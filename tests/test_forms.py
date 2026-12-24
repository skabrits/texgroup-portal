import base64
from io import BytesIO
import json
from zipfile import ZipFile

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from docx import Document
from portal.db import Problem
from portal import word_forms
from tests.test_portal import PortalFixture


def encode(value):
    return base64.b64encode(value).decode()


class PrivateDocuments(PortalFixture):
    def post(self, path, data, role="chief", expected=200):
        resp = self.browsers[role].post("/api/v1/forms/"+path,json=data,headers={"X-Portal-Actor":self.people[role]})
        self.assertEqual(resp.status_code,expected,resp.text[:200])
        return resp.json()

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
