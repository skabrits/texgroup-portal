"""Room-key access must remain personal, atomic and separate from stock and API scopes."""
from datetime import date, timedelta
from io import BytesIO

from docx import Document

from portal import form_docs, iam, permissions
from portal.db import pack, transaction
from tests.test_portal import PortalFixture


class RoomKeys(PortalFixture):
    def setUp(self):
        super().setUp()
        self.day = self.get("chief", "room-keys")["today"]
        self.tomorrow = (date.fromisoformat(self.day) + timedelta(days=1)).isoformat()

    def post(self, action, payload, status=200, role="chief"):
        result = self.browsers[role].post("/api/v1/room-keys/" + action, json=payload,
                                         headers={"X-Portal-Actor":self.people[role]})
        self.assertEqual(result.status_code, status, result.content[:200])
        return result

    def test_corridor_is_independent_and_the_list_is_private(self):
        passage = self.cmd("store", "room.save", {"title":"Коридор", "building":"ФФ", "passage":True})
        hall = self.get("store","rooms/hall")
        self.cmd("store", "room.save", {"id":"hall","title":hall["title"],"via":passage["id"]})
        self.assertNotIn("via", self.get("organizer","rooms/hall"))
        self.assertEqual(self.browsers["organizer"].get("/api/v1/rooms/"+passage["id"]).status_code,404)
        self.cmd("store", "room.save", {"id":passage["id"],"title":"Вход","passage":False},409)
        self.cmd("store", "room.save", {"title":"Коридор","warehouse":True,"passage":True},422)
        self.cmd("store", "room.save", {"title":"Склад","via":"hall"},422)
        grant = {"rooms":["hall"], "people":[self.people["rookie"]], "starts":self.day}
        self.post("grant",grant,403,"store")
        self.post("grant",grant,403,"rookie")
        self.post("grant",dict(grant,groups=["group-0"]),422)
        self.post("grant",dict(grant,people=[self.people["service"]]),422)
        self.assertEqual(self.browsers["chief"].post("/api/v1/room-keys/grant",json=grant).status_code,409)
        self.post("grant",grant)
        self.assertEqual(self.post("grant",grant).json()["created"],[])
        self.assertEqual([r["room"] for r in self.get("rookie","room-keys")["grants"]],["hall"])
        self.assertNotIn("people",self.get("rookie","room-keys"))
        self.assertFalse(self.get("sound","room-keys")["grants"])
        self.assertFalse(self.get("store","room-keys")["grants"])
        self.assertEqual(self.browsers["organizer"].get("/api/v1/room-keys").status_code,403)
        self.assertNotIn(self.people["rookie"],str(self.get("sound","rooms/hall")))
        self.post("grant",dict(grant,rooms=[passage["id"],"hall"],note="Иной срок"),409)
        self.assertEqual(len(self.get("chief","room-keys")["grants"]),1)

    def test_scope_and_explicit_manager_without_stock(self):
        def set_rights(ops):
            policy = {"groups":{"managers":{"roles":[permissions.KEY_MANAGER],"operations":ops}}}
            groups = permissions.grants({"desired":policy,"published":policy}, ["managers"])
            with transaction() as s:
                s.run("UPDATE principals SET groups_json=? WHERE id=?", (pack(sorted(groups | {iam.MEMBER})),self.people["sound"]))
        set_rights(["room.keys"])
        self.assertTrue(self.get("sound","room-keys")["manage"])
        self.cmd("sound","room.save",{"title":"Склад"},403)
        self.post("grant",{"rooms":["store"],"people":[self.people["chief"]],"starts":self.day},role="sound")
        set_rights([])
        self.assertFalse(self.get("sound","me")["registries"]["key_manager"])
        token=self.cmd("chief","token.create",{"name":"Keys","operations":[],"entities":["rooms"]})
        headers={"Authorization":"Bearer "+token["token"]}
        self.assertEqual(self.browsers["chief"].get("/api/v1/room-keys",headers=headers).status_code,403)

    def test_key_sheet_uses_fio_for_registered_users_with_roster_permission(self):
        ident = self.people["rookie"]
        with transaction() as s:
            s.run("INSERT INTO personal_bios VALUES(?,1,?)", (ident,pack({"fio":"Полное Имя","phone":"не выводить"})))
        ids = self.post("grant", {"rooms":["hall"],"people":[ident],"starts":self.day}).json()["created"]
        body = {"grants":ids, "day":self.day, "recipient":"Вахта"}
        preview = self.post("preview",body).json()
        self.assertIn("Полное Имя",str(preview))
        self.assertNotIn("не выводить",str(preview))
        result = self.post("document",dict(body,stamp=preview["stamp"],nonce="testpaper"))
        self.assertIn("Полное Имя",[c.text for row in Document(BytesIO(result.content)).tables[0].rows for c in row.cells])

    def test_actual_pairs_only_expiry_and_stale_document(self):
        first = {"rooms":["hall","store"], "people":[self.people["rookie"]], "starts":self.day,
                 "ends":self.day, "note":"Днём"}
        ids = self.post("grant",first).json()["created"]
        extra = {"rooms":["hall"], "people":[self.people["sound"]], "starts":self.tomorrow}
        self.post("grant",dict(extra,ends=self.day),422)
        later = self.post("grant",extra).json()["created"]
        self.assertEqual(self.get("sound","room-keys")["grants"][0]["status"],"upcoming")
        roster = {row["email"]: row["rooms"] for row in self.get("chief", "forms/roster")["people"]}
        self.assertCountEqual(roster["rookie@example.org"], [self.get("chief","rooms/"+k)["title"] for k in ("hall","store")])
        self.assertEqual(roster["sound@example.org"], [])
        body = {"grants":ids, "day":self.day, "recipient":"Вахта"}
        self.post("preview",dict(body,grants=ids+later),409)
        self.post("preview",dict(body,day=self.tomorrow),409)
        self.post("preview",body,403,"rookie")
        self.post("preview",dict(body,signer=self.people["rookie"]),409)
        preview = self.post("preview",body).json()
        confirmed = dict(body,stamp=preview["stamp"],nonce="12345678")
        document = Document(BytesIO(self.post("document",confirmed).content))
        table = document.tables[0]
        self.assertEqual(len(table.rows),2)
        self.assertEqual(table.cell(1,1).text,self.get("rookie","me")["name"])
        for room in ("hall", "store"):
            self.assertIn(self.get("chief","rooms/"+room)["title"],table.cell(1,2).text)
        self.assertIn("Днём",table.cell(1,3).text)
        self.assertNotIn(self.get("sound","me")["name"],str(preview))
        self.post("document",dict(confirmed,recipient="Другой получатель"),409)
        version = {"id":ids[0],"revision":1}
        self.post("change",dict(version,starts=self.day))
        self.post("revoke",version,409)
        self.post("document",confirmed,409)
        self.post("revoke",dict(version,revision=2))
        rookie, = [row for row in self.get("chief", "forms/roster")["people"] if row["email"] == "rookie@example.org"]
        self.assertEqual(len(rookie["rooms"]), 1)
        self.post("preview",body,409)
        self.assertEqual(len(self.get("rookie","room-keys")["grants"]),1)
        with transaction() as s:
            s.run("UPDATE principals SET active=0 WHERE id=?",(self.people["rookie"],))
        self.post("preview",dict(body,grants=ids[1:]),409)
        self.assertIn("disabled",[g["status"] for g in self.get("chief","room-keys")["grants"]])

    def test_delete_list_preserves_grants_and_blocks_replay(self):
        chief = self.people["chief"]
        with transaction() as s:
            s.run("INSERT INTO personal_vaults VALUES(?,?,?,?)", (chief,1,"fake-public","{}"))
        grant = dict(rooms=["store"], people=[self.people["rookie"]], starts=self.day)
        ids = self.post("grant", grant).json()["created"]
        body = dict(grants=ids, day=self.day, recipient="На вахту", signer=chief)
        body.update(stamp=self.post("preview", body).json()["stamp"], nonce="testsend")
        ident = self.post("document", body).json()["id"]
        template = "/api/v1/forms/templates/" + form_docs.KEY_LIST + "/delete"
        self.assertEqual(self.browsers["chief"].post(template, headers={"X-Portal-Actor":chief},
                                                    json={"confirmed":True}).status_code, 403)
        # A page still open from 1.41.3 can complete its pending confirmation.
        path = f"forms/drafts/{ident}/delete-test"
        info = self.get("chief", path)
        result = self.browsers["chief"].post("/api/v1/" + path, headers={"X-Portal-Actor":chief},
                                              json={"stamp":info["stamp"], "confirmed_test":True})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.get("chief", "forms")["inbox"], [])
        self.assertEqual([g["id"] for g in self.get("chief", "room-keys")["grants"]], ids)
        self.post("document", body, 409)
        self.assertNotEqual(self.post("document", dict(body, nonce="newrequest")).json()["id"], ident)

    def test_approval_and_issue_require_unchanged_grants(self):
        chief = self.people["chief"]
        def forms(path, body, expected=200):
            response = self.browsers["chief"].post("/api/v1/forms/"+path, json=body, headers={"X-Portal-Actor":chief})
            self.assertEqual(response.status_code,expected,response.content[:150])
            return response.json()
        with transaction() as s:
            s.run("INSERT INTO personal_vaults VALUES(?,?,?,?)",(chief,1,"fake-public","{}"))
        ids=self.post("grant",dict(rooms=["store"], people=[self.people["rookie"]], starts=self.day)).json()["created"]
        body=dict(grants=ids,day=self.day,recipient="На вахту",signer=chief)
        body.update(stamp=self.post("preview",body).json()["stamp"],nonce="testsend")
        ident=self.post("document",body).json()["id"]
        self.assertEqual(self.post("document",body).json()["id"],ident)
        self.assertEqual(len(self.get("chief","forms")["inbox"]),1)
        forms("drafts",{"template":form_docs.KEY_LIST,"title":"Подмена"},403)
        review=self.get("chief","forms/inbox/"+ident)
        self.assertCountEqual(review["required"],["fio","signature"])
        self.assertEqual(self.browsers["rookie"].get("/api/v1/forms/inbox/"+ident).status_code,404)
        forms("issue/"+ident,{},409)
        self.post("revoke",dict(id=ids[0],revision=1))
        forms("inbox/"+ident,dict(binding=review["binding"],choice="approve"),409)
        forms("issue/"+ident,{},409)
