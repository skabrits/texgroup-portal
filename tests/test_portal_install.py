"""Release and cutover checks without Docker or access to the operator's host."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]


def module(name):
    path = ROOT / "ops" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    with patch.object(sys, "path", [str(path.parent), *sys.path]):
        spec.loader.exec_module(result)
    return result


class TelegramSetup(unittest.TestCase):
    def setUp(self):
        self.tool = module("texgroup-install")
        self.bot = self.tool.Telegram.__new__(self.tool.Telegram)
        self.bot.bot = {"id": 17}
        self.bot.name = "texgroup_portal_bot"
        self.bot.token = "test-token"
        self.bot.proxy = "direct"
        self.admin = dict(status="administrator", can_manage_topics=True, can_delete_messages=True,
                          can_invite_users=True, can_restrict_members=True)
        self.old = dict(id=-5551234567, type="group", title="TeXgroup Заявки")
        self.queue = dict(id=-1001234567890, type="supergroup", title="TeXgroup Заявки", is_forum=True)

    def test_private_link_offsets_and_bot_api_ids(self):
        parse = self.tool.telegram_chat_id
        self.assertEqual(parse("-5551234567"), -5551234567)
        self.assertEqual(parse("-1012345678901"), -1012345678901)
        self.assertEqual(parse("https://t.me/c/1234567890/9/104?single"), -1001234567890)
        self.assertEqual(parse("t.me/c/3000006/42"), -1000003000006)
        self.assertEqual(parse("t.me/c/12345678901/42"), -1012345678901)
        for raw in ("https://t.me/+privateinvite", "5551234567", "-1000000000000", "t.me/c/0/3"):
            with self.assertRaises(self.tool.ChatInputError):
                parse(raw)

    def test_retry_three_groups_and_follow_only_telegram_migration(self):
        sound = dict(self.queue, id=-1001234567891, title="TeXgroup Звук")
        light = dict(self.queue, id=-1001234567892, title="TeXgroup Свет")
        for migration in ({"chat": self.old, "migrate_to_chat_id": self.queue["id"]},
                          {"chat": self.queue, "migrate_from_chat_id": self.old["id"]}):
            updates = [{"message": {"chat": c}} for c in (sound, light)]
            results = [updates, self.old, [*updates, {"message": migration}], self.queue, self.admin,
                       sound, self.admin, light, self.admin]
            with patch.object(self.bot, "call", side_effect=results) as api, \
                    patch("builtins.input", side_effect=["1 3 4", "-5551234567", ""]), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.bot.chats()
            self.assertIn("обычная группа", output.getvalue())
            self.assertEqual(self.bot.ids, {"queue": self.queue["id"], "sound": sound["id"], "light": light["id"]})
            self.assertEqual([c.kwargs["chat_id"] for c in api.call_args_list if c.args[0] == "getChat"],
                             [self.old["id"], self.queue["id"], sound["id"], light["id"]])
            self.assertTrue(all("offset" not in c.kwargs for c in api.call_args_list))
            self.assertEqual(self.tool.RECORD, {})

    def test_retry_forum_and_admin_rights_with_poller_running(self):
        calls = [dict(self.queue, is_forum=False), self.queue, {"status": "member"},
                 self.queue, dict(self.admin, can_manage_topics=False), self.queue, self.admin]
        with patch.object(self.bot, "call", side_effect=calls) as api, \
                patch("builtins.input", side_effect=["1", "t.me/c/1234567890/5", "", "", ""]), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.bot.chats(adding=True)
        self.assertEqual(self.bot.ids, {"queue": self.queue["id"]})
        self.assertIn("Включите «Темы»", output.getvalue())
        self.assertIn("статус member", output.getvalue())
        self.assertIn("роль администратора", output.getvalue())
        self.assertIn("Требуется управление темами.", output.getvalue())
        link = "https://t.me/texgroup_portal_bot?startgroup&admin=manage_topics+delete_messages+invite_users+restrict_members"
        self.assertEqual(output.getvalue().count(link), 2)
        self.assertNotIn(self.bot.token, output.getvalue())
        self.assertTrue(all(c.args[0] != "getUpdates" for c in api.call_args_list))

    def test_unknown_id_or_public_chat_can_be_corrected_without_saving(self):
        results = [{"ok": False, "status": 400}, {"ok": True, "result": dict(self.queue, username="public")},
                   {"ok": True, "result": self.queue}, {"ok": True, "result": self.admin}]
        answers = ["1", "t.me/+sensitive", "-5551234567", "-1001234567890", "t.me/c/1234567890/28"]
        with patch.object(self.tool, "docker", side_effect=[json.dumps(r) for r in results]), \
                patch("builtins.input", side_effect=answers), contextlib.redirect_stdout(io.StringIO()) as output:
            self.bot.chats(adding=True)
        self.assertEqual(self.bot.ids, {"queue": self.queue["id"]})
        self.assertNotIn("sensitive", output.getvalue())
        self.assertIn("HTTP 400", output.getvalue())
        self.assertIn("закрытую супергруппу", output.getvalue())

    def test_saved_chat_cannot_be_silently_repointed(self):
        self.tool.RECORD.update(bot_id=17, chats={"queue": self.old["id"]})
        migration = {"chat": self.old, "migrate_to_chat_id": self.queue["id"]}
        with patch.object(self.bot, "call", side_effect=[[{"message": migration}], self.old]) as api, \
                self.assertRaises(self.tool.ChatInputError):
            self.bot.chats()
        api.assert_called_with("getChat", chat_id=self.old["id"])
        self.assertEqual(self.tool.RECORD["chats"], {"queue": self.old["id"]})


class Install(unittest.TestCase):
    def test_compose_has_only_registry_images(self):
        for path in ROOT.rglob("*compose*.yaml"):
            data = yaml.safe_load(path.read_text())
            for service in data.get("services", {}).values():
                self.assertNotIn("build", service)
                if "image" in service:
                    self.assertIn("skabrits/", service["image"])
        base = yaml.safe_load((ROOT / "compose.yaml").read_text())
        app = base["services"]["web"]
        self.assertIn("192.168.253.73", app["ports"][0])
        self.assertIn("a.texgroup.duckdns.org", app["environment"]["OIDC_ISSUER"])
        self.assertNotIn("IAM_STATE_PATH", str(base))
        connector = yaml.safe_load((ROOT / "compose.iam.yaml").read_text())["services"]["iam"]
        self.assertNotIn("ports", connector)
        self.assertNotIn("docker.sock", str(connector))
        self.assertEqual(connector["secrets"], ["portal_db_password"])

    def test_vault_overlay_order_and_no_overwriting(self):
        tool = module("vault-domains")
        with tempfile.TemporaryDirectory() as directory, patch.object(tool, "VAULT", Path(directory)):
            self.assertEqual(tool.current_overlay(), "original")
            for stage in ("domain", "issuer", "domain"):
                tool.install(stage)
                self.assertEqual(tool.current_overlay(), stage)
                path = Path(directory) / tool.OVERRIDE
                env = yaml.safe_load(path.read_text())["services"]["vaultwarden"]["environment"]
                self.assertEqual(set(env), {"DOMAIN", "SSO_AUTHORITY"} if stage == "issuer" else {"DOMAIN"})
                self.assertEqual(env["DOMAIN"], tool.NEW_DOMAIN)
                self.assertEqual(env.get("SSO_AUTHORITY", tool.OLD_ISSUER), tool.EXPECTED[stage][1])
            tool.install("original")
            self.assertEqual(tool.current_overlay(), "original")
            path.write_text("services: {}")
            with self.assertRaises(SystemExit):
                tool.current_overlay()

    def test_domain_cutover_keeps_credentials_and_image(self):
        tool = module("vault-domains")
        with tempfile.TemporaryDirectory() as directory, patch.object(tool, "VAULT", Path(directory)):
            (Path(directory) / "compose.yaml").write_text("services: {}")
            updates = []
            def fake(*args):
                if "config" in args:
                    stage = tool.current_overlay()
                    if "-f" in args:
                        stage = next((name for name in ("domain", "issuer")
                                      if any(f"vault-{name}.compose.yaml" in arg for arg in args)), "original")
                    domain, issuer = tool.EXPECTED[stage]
                    env = dict(DOMAIN=domain, SSO_AUTHORITY=issuer, SSO_ONLY="true", SSO_ENABLED="true",
                               SSO_SIGNUPS_ALLOWED="false", SSO_SIGNUPS_MATCH_EMAIL="true", SSO_CLIENT_SECRET="sample")
                    return json.dumps({"services": {"vaultwarden": {"image": "fixture", "environment": env}}})
                if "up" in args:
                    updates.append(args)
                return "container-id"

            with patch.object(tool.shutil, "which", return_value="docker"), patch.object(tool.subprocess, "run"), \
                    patch.object(tool, "docker", side_effect=fake), contextlib.redirect_stdout(io.StringIO()) as output:
                with patch.object(sys, "argv", ["vault-domains.py", "issuer"]), self.assertRaises(SystemExit):
                    tool.main()
                for stage in ("domain", "issuer", "original"):
                    with patch.object(sys, "argv", ["vault-domains.py", stage]):
                        tool.main()
            self.assertEqual(len(updates), 3)
            self.assertNotIn("sample", output.getvalue())
            for args in updates:
                self.assertEqual(args[-1], "vaultwarden")
                self.assertIn("--no-build", args)
                self.assertIn("--no-deps", args)
                self.assertIn("never", args)

    def test_old_worker_resumes_on_failed_precommit(self):
        tool = module("deploy")
        admin = "e1f8aa04-c1c6-4cde-a610-7a8fc0559592"
        key = "a" * 16
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as ctx:
            root = Path(folder)
            (root / "runtime").mkdir()
            (root / "state").mkdir()
            env = root / ".env"
            env.write_text("IAM_ADMIN_UUID=\n")
            entry = dict(uuid=admin, active=True, pk=7)
            plan = {"observed": {"people": {"person": entry}}}
            (root / "state" / f"portal-plan-{key}.json").write_text(json.dumps(plan))
            ctx.enter_context(patch.object(tool, "ROOT", root))
            ctx.enter_context(patch.object(tool, "ENV", env))
            ctx.enter_context(patch.object(tool, "iam_running", return_value=False))
            ctx.enter_context(patch.object(tool, "old_worker", side_effect=["old-id", ""]))
            ctx.enter_context(patch.object(tool, "compose"))
            ctx.enter_context(patch.object(tool, "run_iam", side_effect=RuntimeError("stale")))
            docker = ctx.enter_context(patch.object(tool, "docker"))
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(RuntimeError):
                tool.activate(root / "state", key, admin)
            docker.assert_any_call("stop", "-t", "300", "old-id")
            docker.assert_called_with("start", "old-id")
            backup = root / "runtime" / ("before-iam-" + key)
            self.assertTrue((backup / f"portal-plan-{key}.json").exists())
