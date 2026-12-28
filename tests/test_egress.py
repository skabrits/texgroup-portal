"""Synthetic ingress and egress checks. No external connection required."""
import asyncio
import ipaddress
import json
import os
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from portal import egress, lab, reader
from runner import supervisor
from runner.protocol import RunnerError, lab_seconds


def routes(mode="auto", rules=None):
    return egress.Routes({"default": mode, "domains": rules or {},
                          "proxies": ["http://a.test:80", "socks5h://b.test:1080"]})


def dns(address):
    return [(0, 0, 0, "", (address, 443))]


class Selection(unittest.IsolatedAsyncioTestCase):
    def test_balanced_window_and_specific_overrides(self):
        pool = routes(rules={"a.test": "direct", "b.test": "proxy", "c.b.test": "direct"})
        now = time.monotonic()
        with patch.object(egress.time, "monotonic", return_value=now) as clock:
            for _ in range(9):
                pool.pick("outside.test")
            self.assertEqual([g.count(now) for g in pool.gates], [3, 3, 3])
            self.assertIsNone(pool.pick("docs.a.test").proxy)
            self.assertIsNotNone(pool.pick("b.test").proxy)
            self.assertIsNone(pool.pick("c.b.test").proxy)
            self.assertEqual(pool.policy("notb.test"), "auto")
            clock.return_value = now + 601
            self.assertTrue(all(item["recent"] == 0 for item in pool.stats()["routes"]))

    async def test_direct_first_retries_transport_once_and_remembers_failure(self):
        pool = routes("direct-first")
        lookup = patch.object(asyncio.get_running_loop(), "getaddrinfo", return_value=dns("93.184.216.34"))
        with lookup, patch.object(egress, "dial", side_effect=[TimeoutError(), ("r", "w")]) as dial:
            gate, _, _ = await egress.connect(pool, "a.test", 443)
            self.assertIsNotNone(gate.proxy)
            self.assertIsNone(dial.await_args_list[0].args[0].proxy)
            self.assertEqual(dial.await_count, 2)
            self.assertIsNotNone(pool.pick("a.test").proxy)
            self.assertIsNone(pool.pick("b.test").proxy)

    async def test_no_downgrade_no_replay_on_refusal(self):
        for mode, failure, count in (("direct", TimeoutError, 1), ("proxy", OSError, 2),
                                     ("proxy", egress.Declined, 1), ("auto", egress.Declined, 1)):
            pool = routes(mode)
            with patch.object(asyncio.get_running_loop(), "getaddrinfo", return_value=dns("93.184.216.34")), \
                    patch.object(egress, "dial", side_effect=failure) as dial:
                with self.assertRaises((OSError, egress.Declined)):
                    await egress.connect(pool, "a.test", 443)
                self.assertEqual(dial.await_count, count)
                for call in dial.await_args_list:
                    if mode == "proxy":
                        self.assertIsNotNone(call.args[0].proxy)
                    if mode == "direct":
                        self.assertIsNone(call.args[0].proxy)
        with self.assertRaises(ValueError):
            egress.Routes({"proxies": [], "default": "direct", "domains": {"foo.test": "proxy"}})

    async def test_public_only_including_proxy_and_dns_rebinding(self):
        pool = routes("proxy")
        with patch.object(asyncio.get_running_loop(), "getaddrinfo") as lookup, \
                patch.object(egress, "dial") as dial:
            for host in ("localhost", "a.texgroup.duckdns.org", "a.internal", "192.168.1.1", "bad..test"):
                with self.assertRaises(ValueError):
                    await egress.connect(pool, host, 443)
            lookup.assert_not_called()
            for address in ("10.0.0.2", "::1", "::ffff:127.0.0.1", "64:ff9b::a9fe:a9fe", "224.0.0.1"):
                lookup.return_value = dns("93.184.216.34") + dns(address)
                with self.assertRaises(ValueError):
                    await egress.connect(pool, "a.test", 443)
            dial.assert_not_called()

    async def test_real_reader_connection_via_local_proxy(self):
        requests = []

        async def proxy(rx, tx):
            try:
                requests.append(await rx.readuntil(b"\r\n\r\n"))
                tx.write(b"HTTP/1.1 200 OK\r\n\r\n")
                await tx.drain()
                requests.append(await rx.readuntil(b"\r\n\r\n"))
                tx.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\n\r\nOK")
                await tx.drain()
            finally:
                tx.close()

        async with await asyncio.start_server(proxy, "127.0.0.1", 0) as server:
            url = f"http://user:abc@127.0.0.1:{server.sockets[0].getsockname()[1]}"
            pool = egress.Routes({"default": "proxy", "domains": {}, "proxies": [url]})
            async with await asyncio.start_server(lambda r, w: egress.handle(pool, r, w), "127.0.0.1", 0) as relay:
                real = reader.socket.create_connection
                def local(addr, timeout, source_address=None):
                    self.assertEqual(addr, ("search-egress", egress.PORT))
                    return real(relay.sockets[0].getsockname(), timeout, source_address)
                with patch.dict(os.environ, PORTAL_READER_EGRESS="1"), \
                        patch.object(asyncio.get_running_loop(), "getaddrinfo", return_value=dns("93.184.216.34")), \
                        patch.object(reader.socket, "create_connection", local):
                    result = await asyncio.to_thread(reader.fetch, "http://a.test/doc")
            self.assertEqual(result, ("text/plain", "OK"))
            self.assertIn(b"CONNECT 93.184.216.34:80", requests[0])
            self.assertIn(b"Proxy-Authorization: Basic", requests[0])
            self.assertIn(b"Host: a.test", requests[1])
            self.assertNotIn(b"Proxy-Authorization", requests[1])
            self.assertNotIn("abc", json.dumps(pool.stats()))

    async def test_socks_ip_and_retry_after(self):
        gate = egress.Gateway("socks5h://guest:pw@proxy.test:1080")
        rx = asyncio.StreamReader()
        rx.feed_data(b"\x05\x02\x01\x00\x05\x00\x00\x01" + bytes(6))
        tx = Mock(drain=AsyncMock())
        ip = ipaddress.ip_address("93.184.216.34")
        await egress.socks_connect(gate, rx, tx, ip, 443)
        self.assertEqual(tx.write.call_args.args[0], b"\x05\x01\x00\x01" + ip.packed + b"\x01\xbb")
        gate = egress.Gateway("https://proxy.test:443")
        rx.feed_data(b"HTTP/1.1 429 Busy\r\nRetry-After: 300\r\n\r\n")
        with self.assertRaises(egress.Declined):
            await egress.http_connect(gate, rx, tx, ip, 443)
        self.assertGreater(gate.paused, time.monotonic() + 295)


class Calculation(unittest.TestCase):
    def test_configurable_resources_only_apply_to_calculations(self):
        with patch.dict(os.environ, TEXGROUP_LAB_CPUS="1.5", TEXGROUP_LAB_MEMORY_MIB="2048",
                        TEXGROUP_LAB_SECONDS="181"):
            cmd = supervisor.container_args("test", None, "lab")
            self.assertIn("--cpus=1.5", cmd)
            self.assertIn("--memory=2048m", cmd)
            self.assertIn("--memory-swap=2048m", cmd)
            self.assertIn("--ulimit=cpu=274:275", cmd)
            adapter = supervisor.container_args("test", "/private/socket", "regular")
            self.assertIn("--cpus=0.5", adapter)
            self.assertIn("--memory=128m", adapter)
            self.assertIn("--memory-swap=128m", adapter)
            self.assertIn("--ulimit=cpu=25:26", adapter)

    def test_invalid_limits_fail_before_container_start(self):
        for key, values in {"TEXGROUP_LAB_CPUS": ["", "0", "NaN", "inf", "-1", "0.001", "1 --privileged"],
                            "TEXGROUP_LAB_MEMORY_MIB": ["", "0", "-1", "5", "1g", "2.5"]}.items():
            for value in values:
                with self.subTest(key=key, value=value), patch.dict(os.environ, {key: value}):
                    with self.assertRaises(RunnerError):
                        supervisor.container_args("test", None, "lab")

    def test_deadline_and_cpu_budget(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(lab_seconds(), 120)
            for budget in (30, 120, 181):
                os.environ["TEXGROUP_LAB_SECONDS"] = str(budget)
                self.assertGreater(lab.wait_limit(), budget)
                with patch.object(supervisor, "collect") as collect, patch.object(supervisor, "clear_owned_container"):
                    now = time.monotonic()
                    supervisor.execute_lab({}, image="test", owner="local")
                    cmd, _, deadline = collect.call_args.args
                    self.assertAlmostEqual(deadline - now, budget, delta=0.5)
                    cpu = next(v for v in cmd if v.startswith("--ulimit=cpu="))
                    self.assertGreater(int(cpu.rsplit("=", 1)[1].split(":")[0]), budget)
                    self.assertIn("--network=none", cmd)
                    self.assertNotIn("--mount", cmd)
                self.assertIn("--ulimit=cpu=25:26", supervisor.container_args("test", "/tmp/test", "local"))
            for bad in ("", "-1", "0", "30s", "4000"):
                os.environ["TEXGROUP_LAB_SECONDS"] = bad
                with self.assertRaises(RunnerError):
                    lab_seconds()
