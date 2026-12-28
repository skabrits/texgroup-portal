"""Regression checks for collaborative handbooks and direct task moves."""
from portal import iam, permissions
from portal.db import migrate, pack, transaction, uid
from tests.test_portal import PortalFixture


class WorkspaceTests(PortalFixture):
    def test_existing_portal_gets_guides_once(self):
        with transaction() as s:
            for key in ("team-invite", "switch-account"):
                s.run("DELETE FROM history WHERE target=?", ("wiki:" + key,))
                s.run("DELETE FROM wiki_pages WHERE id=?", (key,))
        migrate()
        with transaction() as s:
            self.assertTrue(s.one("SELECT id FROM wiki_pages WHERE id='team-invite'"))
            s.run("UPDATE wiki_pages SET body='Редакция команды' WHERE id='switch-account'")
        migrate()
        with transaction() as s:
            article = s.one("SELECT body FROM wiki_pages WHERE id='switch-account'")
            self.assertEqual(article["body"], "Редакция команды")
            self.assertEqual(len(s.rows("SELECT * FROM history WHERE target='wiki:team-invite'")), 1)

    def test_links_open_after_sign_in(self):
        client = self.browsers["chief"]
        for route in ("guide/tasks", "dev", "board", "tour/tasks", "tasks", "profile/start"):
            result = client.get("/auth/demo/chief", params={"page": route})
            self.assertEqual(result.headers["location"], "/#/" + route)
        for route in ("https://example.org", "//example.org", "dev/../iam", "board?x", "profile/start/extra"):
            self.assertEqual(client.get("/auth/demo/chief", params={"page": route}).status_code, 422)

    def save(self, role="chief", space="guide", status=200, **changes):
        payload = {"title": "Подготовка", "body": "Проверка", "key": uid(), **changes}
        result = self.browsers[role].post("/api/v1/wiki/" + space, json=payload)
        self.assertEqual(result.status_code, status, result.text)
        return result.json()

    def test_hierarchy_history_and_repeated_migration(self):
        root = self.save(parent="start")
        child = self.save(parent=root["id"], title="Линия")
        self.save(**root, parent=child["id"], status=422)
        self.save(**root, parent=root["id"], status=422)
        self.save(**root, parent="dev-start", status=422)
        self.save(id="start", version=1, parent=root["id"], status=422)
        updated = self.save(**root, parent="tasks", body="Подключение микрофона")
        self.save(**root, body="Параллельная правка", status=409)
        migrate()
        data = self.get("rookie", "wiki/guide?page=" + root["id"] + "&version=1")
        self.assertEqual(data["page"]["version"], updated["version"])
        self.assertEqual(data["previous"]["body"], "Проверка")
        self.assertEqual([h["version"] for h in data["history"]], [2, 1])
        parents = {p["id"]: p["parent"] for p in data["tree"]}
        self.assertEqual(parents[child["id"]], root["id"])
        self.assertEqual(parents[root["id"]], "tasks")
        self.assertIn(root["id"], {p["id"] for p in self.get("rookie", "wiki/guide/search?q=ПОДКЛЮЧЕНИЕ")})

    def test_access_and_search_are_separate_for_each_space(self):
        self.assertFalse(self.get("organizer", "wiki/guide")["rights"]["edit"])
        self.save(role="organizer", status=403)
        self.save(space="dev", body="dev_secret_example")
        self.assertEqual(self.get("organizer", "wiki/guide/search?q=dev_secret_example"), [])
        self.assertFalse(self.get("integrator", "wiki/dev")["rights"]["create"])
        self.save(role="integrator", space="dev", status=403)
        for endpoint in ("dev", "dev/search?q=dev_secret_example", "dev?page=dev-start&version=1"):
            self.assertEqual(self.browsers["organizer"].get("/api/v1/wiki/" + endpoint).status_code, 403)
        self.assertEqual(self.browsers["chief"].get("/api/v1/wiki/guide?page=dev-start").status_code, 404)
        self.assertEqual(self.browsers["service"].get("/api/v1/wiki/guide").status_code, 403)
        token = self.cmd("rookie", "token.create", dict(name="Задачи", entities=["tasks"], operations=[]))
        reply = self.browsers["rookie"].get("/api/v1/wiki/guide", headers={"Authorization": "Bearer " + token["token"]})
        self.assertEqual(reply.status_code, 403)

    def test_group_can_create_without_editing_existing_pages(self):
        group = {"roles": [permissions.GUIDE_EDITOR, permissions.DEV_READER], "operations": ["wiki.guide.create"]}
        state = {"groups": {"editors": group}}
        grants = {iam.MEMBER} | permissions.grants({"desired": state, "published": state}, ["editors"])
        with transaction() as s:
            s.run("UPDATE principals SET groups_json=? WHERE id=?", (pack(sorted(grants)), self.people["rookie"]))
        self.assertFalse(self.get("rookie", "wiki/dev")["rights"]["edit"])
        key = uid()
        first = self.save(role="rookie", key=key)
        self.assertEqual(self.save(role="rookie", key=key), first)
        self.save(role="rookie", key=key, title="Другой текст", status=409)
        self.save(role="rookie", **first, status=403)
        self.save(role="rookie", space="dev", status=403)

    def test_board_move_keeps_content_and_rejects_stale_updates(self):
        data = dict(title="Микрофоны", directions=["sound"], assignees=[self.people["rookie"]],
                    checklist=[{"done": True, "text": "Батарейки"}], priority="urgent")
        row = self.cmd("chief", "task.save", data)
        endpoint = "tasks/" + row["id"]
        self.assertTrue(self.get("chief", endpoint)["can_move"])
        self.assertFalse(self.get("rookie", endpoint)["can_move"])
        change = dict(id=row["id"], version=row["version"], status="doing")
        self.cmd("rookie", "task.save", change, 403)
        self.cmd("chief", "task.save", change)
        self.cmd("chief", "task.save", {**change, "status": "done"}, 409)
        latest = self.get("chief", endpoint)
        self.assertEqual(latest["status"], "doing")
        for key, value in data.items():
            self.assertEqual(latest[key], value)
