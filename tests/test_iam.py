"""Exercise the administrative path and the two external systems using isolated fixtures."""
import contextlib
import copy
import io
import os
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from iam import agent
from portal import cli, db, delivery, iam, identity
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
