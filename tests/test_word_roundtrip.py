from io import BytesIO
import shutil
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.shared import Mm
from PIL import Image

from portal import word_forms as word, word_preview
from portal.db import Problem, pack, transaction
from tests.test_portal import PortalFixture


def save(doc):
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def stationery():
    doc = Document()
    style = doc.styles.add_style("Записка", WD_STYLE_TYPE.PARAGRAPH)
    style.font.bold = True
    head = doc.sections[0].header.paragraphs[0]
    head.text = "Здание {{ doc.block }}"
    logo = BytesIO()
    Image.new("RGB", (40, 20), "navy").save(logo, "PNG")
    head.add_run().add_picture(logo, width=Mm(10))
    page = OxmlElement("w:fldSimple")
    page.set(qn("w:instr"), " PAGE ")
    doc.sections[0].footer.paragraphs[0]._p.append(page)
    note = doc.add_paragraph(style=style)
    note.add_run("Дата\t{{ do")
    note.add_run("c.date }} и {{ doc.rooms }}").italic = True
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), doc.part.relate_to("https://example.org/", RT.HYPERLINK, is_external=True))
    link.append(note.add_run(" · ссылка")._r)
    note._p.append(link)
    doc.add_paragraph("Выдача", style="List Number")
    tab = doc.add_table(rows=1, cols=4)
    for i, token in enumerate(("loop.index", "person.fio", "person.phone", "person.signature")):
        tab.cell(0, i).text = "{{ " + token + " }}"
    tab.cell(0, 3).width = Mm(20)
    direction = OxmlElement("w:textDirection")
    direction.set(qn("w:val"), "lrTb")
    tab.cell(0, 1)._tc.get_or_add_tcPr().append(direction)
    return doc


DATA = {"people":["one", "two"], "rows":[], "values":{"block":"ФФ", "rooms":"102", "date":"01.01"}}
FIELDS = {"one":{"fio":"Иванов", "phone":"01"}, "two":{"fio":"Петров", "phone":"02"}}


class WordRoundtrip(unittest.TestCase):
    def test_edit_download_and_reupload(self):
        source = word.load_template(save(stationery()))
        editor = word.document(source)
        editor.paragraphs[0].add_run(" (правка)")
        source = word.load_template(save(editor))
        fields = word.scan(source, ["fio", "phone"])
        self.assertEqual(fields["doc"], ["date", "rooms", "block"])
        raw, _ = word.render(source, DATA, proof=FIELDS, export="preview")
        doc = Document(BytesIO(raw))
        self.assertTrue(doc.paragraphs[0].style.font.bold)
        self.assertEqual(doc.paragraphs[0].text, "Дата\t01.01 и 102 · ссылка (правка)")
        self.assertTrue(doc.paragraphs[0].runs[1].italic)
        self.assertIn("Здание ФФ", doc.sections[0].header.paragraphs[0].text)
        self.assertEqual(doc.paragraphs[1].style.name, "List Number")
        self.assertEqual(len(doc.tables[0].rows), 2)
        self.assertEqual([c.text for c in doc.tables[0].rows[1].cells], ["2", "Петров", "02", ""])
        self.assertEqual(len(doc.inline_shapes), 2)
        self.assertLessEqual(doc.inline_shapes[0].width, Mm(16.1))
        with ZipFile(BytesIO(raw)) as z:
            self.assertIn(b"PAGE", z.read("word/footer1.xml"))
            self.assertNotIn(b"external", z.read("word/_rels/document.xml.rels").lower())
            self.assertEqual(sum(p.startswith("word/media/") for p in z.namelist()), 3)
        individual = word.render(source, DATA, participant="two", proof=FIELDS, export="paper")
        row, = Document(BytesIO(individual)).tables[0].rows
        self.assertEqual([c.text for c in row.cells], ["2", "Петров", "02", ""])
        self.assertIn("Здание ФФ", word.render(source, DATA)[0][0])

    def test_auto_width_signature_fits_narrow_grid_column(self):
        doc = stationery()
        table = doc.tables[0]
        table.columns[3].width = Mm(17)
        table.cell(0, 3)._tc.tcPr.tcW.type = "auto"
        source = word.load_template(save(doc))
        raw, _ = word.render(source, DATA, export="preview", proof=FIELDS)
        self.assertAlmostEqual(Document(BytesIO(raw)).inline_shapes[0].width.mm, 13, delta=.05)

    def test_untrusted_parts_and_split_field_codes(self):
        for field in ("INCLUDETEXT", "DDE", "LINK", "INCLUDEPICTURE"):
            doc = Document()
            p = doc.add_paragraph("{{ doc.name }}")
            for tag, value in (("fldChar","begin"), ("instrText",field[:2]), ("instrText",field[2:]), ("fldChar","end")):
                node = OxmlElement("w:" + tag)
                if tag == "instrText":
                    node.text = value
                else:
                    node.set(qn("w:fldCharType"), value)
                p.add_run()._r.append(node)
            with self.assertRaises(Problem):
                word.load_template(save(doc))
        buf = BytesIO(save(stationery()))
        with ZipFile(buf, "a") as archive:
            archive.writestr("word/vbaProject.bin", b"test")
        with self.assertRaises(Problem):
            word.load_template(buf.getvalue())

    @unittest.skipUnless(all(shutil.which(t) for t in ("soffice", "pdftoppm", "pdftohtml")), "Writer and Poppler")
    def test_real_pages_with_logo_and_local_signature(self):
        doc = stationery()
        doc.add_page_break()
        doc.add_paragraph("Вторая страница")
        source = word.load_template(save(doc))
        pages = word_preview.pages(source, DATA, FIELDS, participant="one", signature=True)["pages"]
        self.assertEqual([len(p["signatures"]) for p in pages], [1, 0])
        self.assertTrue(pages[0]["image"].startswith("/9j/"))
        self.assertTrue(all(0 <= x < 1 for x in pages[0]["signatures"][0]))


class WordVersions(PortalFixture):
    root = "/api/v1/forms/"

    def post(self, route, role="chief", status=200, **kwargs):
        response = self.browsers[role].post(self.root + route, headers={"X-Portal-Actor":self.people[role]}, **kwargs)
        self.assertEqual(response.status_code, status, response.text[:150])
        return response.json()

    def test_old_draft_stays_bound_to_original_and_replacement_requires_owner(self):
        file = {"file":("sample.docx", save(stationery()))}
        data = {"title":"Тест"}
        old = self.post("templates", data=data, files=file)["id"]
        doc = self.post("drafts", json={"title":"Лист", "template":old})
        data["previous"] = old
        self.post("templates", "sound", status=403, data=data, files=file)
        current = self.post("templates", data=data, files=file)["id"]
        self.post("templates", status=409, data=data, files=file)
        visible = [t["id"] for t in self.get("chief","forms")["templates"]]
        self.assertIn(current, visible)
        self.assertNotIn(old, visible)
        self.assertEqual(self.get("chief","forms/drafts/"+doc["id"])["form"]["id"], old)
        with patch.object(word_preview, "pages", return_value={"pages":[]}) as render:
            self.post("templates/preview", files=file)
            self.get("chief", "forms/templates/"+current+"/pages")
            self.post("pages", json={"title":"Проба","template":current})
            self.assertEqual(render.call_count, 3)
        self.assertEqual(len(self.get("chief", "forms")["mine"]), 1)

    def test_page_authorization_and_personal_field_scope(self):
        template = self.post("outline", json={"title":"Тест","body":"№ | ФИО\n{{ loop.index }} | {{ person.fio }}"})
        users = [self.people[role] for role in ("sound", "rookie")]
        doc = self.post("drafts", json={"title":"Тест", "template":template["id"],"people":users,"send":True})
        self.post("bio","rookie", json={"revision":0,"values":{"fio":"Ирина","phone":"private"}})
        path = self.root + "drafts/" + doc["id"] + "/pages?revision="
        self.assertEqual(self.browsers["chief"].get(path+"0").status_code, 409)
        self.assertEqual(self.browsers["sound"].get(path+"1").status_code, 404)
        inbox = "inbox/" + doc["id"]
        binding = self.get("rookie","forms/"+inbox)["binding"]
        url = self.root + inbox + "/pages?binding="
        self.assertEqual(self.browsers["rookie"].get(url+"old").status_code, 409)
        self.assertEqual(self.browsers["store"].get(url+binding).status_code, 403)
        self.assertEqual(self.browsers["chief"].get(url+binding).status_code, 404)
        self.assertEqual(self.browsers["rookie"].get(url+binding+"&bio_revision=0").status_code, 409)
        with patch.object(word_preview, "pages", return_value={"pages":[]}) as render:
            self.assertEqual(self.browsers["chief"].get(path+"1").status_code, 200)
            self.assertEqual(render.call_args.args[2][users[1]], {"fio":"Ирина"})
            self.assertNotIn("private", str(render.call_args.args[2]))
            response = self.browsers["rookie"].get(url+binding+"&bio_revision=1")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(render.call_args.kwargs["participant"],users[1])
            self.assertEqual(render.call_args.args[2], {users[1]:{"fio":"Ирина"}})

    def test_preview_bio_matches_viewer_access_and_reuses_fields(self):
        form = self.post("outline", json={"title":"Тест","body":"Зал {{ doc.rooms }}\n"
            "№ | ФИО | Служебный | Мобильный | Заметка | Подпись\n"
            "{{ loop.index }} | {{ person.fio }} | {{ person.phone }} | {{person.phone}} | "
            "{{ person.note }} | {{ person.signature }}"})
        first = self.people["rookie"]
        second = next(person["id"] for person in self.get("chief","forms")["people"] if person["id"].startswith("iam-"))
        self.post("bio","rookie",json={"revision":0,"values":{"fio":"Ирина Петрова","phone":"101",
                                                             "workphone":"999","note":"Личное"}})
        self.post("bio/team/"+second,json={"revision":0,"values":{"fio":"Антон Иванов","workphone":"444"}})
        data = {"title":"Список","template":form["id"],"people":[first,second]}
        with patch.object(word_preview, "paginate", return_value=[]):
            unsaved = self.post("pages",json=data)
            self.assertEqual(unsaved["text"][-2],["1","Ирина Петрова","101","101","Личное","⟦signature⟧"])
            self.assertEqual(unsaved["text"][-1],["2","Антон Иванов","","","","⟦signature⟧"])
            self.assertEqual(unsaved["bio"]["missing"]["phone"],[2])
            self.assertEqual(unsaved["empty"],["rooms"])
            self.assertNotIn("repeated",unsaved)
            saved = self.post("drafts",json=data)
            self.assertNotIn("Личное",str(saved))
            self.assertEqual(self.get("chief","forms/drafts/"+saved["id"]+"/pages?revision=1"),unsaved)
            path = "forms/drafts/"+self.post("drafts","sound",json=data)["id"]+"/pages?revision=1"
            limited = self.get("sound",path)
            self.assertNotIn("Ирина Петрова",str(limited))
            self.assertNotIn("Личное",str(limited))
            self.assertEqual(limited["text"][-2][2:5],["","",""])
            with transaction() as s:
                s.run("UPDATE principals SET groups_json=? WHERE id=?",
                      (pack(["tg-team","tg-verified","portal:roster-reader"]),self.people["sound"]))
            allowed = self.get("sound",path)
            self.assertEqual(allowed["text"][-2][1:5],["Ирина Петрова","101","101",""])
            self.assertEqual(allowed["bio"]["restricted"],["note"])
            self.assertNotIn("Личное", str(allowed))

    def test_print_before_first_signature_uses_only_visible_fields(self):
        template = self.post("outline", json={"title":"Список","body":
            "Зал {{ doc.rooms }}\n№ | ФИО | Тел. | Ещё раз | Подпись\n"
            "{{ loop.index }} | {{ person.fio }} | {{ person.phone }} | {{person.phone}} | {{ person.signature }}"})
        self.post("bio","rookie",json={"revision":0,"values":{"fio":"Имя из Bio","phone":"101"}})
        data = {"title":"Выдача", "template":template["id"], "values":{"rooms":"102"}, "people":[self.people["rookie"]]}
        def download(role):
            response = self.browsers[role].post(self.root+"download", json=data, headers={"X-Portal-Actor":self.people[role]})
            self.assertEqual(response.status_code,200,response.content[:100])
            self.assertEqual(response.headers["cache-control"],"no-store")
            with ZipFile(BytesIO(response.content)) as archive:
                self.assertFalse(any(n.startswith("word/media/") for n in archive.namelist()))
                self.assertNotIn(b"__TG_",archive.read("word/document.xml"))
            doc = Document(BytesIO(response.content))
            self.assertEqual(doc.paragraphs[1].text,"Зал 102")
            row = doc.tables[0].rows[-1]
            self.assertAlmostEqual(row.height.mm,10,delta=.05)
            return [cell.text for cell in row.cells]
        self.assertEqual(download("chief"),["1","Имя из Bio","101","101",""])
        self.assertEqual(download("sound"),["1",self.get("rookie","me")["name"],"","",""])
        self.assertEqual(self.get("chief","forms/vault")["revision"],0)
        self.assertFalse(self.get("rookie","forms")["inbox"])
        self.assertFalse(self.get("chief","forms")["mine"])
        self.post("download", "rookie", status=403, json=data)
        self.post("download", status=403, json=dict(data,template="roomkeyslistv1"))
        self.post("download", status=422, json=dict(data,send=True))

    def test_preview_of_issued_consent_uses_confirmed_snapshot(self):
        form = self.post("outline", json={"title":"Тест","body":"{{ person.fio }}"})
        self.post("bio","rookie",json={"revision":0,"values":{"fio":"До изменения"}})
        doc = self.post("drafts","sound",json={"title":"Список","template":form["id"],
                                               "people":[self.people["rookie"]],"send":True})
        inbox = "inbox/"+doc["id"]
        binding = self.get("rookie","forms/"+inbox)["binding"]
        self.post(inbox,"rookie",json={"choice":"approve","binding":binding,"bio_revision":1})
        self.post("issue/"+doc["id"],"sound",json={})
        self.post("bio","rookie",json={"revision":1,"values":{"fio":"Новое имя"}})
        with patch.object(word_preview, "paginate", return_value=[]):
            result = self.get("sound","forms/drafts/"+doc["id"]+"/pages?revision=1")
            self.assertTrue(result["bio"]["snapshot"])
            self.assertEqual(result["text"][-1],["До изменения"])
