"""Application registration, discovery and authorization through the deployed HTTP interfaces."""
import hashlib
import json
from urllib.parse import parse_qs, urlsplit

from portal import permissions
from portal.config import SOURCE_OPERATIONS
from portal.db import transaction, uid
from tests.test_portal import PortalFixture


class RegistryTests(PortalFixture):
    app = {"id": "reports", "name": "Отчёты", "origin": "https://reports.example.org",
           "description": "Чтение отчётов", "enabled": True, "version": 0,
           "actions": [{"id": "export", "name": "Экспорт", "description": "Скачать CSV"}]}
    login = "portal:app:reports"
    export = login + ":export"

    def submit(self, action, data, status=202, user="chief"):
        revision = self.get("chief", "iam")["revision"]
        reply = self.browsers[user].post("/api/v1/iam/commands", json={
            "key": uid(), "revision": revision, "action": action, "data": data})
        self.assertEqual(reply.status_code, status, reply.text)
        return reply.json()

    def assign(self, roles, status=202):
        self.submit("group", dict(id="group-0", name="Звуковая группа",
                                  roles=["tg-team", "tg-sound", *roles], collections=[]), status)

    def launch(self, key):
        browser = self.browsers["sound"]
        verifier = "k" * 48
        state = hashlib.sha256(verifier.encode()).hexdigest()
        result = browser.get("/auth/apps/reports?state=" + state)
        self.assertEqual(result.status_code, 303, result.text)
        callback = urlsplit(result.headers["location"])
        self.assertEqual(callback.netloc, "reports.example.org")
        code = parse_qs(callback.query)["code"][0]
        answer = browser.post("/internal/apps/reports/exchange", headers={"X-Gateway-Key": key},
                              json={"verifier": verifier, "code": code})
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()

    def check(self, key, grant, status, **values):
        result = self.browsers["sound"].post("/internal/apps/reports/check", headers={"X-Gateway-Key": key},
                                             json={"grant": grant, **values})
        self.assertEqual(result.status_code, status, result.text)
        return result.json()

    def test_live_permissions_and_revocation(self):
        key = self.submit("application.save", self.app)["gateway_key"]
        directory = self.get("chief", "iam")
        self.assertNotIn(key, json.dumps(directory))
        self.assertEqual(directory["explanations"]["roles"][self.export], "Скачать CSV")
        with transaction() as s:
            self.assertNotEqual(s.one("SELECT key_digest FROM iam_applications")["key_digest"], key)
        self.assertNotIn("Отчёты", str(self.get("sound", "me")["services"]))
        self.assertEqual(self.browsers["sound"].get("/auth/apps/reports?state=" + "a" * 64).status_code, 403)
        self.assign([self.export], 422)
        self.assign([self.login])
        self.assertIn("Отчёты", str(self.get("sound", "me")["services"]))
        first = self.launch(key)
        self.assertEqual(first["permissions"], [])
        grant = first["grant"]
        self.check(key, grant, 403, permission="export")
        self.assign([self.login, self.export])
        self.assertEqual(self.check(key, grant, 200, permission="export")["permissions"], ["export"])
        self.check(key, grant, 403, permission="missing")
        self.check(key, grant, 422, permissions=["missing"])
        self.submit("application.save", {**self.app, "version": 1, "actions": []}, 409)
        self.assign([self.login])
        self.check(key, grant, 403, permission="export")
        self.check(key, grant, 200)
        self.assign([])
        self.check(key, grant, 403)

    def test_registration_ownership_and_rotation(self):
        self.submit("application.save", self.app, 403, user="sound")
        for invalid in ("http://example.org", "https://reports.example.org/other", "https://a@b",
                        "https://x.example.org?bad", "https://example.org:70000"):
            self.submit("application.save", {**self.app, "origin": invalid}, 422)
        self.submit("application.save", {**self.app, "id": "fusion"}, 409)
        self.submit("application.save", {**self.app, "id": "bad:id"}, 422)
        key = self.submit("application.save", self.app)["gateway_key"]
        self.submit("application.save", self.app, 409)
        self.submit("application.save", {**self.app, "id": "duplicate", "name": "Дубликат"}, 409)
        self.assign([self.login, self.export])
        first = self.launch(key)
        replacement = self.submit("application.rotate", {"id": "reports", "version": 1})["gateway_key"]
        self.check(key, first["grant"], 403)
        self.check(replacement, first["grant"], 401)
        current = self.launch(replacement)
        self.submit("application.save", {**self.app, "version": 2, "enabled": False})
        self.check(replacement, current["grant"], 404)
        self.submit("application.save", {**self.app, "version": 3})
        self.check(replacement, current["grant"], 401)

    def test_all_permissions_described(self):
        self.submit("application.save", self.app)
        directory = self.get("chief", "iam")
        help = directory["explanations"]
        self.assertEqual(set(help["roles"]), set(directory["roles"]))
        self.assertEqual(set(help["resources"]), permissions.RESOURCE_KINDS)
        self.assertEqual(set(help["delegation"]), set(directory["pending_actions"]))
        self.assertTrue(SOURCE_OPERATIONS.keys() <= help["keys"].keys())
        for section in directory["operation_sections"].values():
            for key in section:
                self.assertTrue(help["actions"][key].strip(), key)
        for name in self.browsers:
            self.assertTrue(set(self.get(name, "me")["permissions"]) <= help["keys"].keys())
