import base64
import hashlib
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import httpx

from adapters import attachments, mattermost


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False, trust_env=False)


class AttachmentTests(unittest.TestCase):
    def setUp(self):
        self.content = "Программа концерта".encode()
        self.key = hashlib.sha256(self.content).hexdigest()

    def test_local_parallel_upload_and_shared_object(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"DATA_DIR": folder, "FILES_BACKEND": "local"}):
            with ThreadPoolExecutor(max_workers=5) as executor:
                list(executor.map(lambda _: attachments.put(self.key, self.content), range(12)))
            self.assertEqual(attachments.get(self.key), self.content)
            self.assertEqual([x.name for x in (Path(folder) / "files").iterdir()], [self.key])
            with self.assertRaises(attachments.StorageError):
                attachments.put(self.key, self.content + b"unexpected")
            self.assertEqual(attachments.get(self.key), self.content)
            attachments.delete(self.key)
            attachments.delete(self.key)
            with self.assertRaises(FileNotFoundError):
                attachments.get(self.key)

    def test_local_integrity_and_validated_keys(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"DATA_DIR": folder, "FILES_BACKEND": "local"}):
            for bad in ("abc", self.key.upper(), self.key + "/", "files/unknown"):
                with self.assertRaises(ValueError):
                    attachments.delete(bad)
            attachments.put(self.key, self.content)
            path = Path(folder, "files", self.key)
            path.write_bytes(b"old object")
            with self.assertRaises(attachments.StorageError):
                attachments.get(self.key)
            with self.assertRaises(attachments.StorageError):
                attachments.put(self.key, self.content)
            self.assertEqual(path.read_bytes(), b"old object")
            path.unlink()
            target = Path(folder, "decoy")
            target.write_bytes(self.content)
            path.symlink_to(target)
            with self.assertRaises(OSError):
                attachments.get(self.key)

    def test_webdav_headers_duplicates_and_delete(self):
        with tempfile.TemporaryDirectory() as folder:
            secret = Path(folder) / "dav-password"
            secret.write_text("local-test-value\n")
            env = {"FILES_BACKEND": "webdav", "WEBDAV_URL": "https://cloud.example.invalid/remote.php/dav/files/portal/blobs/",
                   "WEBDAV_USER": "portal", "WEBDAV_PASSWORD_FILE": str(secret)}
            remote, methods = {}, []
            def upstream(request):
                methods.append(request.method)
                self.assertEqual(request.url.path, "/remote.php/dav/files/portal/blobs/" + self.key)
                expected = base64.b64encode(b"portal:local-test-value").decode()
                self.assertEqual(request.headers["authorization"], "Basic " + expected)
                if request.method == "PUT":
                    self.assertEqual(request.headers["if-none-match"], "*")
                    if self.key in remote:
                        return httpx.Response(412)
                    remote[self.key] = request.content
                    return httpx.Response(201)
                if request.method == "GET":
                    return httpx.Response(200, content=remote[self.key]) if self.key in remote else httpx.Response(404)
                if self.key not in remote:
                    return httpx.Response(404)
                del remote[self.key]
                return httpx.Response(204)

            with patch.dict(os.environ, env), patch.object(attachments, "_client", side_effect=lambda: client(upstream)):
                attachments.put(self.key, self.content)
                attachments.put(self.key, self.content)
                self.assertEqual(attachments.get(self.key), self.content)
                attachments.delete(self.key)
                attachments.delete(self.key)
                with self.assertRaises(FileNotFoundError):
                    attachments.get(self.key)
            self.assertEqual(methods, ["PUT", "PUT", "GET", "GET", "DELETE", "DELETE", "GET"])

    def test_remote_integrity_tls_and_redirects(self):
        env = {"FILES_BACKEND": "webdav", "WEBDAV_URL": "https://cloud.example.invalid/blobs", "WEBDAV_USER": "test",
               "WEBDAV_PASSWORD": "simulated", "WEBDAV_PASSWORD_FILE": ""}
        def redirect(request):
            return httpx.Response(302, headers={"Location": "https://other.example.invalid/payload"})
        with patch.dict(os.environ, env), patch.object(attachments, "_client", side_effect=lambda: client(redirect)):
            with self.assertRaisesRegex(attachments.StorageError, "302"):
                attachments.get(self.key)
        with patch.dict(os.environ, {**env, "WEBDAV_URL": "http://cloud.example.invalid"}):
            with self.assertRaisesRegex(attachments.StorageError, "HTTPS"):
                attachments.get(self.key)
        with patch.dict(os.environ, env), patch.object(attachments, "_client",
                                                      side_effect=lambda: client(lambda r: httpx.Response(200, content=b"altered"))):
            with self.assertRaisesRegex(attachments.StorageError, "контрольная сумма"):
                attachments.get(self.key)


class MattermostTests(unittest.TestCase):
    base = "https://chat.example.invalid/mm"
    token = "local-test-token"
    channel = "c" * 26
    root = "r" * 26
    user = "u" * 26

    def test_create_post_and_reply(self):
        def upstream(request):
            self.assertEqual((request.method, request.url.path), ("POST", "/mm/api/v4/posts"))
            self.assertEqual(request.headers["authorization"], "Bearer " + self.token)
            data = json.loads(request.content)
            self.assertEqual(data["channel_id"], self.channel)
            self.assertEqual(data["message"], "Проверка")
            return httpx.Response(201, json={"id": "a" * 26, "channel_id": data["channel_id"], "root_id": data.get("root_id", "")})
        with patch.object(mattermost, "_client", side_effect=lambda: client(upstream)):
            for root in ("", self.root):
                self.assertEqual(mattermost.post(self.base, self.token, self.channel, "Проверка", root), "a" * 26)
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            mattermost.post(self.base.replace("https:", "http:"), self.token, self.channel, "Проверка")

    def test_uncertain_post_is_not_retried(self):
        count = []
        def no_reply(request):
            count.append(request)
            raise httpx.ReadTimeout("transmitted", request=request)
        with patch.object(mattermost, "_client", side_effect=lambda: client(no_reply)):
            with self.assertRaises(mattermost.MattermostError) as raised:
                mattermost.post(self.base, self.token, self.channel, "Готово")
            self.assertTrue(raised.exception.uncertain)
            self.assertNotIn(self.token, str(raised.exception))
        self.assertEqual(len(count), 1)

    def test_inclusive_cursor_explicit_replies_and_pagination(self):
        def row(key, message, at, **fields):
            return {"id": key * 26, "channel_id": self.channel, "root_id": self.root, "message": message,
                    "user_id": self.user, "create_at": at, **fields}
        a = row("a", "!организатору Да", 100)
        b = row("b", "Служебная запись", 100)
        c = row("c", "!организатору Личное", 102, channel_id="w" * 26)
        d = row("d", "!организатору Старое", 99)
        e = row("e", "!организатору Из другой ветки", 103, root_id="x" * 26)
        f = row("f", "!организатору Из входящего webhook", 104, props={"from_webhook": "true"})
        g = row("g", "!организатору Удалено", 105, delete_at=110)
        h = row("h", "!Организатору\nУточните время", 100)
        def response(rows, more):
            all_rows = [{"id": self.root, "channel_id": self.channel, "root_id": ""}, *rows]
            return httpx.Response(200, json={"order": [r["id"] for r in all_rows],
                                            "posts": {r["id"]: r for r in all_rows}, "has_next": more})
        requests = []
        def upstream(request):
            self.assertEqual(request.url.path, "/mm/api/v4/posts/" + self.root + "/thread")
            requests.append(request)
            if len(requests) == 1:
                self.assertEqual(request.url.params.get("fromCreateAt"), "99")
                return response([d, a, b], True)
            self.assertEqual(request.url.params.get("fromPost"), b["id"])
            self.assertEqual(request.url.params.get("fromCreateAt"), "100")
            return response([a, h, c, e, f, g], False)
        with patch.object(mattermost, "_client", side_effect=lambda: client(upstream)):
            result = mattermost.read_replies(self.base, self.token, self.root, since=100)
        self.assertEqual([r["text"] for r in result], ["Да", "Уточните время"])
        self.assertEqual(set(result[0]), {"id", "user_id", "channel_id", "text", "at"})


if __name__ == "__main__":
    unittest.main()
