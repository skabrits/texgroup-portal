import io
import os
from pathlib import Path
from unittest.mock import patch

import httpx
from PIL import Image

from portal import delivery, telegram, telegram_api, telegram_poll
from portal.config import cfg
from portal.db import pack, transaction
from tests.test_portal import PortalFixture


class TelegramCase(PortalFixture):
    def setUp(self):
        super().setUp()
        # Complete the demo event and queue before tracking a new discussion.
        self.drain()

    def private_only(self):
        options = cfg().telegram
        options.routes = {}
        options.queue_chat = options.finance_chat = 0
        options.queue_thread = options.finance_thread = 0

    def send(self, request):
        return self.cmd(
            "organizer",
            "message.send",
            {"id": request["id"], "direction": "sound", "text": "Нужен один микрофон"},
        )

    def finish_topics(self):
        self.drain()
        with transaction() as s:
            s.run("UPDATE outbox SET next_at=0 WHERE status='retry'")
        self.drain()

    def private_message(self, role, text, thread=None):
        tg_id = int(self.tsv[role])
        return {
            "message": {
                "from": {"id": tg_id},
                "chat": {"id": tg_id, "type": "private"},
                "text": text,
                "message_thread_id": thread,
            }
        }

    def test_invite_in_profile_and_join_request_recheck(self):
        chats = self.get("sound", "me")["telegram_chats"]
        self.assertEqual({c["id"] for c in chats}, {"-1001", "-1003"})
        invite = "/api/v1/telegram/chats/-1003/invite"
        client = self.browsers["sound"]
        self.assertEqual(client.post(invite).json(), {"url": "https://t.me/+demo", "expires_in": 3600})
        self.assertEqual(self.browsers["organizer"].post(invite).status_code, 403)
        self.assertEqual(client.post(invite.replace("-1003", "-1002")).status_code, 403)

        def join(role):
            return self.hook(
                {"chat_join_request": {"chat": {"id": -1003}, "from": {"id": int(self.tsv[role])}}}
            )

        self.assertFalse(join("other")["accepted"])
        self.assertTrue(join("sound")["accepted"])
        with transaction() as s:
            s.run("UPDATE principals SET groups_json=? WHERE id=?", (pack(["tg-team"]), self.people["sound"]))
        self.assertEqual(client.post(invite).status_code, 403)
        with patch.object(delivery, "tg") as api:
            self.drain()
            self.assertEqual(
                [c.args[0] for c in api.call_args_list if c.args[0].endswith("ChatJoinRequest")],
                ["declineChatJoinRequest", "declineChatJoinRequest"],
            )
        self.cmd("sound", "telegram.unlink")
        self.assertEqual(self.get("sound", "me")["telegram_chats"], [])

    @patch.dict(os.environ, {"TELEGRAM_PRIVATE_TOPICS": "1"})
    def test_private_topics_with_and_without_shared_chats(self):
        r = self.apply_request(equipment=[], readers=[self.people["chief"]])
        self.approve(r)
        self.send(r)
        self.finish_topics()
        with transaction(False) as s:
            self.assertFalse(s.rows("SELECT * FROM topic_map WHERE project=?", (r["id"],)))
            threads = s.rows("SELECT * FROM telegram_private_topics WHERE project=?", (r["id"],))
        self.assertEqual([row["person"] for row in threads], [self.people["chief"]])
        thread = int(threads[0]["thread"])
        self.assertTrue(self.hook(self.private_message("chief", "Принято", thread))["accepted"])
        self.finish_topics()
        self.assertEqual(len(self.get("organizer", "messages?project=" + r["id"])), 2)
        with transaction(False) as s:
            records = s.rows("SELECT chat FROM telegram_private_topics WHERE project=?", (r["id"],))
            self.assertEqual({r["chat"] for r in records}, {self.tsv["chief"], self.tsv["organizer"]})

    @patch.dict(os.environ, {"TELEGRAM_PRIVATE_TOPICS": "1"})
    def test_no_chats_relay_and_revocation(self):
        self.private_only()
        self.assertEqual(self.hook(self.private_message("sound", "/join"))["chats"], 0)
        r = self.apply_request(equipment=[])
        self.drain()
        with transaction(False) as s:
            self.assertTrue(
                s.one("SELECT * FROM bot_messages WHERE target=? AND chat=?", (r["id"], self.tsv["chief"]))
            )
        self.approve(r)
        self.send(r)
        self.finish_topics()
        with transaction(False) as s:
            threads = s.rows("SELECT * FROM telegram_private_topics WHERE project=?", (r["id"],))
            self.assertEqual(
                {entry["chat"] for entry in threads}, {self.tsv[x] for x in ["chief", "rookie", "sound"]}
            )
        thread = int(next(entry["thread"] for entry in threads if entry["chat"] == self.tsv["sound"]))
        with patch.object(delivery, "tg", wraps=delivery.tg) as api:
            self.assertTrue(self.hook(self.private_message("sound", "Подключу", thread))["accepted"])
            self.finish_topics()
            self.assertEqual(
                {
                    call.args[1]["chat_id"]
                    for call in api.call_args_list
                    if call.args[0] == "sendMessage" and "Подключу" in call.args[1]["text"]
                },
                {self.tsv[x] for x in ["chief", "rookie", "organizer"]},
            )
        with transaction() as s:
            s.run("UPDATE principals SET groups_json=? WHERE id=?", (pack(["tg-team"]), self.people["sound"]))
        self.assertFalse(self.hook(self.private_message("sound", "Старая тема", thread))["accepted"])
        self.assertEqual(len(self.get("organizer", "messages?project=" + r["id"])), 2)

    def test_shared_topic_on_approval_created_once(self):
        r = self.apply_request(equipment=[])
        self.approve(r)
        with patch.object(delivery, "tg", wraps=delivery.tg) as api:
            self.drain()
            with transaction(False) as s:
                self.assertTrue(s.one("SELECT * FROM topic_map WHERE project=? AND chat='-1003'", (r["id"],)))
            self.send(r)
            self.drain()
            self.assertEqual(
                [call.args[1]["chat_id"] for call in api.call_args_list if call.args[0] == "createForumTopic"],
                [-1003],
            )

    def prepare_package(self):
        self.private_only()
        people = self.get("finance", "telegram/finance-recipients")
        self.assertEqual({p["id"] for p in people}, {self.people["chief"], self.people["finance"]})
        self.assertEqual(self.browsers["other"].get("/api/v1/telegram/finance-recipients").status_code, 403)
        purchase = self.cmd(
            "finance",
            "purchase.save",
            {"title": "Доставка", "amount": "320.00", "lines": [{"title": "Доставка", "service": True}]},
        )
        image = io.BytesIO()
        Image.new("RGB", (4, 4)).save(image, format="PNG")
        upload = self.browsers["finance"].post(
            "/api/v1/files",
            params={"kind": "purchases", "id": purchase["id"]},
            files={"file": ("receipt.png", image.getvalue(), "image/png")},
        )
        self.assertEqual(upload.status_code, 200)
        draft = self.cmd("finance", "compensation.create", {"purchases": [purchase["id"]]})
        args = {"id": draft["id"]}
        self.cmd("finance", "compensation.send", args, 422)
        self.cmd("finance", "compensation.send", {**args, "recipient_id": self.people["sound"]}, 403)
        self.cmd("finance", "compensation.send", {**args, "recipient_id": self.people["chief"]})
        return draft["id"]

    def test_single_finance_recipient_receives_text_and_receipt(self):
        package_id = self.prepare_package()
        with patch.object(delivery, "tg", wraps=delivery.tg) as api:
            self.drain()
            self.assertEqual([call.args[0] for call in api.call_args_list], ["sendMessage", "sendDocument"])
            for call in api.call_args_list:
                self.assertEqual(call.args[1]["chat_id"], self.tsv["chief"])
        self.assertEqual(self.get("finance", "compensations/" + package_id)["status"], "sent")

    def test_finance_recipient_revoked_before_attachment(self):
        self.prepare_package()
        with patch.object(delivery, "tg", wraps=delivery.tg) as api:
            self.assertTrue(delivery.once())
            self.cmd("chief", "telegram.unlink")
            self.drain()
            self.assertEqual([c.args[0] for c in api.call_args_list], ["sendMessage"])
            self.assertEqual(api.call_args.args[1]["chat_id"], self.tsv["chief"])
        with transaction(False) as s:
            self.assertTrue(s.one("SELECT * FROM outbox WHERE kind='compensation' AND status='failed'"))

    @patch.dict(os.environ, TELEGRAM_UPDATES="polling", TELEGRAM_ENABLED="1")
    def test_proxy_disconnect_reduces_wait_without_advancing_offset(self):
        calls = []
        replies = iter([81, httpx.RemoteProtocolError("SECRET"), httpx.ReadTimeout("SECRET"),
                        81, 82, telegram_poll.PollError("429", 92), KeyboardInterrupt()])

        def poll(offset, timeout):
            calls.append((offset, timeout))
            result = next(replies)
            if isinstance(result, BaseException):
                raise result
            return result

        with (
            patch.object(telegram_poll, "HEARTBEAT", Path(self.tmp.name) / "poll"),
            patch.object(telegram_poll, "receive", poll),
            patch.object(telegram_poll.time, "sleep") as pause,
            patch("builtins.print") as messages,
            self.assertRaises(KeyboardInterrupt),
        ):
            telegram_poll.serve()
        self.assertEqual(calls, [(None, 5), (81, 5), (81, 1), (81, 0), (81, 0), (82, 0), (82, 0)])
        self.assertEqual([call.args[0] for call in pause.call_args_list], [2, 2, 3, 92])
        self.assertNotIn("SECRET", str(messages.call_args_list))

    @patch.dict(os.environ, {"TELEGRAM_UPDATES": "polling"})
    def test_poll_commits_then_acknowledges_and_replays_safely(self):
        update = {"update_id": 1000, **self.private_message("sound", "/join")}
        self.assertEqual(
            self.browsers["chief"]
            .post("/hooks/telegram", json=update, headers={"X-Telegram-Bot-Api-Secret-Token": "local-hook"})
            .status_code,
            404,
        )
        batch = [update, {**update, "update_id": 1001}]

        def interrupted(store, item):
            telegram.process(store, item)
            if item["update_id"] == 1001:
                raise OSError("interrupted")

        real_process = telegram.process
        with (
            patch.object(telegram_poll, "HEARTBEAT", Path(self.tmp.name) / "poll"),
            patch.object(telegram_poll, "updates", return_value=batch),
        ):
            with patch.object(telegram_poll, "telegram") as handler:
                handler.process.side_effect = interrupted
                with self.assertRaises(OSError):
                    telegram_poll.receive(None)
            self.assertIs(telegram.process, real_process)
            with transaction(False) as s:
                self.assertEqual(len(s.rows("SELECT * FROM receipts WHERE domain='telegram'")), 1)
            self.assertEqual(telegram_poll.receive(None), 1002)
            self.assertEqual(telegram_poll.receive(None), 1002)
            with transaction(False) as s:
                self.assertEqual(len(s.rows("SELECT * FROM receipts WHERE domain='telegram'")), 2)
                self.assertEqual(len(s.rows("SELECT * FROM outbox WHERE kind='member.invite'")), 4)

    @patch.dict(os.environ, {"TELEGRAM_UPDATES": "polling", "TELEGRAM_ENABLED": "1"})
    def test_single_transport_upload_poll_and_download(self):
        self.private_only()
        proxy = Path(self.tmp.name) / "telegram_proxy"
        r = self.apply_request(equipment=[])
        message = self.send(r)
        job = {
            "kind": "tg.download",
            "target": message["id"],
            "body": pack(
                {
                    "file": "tg-file",
                    "filename": "test.png",
                    "actor": self.people["organizer"],
                    "tgid": self.tsv["organizer"],
                }
            ),
        }
        with patch.dict(os.environ, {"TELEGRAM_PROXY_FILE": str(proxy)}):
            with self.assertRaises(FileNotFoundError):
                telegram_api.transport()
            proxy.write_text("invalid")
            with self.assertRaises(ValueError):
                telegram_api.transport()
            proxy.write_text("socks5://example.test:1080")
            with (
                patch.object(httpx, "post") as post,
                patch.object(httpx, "stream") as stream,
                patch("portal.files.upload"),
            ):
                post.return_value = httpx.Response(200, json={"ok": True, "result": []})
                self.assertEqual(telegram_poll.updates(123), [])
                self.assertEqual(post.call_args.kwargs["json"]["offset"], 123)
                delivery.tg("sendDocument", {"chat_id": 123}, ("demo.txt", b"demo", "text/plain"))
                self.assertIn("document", post.call_args.kwargs["files"])
                post.return_value = httpx.Response(200, json={"ok": True, "result": {"file_path": "demo/path"}})
                with transaction() as s:
                    delivery.deliver(s, job)
                self.assertEqual(post.call_count, 3)
                stream.assert_called_once()
                for call in [*post.call_args_list, stream.call_args]:
                    self.assertEqual(call.kwargs["proxy"], proxy.read_text())
                    self.assertFalse(call.kwargs["trust_env"])
                    self.assertFalse(call.kwargs["follow_redirects"])
            proxy.write_text("direct")
            self.assertIsNone(telegram_api.transport()["proxy"])
