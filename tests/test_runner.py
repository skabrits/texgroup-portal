"""Local contract tests; only a fixed, repository-owned example is executed."""
import hashlib
import json
import os
import socket
import shutil
import ssl
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from adapters import demo
from runner import client, entry
from runner.broker import approved_public, handle_call, matching_route, source_fetch
from runner.protocol import RunnerError, json_bytes
from runner.supervisor import container_args, drain, policy_for

ROOT = Path(__file__).resolve().parents[1]
CODE = b"""API_VERSION = 1
def pull(config, cursor, fetch):
    return {"records": [{"entity":"equipment","external_id":"lamp","version":"1",
                          "data":{"title": config["title"]}}], "cursor":"1", "complete": True}
"""


class FileProtocolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.slot = Path(self.temp.name) / "demo"
        for name in ("in", "out"):
            (self.slot / name).mkdir(parents=True)

    def submit(self, **kwargs):
        return client.submit(self.slot, CODE, {"title": "Софит"}, None, **kwargs)

    def test_round_trip_fixed_example(self):
        uid = self.submit()
        self.assertIsNone(client.poll(self.slot, uid))
        def actual_entry(payload):
            result = subprocess.run([sys.executable, "-IB", str(ROOT / "runner/entry.py")],
                                    input=json_bytes(payload), stdout=subprocess.PIPE,
                                    check=True, timeout=5)
            return json.loads(result.stdout)
        self.assertEqual(drain(self.slot, actual_entry), 1)
        self.assertEqual(client.poll(self.slot, uid)["records"][0]["data"]["title"], "Софит")
        self.assertEqual(drain(self.slot, actual_entry), 0)
        self.assertEqual(self.submit(job_id=uid), uid)
        with self.assertRaises(RunnerError):
            client.submit(self.slot, CODE, {"title": "другая версия"}, None, job_id=uid)

    def test_foreign_slot_and_digest(self):
        uid = self.submit()
        request = json.loads((self.slot / "in" / f"{uid}.json").read_bytes())
        out = self.slot / "out" / f"{uid}.json"
        response = {"protocol": 1, "slot": "different", "id": uid, "digest": request["digest"], "status": "ok",
                    "batch": {"records": [], "complete": True, "cursor": None}}
        out.write_bytes(json_bytes(response))
        with self.assertRaises(RunnerError):
            client.poll(self.slot, uid)
        response.update(slot="demo", digest=hashlib.sha256(b"old").hexdigest())
        out.write_bytes(json_bytes(response))
        with self.assertRaises(RunnerError):
            client.poll(self.slot, uid)

    def test_input_age_and_errors(self):
        uid = self.submit()
        path = self.slot / "in" / f"{uid}.json"
        os.utime(path, (1, 1))
        self.assertEqual(drain(self.slot, lambda _: self.fail("просроченное задание запущено")), 1)
        with self.assertRaisesRegex(RunnerError, "устарело"):
            client.poll(self.slot, uid)

    def test_slot_name_and_duplicate_rows(self):
        with self.assertRaises(RunnerError):
            client.submit(self.slot / "..", CODE, {}, None)
        uid = self.submit()
        row = {"entity": "equipment", "external_id": "same", "version": "1", "data": {"title": "цикл"}}
        drain(self.slot, lambda _: {"records": [row, row], "complete": True, "cursor": None})
        with self.assertRaises(RunnerError):
            client.poll(self.slot, uid)

    def test_docker_limits_and_mount(self):
        args = container_args("test-image", "/private/socket", "owner")
        self.assertIn("--network=none", args)
        self.assertIn("--read-only", args)
        self.assertIn("--cap-drop=ALL", args)
        self.assertIn("--memory=128m", args)
        self.assertIn("--cpus=0.5", args)
        self.assertEqual(args.count("--mount"), 1)
        mount = args[args.index("--mount") + 1]
        self.assertEqual(mount, "type=bind,source=/private/socket,target=/run/adapter-broker.sock,readonly")


class BrokerTests(unittest.TestCase):
    def test_bounded_https_contract(self):
        policy = {"routes": [{"url": "https://feeds.example.org/calendar", "methods": ["REPORT"], "query": ["cursor"]}]}
        route, part, query = matching_route(policy, "REPORT", "https://feeds.example.org/calendar?cursor=2")
        self.assertEqual(query, {"cursor": "2"})
        for method, url in [("GET", route["url"]), ("REPORT", "https://example.org/calendar"),
                            ("REPORT", route["url"] + "?extra=A"), ("REPORT", route["url"] + "/more"),
                            ("REPORT", "http://feeds.example.org/calendar")]:
            with self.subTest(url=url, method=method), self.assertRaises(RunnerError):
                matching_route(policy, method, url)
        self.assertFalse(approved_public("127.0.0.1"))
        self.assertFalse(approved_public("169.254.169.254"))
        self.assertFalse(approved_public("::ffff:192.168.1.1"))
        self.assertTrue(approved_public("93.184.216.34"))

    def test_own_file_and_database(self):
        with tempfile.TemporaryDirectory() as folder:
            f = Path(folder)
            (f / "sample.txt").write_text("Микрофон", encoding="utf-8")
            dbfile = f / "inventory.sqlite3"
            with sqlite3.connect(dbfile) as db:
                db.execute("CREATE TABLE items(id integer, name text)")
                db.execute("INSERT INTO items VALUES(1,'Свет')")
            query_file = f / "export.sql"
            query_file.write_text("SELECT id,name FROM items WHERE id > CAST(COALESCE(:cursor,'0') AS integer)")
            cfg = {"slot": "demo", "routes": [
                {"url": "source://export/item-file", "file": str(f / "sample.txt")},
                {"url": "source://export/items", "driver": "sqlite", "sqlite_file": str(dbfile),
                 "query_file": str(query_file), "query": ["cursor"]}]}
            conf = f / "policy.json"
            conf.write_bytes(json_bytes(cfg))
            self.assertEqual(policy_for(conf, "demo"), cfg)
            self.assertEqual(source_fetch(cfg, {"method": "GET", "url": "source://export/item-file"}, 0).decode(), "Микрофон")
            self.assertEqual(json.loads(source_fetch(cfg, {"method": "GET", "url": "source://export/items?cursor=0"}, 0)),
                             [{"id": 1, "name": "Свет"}])
            with self.assertRaises(RunnerError):
                source_fetch(cfg, {"method": "GET", "url": "source://export/item-file", "headers": {"Authorization": "sample"}}, 0)

    def test_demo_source_over_private_socket(self):
        route = {"url": "source://demo/feed", "file": str(ROOT / "examples/demo-feed.json")}
        policy = {"routes": [route]}

        def fetch(method, url, *, headers=None, body=None):
            # A real OS socket pair exercises the same framing as the mounted Unix socket.
            server, peer = socket.socketpair()
            with server, peer:
                thread = threading.Thread(target=handle_call,
                                          args=(server, policy, time.monotonic() + 2, 4 * 1024 * 1024))
                thread.start()
                try:
                    return entry.exchange(peer, method, url, headers=headers, body=body)
                finally:
                    thread.join(2)
                    self.assertFalse(thread.is_alive())

        batch = demo.pull({"url": route["url"]}, None, fetch)
        self.assertEqual({row["entity"] for row in batch["records"]}, {"calendar", "equipment"})
        second = demo.pull({"url": route["url"]}, batch["cursor"], fetch)
        self.assertEqual(second["records"], [])
        with self.assertRaises(OSError):
            fetch("GET", "source://unpublished/feed")


    @unittest.skipUnless(shutil.which("openssl"), "для локального теста TLS нужен openssl")
    def test_tls_pin_credentials_and_redirect(self):
        import http.server

        received = []
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                received.append((self.path, self.headers.get("Authorization")))
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/missing")
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"allowed")

            def log_message(self, *args):
                pass

        with tempfile.TemporaryDirectory() as folder, http.server.HTTPServer(("127.0.0.1", 0), Handler) as server:
            directory = Path(folder)
            cert, key, secret = directory / "ca.pem", directory / "test.key", directory / "auth"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=source.example.test", "-addext", "subjectAltName=DNS:source.example.test",
                            "-keyout", str(key), "-out", str(cert)], capture_output=True, check=True, timeout=10)
            secret.write_text("Bearer fixture", encoding="ascii")
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.04})
            thread.start()
            base = f"https://source.example.test:{server.server_port}"
            route = {"url": base + "/items", "connect_ips": ["127.0.0.1"], "authorization_file": str(secret),
                     "ca_file": str(cert), "query": ["page"]}
            cfg = {"routes": [route, {**route, "url": base + "/redirect"}]}
            try:
                self.assertEqual(source_fetch(cfg, {"method": "GET", "url": base + "/items?page=2"}, time.monotonic() + 3), b"allowed")
                with self.assertRaises(RunnerError):
                    source_fetch(cfg, {"method": "GET", "url": base + "/redirect"}, time.monotonic() + 3)
                self.assertEqual(received, [("/items?page=2", "Bearer fixture"), ("/redirect", "Bearer fixture")])
            finally:
                server.shutdown()
                thread.join(2)


class InstallFromGitTests(unittest.TestCase):
    def test_verified_blob_uploaded_once(self):
        import http.server

        calls = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                calls.append((self.path, self.headers["Authorization"], self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        with tempfile.TemporaryDirectory() as folder, http.server.HTTPServer(("127.0.0.1", 0), Handler) as server:
            root = Path(folder)
            def git(*args):
                return subprocess.check_output(["git", "-C", folder, *args], stderr=subprocess.DEVNULL).decode().strip()
            git("init", "-q")
            (root / "sample.py").write_bytes(CODE)
            git("add", "sample.py")
            git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")
            rev = git("rev-parse", "HEAD")
            (root / "sample.py").write_bytes(b"# local unstaged change")
            token = root / "test-token"
            token.write_text("local-fixture")
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
            thread.start()
            argv = [sys.executable, str(ROOT / "ops/install-adapter"), "--repo", folder, "--commit", rev,
                    "--path", "sample.py", "--source", "demo", "--portal", f"http://127.0.0.1:{server.server_port}",
                    "--token-file", str(token), "--sha256"]
            try:
                valid = subprocess.run([*argv, hashlib.sha256(CODE).hexdigest()], capture_output=True, timeout=5)
                self.assertEqual(valid.returncode, 0, valid.stderr)
                self.assertEqual(calls[0][:2], ("/api/v1/sources/demo/code", "Bearer local-fixture"))
                self.assertIn(CODE, calls[0][2])
                self.assertNotIn(b"local unstaged change", calls[0][2])
                invalid = subprocess.run([*argv, "f" * 64], capture_output=True, timeout=5)
                self.assertNotEqual(invalid.returncode, 0)
                self.assertEqual(len(calls), 1)
            finally:
                server.shutdown()
                thread.join(2)
