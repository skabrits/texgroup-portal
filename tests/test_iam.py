"""Exercise the administrative path and the two external systems using isolated fixtures."""
import contextlib
import copy
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

# The IAM executable prepends its own directory. Isolate that change so
# importing this fixture first cannot shadow the Qwen agent package.
with patch.object(sys, "path", sys.path.copy()):
    from iam import agent, mail_repair
from portal import account_removal, cli, db, delivery, iam, identity
from portal.access import Actor
from portal.config import Service, cfg
from portal.main import app

m, p, oauth = agent.m, agent.p, agent.oauth


def ident():
    return str(uuid.uuid4())


class Directory:
    def __init__(self):
        self.users, self.groups, self.connections, self.writes = {}, {}, [], []
        self.sources = {}
        self.flows = {}
        self.bindings = []
        self.policy = {"name": oauth.NAME, "pk": ident(), "expression": ""}
        for slug in oauth.FLOWS.values():
            self.flows[slug] = dict(pk=ident(), policies=[], policy_engine_mode="all", stages=[ident()])
        for label, slug in [("Google", "google"), ("Mail.ru", "mailru")]:
            self.sources[label] = dict(pk=ident(), enabled=True, slug=slug, user_matching_mode="identifier",
                provider_type="google" if label == "Google" else "openidconnect",
                authorization_url="https://oauth.mail.ru/login",
                **{attr: self.flows[name]["pk"] for attr, name in oauth.FLOWS.items()})

    def install(self, mapping):
        self.bindings.clear()
        for flow in self.flows.values():
            flow["policies"] = []
        sources = oauth.source_info(self)
        expression = p.policy_data(mapping, sources)
        self.policy["expression"] = expression
        flows = {slug: oauth.flow_info(self, slug)[0] for slug in self.flows}
        plan = dict(sources=sources, flows=flows, org=oauth.ORG, expression=expression)
        links = {}
        for slug, flow in self.flows.items():
            flow["policies"].append(self.policy["pk"])
            links[slug] = ident()
            self.bindings.append(dict(pk=links[slug], expiring=False,
                                      **oauth.binding_data(self.policy["pk"], flow["pk"])))
        key = m.plan_id(plan)
        m.write_file(f"oauth-plan-{key}.json", plan)
        m.write_file(oauth.JOURNAL, dict(plan=key, phase="active", policy=self.policy["pk"], links=links))

    def register(self, email, source="Google"):
        ak = ident()
        pk = len(self.users) + 1
        self.users[ak] = dict(uuid=ak, pk=pk, groups=[], email=email, name="Example",
                              is_active=True, type="external", is_superuser=False)
        self.connections.append(dict(user=pk, source=self.sources[source]["pk"], identifier=ident()))
        return ak

    def get(self, url):
        return copy.deepcopy(self.flows[url.split("/")[-2]])

    def pages(self, url):
        if url.startswith(p.GROUPS):
            for key, group in self.groups.items():
                group["users"] = [u["pk"] for u in self.users.values() if key in u["groups"]]
            rows = list(self.groups.values())
        elif url.startswith(p.CONNECTIONS):
            rows = self.connections
        elif url.startswith("/api/v3/core/users/"):
            rows = list(self.users.values())
        elif url.startswith("/api/v3/sources/oauth/"):
            rows = list(self.sources.values())
        elif url.startswith(oauth.EXPR):
            rows = [self.policy]
        elif url.startswith(oauth.BIND):
            rows = [b for b in self.bindings if url.endswith(b["target"])]
        else:
            raise AssertionError(url)
        return copy.deepcopy(rows)

    def call(self, method, url, body, **kwargs):
        self.writes.append((method, url))
        if url.startswith(oauth.EXPR):
            self.policy.update(body)
            return self.policy
        if url == p.GROUPS:
            ak = ident()
            self.groups[ak] = dict(pk=ak, **copy.deepcopy(body))
            return self.groups[ak]
        if url.endswith("_user/"):
            group = url.split("/")[-3]
            user = next(u for u in self.users.values() if u["pk"] == body["pk"])
            if "remove_user" in url:
                user["groups"].remove(group)
            else:
                user["groups"].append(group)
        elif method == "PATCH":
            self.groups[url.split("/")[-2]].update(copy.deepcopy(body))
        else:
            raise AssertionError(url)


class Vault:
    def __init__(self):
        self.groups, self.users, self.writes = {}, {}, []
        self.invites = []
        self.collection = ident()
        self.collections = [self.collection]

    def member(self, mail, status=0):
        mid = ident()
        self.users[mid] = dict(id=mid, email=mail, groups=[], collections=[], status=status, type=2,
                               userId=ident() if status == 2 else None)
        return mid

    def get(self, url):
        path = url.split("?")[0].removeprefix(p.ROOT)
        if path.endswith("/details"):
            return copy.deepcopy(self.groups[path.split("/")[-2]])
        return {"data": copy.deepcopy({"/groups": list(self.groups.values()), "/users": list(self.users.values()),
                                      "/collections": [{"id": key, "name": "ciphertext"} for key in self.collections]}[path])}

    def call(self, method, url, body, **kwargs):
        self.writes.append((method, url))
        if url.endswith("/users/invite"):
            assert method == "POST" and body["type"] == 2 and set(body["groups"]) <= self.groups.keys()
            self.invites.append(copy.deepcopy(body))
            mid = self.member(body["emails"][0])
            self.users[mid]["groups"] = list(body["groups"])
        elif url.endswith("/groups"):
            group = ident()
            self.groups[group] = dict(id=group, organizationId=oauth.ORG, name=body["name"], collections=[])
            return {"id": group}
        elif method == "PUT":
            assert "accessAll" not in body
            key = url.split("/")[-1]
            self.groups[key].update(name=body["name"], collections=body["collections"])
            for mid, user in self.users.items():
                user["groups"] = [g for g in user["groups"] if g != key]
                if mid in body["users"]:
                    user["groups"].append(key)
        else:
            raise AssertionError(url)


class PortalIAM(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.dict(os.environ, {"APP_MODE": "demo", "DATA_DIR": folder.name,
            "PUBLIC_URL": "http://testserver", "DATABASE_URL": "", "POSTGRES_HOST": "", "IAM_ADMIN_UUID": ""}))
        self.enterContext(patch.object(m, "STATE", Path(folder.name)))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        db.migrate()
        self.admin = Actor("admin", "Owner", {"tg-chief"})

    def prepare(self):
        self.auth, self.vw = Directory(), Vault()
        self.ak = self.auth.register("admin@example.org")
        self.mid = self.vw.member("admin@example.org", 2)
        self.pending = self.vw.member("wait@vk.com")
        self.group, self.gid = ident(), ident()
        self.auth.users[self.ak]["groups"] = [self.group]
        self.auth.groups[self.group] = dict(pk=self.group, name="vw-team", is_superuser=False,
            attributes={m.ATTRIBUTE: dict(group_id=self.gid, organization_id=oauth.ORG, collections=[])})
        self.vw.groups[self.gid] = dict(id=self.gid, organizationId=oauth.ORG, name="Команда", collections=[])
        for u in self.vw.users.values():
            u["groups"] = [self.gid]
        mapping = dict(org=oauth.ORG, groups={self.gid: self.group},
                       pairs={self.ak: {"id": self.mid, "email": "admin@example.org"}},
                       pending={self.pending: dict(user_id=None, groups=[self.gid], email="wait@vk.com")})
        m.write_file("credentials.json", {"vw_client_id": "fixture"})
        m.write_file("mapping.json", mapping)
        staged = copy.deepcopy(mapping)
        staged["pending"][self.pending]["source"] = "Mail.ru"
        self.auth.install(staged)
        os.environ["IAM_ADMIN_UUID"] = self.ak
        agent.prepare(self.auth, self.vw)
        return m.plan_id(agent.import_plan(self.auth, self.vw))

    def start(self):
        key = self.prepare()
        agent.prepare(self.auth, self.vw, key)
        self.sync()
        self.assertFalse(self.auth.writes or self.vw.writes)

    def sync(self):
        m.RUN = uuid.uuid4().hex[:12]
        with db.transaction() as s:
            state = iam.load(s)
        agent.reconcile(self.auth, self.vw, state)

    def edit(self, action, **data):
        with db.transaction() as s:
            iam.submit(s, self.admin, action, data, iam.load(s)["revision"], ident())
            return iam.load(s)["desired"]

    def test_web_admin_only_origin_version_and_duplicate(self):
        cli.seed()
        client = TestClient(app)
        for persona in ("service", "organizer", "sound"):
            client.get("/auth/demo/" + persona)
            self.assertEqual(client.get("/api/v1/iam").status_code, 403)
        client.get("/auth/demo/chief")
        path = "/api/v1/iam/commands"
        body = dict(key=ident(), revision=client.get("/api/v1/iam").json()["revision"], action="invite",
                    data={"email": "x@vk.com", "source": "Mail.ru", "groups": ["group-1"]})
        self.assertEqual(client.post(path, json=body).status_code, 403)
        client.headers["origin"] = "http://testserver"
        for _ in range(2):
            self.assertEqual(client.post(path, json=body).status_code, 202)
        self.assertEqual(client.post(path, json=dict(body, key=ident())).status_code, 409)
        self.assertEqual(client.post(path, json=dict(body, key=ident(), revision=2)).status_code, 422)
        with db.transaction() as s:
            key = s.one("SELECT id FROM principals WHERE subject='chief'")["id"]
            token = identity.session(s, key, "mini", "test")
        self.assertEqual(client.get("/api/v1/iam", headers={"x-mini-session": token}).status_code, 403)
        self.assertFalse(iam.is_admin(Actor("x", "Test", {"tg-chief"}, channel="api")))

    def removal_fixture(self, *, joined=True):
        self.start()
        self.enterContext(patch.dict(os.environ, OIDC_ISSUER="https://id.example.org/"))
        self.client = TestClient(app, headers={"origin": "http://testserver"})
        self.enterContext(patch.object(identity, "actor", return_value=self.admin))
        self.address = "test@mail.ru"
        people = self.edit("invite", email=self.address, groups=[self.group])["people"]
        self.key = p.lookup(people, self.address)
        self.sync()
        self.member = p.lookup(self.vw.users, self.address)
        self.path = "/api/v1/iam/removals/"
        if joined:
            self.aid = self.auth.register(self.address, "Mail.ru")
            user = self.auth.users[self.aid]
            user["date_joined"] = db.now()
            self.sync()
            with db.transaction() as s:
                self.person = identity.upsert(s, identity.issuer(), self.aid, str(user["pk"]), "Test", [])["id"]
                s.run("UPDATE principals SET iam_uuid=? WHERE id=?", (self.aid, self.person))
                identity.session(s, self.person)
                s.run("INSERT INTO onboarding(account) VALUES(?)", (self.person,))
                s.run("INSERT INTO personal_vaults VALUES(?,1,'public','secret')", (self.person,))
                s.run("INSERT INTO personal_bios VALUES(?,1,'{}')", (self.person,))
                s.run("INSERT INTO drive_entries VALUES('doc1','',?,'test','file','[]','[]',1,2,2,'')", (self.person,))
                self.drive = m.STATE / "drive"
                self.drive.mkdir()
                for i in range(1, 3):
                    name = f"file-{i}"
                    (self.drive / name).write_bytes(b"test")
                    s.run("INSERT INTO drive_versions VALUES('doc1',?,?,'',?,4)", (i, self.person, name))
        get, auth_call, vault_call = self.auth.get, self.auth.call, self.vw.call

        def get_account(url):
            if url == "/api/v3/core/users/me/":
                return {"user": self.auth.users[self.ak]}
            if url.startswith("/api/v3/core/users/"):
                return self.auth.users[self.aid]
            return get(url)

        def auth_request(method, url, *args, **kw):
            if method != "DELETE":
                return auth_call(method, url, *args, **kw)
            pk = self.auth.users[self.aid]["pk"]
            self.assertEqual(url, f"/api/v3/core/users/{pk}/")
            del self.auth.users[self.aid]
            self.auth.connections = [r for r in self.auth.connections if r["user"] != pk]
            if getattr(self, "lost", False):
                raise TimeoutError()

        def vault_request(method, url, *args, **kw):
            if method != "DELETE":
                return vault_call(method, url, *args, **kw)
            self.assertEqual(url, p.ROOT + "/users/" + self.member)
            del self.vw.users[self.member]

        self.auth.get, self.auth.call, self.vw.call = get_account, auth_request, vault_request

    def preview_removal(self):
        result = self.client.post(self.path + "preview", json={"id": self.key})
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def confirm_removal(self, preview, status=202, email=None):
        request = dict(id=self.key, email=email or self.address, plan=preview["plan"])
        response = self.client.post(self.path + "confirm", json=request)
        self.assertEqual(response.status_code, status, response.text)

    def test_recent_removal_web_and_resume(self):
        self.removal_fixture()
        self.assertNotIn(self.path + "confirm", app.openapi()["paths"])
        with patch.object(identity, "actor", return_value=Actor("u", "U", {"tg-team"})):
            self.assertEqual(self.client.post(self.path + "preview", json={"id": self.key}).status_code, 403)
        preview = self.preview_removal()
        self.assertEqual(preview["blockers"], [])
        self.assertEqual(preview["counts"]["versions"], 2)
        self.assertTrue(preview["counts"]["bio"] and preview["counts"]["signature"])
        self.confirm_removal(preview, 422, "wrong@example.org")
        with db.transaction() as s:
            s.run("UPDATE personal_bios SET revision=2 WHERE account=?", (self.person,))
        self.confirm_removal(preview, 409)
        preview = self.preview_removal()
        self.confirm_removal(preview)
        self.confirm_removal(preview)
        with self.assertRaises(db.Problem):
            self.edit("access", id=self.key, enabled=True)
        with db.transaction(False) as s:
            self.assertIsNone(s.one("SELECT 1 FROM sessions WHERE principal=?", (self.person,)))
        self.lost = True
        self.sync()
        self.assertNotIn(self.aid, self.auth.users)
        self.assertIn(self.member, self.vw.users)
        self.sync()
        self.assertNotIn(self.member, self.vw.users)
        self.assertIn(self.ak, self.auth.users)
        self.assertIn(self.mid, self.vw.users)
        (self.drive / "file-1").unlink()
        account_removal.purge_files()
        account_removal.purge_files()
        self.assertEqual(list(self.drive.iterdir()), [])
        with db.transaction(False) as s:
            self.assertNotIn(self.key, iam.load(s)["desired"]["people"])
            for table in ("drive_versions", "drive_entries", "personal_vaults", "personal_bios",
                          "onboarding", "iam_removals", "principals"):
                self.assertIsNone(s.one("SELECT 1 FROM " + table), table)
        self.sync()
        self.edit("invite", email=self.address, groups=[self.group])
        self.sync()
        self.assertNotEqual(p.lookup(self.vw.users, self.address), self.member)
        new = self.auth.register(self.address, "Mail.ru")
        self.sync()
        self.assertIn(new, self.auth.policy["expression"])

    def test_block_removal_age_sharing_and_references(self):
        self.removal_fixture()
        self.auth.users[self.aid]["date_joined"] = "2005-01-01T00:00:00Z"
        self.sync()
        with db.transaction() as s:
            s.run("UPDATE drive_entries SET readers='[1]'")
            s.run("INSERT INTO wiki_pages VALUES('topic','guide',NULL,'Guide','',1,1,?,'')", (self.person,))
        preview = self.preview_removal()
        self.assertGreaterEqual(len(preview["blockers"]), 3)
        self.confirm_removal(preview, 409)
        self.assertIn(self.aid, self.auth.users)
        self.assertTrue((self.drive / "file-1").exists())

    def test_protect_existing_members_and_new_links(self):
        self.removal_fixture()
        self.vw.users[self.member]["status"] = 1
        self.sync()
        denied = self.preview_removal()
        self.assertIn("Vaultwarden", str(denied["blockers"]))
        self.confirm_removal(denied, 409)
        self.vw.users[self.member]["status"] = 0
        self.sync()
        self.confirm_removal(self.preview_removal())
        with db.transaction() as s:
            s.run("INSERT INTO wiki_pages VALUES('link','guide',NULL,'test','doc1',1,1,'','')")
        self.sync()
        self.assertIn(self.aid, self.auth.users)
        self.assertIn(self.member, self.vw.users)
        self.assertIn("link", str(self.preview_removal()["blockers"]))
        self.assertTrue((self.drive / "file-1").exists())

    def test_revoked_mail_account_without_portal_session(self):
        self.removal_fixture(joined=False)
        self.aid = self.auth.register(self.address, "Mail.ru")
        self.auth.users[self.aid]["date_joined"] = db.now()
        self.sync()
        with patch.object(iam, "managed", return_value=True):
            rows = self.client.get("/api/v1/forms/roster?edit=true").json()["people"]
            person = next(r for r in rows if r["email"] == self.address)
            response = self.client.post("/api/v1/forms/bio/team/"+person["id"],
                                        headers={"X-Portal-Actor": self.admin.id},
                                        json={"revision":0, "values":{"course":"2"}})
            self.assertEqual(response.status_code, 200, response.text)
        self.edit("access", id=self.key, enabled=False)
        self.sync()
        preview = self.preview_removal()
        self.assertEqual(preview["blockers"], [])
        self.assertTrue(preview["counts"]["bio"])
        self.confirm_removal(preview)
        self.sync()
        with db.transaction() as s:
            self.assertIsNone(s.one("SELECT 1 FROM pending_bios"))
        self.assertNotIn(self.aid, self.auth.users)
        self.assertNotIn(self.member, self.vw.users)
        account_removal.purge_files()
        self.sync()
        self.edit("invite", email=self.address, groups=[self.group])
        self.sync()
        self.assertIn(self.address, self.auth.policy["expression"])

    def test_recent_pending_removal(self):
        self.removal_fixture(joined=False)
        with patch.object(iam, "managed", return_value=True):
            rows = self.client.get("/api/v1/forms/roster?edit=true").json()["people"]
            person = next(r for r in rows if r["email"] == self.address)
            self.assertTrue(person["invited"])
            previous = self.preview_removal()
            response = self.client.post("/api/v1/forms/bio/team/"+person["id"],
                                        headers={"X-Portal-Actor":self.admin.id},
                                        json={"revision":0,"values":{"course":"2"}})
            self.assertEqual(response.status_code, 200, response.text)
            self.confirm_removal(previous,409)
        preview = self.preview_removal()
        self.assertTrue(preview["counts"]["bio"])
        self.confirm_removal(preview)
        self.sync()
        account_removal.purge_files()
        self.assertNotIn(self.member, self.vw.users)
        self.assertNotIn(self.address, self.auth.policy["expression"])
        self.edit("invite", email=self.address, groups=[self.group])
        with patch.object(iam, "managed", return_value=True):
            rows = self.client.get("/api/v1/forms/roster?edit=true").json()["people"]
            current = next(r for r in rows if r["email"] == self.address)
            self.assertNotEqual(current["id"], person["id"])
            self.assertFalse(current["filled"])
            with db.transaction() as s:
                self.assertIsNone(s.one("SELECT 1 FROM pending_bios"))

    def test_pending_removal_detects_linked_work(self):
        self.removal_fixture(joined=False)
        with patch.object(iam, "managed", return_value=True):
            rows = self.client.get("/api/v1/forms/roster?edit=true").json()["people"]
            key = next(r["id"] for r in rows if r["email"] == self.address)
        with db.transaction() as s:
            task = s.put("tasks", {"assignees":[key]}, title="Назначение")
        self.assertIn(task["id"], str(self.preview_removal()["blockers"]))

    def test_mail_profile_and_policy_codes(self):
        import textwrap
        from types import SimpleNamespace
        from unittest.mock import Mock
        address = "new@mail.ru"
        client = Mock()
        env = dict(client=client, token={}, info={"email": "  NEW@MAIL.RU ", "name": "Test"})
        expression = (db.ROOT / "ops/mailru-userinfo.expr").read_text()
        exec("def mapping():\n" + textwrap.indent(expression, "    "), env)
        self.assertEqual(env["mapping"]()["email"], address)
        client.do_request.assert_not_called()
        env.update(token={"access_token":"fixture"}, info={"id":44})
        client.do_request.return_value.json.return_value = {"id":44, "email":address}
        self.assertEqual(env["mapping"]()["email"], address)
        client.do_request.return_value.json.return_value = {"id":45, "email":address}
        with self.assertRaisesRegex(ValueError, "profile-mismatch"):
            env["mapping"]()
        request = SimpleNamespace(context={"source":SimpleNamespace(pk=1, slug="mail"),
                                           "oauth_userinfo":{"id":44, "email":address}})
        env.update(request=request, ak_is_sso_flow=True, ak_logger=Mock(), ak_message=Mock(), User=Mock())
        env["User"].objects.filter.return_value.exists.return_value = False
        policy = oauth.expression({"Mail.ru": {"slug":"mail","id":"1"}}, {address:"mail"}, {})
        policy = policy.replace("from authentik.core.models import User", "")
        exec("def policy():\n" + textwrap.indent(policy, "    "), env)
        for email, reason in [(None, "missing-email"), ("other@mail.ru", "no-invite")]:
            request.context["prompt_data"] = {"email": email}
            self.assertFalse(env["policy"]())
            env["ak_logger"].warning.assert_called_with("tg-oauth-deny-" + reason)
        request.context["prompt_data"] = {"email": " NEW@mail.ru "}
        self.assertTrue(env["policy"]())
        env["User"].objects.filter.return_value.exists.return_value = True
        self.assertFalse(env["policy"]())
        env["ak_logger"].warning.assert_called_with("tg-oauth-deny-email-taken")

    def test_mail_switch_after_revoked_identity(self):
        import textwrap
        from types import SimpleNamespace
        from unittest.mock import Mock
        invited = "new@mail.ru"
        old = SimpleNamespace(email="revoked@mail.ru", pk=2, uuid="previous", is_active=True)
        context = {"source": SimpleNamespace(pk=1, slug="mail")}
        env = dict(request=SimpleNamespace(context=context), ak_is_sso_flow=True, ak_logger=Mock(),
                   ak_message=Mock(), User=Mock())
        env["User"].objects.filter.return_value.exists.return_value = False
        gate = oauth.expression({"Mail.ru": {"slug":"mail","id":"1"}}, {invited:"mail"}, {})
        exec("def allow():\n" + textwrap.indent(gate.replace("from authentik.core.models import User", ""), "    "), env)
        for profile, user, email, reason in [
            ({"id": 11}, old, old.email, "unlisted-account"),
            ({"id": 11}, old, invited, "profile-mismatch"),
            ({"error": "no profile"}, old, invited, "mail-identifier"),
            ({"id": "None"}, None, invited, "mail-identifier"),
            ({"id": 22}, None, "new@bk.ru", "no-invite"),
            ({"id": 22}, None, invited, ""),
            ({"sub": "second"}, None, invited.upper(), ""),
        ]:
            context.update(pending_user=user, prompt_data={"email":email}, oauth_userinfo=profile)
            self.assertEqual(env["allow"](), not reason)
            if reason:
                env["ak_logger"].warning.assert_called_with("tg-oauth-deny-" + reason)
                self.assertNotIn("@", env["ak_message"].call_args.args[0])

    def test_auto_repair_is_limited_to_enabled_migrated_mail_links(self):
        import json
        self.start()
        with m.lock_state():
            self.assertFalse(agent.execute("sync"))
        with db.transaction(False) as s:
            self.assertFalse(iam.load(s)["failure"])
        address = self.vw.users[self.pending]["email"]
        uid = self.auth.register(address, "Mail.ru")
        self.sync()
        row = self.auth.connections[-1]
        row.update(pk=44, identifier="None")
        mapping = m.read_file(agent.STATE_FILE)
        pair = mapping["pairs"][uid]
        pair.pop("source")
        pin = pair.pop("connection")
        p.save(mapping)
        self.vw.users[self.pending]["status"] = 2
        before = copy.deepcopy((self.vw.users, self.auth.users, self.auth.groups))
        def pending():
            line = next(v for v in self.auth.policy["expression"].splitlines() if v.startswith("mail_restore = "))
            return json.loads(line.partition(" = ")[2])

        self.sync()
        target = {"uuid":uid, "user":row["user"], "link":44, "source":row["source"], "pin":""}
        self.assertEqual(pending(), {address:target})
        self.assertNotIn("texgroup.mail.v1", self.auth.policy["expression"])
        with self.assertRaises(m.Stop):
            p.connection(self.auth, self.auth.users[uid], oauth.source_info(self.auth)["Mail.ru"])
        self.edit("access", id=self.pending, enabled=False)
        self.sync()
        self.assertEqual(pending(), {})
        self.edit("access", id=self.pending, enabled=True)
        self.sync()
        self.assertEqual(pending(), {address:target})
        # An unambiguous successful callback changes only the ID on that row.
        row["identifier"] = "12345"
        self.sync()
        self.sync()
        self.assertEqual(pending(), {})
        fixed = m.read_file(agent.STATE_FILE)["pairs"][uid]
        self.assertEqual(fixed, dict(pair, connection=m.plan_id([row["source"], "12345"])))
        self.assertEqual(before, (self.vw.users, self.auth.users, self.auth.groups))
        with db.transaction(False) as s:
            self.assertEqual(len(s.rows("SELECT * FROM iam_events WHERE action='mail-repair'")), 1)
        row["identifier"] = "undefined"
        self.sync()
        self.assertEqual(pending()[address]["pin"], fixed["connection"])
        self.assertNotEqual(pending()[address]["pin"], pin)

    def test_mail_callback_only_repairs_a_matching_pinned_link(self):
        import sys
        import textwrap
        from types import SimpleNamespace as Obj
        from unittest.mock import Mock, MagicMock
        sid, uid, address = ident(), ident(), "old@mail.ru"
        remote = "12345678"
        source = Obj(pk=sid, slug="mail", enabled=True, user_matching_mode="identifier",
                     provider_type="openidconnect")
        target = {"uuid":uid, "user":3, "link":81, "source":sid, "pin":m.plan_id([sid,remote])}
        policy = Obj(expression=oauth.expression({"Mail.ru":{"slug":"mail","id":sid}}, {}, {uid:address},
                                                 {address:target}))
        model = Mock()
        policies = model.objects.filter.return_value
        policies.get.return_value = policies.select_for_update.return_value.get.return_value = policy
        user = Obj(email=address, uuid=uid, pk=3, is_active=True, is_superuser=False, type="external")
        users, sources, links, child = Mock(), Mock(), Mock(), Mock()
        users.objects.select_for_update.return_value.get.return_value = user
        sources.objects.select_for_update.return_value.get.return_value = source
        old = child.objects.get.return_value = Obj(pk=81, identifier="None")
        items = links.objects.filter.return_value.filter.return_value
        items.exists.return_value = False
        items.values_list.return_value = [81]
        items.update.return_value = 1
        self.enterContext(patch.dict(sys.modules, {
            "authentik.core.models":Obj(User=users, UserSourceConnection=links),
            "authentik.sources.oauth.models":Obj(UserOAuthSourceConnection=child, OAuthSource=sources),
            "authentik.policies.expression.models":Obj(ExpressionPolicy=model),
            "django.db":Obj(transaction=MagicMock(),connection=MagicMock())}))
        client = Mock(source=source, request=Obj(user=Obj(is_authenticated=False),
                                               path_info="/source/oauth/callback/mail/"))
        good = {"id":int(remote), "email":address.upper()}
        response = client.do_request.return_value
        response.status_code = 200
        response.json.return_value = good
        env = dict(info=good, tg_profile=lambda:{"email":address}, source=source, tg_source=sid,
                   tg_policy=ident(), client=client, token={"access_token":"test"}, ak_logger=Mock())
        exec("def mapping():\n" + textwrap.indent(mail_repair.HOOK, "    "), env)
        for info in [dict(good,email_verified=False),dict(good,email="other@mail.ru"),
                     dict(good,sub="32"),dict(good,id="None"),dict(good,id=42)]:
            env["info"] = info
            self.assertEqual(env["mapping"](), {"email":address})
        client.do_request.assert_not_called()
        env["info"] = good
        response.json.return_value = dict(good,id=42)
        env["mapping"]()
        response.json.return_value = good
        old.identifier = "999"
        env["mapping"]()
        old.identifier = "None"
        items.exists.return_value = True
        env["mapping"]()
        items.exists.return_value = False
        user.is_active = False
        env["mapping"]()
        user.is_active = True
        items.update.assert_not_called()
        self.assertEqual(env["mapping"](), {"email":address})
        items.update.assert_called_once_with(identifier=remote)
        env["ak_logger"].warning.assert_not_called()

    def test_preflight_and_stale_import(self):
        key = self.prepare()
        self.vw.groups[self.gid]["name"] = "Renamed"
        with self.assertRaises(m.Stop):
            agent.prepare(self.auth, self.vw, key)
        self.assertFalse(self.auth.writes or self.vw.writes)

    def test_server_resolves_provider_from_exact_domain_and_pins_invitation(self):
        self.start()
        for domain in ("gmail.com", "googlemail.com", "vk.com", "mail.ru", "bk.ru", "inbox.ru", "list.ru"):
            email = "new@" + domain
            policy = self.edit("invite", email=" " + email.upper() + " ", groups=[self.group])
            person = policy["people"][p.lookup(policy["people"], email)]
            expected = "Google" if domain in ("gmail.com", "googlemail.com") else "Mail.ru"
            self.assertEqual(person["source"], expected)
        for email, source in [("a@gmail.com", "Mail.ru"), ("a@vk.com", "Google"),
                              ("a@gmail.com.example", ""), ("a@custom.org", "unknown")]:
            with self.subTest(email=email), self.assertRaises(db.Problem):
                self.edit("invite", email=email, groups=[], source=source)
        with self.assertRaises(db.Problem):
            self.edit("invite", email="a@custom.org", groups=[])
        self.edit("invite", email="a@custom.org", source="Google", groups=[])
        self.edit("invite", email="b@custom.org", source="Mail.ru", groups=[])
        self.sync()
        self.assertIn('"new@gmail.com": "google"', self.auth.policy["expression"])
        self.assertIn('"new@vk.com": "mailru"', self.auth.policy["expression"])
        self.assertIn('"b@custom.org": "mailru"', self.auth.policy["expression"])
        mid = p.lookup(self.vw.users, "new@vk.com")
        self.assertEqual(self.vw.users[mid]["groups"], [self.gid])
        self.assertIsNone(p.lookup(self.auth.users, "new@vk.com"))

    def test_operations_are_published_only_after_reconciliation(self):
        self.start()
        user = self.auth.users[self.auth.register("wait@vk.com", "Mail.ru")]
        def permissions():
            with db.transaction() as s:
                return Actor("user", "User", set(iam.effective(s, user))).operations()
        group = dict(id=self.group, name="Команда", roles=["tg-stock"], collections=[])
        self.edit("group", **group, operations=["stock.issue"])
        self.assertNotIn("stock.issue", permissions())
        self.sync()
        self.assertIn("stock.issue", permissions())
        self.assertNotIn("equipment.save", permissions())
        self.edit("group", **group, operations=["stock.return"])
        self.assertFalse({"stock.issue", "stock.return"} & permissions())
        self.sync()
        self.assertIn("stock.return", permissions())
        self.assertNotIn("stock.issue", permissions())
        self.edit("group", **group, operations=[], resources=["bookings"])
        self.assertNotIn("stock.return", permissions())
        self.sync()
        self.assertNotIn("stock.return", permissions())

    def test_key_manager_and_unpublished_iam_removal(self):
        self.start()
        user = self.auth.users[self.auth.register("wait@vk.com", "Mail.ru")]
        group = dict(id=self.group, name="Команда", roles=["tg-team", "portal:room-keys"], collections=[])
        self.edit("group", **group, operations=["room.keys"])
        self.sync()
        issuer = "https://id.example.test/application/o/texgroup/"
        self.enterContext(patch.dict(os.environ, OIDC_ISSUER=issuer))
        self.enterContext(patch.object(iam, "managed", return_value=True))
        def directory(url, **kwargs):
            return httpx.Response(200,json=dict(user,groups_obj=[]),request=httpx.Request("GET",url))
        self.enterContext(patch.object(identity.httpx, "get", side_effect=directory))
        with db.transaction() as s:
            person = identity.upsert(s,issuer,"keys-user",str(user["pk"]),"Ответственный",[])["id"]
            session = identity.session(s, person)
        client = self.enterContext(TestClient(app, headers={"origin":"http://testserver", "X-Portal-Actor":person}))
        client.cookies.set("portal_session",session)
        path = "/api/v1/room-keys"
        listing = client.get(path).json()
        self.assertTrue(listing["manage"])
        self.assertIn(person,listing["people"])
        self.edit("group", **group, operations=[])
        self.assertFalse(client.get(path).json()["manage"])
        self.assertEqual(client.post(path+"/grant",json={"rooms":["hall"],"people":[person],
                                                         "starts":listing["today"]}).status_code,403)

    def portal_login(self):
        issuer = "https://id.example.test/application/o/texgroup/"
        self.enterContext(patch.dict(os.environ, OIDC_ISSUER=issuer))
        self.enterContext(patch.object(iam, "managed", return_value=True))

        def directory(url, **kwargs):
            pk = int(url.rstrip("/").split("/")[-1])
            user = next(person for person in self.auth.users.values() if person["pk"] == pk)
            return httpx.Response(200, json=dict(user, groups_obj=[]), request=httpx.Request("GET",url))

        def login(user, *, waiting=False):
            with db.transaction() as s:
                key = identity.upsert(s,issuer,user["uuid"],str(user["pk"]),user["name"],[])["id"]
                if waiting:
                    identity.fresh_person(s, key, True, allow_pending=True)
                token = identity.session(s, key)
            client = self.enterContext(TestClient(app, headers={"origin":"http://testserver","X-Portal-Actor":key}))
            client.cookies.set("portal_session", token)
            if not waiting:
                self.assertEqual(client.get("/api/v1/me").status_code, 200)
            return client, key

        self.enterContext(patch.object(identity.httpx, "get", side_effect=directory))
        return login

    def test_invitation_before_role_assignment(self):
        self.start()
        self.edit("group", id=self.group, name="Команда", roles=["tg-chief","tg-team","tg-verified"], collections=[])
        self.sync()
        login = self.portal_login()
        chief, _ = login(self.auth.users[self.ak])
        email = "invited@gmail.com"
        policy = self.edit("invite", email=email, groups=[])
        member = p.lookup(policy["people"], email)
        self.sync()
        base = "/api/v1/"
        def candidate():
            return next(row for row in chief.get(base+"people").json() if email in row["name"])

        key = candidate()["id"]
        self.assertIn("нужна роль", candidate()["name"])
        self.assertFalse(chief.get(base+"room-keys").json()["people"][key]["signer"])
        self.assertIn(key, [p["id"] for p in chief.get(base+"forms").json()["people"]])
        task = chief.post(base+"commands/task.save", json={"title":"Подготовка", "assignees":[key]}).json()["id"]
        self.edit("membership", id=member, groups=[], name="Имя для списка")
        self.assertIn("Имя для списка", candidate()["name"])
        self.assertEqual(candidate()["id"], key)
        self.sync()
        user = self.auth.users[self.auth.register(email)]
        self.sync()
        visitor, account = login(user)
        self.assertNotEqual(visitor.get(base+"tasks/"+task).status_code, 200)
        self.assertEqual(visitor.get(base+"forms").status_code, 403)
        with self.assertRaises(db.Problem):
            self.edit("membership", id=member, groups=[], name="Другое имя")
        self.edit("membership", id=member, groups=[self.group])
        self.sync()
        self.assertEqual(visitor.get(base+"tasks/"+task).json()["assignees"], [account])

    def test_invitation_assignments_survive_waiting_session_and_registration(self):
        self.start()
        self.edit("group", id=self.group, name="Команда", roles=["tg-team","tg-chief","tg-verified"], collections=[])
        self.sync()
        login = self.portal_login()
        chief, chief_id = login(self.auth.users[self.ak])
        base = "/api/v1/"
        def post(path, body, status=200):
            reply = chief.post(base+path, json=body)
            self.assertEqual(reply.status_code, status, reply.text)
            return reply.json()

        email = "new.person@gmail.com"
        policy = self.edit("invite", email=email, groups=[self.group], name="Ирина Петрова")
        member = p.lookup(policy["people"], email)
        listing = chief.get(base+"forms/roster?edit=true").json()["people"]
        row = next(r for r in listing if r["email"] == email)
        key = row["id"]
        self.assertEqual(row["fio"], "Ирина Петрова")
        self.assertTrue(row["invited"])
        for path in ("people", "people/owners", "people/readers"):
            self.assertIn(key, {r["id"] for r in chief.get(base+path).json()})
        bio = {"fio":"Петрова Ирина Николаевна","course":"1"}
        post("forms/bio/team/"+key, {"revision":0, "values":bio})
        room = chief.get(base+"room-keys").json()
        self.assertTrue(room["people"][key]["signer"])
        grant = {"people":[key],"rooms":["hall"],"starts":room["today"]}
        ids = post("room-keys/grant", grant)["created"]
        selection = {"grants":ids,"day":room["today"],"recipient":"Вахта","signer":key}
        preview = post("room-keys/preview", selection)
        self.assertIn(bio["fio"], str(preview))
        self.assertNotIn(email, str(preview))
        with db.transaction() as s:
            s.run("INSERT INTO personal_vaults VALUES(?,1,'public','{}')", (chief_id,))
        sheet = post("room-keys/document", dict(selection,stamp=preview["stamp"],nonce="test-keys"))["id"]
        task = post("commands/task.save", {"title":"Проверка", "assignees":[key]})["id"]
        req = post("commands/request.create", {"title":"Репетиция","readers":[key]})["id"]
        item = post("commands/equipment.save", {"title":"Камера","room":"hall","category":"personal","owner_id":key})["id"]
        template = post("forms/outline", {"title":"Заявка","body":"Имя {{ person.fio }}"})["id"]
        doc = dict(template=template, people=[key], title="Подтверждение", send=True)
        draft = post("forms/drafts", doc)["id"]
        before = chief.get(base+"forms/drafts/"+draft).json()
        self.assertEqual(before["decisions"][0]["decision"], "invited")
        post("forms/issue/"+draft, {}, 409)
        self.assertTrue(all(d["total"] == 1 for d in chief.get(base+"forms").json()["mine"]))
        self.edit("access", id=member, enabled=False)
        self.assertNotIn(key, chief.get(base+"room-keys").json()["people"])
        post("commands/task.save", {"title":"Ещё", "assignees":[key]}, 422)
        post("room-keys/grant", grant, 422)
        post("forms/drafts", doc, 422)
        self.edit("access", id=member, enabled=True)
        self.sync()
        user = self.auth.users[self.auth.register(email)]
        owner, account = login(user, waiting=True)
        with db.transaction() as s:
            self.assertFalse(s.one("SELECT 1 FROM word_consents WHERE account=?", (account,)))
        self.sync()
        self.assertEqual(owner.get(base+"forms/bio").json()["values"], bio)
        self.assertEqual(owner.get(base+"tasks/"+task).json()["assignees"], [account])
        equipment = owner.get(base+"equipment/"+item).json()
        self.assertTrue(equipment["my_equipment"])
        self.assertEqual(equipment["owner_name"], user["name"])
        with db.transaction() as s:
            self.assertEqual(s.get(req)["readers"], [account])
            self.assertFalse(s.one("SELECT 1 FROM word_pending WHERE ref=?", (key,)))
        self.assertEqual(post("room-keys/grant",grant)["created"], [])
        self.assertEqual(post("room-keys/preview",selection), preview)
        self.assertEqual(owner.get(base+"forms/inbox/"+sheet).status_code, 200)
        review = owner.get(base+"forms/inbox/"+draft).json()
        self.assertEqual(review["binding"], before["binding"])
        decision = {"binding":review["binding"], "choice":"approve", "bio_revision":1}
        self.assertEqual(owner.post(base+"forms/inbox/"+draft, json=decision).status_code, 200)
        self.assertEqual(post("forms/issue/"+draft, {})["rows"], [{"account":account,"values":{"fio":bio["fio"]}}])
        self.assertEqual(post("commands/task.save", {"title":"Старая форма","assignees":[key, account]})["assignees"], [account])

    def test_key_directory_includes_active_iam_people_before_first_portal_login(self):
        self.start()
        self.edit("group", id=self.group, name="Команда", roles=["tg-team","tg-chief","tg-verified"], collections=[])
        emails = [f"member{n}@gmail.com" for n in range(5)]
        for email in emails:
            self.edit("invite", email=email, groups=[])
        self.sync()
        users = [self.auth.users[self.auth.register(email)] for email in emails]
        for index, user in enumerate(users):
            user["name"] = f"Участник {index}"
        self.sync()
        login = self.portal_login()
        chief, _ = login(self.auth.users[self.ak])
        for user in users[:2]:
            login(user)
        path = "/api/v1/room-keys"
        data = chief.get(path).json()
        registered = [v["name"] for v in data["people"].values() if "приглашение" not in v["label"]]
        self.assertCountEqual(registered, ["Example"]+[u["name"] for u in users])
        self.assertTrue(any("wait@vk.com" in v["label"] for v in data["people"].values()))
        self.assertNotIn(self.pending, data["people"])
        with db.transaction() as s:
            self.assertEqual(len(s.rows("SELECT id FROM principals")), 3)
        pending_login = next(k for k,v in data["people"].items() if v["name"] == users[-1]["name"])
        self.assertFalse(data["people"][pending_login]["signer"])
        body = dict(rooms=["hall"], people=[pending_login], starts=data["today"])
        ids = chief.post(path+"/grant",json=body).json()["created"]
        def roster():
            return {row["email"]:row for row in chief.get("/api/v1/forms/roster").json()["people"]}
        before_login = roster()
        self.assertEqual(len(before_login), 7)
        self.assertTrue(before_login["wait@vk.com"]["invited"])
        self.assertEqual(before_login[emails[-1]]["fio"], users[-1]["name"])
        self.assertEqual(before_login[emails[-1]]["rooms"], [chief.get("/api/v1/rooms/hall").json()["title"]])
        sheet = dict(grants=ids,day=data["today"],recipient="Вахта")
        before = chief.post(path+"/preview",json=sheet).json()
        self.assertIn(users[-1]["name"], str(before))
        self.assertEqual(chief.post(path+"/preview",json=dict(sheet,signer=pending_login)).status_code,409)
        bio_path = "/api/v1/forms/bio/team/" + pending_login
        filled = {"revision":0, "values":{"course":"2", "phone":"123"}}
        self.assertEqual(chief.post(bio_path, json=filled).status_code, 200)
        self.assertEqual(roster()[emails[-1]]["course"], "2")
        self.assertTrue(any(r["id"] == pending_login and r["filled"]
                            for r in chief.get("/api/v1/forms/bio/team").json()["people"]))
        with db.transaction() as s:
            self.assertEqual(len(s.rows("SELECT id FROM principals")), 3)
        owner, key = login(users[-1])
        self.assertEqual(owner.get("/api/v1/forms/bio").json()["values"], filled["values"])
        self.assertTrue(owner.get("/api/v1/me").json()["onboarding"]["bio"])
        self.assertEqual(chief.post(bio_path, json=filled).status_code, 409)
        self.assertEqual(chief.post(bio_path, json={"revision":1,"values":{"phone":""}}).status_code, 200)
        with db.transaction() as s:
            self.assertIsNone(s.one("SELECT 1 FROM pending_bios"))
        listing = chief.get(path).json()
        self.assertEqual(len(listing["people"]),7)
        self.assertEqual(listing["grants"][0]["person"],key)
        self.assertEqual(chief.post(path+"/grant",json=dict(body,people=[key])).json()["created"],[])
        self.assertEqual(chief.post(path+"/grant",json=body).json()["created"],[])
        self.assertEqual(chief.post(path+"/preview",json=sheet).json(),before)
        self.assertEqual(owner.post(path+"/grant",json=body).status_code,403)
        self.assertEqual(owner.post("/api/v1/forms/bio",json={"revision":2,"values":{"course":"3"}}).status_code,200)
        self.assertEqual(chief.get("/api/v1/forms/bio/team/"+key).json()["values"],{"course":"3"})
        self.assertEqual(roster()[emails[-1]], dict(before_login[emails[-1]], course="3"))
        with db.transaction() as s:
            identity_key = p.lookup(iam.load(s)["desired"]["people"], emails[-1])
        self.edit("access",id=identity_key,enabled=False)
        self.assertNotIn(emails[-1], roster())
        self.assertEqual(chief.get("/api/v1/forms/bio/team/"+key).status_code,404)
        self.assertEqual(chief.post(bio_path, json=filled).status_code, 404)
        self.assertNotIn(key, chief.get(path).json()["people"])
        self.assertEqual(chief.get(path).json()["grants"][0]["status"],"disabled")
        self.assertEqual(chief.post(path+"/preview",json=sheet).status_code,409)
        self.assertEqual(chief.post(path+"/grant",json=dict(body,people=[key])).status_code,422)

    def test_agent_uses_published_membership_and_rechecks_directory_before_write(self):
        self.start()
        user = self.auth.users[self.auth.register("wait@vk.com", "Mail.ru")]
        group = dict(id=self.group, name="Команда", roles=["tg-stock"], collections=[])
        self.edit("group", **group, operations=["room.save", "agent.lookup", "agent.propose"])
        self.sync()
        issuer = "https://id.example.test/application/o/texgroup/"
        self.enterContext(patch.dict(os.environ, OIDC_ISSUER=issuer, PORTAL_AGENT="1"))
        self.enterContext(patch.object(iam, "managed", return_value=True))

        def directory(url, **kwargs):
            self.assertTrue(url.endswith(f"/users/{user['pk']}/"))
            return httpx.Response(200, json=dict(user, groups_obj=[{"name":"tg-chief"}]),
                                  request=httpx.Request("GET", url))

        self.enterContext(patch.object(identity.httpx, "get", side_effect=directory))
        with db.transaction() as s:
            person = identity.upsert(s, issuer, "agent-user", str(user["pk"]), "Сотрудник", [])["id"]
            session = identity.session(s, person)
        client = self.enterContext(TestClient(app, headers={"origin":"http://testserver", "X-Portal-Actor":person}))
        client.cookies.set("portal_session", session)
        path = "/api/v1/agent/"
        self.assertEqual(client.post(path+"preview", json={"tool":"create","titles":["Чужая роль"]}).status_code, 403)

        def prepare(name):
            card = client.post(path+"preview", json={"tool":"room","title":name})
            self.assertEqual(card.status_code, 200, card.text)
            self.assertEqual(card.json()["actor"], "Сотрудник")
            return {"token":card.json()["token"],"decision":"approve"}

        first = prepare("Е-102")
        result = client.post(path+"decision", json=first)
        self.assertEqual(result.status_code, 200, result.text)
        with db.transaction() as s:
            self.assertEqual(s.get(result.json()["results"][0]["id"])["owner"], person)

        second = prepare("Е-205")
        with patch.object(identity.httpx, "get", side_effect=httpx.ConnectError("offline")):
            self.assertEqual(client.post(path+"decision", json=second).status_code, 503)
        user["groups"] = []
        self.assertEqual(client.post(path+"decision", json=second).status_code, 403)
        with db.transaction() as s:
            self.assertEqual([r["title"] for r in s.all("rooms") if r["owner"] == person], ["Е-102"])

    def test_managed_roles_across_web_bot_mini_token_and_delivery(self):
        self.start()
        user = self.auth.users[self.auth.register("wait@vk.com", "Mail.ru")]
        issuer = "https://id.example.test/application/o/texgroup/"
        self.enterContext(patch.dict(os.environ, {"OIDC_ISSUER": issuer}))
        self.enterContext(patch.object(iam, "managed", return_value=True))
        link = Service(name="Студия", url="https://studio.example.org", groups=["studio-links"])
        self.enterContext(patch.object(cfg(), "services", [link]))
        self.assertNotIn(iam.MEMBER, iam.roles())
        self.assertNotIn(iam.WAITING, iam.roles())

        def directory(url, **kwargs):
            self.assertTrue(url.endswith(f"/users/{user['pk']}/"))
            # Raw group names in the directory cannot grant portal roles.
            data = dict(user, groups_obj=[{"name": "tg-chief"}])
            return httpx.Response(200, json=data, request=httpx.Request("GET", url))

        self.enterContext(patch.object(identity.httpx, "get", side_effect=directory))
        with db.transaction() as s:
            person = identity.upsert(s, issuer, "test-user", str(user["pk"]), "User", [])["id"]
            s.run("UPDATE principals SET telegram_id='765' WHERE id=?", (person,))
            session = identity.session(s, person)
            mini = identity.session(s, person, "mini", "765")
            project = ident()
            s.put("requests", {}, key=project, project=project, directions=["sound", "light"],
                  owner="organizer", title="Репетиция", status="submitted")
            own = s.put("requests", {}, owner=person, title="Собственная заявка")
        client = TestClient(app, headers={"origin": "http://testserver"})
        client.cookies.set("portal_session", session)
        self.assertEqual(client.get("/api/v1/me").status_code, 403)
        roles = ["tg-team", "tg-sound", "tg-verified", "tg-sound-reply", "studio-links"]
        self.edit("group", id=self.group, name="Команда", roles=roles, collections=[])
        self.sync()
        info = client.get("/api/v1/me").json()
        self.assertEqual([item["name"] for item in info["services"]], ["Студия"])
        self.assertEqual(info["reply_directions"], ["sound"])
        self.assertFalse(info["decision_directions"] or info["iam_admin"])
        self.assertNotIn("purchase.save", info["permissions"])
        payload = {"id": project, "direction": "sound", "text": "Проверка звука"}
        path = "/api/v1/commands/"
        self.assertEqual(client.post(path + "message.reply", json=payload).status_code, 200)
        self.assertEqual(client.post(path + "message.reply", json=dict(payload, direction="light")).status_code, 403)
        self.assertEqual(client.post(path + "request.decide", json={"id": project}).status_code, 403)
        with db.transaction() as s:
            self.assertEqual(identity.telegram_actor(s, "765").directions("replies"), {"sound"})
        token = client.post(path + "token.create", json={"name": "test", "operations": ["message.reply"],
                            "entities": ["requests", "messages"], "directions": []}).json()["token"]
        headers = {"authorization": "Bearer " + token}
        self.assertEqual(client.post(path + "message.reply", headers=headers, json=payload).status_code, 200)
        self.edit("group", id=self.group, name="Команда", roles=["tg-stock"], collections=[])
        self.assertEqual(client.post(path + "message.reply", headers=headers, json=payload).status_code, 403)
        self.assertEqual(client.post(path + "room.save", json={"title": "Студия"}).status_code, 403)
        self.sync()
        self.assertFalse(client.get("/api/v1/me").json()["services"])
        self.assertEqual(client.post(path + "room.save", headers={"x-mini-session": mini},
                                     json={"title": "Студия"}).status_code, 200)
        with db.transaction() as s:
            self.assertIsNotNone(delivery.accessible_person(s, person, own))
        self.edit("access", id=self.pending, enabled=False)
        for channel in ({}, {"x-mini-session": mini}, headers):
            self.assertEqual(client.get("/api/v1/me", headers=channel).status_code, 403)
        with db.transaction() as s:
            self.assertIsNone(delivery.accessible_person(s, person, own))
            with self.assertRaises(db.Problem):
                identity.telegram_actor(s, "765")

    def test_texgroup_import_preserves_six_groups_and_all_invites(self):
        self.prepare()
        self.vw.collections.extend(ident() for _ in range(7))
        mapping = m.read_file("mapping.json")
        mapping["pending"][self.pending]["source"] = "Mail.ru"
        for i in range(1, 6):
            ak, gid = ident(), ident()
            rules = [dict(id=self.vw.collections[i], readOnly=True, hidePasswords=False, manage=False)]
            self.auth.groups[ak] = dict(pk=ak, name="vw-team-" + str(i), is_superuser=False,
                attributes={m.ATTRIBUTE: dict(organization_id=oauth.ORG, group_id=gid, collections=rules)})
            self.vw.groups[gid] = dict(id=gid, organizationId=oauth.ORG, name="Group " + str(i), collections=rules)
            mapping["groups"][gid] = ak
        second = list(mapping["groups"])[1]
        for i in range(4):
            mail = f"pair{i}@example.org"
            ak = self.auth.register(mail)
            mid = self.vw.member(mail, 2)
            mapping["pairs"][ak] = {"id": mid, "email": mail}
            self.vw.users[mid]["groups"] = [self.gid, second]
            self.auth.users[ak]["groups"] = [self.group, mapping["groups"][second]]
            mail = f"invite{i}@gmail.com"
            mid = self.vw.member(mail)
            group = self.gid if i == 0 else second
            self.vw.users[mid]["groups"] = [group]
            mapping["pending"][mid] = dict(user_id=None, groups=[group], email=mail, source="Google")
        self.vw.users[self.mid]["collections"] = [{"id": self.vw.collection}]
        self.auth.install(mapping)
        for row in mapping["pending"].values():
            del row["source"]
        m.write_file("mapping.json", mapping)
        agent.prepare(self.auth, self.vw)
        token = m.plan_id(agent.import_plan(self.auth, self.vw))
        agent.prepare(self.auth, self.vw, token)
        self.sync()
        with db.transaction() as s:
            view = iam.view(s)
        self.assertEqual((len(view["groups"]), len(view["collections"]), len(view["people"])), (6, 8, 10))
        pending = [v for k, v in view["people"].items() if not view["observed"]["people"][k]["uuid"]]
        self.assertEqual(len(pending), 5)
        self.assertEqual(sum(self.group in v["groups"] for v in pending), 2)
        self.assertEqual(sum(mapping["groups"][second] in v["groups"] for v in pending), 3)
        self.assertNotIn("ciphertext", str(view))
        self.assertEqual(view["observed"]["people"][self.mid]["direct"], 1)
        self.assertEqual(view["observed"]["people"][self.mid]["direct_collections"], [self.vw.collection])
        self.assertFalse(self.vw.writes or self.auth.writes)

    def test_existing_oauth_invitation_then_removal(self):
        self.start()
        user = self.auth.register("wait@vk.com", "Mail.ru")
        self.sync()
        self.assertEqual([self.group], self.auth.users[user]["groups"])
        self.assertIn(user, self.auth.policy["expression"])
        self.edit("membership", id=self.pending, groups=[])
        self.sync()
        self.sync()
        self.assertEqual(self.vw.users[self.pending]["groups"], [])
        self.assertEqual(self.auth.users[user]["groups"], [])
        self.edit("access", id=self.pending, enabled=False)
        self.sync()
        self.assertNotIn("wait@vk.com", self.auth.policy["expression"])

    def test_invite_assigns_groups_before_oauth_and_vault_confirmation(self):
        self.start()
        acl = [dict(id=self.vw.collection, readOnly=True, hidePasswords=True, manage=False)]
        policy = self.edit("group", name="Видео", collections=acl, roles=["tg-stock"])
        new = next(k for k in policy["groups"] if k != self.group)
        policy = self.edit("invite", email="new@gmail.com", groups=[new, self.group], source="Google")
        person = p.lookup(policy["people"], "new@gmail.com")
        self.assertCountEqual(policy["people"][person]["groups"], [new, self.group])
        self.sync()
        new_mid = p.lookup(self.vw.users, "new@gmail.com")
        gid = next(k for k in self.vw.groups if k != self.gid)
        expected = sorted([gid, self.gid])
        self.assertEqual(len(self.vw.invites), 1)
        self.assertEqual(self.vw.invites[0]["groups"], expected)
        self.assertFalse(self.vw.invites[0]["collections"] or self.vw.invites[0]["accessAll"])
        self.assertCountEqual(self.vw.users[new_mid]["groups"], expected)
        self.assertEqual(self.vw.users[new_mid]["status"], 0)
        self.assertIsNone(p.lookup(self.auth.users, "new@gmail.com"))
        with db.transaction() as s:
            view = iam.view(s)
        self.assertEqual(view["observed"]["people"][person]["vw_groups"], expected)
        self.assertFalse(view["observed"]["people"][person]["uuid"])
        self.assertEqual(view["revision"], view["completed"])
        self.assertEqual(self.vw.groups[gid]["collections"], acl)
        self.assertIn("new@gmail.com", self.auth.policy["expression"])
        self.vw.writes.clear()
        who = self.auth.register("new@gmail.com")
        self.sync()
        self.assertCountEqual(self.vw.users[new_mid]["groups"], expected)
        self.assertCountEqual(self.auth.users[who]["groups"], [self.group, view["observed"]["groups"][new]["ak"]])
        self.vw.users[new_mid].update(status=1, userId=ident())
        self.sync()
        self.assertCountEqual(self.vw.users[new_mid]["groups"], expected)
        self.vw.users[new_mid]["status"] = 2
        self.sync()
        self.assertCountEqual(self.vw.users[new_mid]["groups"], expected)
        self.assertFalse(self.vw.writes)
        with db.transaction() as s:
            current = self.auth.users[who]
            self.assertIn("tg-stock", iam.effective(s, current))
            self.assertNotIn("tg-stock", iam.effective(s, dict(current, groups=[])))
            self.assertNotIn("tg-stock", iam.effective(s, dict(current, uuid=ident())))
        self.edit("group", id=new, name="Видео", roles=[], collections=[])
        with db.transaction() as s:
            self.assertNotIn("tg-stock", iam.effective(s, current))
        self.sync()
        self.assertEqual(self.vw.groups[gid]["collections"], [])
        self.assertEqual(len(self.vw.groups), 2)

    def test_edit_revoke_and_resume_invitation_before_first_login(self):
        self.start()
        policy = self.edit("group", name="Студия", collections=[], roles=[])
        other = next(k for k in policy["groups"] if k != self.group)
        mail = "new@vk.com"
        policy = self.edit("invite", email=mail, groups=[self.group], source="Mail.ru")
        key = p.lookup(policy["people"], mail)
        self.sync()
        mid = p.lookup(self.vw.users, mail)
        gid = next(k for k in self.vw.groups if k != self.gid)
        self.assertEqual(self.vw.users[mid]["groups"], [self.gid])
        self.edit("membership", id=key, groups=[other])
        self.sync()
        self.assertEqual(self.vw.users[mid]["groups"], [gid])
        self.edit("access", id=key, enabled=False)
        self.sync()
        self.assertNotIn(mail, self.auth.policy["expression"])
        self.assertEqual(self.vw.users[mid]["groups"], [])
        self.edit("access", id=key, enabled=True)
        self.sync()
        self.assertIn(mail, self.auth.policy["expression"])
        self.assertEqual(self.vw.users[mid]["groups"], [gid])
        self.assertIsNone(p.lookup(self.auth.users, mail))
        user = self.auth.register(mail, "Mail.ru")
        self.sync()
        self.assertEqual(len(self.auth.users[user]["groups"]), 1)
        self.assertNotIn(self.group, self.auth.users[user]["groups"])
        self.vw.users[mid].update(status=1, userId=ident())
        self.edit("membership", id=key, groups=[self.group])
        self.sync()
        self.assertEqual(self.vw.users[mid]["groups"], [self.gid])
        self.assertEqual(self.auth.users[user]["groups"], [self.group])
        self.assertEqual(len(self.vw.invites), 1)

    def test_recover_invite_with_changed_selection_after_lost_reply(self):
        self.start()
        mail = "new@gmail.com"
        policy = self.edit("invite", email=mail, groups=[self.group], source="Google")
        key = p.lookup(policy["people"], mail)
        real = self.vw.call

        def lost(*args, **kwargs):
            real(*args, **kwargs)
            raise m.Stop("lost POST")

        with patch.object(self.vw, "call", side_effect=lost), self.assertRaises(m.Stop):
            self.sync()
        self.assertNotIn(mail, self.auth.policy["expression"])
        mid = p.lookup(self.vw.users, mail)
        self.assertEqual(self.vw.users[mid]["groups"], [self.gid])
        self.edit("membership", id=key, groups=[])
        self.sync()
        self.assertEqual(self.vw.users[mid]["groups"], [])
        self.assertEqual(len(self.vw.invites), 1)
        self.assertIn(mail, self.auth.policy["expression"])

    def test_cancel_before_failed_post_is_retried(self):
        self.start()
        mail = "cancel@gmail.com"
        policy = self.edit("invite", email=mail, groups=[self.group], source="Google")
        with patch.object(self.vw, "call", side_effect=m.Stop("offline")), self.assertRaises(m.Stop):
            self.sync()
        self.edit("access", id=p.lookup(policy["people"], mail), enabled=False)
        self.sync()
        self.assertNotIn(mail, self.auth.policy["expression"])
        self.assertFalse(self.vw.invites)
        self.assertNotIn("inviting", m.read_file(agent.STATE_FILE)["bridge"])

    def test_cancel_during_invite_does_not_open_oauth(self):
        self.start()
        mail = "cancel@gmail.com"
        policy = self.edit("invite", email=mail, groups=[self.group], source="Google")
        real = self.vw.call

        def revoke_while_sending(*args, **kwargs):
            real(*args, **kwargs)
            self.edit("access", id=p.lookup(policy["people"], mail), enabled=False)

        with patch.object(self.vw, "call", side_effect=revoke_while_sending):
            self.sync()
        self.assertNotIn(mail, self.auth.policy["expression"])
        self.sync()
        self.assertNotIn(mail, self.auth.policy["expression"])
        self.assertEqual(self.vw.users[p.lookup(self.vw.users, mail)]["groups"], [])
        self.assertEqual(len(self.vw.invites), 1)

    def test_incomplete_invite_requires_verified_repair_before_enabling_oauth(self):
        self.start()
        mail = "partial@gmail.com"
        self.edit("invite", email=mail, groups=[self.group], source="Google")
        real = self.vw.call

        def partial(method, url, body, **kwargs):
            if method == "PUT":
                raise m.Stop("PUT offline")
            real(method, url, body, **kwargs)
            self.vw.users[p.lookup(self.vw.users, mail)]["groups"] = []

        with patch.object(self.vw, "call", side_effect=partial), self.assertRaises(m.Stop):
            self.sync()
        self.assertNotIn(mail, self.auth.policy["expression"])
        self.sync()
        self.assertEqual(len(self.vw.invites), 1)
        self.assertEqual(self.vw.users[p.lookup(self.vw.users, mail)]["groups"], [self.gid])
        self.assertIn(mail, self.auth.policy["expression"])

    def test_unexpected_invite_permissions_block_oauth(self):
        self.start()
        mail = "drift@gmail.com"
        self.edit("invite", email=mail, groups=[], source="Google")
        real = self.vw.call

        def extra(*args, **kwargs):
            real(*args, **kwargs)
            self.vw.users[p.lookup(self.vw.users, mail)]["groups"] = [self.gid]

        with patch.object(self.vw, "call", side_effect=extra), self.assertRaises(m.Stop):
            self.sync()
        with self.assertRaises(m.Stop):
            self.sync()
        self.assertNotIn(mail, self.auth.policy["expression"])
        self.assertEqual(len(self.vw.invites), 1)

    def test_upgrade_applies_previously_saved_pending_groups_once(self):
        self.start()
        mail = "old@gmail.com"
        self.edit("invite", email=mail, groups=[self.group], source="Google")
        self.sync()
        # 1.2.0 stored the selection in IAM and issued the invitation with no VW groups.
        mid = p.lookup(self.vw.users, mail)
        self.vw.users[mid]["groups"] = []
        with db.transaction() as s:
            observed = iam.load(s)["observed"]
            for row in observed["people"].values():
                row.pop("vw_groups", None)
            s.run("UPDATE iam_state SET observed=? WHERE id=1", (db.pack(observed),))
        self.vw.writes.clear()
        self.sync()
        self.sync()
        self.assertEqual(self.vw.writes, [("PUT", p.ROOT + "/groups/" + self.gid)])
        self.assertEqual(self.vw.users[mid]["groups"], [self.gid])
        self.assertEqual(self.vw.users[self.pending]["groups"], [self.gid])
        self.assertIsNone(p.lookup(self.auth.users, mail))

    def test_revoke_blocks_oauth_even_if_vault_write_fails(self):
        self.start()
        self.edit("access", id=self.pending, enabled=False)
        with patch.object(self.vw, "call", side_effect=m.Stop("offline")), self.assertRaises(m.Stop):
            self.sync()
        self.assertNotIn("wait@vk.com", self.auth.policy["expression"])
        self.assertIn(self.ak, self.auth.policy["expression"])
        self.sync()
        self.assertEqual(self.vw.users[self.pending]["groups"], [])

    def test_unlinked_confirmed_identity_cannot_receive_a_new_grant(self):
        self.start()
        self.vw.users[self.pending].update(status=2, userId=ident())
        self.edit("membership", id=self.pending, groups=[])
        self.sync()
        self.edit("membership", id=self.pending, groups=[self.group])
        with self.assertRaises(m.Stop):
            self.sync()
        self.assertFalse(self.vw.users[self.pending]["groups"])
        self.auth.register("wait@vk.com", "Mail.ru")
        self.sync()
        self.assertEqual(self.vw.users[self.pending]["groups"], [self.gid])

    def test_manual_removal_of_verified_pending_membership_needs_review(self):
        self.start()
        self.vw.users[self.pending]["groups"] = []
        with self.assertRaises(m.Stop):
            self.sync()
        self.assertFalse(self.vw.writes)
        self.edit("membership", id=self.pending, groups=[])
        self.sync()
        self.assertFalse(self.vw.writes)

    def test_revoke_pending_and_refuse_stale_acl(self):
        self.start()
        self.edit("access", id=self.pending, enabled=False)
        self.sync()
        self.assertNotIn("wait@vk.com", self.auth.policy["expression"])
        self.assertFalse(self.vw.users[self.pending]["groups"])
        with self.assertRaises(db.Problem):
            self.edit("group", name="Test", roles=[], collections=[{"id": self.vw.collection}])
        with self.assertRaises(db.Problem):
            self.edit("group", name="Test", roles=["superuser"], collections=[])

    def test_wrong_provider_and_drift(self):
        self.start()
        self.auth.register("wait@vk.com", "Google")
        with self.assertRaises(m.Stop):
            self.sync()
        self.assertFalse(self.auth.writes or self.vw.writes)
        self.auth.policy["expression"] += " altered"
        with self.assertRaises(m.Stop):
            self.sync()
        self.assertFalse(self.auth.writes or self.vw.writes)

    def test_explicit_groups_project_as_one_revision_and_resume(self):
        self.start()
        with db.transaction() as s:
            before = iam.load(s)
            entries = []
            for key in ("sound", "light", "cameras", "stream"):
                d = cfg().directions[key]
                entries.append({"name":d.name, "roles":[d.members]})
                entries.append({"name":d.name + " old", "roles":[d.members,d.leads,d.replies,d.decisions]})
            plan = iam.group_plan(before, entries, {})
            key = ident()
            for _ in range(2):
                result = iam.submit(s, self.admin, "groups.create", plan["data"], plan["revision"], key)
                self.assertEqual(result["revision"], before["revision"] + 1)
            pending = iam.load(s)
            self.assertEqual(pending["published"], before["published"])
            self.assertEqual(pending["desired"]["people"], before["desired"]["people"])
            self.assertEqual(iam.group_plan(pending, entries, {})["items"], [])
        names = {"Звук", "Свет", "Камеры", "Трансляция"}
        expected = names | {name + " old" for name in names}
        self.assertEqual({i["name"] for i in plan["items"]}, expected)
        original = self.vw.call
        def interrupted(method, url, *args, **kwargs):
            reply = original(method, url, *args, **kwargs)
            if method == "POST" and url.endswith("/groups") and len(self.vw.groups) == 4:
                raise m.Stop("lost reply")
            return reply
        with patch.object(self.vw, "call", side_effect=interrupted), self.assertRaises(m.Stop):
            self.sync()
        self.sync()
        self.sync()
        self.assertEqual({g["name"] for g in self.vw.groups.values()}, expected | {"Команда"})
        self.assertEqual({g["name"] for g in self.auth.groups.values()}, {"vw-" + n for n in expected} | {"vw-team"})
        self.assertEqual(len(self.vw.groups), 9)
        self.assertEqual(len(self.auth.groups), 9)
        self.assertFalse(self.vw.invites)
        with db.transaction() as s:
            state = iam.load(s)
            self.assertEqual(state["completed"], pending["revision"])
            self.assertEqual(state["published"], pending["desired"])
            event = next(e for e in iam.view(s)["events"] if e["action"] == "groups.create")
            self.assertEqual(set(event["groups"]), expected)

    def test_group_batch_validates_each_entry_before_applying(self):
        self.start()
        with db.transaction() as s:
            before = iam.load(s)
            for bad in ({"name":"Дежурные", "roles":[]}, {"name":"setup-secret","roles":[]},
                        {"name":"Проект","roles":["unknown"]}, {"name":"Проект","roles":"tg-team"},
                        {"name":"Проект","roles":["tg-team","tg-team"]},
                        {"name":"Проект","roles":[], "people":["user"]}):
                entries = [{"name":"дежурные","roles":["tg-team"]}, bad]
                with self.subTest(bad=bad), self.assertRaises(db.Problem):
                    iam.submit(s, self.admin, "groups.create", {"entries":entries}, before["revision"], ident())
                self.assertEqual(iam.load(s)["desired"], before["desired"])

    def test_rename_from_web_checks_access_revision_and_name(self):
        cli.seed()
        client = TestClient(app, headers={"origin": "http://testserver"})
        client.get("/auth/demo/chief")
        path = "/api/v1/iam/commands"
        before = client.get("/api/v1/iam").json()
        data = {"id": "group-0", "name": "Акустика"}
        body = dict(key=ident(), revision=before["revision"], action="group.rename", data=data)
        client.get("/auth/demo/sound")
        self.assertEqual(client.post(path, json=body).status_code, 403)
        client.get("/auth/demo/chief")
        for invalid in [dict(data, name=value) for value in (
                "   ", "x"*101, "Звуковая группа", " видеогруппа ", "SETUP-reserved", "А\nБ"
        )] + [dict(data, id="missing"), dict(data, roles=["tg-chief"])]:
            with self.subTest(invalid=invalid):
                self.assertEqual(client.post(path, json=dict(body, data=invalid)).status_code, 422)
        for _ in range(2):
            self.assertEqual(client.post(path, json=body).status_code, 202)
        self.assertEqual(client.post(path, json=dict(body, key=ident())).status_code, 409)
        after = client.get("/api/v1/iam").json()
        before["groups"]["group-0"]["name"] = "Акустика"
        self.assertEqual(before["groups"], after["groups"])
        self.assertEqual(before["people"], after["people"])
        self.assertEqual(before["revision"] + 1, after["revision"])

    def test_rename_linked_groups_preserves_access(self):
        self.start()
        acl = [dict(id=self.vw.collection, readOnly=True, hidePasswords=True, manage=False)]
        policy = self.edit("group", name="Студия", roles=["tg-team"], collections=acl,
                           people=[self.mid, self.pending])
        key = next(k for k in policy["groups"] if k != self.group)
        self.sync()
        with db.transaction() as s:
            observed = iam.load(s)["observed"]
            link = observed["groups"][key]
            for group in observed["groups"].values():
                group.pop("ak_name")  # state saved by the previous release
            s.run("UPDATE iam_state SET observed=?", (db.pack(observed),))
        self.edit("group.rename", id=self.group, name="  Новое имя  ")
        with self.assertRaisesRegex(db.Problem, "после синхронизации"):
            self.edit("group", name="Команда", roles=[], collections=[])
        desired = self.edit("group.rename", id=key, name="студия")
        policy["groups"][self.group]["name"] = "Новое имя"
        policy["groups"][key]["name"] = "студия"
        self.assertEqual(desired, policy)
        self.sync()
        for ak, gid, name in [(self.group, self.gid, "Новое имя"), (link["ak"], link["vw"], "студия")]:
            self.assertEqual(self.auth.groups[ak]["name"], "vw-" + name)
            self.assertEqual(self.vw.groups[gid]["name"], name)
        self.assertEqual(self.vw.groups[link["vw"]]["collections"], acl)
        self.assertCountEqual(self.auth.users[self.ak]["groups"], [self.group, link["ak"]])
        for mid in (self.mid, self.pending):
            self.assertCountEqual(self.vw.users[mid]["groups"], [self.gid, link["vw"]])
        writes = (self.auth.writes.copy(), self.vw.writes.copy())
        self.sync()
        self.assertEqual(writes, (self.auth.writes, self.vw.writes))
        self.edit("group", name="Команда", roles=[], collections=[])
        self.sync()
        self.assertEqual(len(self.vw.groups), 3)

    def test_rename_resumes_after_lost_replies(self):
        self.start()
        def interrupt(service, method):
            call = service.call
            def lost(*args, **kwargs):
                reply = call(*args, **kwargs)
                if args[0] == method:
                    raise m.Stop("lost " + method)
                return reply
            with patch.object(service, "call", side_effect=lost), self.assertRaisesRegex(m.Stop, "lost " + method):
                self.sync()
        self.edit("group.rename", id=self.group, name="Свет")
        interrupt(self.auth, "PATCH")
        self.assertEqual(self.auth.groups[self.group]["name"], "vw-Свет")
        self.assertEqual(self.vw.groups[self.gid]["name"], "Команда")
        self.edit("group.rename", id=self.group, name="Световики")
        interrupt(self.vw, "PUT")
        self.sync()
        self.assertEqual(self.auth.groups[self.group]["name"], "vw-Световики")
        self.assertEqual(self.vw.groups[self.gid]["name"], "Световики")
        self.assertEqual([method for method, _ in self.vw.writes], ["PUT"])
        with db.transaction() as s:
            state = iam.load(s)
            self.assertEqual(state["published"], state["desired"])
            self.assertEqual(state["revision"], state["completed"])

    def test_rename_unpublished_group_after_lost_creation_reply(self):
        self.start()
        policy = self.edit("group", name="Экран", roles=["tg-team"], collections=[], people=[self.pending])
        key = next(k for k in policy["groups"] if k != self.group)
        real = self.auth.call

        def lost(*args, **kwargs):
            real(*args, **kwargs)
            raise m.Stop("lost POST")

        with patch.object(self.auth, "call", side_effect=lost), self.assertRaisesRegex(m.Stop, "lost POST"):
            self.sync()
        self.edit("group.rename", id=key, name="Проекция")
        self.sync()
        with db.transaction() as s:
            link = iam.load(s)["observed"]["groups"][key]
        self.assertEqual(len(self.auth.groups), 2)
        self.assertEqual(len(self.vw.groups), 2)
        self.assertEqual(self.auth.groups[link["ak"]]["name"], "vw-Проекция")
        self.assertEqual(self.vw.groups[link["vw"]]["name"], "Проекция")
        self.assertIn(link["vw"], self.vw.users[self.pending]["groups"])

    def test_rename_cancel_restores_imported_technical_name(self):
        self.start()
        self.edit("group.rename", id=self.group, name="Звук")
        with patch.object(self.vw, "call", side_effect=m.Stop("offline")), self.assertRaises(m.Stop):
            self.sync()
        self.assertEqual(self.auth.groups[self.group]["name"], "vw-Звук")
        self.edit("group.rename", id=self.group, name="Команда")
        self.sync()
        self.assertEqual(self.auth.groups[self.group]["name"], "vw-team")
        self.assertEqual(self.vw.groups[self.gid]["name"], "Команда")
        self.assertFalse(self.vw.writes)

    def test_rename_detects_external_conflict_and_drift(self):
        self.start()
        other = ident()
        self.auth.groups[other] = dict(pk=other, name="vw-СВЕТ", attributes={}, is_superuser=False)
        self.edit("group.rename", id=self.group, name="Свет")
        with self.assertRaisesRegex(m.Stop, "занято в Authentik"):
            self.sync()
        del self.auth.groups[other]
        self.vw.groups[other] = dict(id=other, organizationId=oauth.ORG, name="свет", collections=[])
        with self.assertRaisesRegex(m.Stop, "занято в Vaultwarden"):
            self.sync()
        del self.vw.groups[other]
        self.auth.groups[self.group]["name"] = "vw-Вне портала"
        with self.assertRaisesRegex(m.Stop, "вне портала"):
            self.sync()
        self.assertFalse(self.auth.writes or self.vw.writes)
        self.auth.groups[self.group]["name"] = "vw-team"
        self.sync()
        self.vw.groups[self.gid]["name"] = "Команда"
        with self.assertRaisesRegex(m.Stop, "вне портала"):
            self.sync()

    def test_resume_lost_group_reply(self):
        self.start()
        self.edit("group", name="New", collections=[], roles=[])
        real = self.vw.call
        def lost(*args, **kwargs):
            real(*args, **kwargs)
            raise m.Stop("lost reply")
        with patch.object(self.vw, "call", side_effect=lost), self.assertRaises(m.Stop):
            self.sync()
        self.sync()
        self.assertEqual(len(self.vw.groups), 2)
        self.assertEqual(len(self.auth.groups), 2)
        self.assertEqual(self.vw.users[self.pending]["groups"], [self.gid])

    def test_group_members_and_resume_lost_put_reply(self):
        self.start()
        policy = self.edit("group", name="Studio", collections=[], roles=["tg-team"],
                           people=[self.mid, self.pending])
        key = next(k for k in policy["groups"] if k != self.group)
        self.assertIn(key, policy["people"][self.pending]["groups"])
        real = self.vw.call
        def lose_first_put(*args, **kwargs):
            reply = real(*args, **kwargs)
            if args[0] == "PUT":
                raise m.Stop("lost PUT")
            return reply
        with patch.object(self.vw, "call", side_effect=lose_first_put), self.assertRaises(m.Stop):
            self.sync()
        self.sync()
        self.assertEqual(len(self.vw.users[self.mid]["groups"]), 2)
        self.assertCountEqual(self.vw.users[self.pending]["groups"], self.vw.groups.keys())
        self.assertEqual(len([row for row in self.vw.writes if row[0] == "PUT"]), 1)
        self.assertEqual(m.read_file(next(m.STATE.glob("journal-*.json")).name)["state"], "reconciled")

    def test_out_of_band_membership_change_stops_sync(self):
        self.start()
        self.auth.users[self.ak]["groups"] = []
        with self.assertRaises(m.Stop):
            self.sync()
        self.assertFalse(self.vw.writes)

    def test_pending_does_not_grant_iam(self):
        self.start()
        user = self.auth.register("wait@vk.com", "Mail.ru")
        row = self.auth.users[user]
        with db.transaction() as s:
            self.assertEqual(iam.effective(s, row), [iam.WAITING])
            self.assertEqual(iam.effective(s, dict(row, email="uninvited@example.org")), [])
        self.edit("group", id=self.group, name="Команда", roles=[iam.ADMIN], collections=[])
        self.sync()
        with db.transaction() as s:
            self.assertIn(iam.ADMIN, iam.effective(s, row))
            self.assertNotIn(iam.ADMIN, iam.effective(s, dict(row, type="service_account")))
        self.edit("membership", id=self.pending, groups=[])
        with db.transaction() as s:
            self.assertNotIn(iam.ADMIN, iam.effective(s, row))
