"""Private CONNECT relay for SearXNG and the public page reader. No TLS interception."""
import asyncio
import base64
from collections import deque, OrderedDict
from contextlib import suppress
import ipaddress
import json
from pathlib import Path
import re
import socket
import ssl
import sys
import time
from urllib.parse import unquote, urlsplit

from .web_search import wait_seconds

PORT = 8170
CONFIG = Path("/etc/texgroup-egress.json")
WINDOW = 600
MODES = {"direct", "proxy", "auto", "direct-first"}
DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")


def public_name(host):
    return (len(host) <= 253 and DOMAIN.fullmatch(host) and
            host != "texgroup.duckdns.org" and not host.endswith(
                (".local", ".localdomain", ".internal", ".localhost", ".home.arpa",
                 ".lan", ".texgroup.duckdns.org")))


def public_address(answers):
    addresses = [ipaddress.ip_address(row[4][0]) for row in answers]
    for ip in addresses:
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            raise ValueError("Non-public address")
        if ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo or
                                ip in ipaddress.ip_network("64:ff9b::/96")):
            raise ValueError("Address translation")
    if not addresses:
        raise ValueError("No addresses")
    return min(addresses, key=lambda ip: ip.version)


class Gateway:
    def __init__(self, proxy):
        self.proxy = urlsplit(proxy) if proxy else None
        self.recent = deque(maxlen=8192)
        self.active = self.failed = self.paused = 0
        self.last = 0

    def count(self, now):
        while self.recent and self.recent[0] <= now - WINDOW:
            self.recent.popleft()
        return len(self.recent)


class Routes:
    def __init__(self, config):
        self.default = config["default"]
        self.domains = config["domains"]
        proxies = config["proxies"]
        if (not isinstance(self.domains, dict) or len(self.domains) > 512 or
                not all(public_name(name) for name in self.domains) or
                not isinstance(proxies, list) or len(proxies) > 32 or len(set(proxies)) != len(proxies)):
            raise ValueError("Check domains and proxy list")
        for mode in [self.default, *self.domains.values()]:
            if mode not in MODES or (mode == "proxy" and not proxies):
                raise ValueError("Check policy")
        self.gates = [Gateway(None)]
        for proxy in proxies:
            gate = Gateway(proxy)
            url = gate.proxy
            if (not url or url.scheme not in {"http", "https", "socks5", "socks5h"} or
                    not url.hostname or not url.port or url.query or url.fragment or url.path not in ("", "/")
                    or re.search(r"[\x00-\x20\x7f\\]", proxy)):
                raise ValueError("Check proxy")
            self.gates.append(gate)
        self.failed_pairs = OrderedDict()

    def policy(self, host):
        suffix = host
        while "." in suffix:
            if suffix in self.domains:
                return self.domains[suffix]
            suffix = suffix.partition(".")[2]
        return self.default

    def pick(self, host, exclude=None):
        mode = self.policy(host)
        now = time.monotonic()
        best = []
        for gate in self.gates:
            if gate is exclude or gate.paused > now or self.failed_pairs.get((gate, host), 0) > now:
                continue
            if gate.proxy is None and mode == "proxy":
                continue
            if gate.proxy is not None and mode == "direct":
                continue
            best.append(gate)
        if not best:
            raise OSError("No permitted route")
        chosen = min(best, key=lambda g: (mode == "direct-first" and g.proxy is not None,
                                          g.count(now) + g.active, g.last))
        chosen.recent.append(now)
        chosen.last = now
        return chosen

    def failed(self, gate, host):
        gate.failed += 1
        self.failed_pairs[gate, host] = time.monotonic() + 60
        self.failed_pairs.move_to_end((gate, host))
        if len(self.failed_pairs) > 2048:
            self.failed_pairs.popitem(last=False)

    def stats(self):
        now = time.monotonic()
        return {"default": self.default, "rules": len(self.domains),
                "routes": [{"recent": g.count(now), "active": g.active, "failures": g.failed,
                            "paused": max(0, int(g.paused - now))} for g in self.gates]}


class Declined(ValueError):
    """A proxy explicitly refused a tunnel. End the request."""


def credentials(proxy):
    return unquote(proxy.username or "").encode(), unquote(proxy.password or "").encode()


async def http_connect(gate, reader, writer, address, port):
    target = f"[{address}]:{port}" if address.version == 6 else f"{address}:{port}"
    headers = f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n"
    if gate.proxy.username is not None:
        basic = base64.b64encode(b":".join(credentials(gate.proxy))).decode()
        headers += f"Proxy-Authorization: Basic {basic}\r\n"
    writer.write((headers + "\r\n").encode())
    await writer.drain()
    head = await reader.readuntil(b"\r\n\r\n")
    status = head.split(b"\r\n", 1)[0].split()[1:2]
    if status in ([b"502"], [b"504"]):
        raise OSError("Proxy connection error")
    if status != [b"200"]:
        retry = re.search(rb"(?im)^retry-after:[ \t]*([^\r\n]+)", head)
        if status in ([b"407"], [b"429"], [b"503"]):
            gate.paused = time.monotonic() + wait_seconds(retry[1].decode("ascii", "ignore") if retry else "", 60)
        raise Declined


async def socks_connect(gate, reader, writer, address, port):
    method = 2 if gate.proxy.username is not None else 0
    writer.write(bytes([5, 1, method]))
    await writer.drain()
    if await reader.readexactly(2) != bytes([5, method]):
        raise Declined
    if method:
        user, password = credentials(gate.proxy)
        writer.write(bytes([1, len(user)]) + user + bytes([len(password)]) + password)
        await writer.drain()
        if await reader.readexactly(2) != b"\x01\x00":
            raise Declined
    # Pin even for socks5h. A second resolution could reach a private destination.
    kind = 1 if address.version == 4 else 4
    writer.write(bytes([5, 1, 0, kind]) + address.packed + port.to_bytes(2, "big"))
    await writer.drain()
    version, status, reserved, atyp = await reader.readexactly(4)
    if version != 5 or reserved or status == 2:
        raise Declined
    if status:
        raise OSError("SOCKS connection error")
    if atyp == 3:
        size = (await reader.readexactly(1))[0]
    elif atyp in (1, 4):
        size = 4 if atyp == 1 else 16
    else:
        raise Declined
    await reader.readexactly(size + 2)


async def dial(gate, address, port):
    proxy = gate.proxy
    if not proxy:
        return await asyncio.open_connection(str(address), port)
    context = ssl.create_default_context() if proxy.scheme == "https" else None
    try:
        reader, writer = await asyncio.open_connection(proxy.hostname, proxy.port, ssl=context, limit=16384)
    except OSError:
        gate.paused = time.monotonic() + 30
        raise
    try:
        handshake = socks_connect if proxy.scheme.startswith("socks") else http_connect
        await handshake(gate, reader, writer, address, port)
        return reader, writer
    except BaseException:
        writer.close()
        raise


async def connect(routes, host, port):
    if port not in (80, 443) or not public_name(host):
        raise Declined
    answers = await asyncio.get_running_loop().getaddrinfo(host + ".", port, type=socket.SOCK_STREAM)
    address = public_address(answers)
    gate = None
    for attempt in range(2):
        gate = routes.pick(host, gate)
        try:
            async with asyncio.timeout(3):
                reader, writer = await dial(gate, address, port)
            return gate, reader, writer
        except (Declined, ssl.SSLCertVerificationError):
            routes.failed(gate, host)
            raise
        except (OSError, asyncio.IncompleteReadError):
            routes.failed(gate, host)
            if attempt:
                raise


async def copy_stream(source, target):
    while data := await source.read(65536):
        target.write(data)
        await target.drain()


async def tunnel(reader, writer, remote_reader, remote_writer):
    tasks = [asyncio.create_task(copy_stream(reader, remote_writer)),
             asyncio.create_task(copy_stream(remote_reader, writer))]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def handle(routes, reader, writer):
    remote = None
    try:
        async with asyncio.timeout(9):
            head = await reader.readuntil(b"\r\n\r\n")
            line = head.split(b"\r\n", 1)[0]
            if line.startswith(b"GET /status ") and writer.get_extra_info("peername")[0] == "127.0.0.1":
                body = json.dumps(routes.stats()).encode()
                writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Type: application/json\r\n\r\n" + body)
                await writer.drain()
                return
            match = re.fullmatch(rb"CONNECT ([a-zA-Z0-9.-]{1,253}):(80|443) HTTP/1\.[01]", line)
            if not match:
                raise Declined
            host = match[1].decode().lower().rstrip(".")
            gate, upstream, remote = await connect(routes, host, int(match[2]))
        gate.active += 1
        try:
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            async with asyncio.timeout(45):
                await tunnel(reader, writer, upstream, remote)
        finally:
            gate.active -= 1
    except (OSError, ValueError, asyncio.LimitOverrunError, asyncio.IncompleteReadError):
        if remote is None:
            with suppress(OSError):
                writer.write(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
    finally:
        if remote is not None:
            remote.close()
        writer.close()


async def serve(routes):
    server = await asyncio.start_server(lambda r, w: handle(routes, r, w), "0.0.0.0", PORT, limit=16384)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        if "--check" in sys.argv:
            Routes(json.load(sys.stdin))
        else:
            asyncio.run(serve(Routes(json.loads(CONFIG.read_text()))))
    except (ValueError, KeyError, TypeError, OSError):
        sys.exit("Invalid egress configuration or service unavailable")
