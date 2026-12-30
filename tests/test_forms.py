import base64
from io import BytesIO
import json
import os
from unittest.mock import patch
from zipfile import ZipFile

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from docx import Document
from portal.db import Problem, pack, transaction
from portal import iam, word_forms
from tests.test_portal import PortalFixture


def encode(value):
    return base64.b64encode(value).decode()


class PrivateDocuments(PortalFixture):
    def post(self, path, data, role="chief", expected=200):
        resp = self.browsers[role].post("/api/v1/forms/"+path,json=data,headers={"X-Portal-Actor":self.people[role]})
        self.assertEqual(resp.status_code,expected,resp.text[:200])
        return resp.json()

    def test_roster_projects_personal_and_published_access_fields(self):
        self.assertEqual(self.get("rookie", "forms/bio")["labels"]["workplace"], "Место работы")
        with transaction() as s:
            s.run("INSERT INTO personal_fields VALUES (?,?)", ("workplace", "Другая категория"))
            s.run("INSERT INTO personal_fields VALUES (?,?)", ("employer", "Место работы"))
            iam.demo_state(s)
            state = iam.load(s)
            for stage in ("desired", "published"):
                state[stage]["groups"]["group-0"]["roles"].extend(["portal:app:bambuddy", "portal:app:fusion"])
            state["desired"]["people"][self.people["rookie"]]["groups"].append("trusted")
            state["observed"]["people"][self.people["rookie"]]["direct_collections"] = ["demo-1", "demo-3"]
            s.run("UPDATE iam_state SET desired=?,published=?,observed=? WHERE id=1",
                  tuple(pack(state[k]) for k in ("desired", "published", "observed")))
        values = dict(fio="Иван Иванов", workphone="123-45", course="2, магистратура", direction="Физика",
                      employer="Техгруппа", workplace="Скрыто", note="Личная заметка", role="Должность")
        self.post("bio", {"values":values, "revision":0}, "rookie")
        with patch.dict(os.environ, BAMBUDDY_URL="https://bb.example.org", FUSION_URL=""):
            entries = self.get("chief", "forms/roster")["people"]
        invited, = [v for v in entries if v["email"] == "pending1@example.org"]
        self.assertTrue(invited["invited"])
        self.assertEqual(invited["groups"], ["Звуковая группа"])
        self.assertEqual(invited["applications"], [])
        entry, = [v for v in entries if v["email"] == "rookie@example.org"]
        self.assertEqual(entry, dict(fio="Иван Иванов", phone="123-45", course="2, магистратура",
            direction="Физика", workplace="Техгруппа", groups=["Звуковая группа"], email="rookie@example.org",
            rooms=[], applications=["Bambuddy"], collections=["Документация", "Сцена"]))

    def test_bio_access_and_separation_from_signature(self):
        self.post("fields", {"code":"faculty","label":"Факультет"})
        account = self.people["rookie"]
        body = {"revision":0,"values":{"fio":"Иван Иванов","phone":"123-45","faculty":"ФФ"}}
        self.post("bio",body,"rookie")
        self.post("bio",body,"rookie",409)
        self.post("bio",{"revision":1,"values":{"signature":"image"}},"rookie",422)
        self.post("bio",{"revision":1,"values":{"unknown":"x"}},"rookie",422)
        self.post("bio",dict(body,account=account),"chief",422)
        self.assertEqual(self.get("rookie","forms/bio")["values"],body["values"])
        self.assertEqual(self.get("rookie","forms/vault")["revision"],0)
        with transaction() as s:
            s.run("INSERT INTO personal_vaults VALUES(?,?,?,?)",(account,1,"private-user-key",pack({"data":"opaque-content"})))
            s.run("UPDATE principals SET groups_json=? WHERE id=?",
                  (pack(["tg-team","portal:iam-admin","portal:room-keys"]),self.people["sound"]))
        self.assertTrue(self.get("rookie","forms/bio")["legacy"])
        team = self.get("chief","forms/bio/team")
        self.assertNotIn("123-45",str(team))
        self.assertNotIn(self.people["service"],str(team))
        self.assertIn(account,[v["id"] for v in team["people"] if v["filled"]])
        path = "forms/bio/team/"+account
        self.assertEqual(self.get("chief",path),dict(body,revision=1))
        for role in ("sound","store","rookie","organizer","service"):
            for target in ("forms/bio/team",path):
                self.assertEqual(self.browsers[role].get("/api/v1/"+target).status_code,403)
        self.assertEqual(self.browsers["service"].get("/api/v1/forms/bio").status_code,403)
        token = self.cmd("chief","token.create",{"name":"bio","operations":[],"entities":["documents"]})
        headers = {"Authorization":"Bearer "+token["token"]}
        self.assertEqual(self.browsers["chief"].get("/api/v1/"+path,headers=headers).status_code,403)
        self.post("bio",{"revision":1,"values":{}},"rookie")
        self.assertEqual(self.get("rookie","forms/vault")["data"],"opaque-content")
        self.assertEqual(self.get("chief",path)["values"],{})
        with transaction() as s:
            self.assertNotIn("123-45",str(s.rows("SELECT detail FROM audit WHERE action LIKE ?",("forms.bio%",))))

    def test_chief_can_fill_and_correct_another_bio_with_revision_and_audit(self):
        account = self.people["rookie"]
        path = "bio/team/" + account
        self.post("fields", {"code":"faculty", "label":"Факультет"})
        with transaction() as s:
            s.run("INSERT INTO personal_vaults VALUES(?,1,'user-key',?)", (account, pack({"data":"sealed"})))
        roster = self.get("chief", "forms/roster?edit=true")
        self.assertEqual(roster["labels"]["faculty"], "Факультет")
        self.assertFalse(next(r for r in roster["people"] if r["id"] == account)["filled"])
        before = self.get("chief", "forms/" + path)
        self.assertEqual(before, {"revision":0, "values":{}})
        values = {"fio":"Алина Петрова", "course":"3", "faculty":"Физфак", "phone":"123-45"}
        saved = self.post(path, {"revision":0, "values":values})
        self.assertEqual(saved, {"revision":1, "values":values})
        self.assertEqual(self.get("rookie", "forms/bio")["values"], values)
        self.assertEqual(self.get("chief", "forms/bio")["values"], {})
        self.post("bio", before, "rookie", 409)
        self.post("bio", dict(saved, values=dict(values, course="4")), "rookie")
        self.post(path, saved, expected=409)
        updated = self.post(path, {"revision":2, "values":{"phone":"", "fio":"  Алина М. Петрова  "}})
        self.assertEqual(updated, {"revision":3, "values":{"faculty":"Физфак", "course":"4", "fio":"Алина М. Петрова"}})
        self.assertEqual(self.get("rookie","forms/vault")["data"], "sealed")
        row = next(r for r in self.get("chief", "forms/roster?edit=true")["people"] if r["id"] == account)
        self.assertTrue(row["filled"])
        self.assertEqual((row["fio"], row["phone"], row["course"]), ("Алина М. Петрова", "", "4"))
        with transaction() as s:
            audit = s.rows("SELECT actor,target,detail FROM audit WHERE action='forms.bio.team' ORDER BY detail")
        self.assertEqual(audit, [dict(actor=self.people["chief"], target=account, detail=pack({"revision":n}))
                                 for n in (1,3)])

    def test_team_bio_requires_current_chief_web_session_and_active_person(self):
        path = "bio/team/" + self.people["rookie"]
        body = {"revision":0, "values":{"course":"4"}}
        chief = self.browsers["chief"]
        uri = "/api/v1/forms/" + path
        self.assertEqual(chief.post(uri, json=body).status_code, 409)
        self.assertEqual(chief.post(uri, json=body, headers={"X-Portal-Actor":self.people["rookie"]}).status_code, 409)
        token = self.cmd("chief","token.create",{"name":"bio","operations":[],"entities":["documents"]})
        self.assertEqual(chief.post(uri, json=body, headers={"Authorization":"Bearer "+token["token"],
                         "X-Portal-Actor":self.people["chief"]}).status_code, 403)
        with transaction() as s:
            s.run("UPDATE principals SET groups_json=? WHERE id=?",
                  (pack(["tg-team","portal:iam-admin","portal:roster-reader"]), self.people["sound"]))
        self.assertTrue(self.get("sound", "forms/roster")["people"])
        self.assertEqual(self.browsers["sound"].get("/api/v1/forms/roster?edit=true").status_code, 403)
        for role in ("sound","store","rookie","service"):
            self.post(path, body, role, 403)
        for invalid in (dict(body, migrated_vault=None), dict(body, account=self.people["chief"]),
                        dict(body, values={"signature":"data"}), dict(body, values={"unknown":"value"})):
            self.post(path, invalid, expected=422)
        self.post("bio/team/"+self.people["service"], body, expected=404)
        self.assertEqual(self.get("chief","forms/"+path)["revision"],0)
        with transaction() as s:
            s.run("UPDATE principals SET active=0 WHERE id=?", (self.people["rookie"],))
        self.post(path, body, expected=404)
        with transaction() as s:
            s.run("UPDATE principals SET groups_json=? WHERE id=?", (pack(["tg-team"]), self.people["chief"]))
        self.post("bio/team/"+self.people["store"], body, expected=403)

    def test_unsigned_doc_uses_only_reviewed_bio_fields_at_confirmed_revision(self):
        form = self.post("outline",{"title":"Список","body":"Имя {{ person.fio }}"})
        doc = self.post("drafts",{"template":form["id"],"people":[self.people["rookie"]],"title":"ФИО","send":True})
        inbox = "inbox/"+doc["id"]
        issue = "issue/"+doc["id"]
        review = self.get("rookie","forms/"+inbox)
        self.assertTrue(review["bio_only"])
        consent = {"choice":"approve","binding":review["binding"],"bio_revision":1}
        self.post("bio",{"revision":0,"values":{"fio":"Ирина","phone":"private"}},"rookie")
        self.post("bio",{"revision":1,"values":{"fio":"Ирина М.","phone":"private"}},"rookie")
        self.post(inbox,consent,"rookie",409)
        self.post(issue,{},expected=409)
        self.post(inbox,dict(consent,bio_revision=2),"rookie")
        self.post("bio",{"revision":2,"values":{"fio":"Позже"}},"rookie")
        self.post(issue,{},"sound",404)
        result = self.post(issue,{})
        self.assertEqual(result["rows"],[{"account":self.people["rookie"],"values":{"fio":"Ирина М."}}])

    def test_exact_revision_consent_and_author_only(self):
        users = [self.people[r] for r in ("rookie","sound")]
        self.post("fields",{"code":"study","label":"Программа"},"rookie",403)
        self.post("fields",{"code":"study","label":"Программа"})
        outline = {"title":"Заявка","body":"Адрес {{ doc.address }}\n№ | Учёба | Подпись\n{{ loop.index }} | {{ person.study }} | {{ person.signature }}"}
        self.post("outline",outline,"rookie",403)
        form = self.post("outline",outline)
        private_key = rsa.generate_private_key(public_exponent=65537,key_size=2048)
        vault = {"revision":0, "salt":encode(b"a"*16), "iv":encode(b"b"*12), "data":encode(b"c"*40),
                 "public":encode(private_key.public_key().public_bytes(serialization.Encoding.DER,
                     serialization.PublicFormat.SubjectPublicKeyInfo))}
        self.post("vault",vault)
        self.post("vault",vault,expected=409)
        self.assertNotIn("data",self.get("sound","forms/vault"))
        document = {"title":"Тест","template":form["id"],"values":{"address":"Зал"},"people":users}
        self.post("drafts",{**document,"values":{"study":"test"}},expected=422)
        result = self.post("drafts",document)
        ident = result["id"]
        self.post("drafts",{**document,"id":ident,"revision":1,"send":True})
        self.post("drafts",{**document,"id":ident,"revision":1},expected=409)
        inbox = "inbox/"+ident
        issue = "issue/"+ident
        self.assertEqual(self.browsers["sound"].get("/api/v1/forms/drafts/"+ident).status_code,404)
        self.assertEqual(self.browsers["organizer"].get("/api/v1/forms/"+inbox).status_code,403)
        visible = self.get("rookie","forms/"+inbox)
        self.assertEqual(visible["preview"][-1][0],"1")
        self.assertNotIn(users[1],json.dumps(visible))
        self.assertNotIn("envelope",json.dumps(visible))
        self.assertEqual(len(visible["preview"]),4)
        consent = {"binding":visible["binding"],"choice":"approve","key":encode(b"d"*256),"iv":vault["iv"],"data":vault["data"]}
        self.post(inbox,{"binding":visible["binding"],"choice":"approve","bio_revision":1},"rookie",422)
        self.post(inbox,{**consent,"binding":"wrong"},"rookie",409)
        self.post(inbox,consent,"rookie")
        self.post(inbox,consent,"rookie",409)
        self.post(issue,{},expected=409)
        self.post(inbox,{"binding":consent["binding"],"choice":"withdraw"},"rookie")
        self.post(inbox,consent,"sound")
        self.post(issue,{},expected=409)
        self.post(inbox,consent,"rookie")
        self.post(issue,{},"sound",404)
        out = self.post(issue,{})
        self.assertEqual([v["account"] for v in out["rows"]],users)
        self.assertEqual(len(out["package"]["images"]),2)
        self.assertEqual(len(out["package"]["markers"]),2)
        self.post(inbox,{"binding":consent["binding"],"choice":"withdraw"},"rookie",409)

    def test_split_run_loop_and_conditions(self):
        doc = Document()
        p = doc.add_paragraph("Зал {{ doc.")
        p.add_run("room }}").bold=True
        doc.add_paragraph("{% if doc.note %}")
        doc.add_paragraph("Скрытая строка")
        doc.add_paragraph("{% endif %}")
        row = doc.add_table(rows=1,cols=2).rows[0]
        row.cells[0].text = "{{ loop.index }}"
        row.cells[1].text = "{{ row.title }} · {{ row.qty }}"
        stream = BytesIO()
        doc.save(stream)
        source = word_forms.load_template(stream.getvalue())
        self.assertEqual(word_forms.scan(source,{})["row"],["title","qty"])
        result = word_forms.render(source,{"people":[],"values":{"room":"Е-102"},
            "rows":[{"title":"Пульт","qty":"1"},{"title":"Стойка","qty":"2"}]})
        self.assertEqual(result,[["Зал Е-102"],["1","Пульт · 1"],["2","Стойка · 2"]])
        with self.assertRaises(Problem):
            word_forms.scan(source.replace("row.title","row.__class__"),{})
        unsafe=BytesIO()
        with ZipFile(unsafe,"w") as out:
            out.writestr("word/document.xml",b"<!DOCTYPE template><doc/>")
        with self.assertRaises(Problem):
            word_forms.load_template(unsafe.getvalue())
