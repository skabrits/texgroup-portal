"""Restricted Word template language. Imported OPC relationships are never copied."""
from base64 import b64encode
from copy import deepcopy
from io import BytesIO
import re
from zipfile import ZipFile

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from docx.shared import Mm
from docx.text.paragraph import Paragraph
from lxml import etree
from PIL import Image

from .db import Problem, require, uid

NAME = r"[a-z][a-z0-9_]{0,39}"
TOKEN = re.compile(r"{{\s*(doc|row|person|loop)\.(" + NAME + r")\s*}}")
START = re.compile(r"{%\s*if\s+doc\.(" + NAME + r")\s*%}")
END = re.compile(r"{%\s*endif\s*%}")
WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
BLOCK = {qn("w:p"), qn("w:tbl")}
# Only the body, paragraph/run/layout properties and ordinary tables are imported.
UNSAFE = set("""altChunk subDoc control object sdt fldSimple fldChar instrText hyperlink pict drawing
    del ins delText moveFrom moveTo vanish webHidden specVanish txbxContent customXml
    commentRangeStart commentReference dataBinding footnoteReference endnoteReference
    headerReference footerReference framePr textDirection""".split())


def encoded(raw):
    return b64encode(raw).decode("ascii")


def text(node):
    return "".join(x.text or "" for x in node.iter(qn("w:t")))


def load_template(raw):
    try:
        with ZipFile(BytesIO(raw)) as z:
            require(len(z.infolist()) <= 180 and sum(p.file_size for p in z.infolist()) <= 10_000_000,
                    "Превышен лимит распакованного DOCX")
            require(z.getinfo("word/document.xml").file_size <= 600_000, "Слишком большой текст шаблона")
            require(not any(p.endswith((".bin", ".exe")) or "/embeddings/" in p for p in z.namelist()),
                    "Удалите макросы и встроенные объекты")
            xml = z.read("word/document.xml")
            root = etree.fromstring(xml, etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))
            require(not root.getroottree().docinfo.doctype, "DTD в шаблоне запрещён")
            body = root.find(qn("w:body"))
            require(body is not None and len(body) <= 600, "Проверьте структуру документа")
            for node in body.iter():
                name = etree.QName(node)
                require(name.namespace == WORD and name.localname not in UNSAFE and
                        all(not attr.startswith("{http://schemas.openxmlformats.org/officeDocument/2006/relationships")
                            for attr in node.attrib),
                        "Оставьте в основном тексте только абзацы, стили и таблицы. Удалите колонтитулы, поля Word, ссылки и вложения.")
            require(all(x.tag in BLOCK | {qn("w:sectPr")} for x in body), "Неизвестный элемент Word")
            require(not body.findall(".//w:tbl//w:tbl", {"w": WORD}), "Вложенные таблицы не поддерживаются")
            require("⟦" not in text(body) and "⟧" not in text(body), "Знаки ⟦ ⟧ зарезервированы для просмотра полей")
            clean = etree.tostring(body, encoding="utf-8")
            document(clean)
            return clean.decode()
    except Problem:
        raise
    except Exception:
        raise Problem(422, "Не удалось прочитать DOCX. Проверьте формат и структуру документа.") from None


def document(source):
    result = Document()
    body = result._element.body
    for child in list(body):
        body.remove(child)
    for child in list(parse_xml(source)):
        body.append(child)
    return result


def scan(source, available):
    root = parse_xml(source)
    fields = {"doc": [], "row": [], "person": []}
    inside = single = False
    for node in root:
        if node.tag == qn("w:sectPr"):
            continue
        value = text(node).strip()
        if node.tag == qn("w:p") and (cond := START.fullmatch(value)):
            require(not inside, "Вложенные условия не поддерживаются")
            inside = True
            if cond[1] not in fields["doc"]:
                fields["doc"].append(cond[1])
            continue
        if node.tag == qn("w:p") and END.fullmatch(value):
            require(inside, "Лишний endif")
            inside = False
            continue
        for unit in ([node] if node.tag == qn("w:p") else node.findall(qn("w:tr"))):
            kinds = set()
            for para in unit.iter(qn("w:p")):
                line = text(para)
                require(not re.search(r"{{|}}|{%|%}", TOKEN.sub("", line)), "Проверьте метку в абзаце «" + line[:90] + "»")
                for match in TOKEN.finditer(line):
                    scope, key = match.groups()
                    kinds.add(scope)
                    if scope == "loop":
                        require(key == "index", "Доступен только loop.index")
                        continue
                    if scope == "person":
                        require(key in available or key == "signature", "Неизвестное личное поле " + key)
                    if key not in fields[scope]:
                        fields[scope].append(key)
            repeat = kinds & {"person", "row"}
            require(len(repeat) <= 1, "Разделите строки участников и предметов")
            require("loop" not in kinds or repeat, "Для нумерации нужна повторяемая строка")
            require("row" not in kinds or unit.tag == qn("w:tr"), "row применяется в строках таблицы")
            if inside:
                require("person" not in kinds, "Личные поля должны быть видны при любом заполнении")
            if "person" in kinds and unit.tag == qn("w:p"):
                single = True
    require(not inside, "Добавьте {% endif %} отдельным абзацем")
    require(0 < sum(map(len, fields.values())) <= 64, "Нужно от 1 до 64 разных полей")
    require(not any(k in {"constructor","prototype","then"} for kind in fields.values() for k in kind), "Зарезервированный код поля")
    return {**fields, "single": single}


def image_slot(doc, run, index, slots):
    # Distinct placeholders force python-docx to assign different image parts.
    output = BytesIO()
    Image.new("RGB", (300, 100), (255, 255, 254-index)).save(output, "PNG")
    shape = run.add_picture(output, width=Mm(24), height=Mm(8))
    ref = shape._inline.graphic.graphicData.pic.blipFill.blip.embed
    path = str(doc.part.related_parts[ref].partname).lstrip("/")
    slots[path] = index


def render(source, data, *, participant=None, export=False):
    doc = document(source)
    body = doc._element.body
    slots, markers, preview = {}, {}, []
    serial = uid()
    hidden = False
    people = data["people"]
    names = {p: i for i, p in enumerate(people)}
    entries = [participant] if participant else people
    count = 0
    expanded = 0

    def paragraph(node, values, person, number):
        nonlocal count
        line = text(node)
        if not TOKEN.search(line):
            return line
        para = Paragraph(node, doc)
        require("".join(r.text for r in para.runs) == line, "Поместите поля в обычный абзац без табуляторов и разрывов")
        # Retain run styling on each side even when Word splits a token across runs.
        runs = para.runs
        spans = []
        pos = 0
        for run in runs:
            spans.append((pos, pos + len(run.text), run))
            pos += len(run.text)
        display = line
        for match in reversed(list(TOKEN.finditer(line))):
            scope, key = match.groups()
            if scope == "loop":
                value = str(number)
            elif scope == "person":
                value = f"⟦{key}⟧"
            else:
                value = (data["values"] if scope == "doc" else values).get(key, "")
            display = display[:match.start()] + value + display[match.end():]
            image = False
            if export and scope == "person":
                image = key == "signature"
                if not image:
                    value = f"__TG_{serial}_{names[person]}_{key}__"
                    markers[value] = [names[person], key]
            for start, end, run in reversed(spans):
                if end <= match.start() or start >= match.end():
                    continue
                before = run.text[:max(0, match.start()-start)]
                after = run.text[max(0, match.end()-start):]
                if start <= match.start():
                    if image:
                        require(line.strip() == match[0] and len(list(TOKEN.finditer(line))) == 1,
                                "Подпись должна занимать отдельный абзац или ячейку")
                        run.text = ""
                        image_slot(doc, run, names[person], slots)
                    else:
                        run.text = before + value + after
                else:
                    run.text = after
        count += len(display)
        require(count < 300_000, "Итоговый текст слишком велик")
        return display

    for node in list(body):
        if node.tag not in BLOCK:
            continue
        value = text(node).strip()
        if node.tag == qn("w:p"):
            condition = START.fullmatch(value)
            if condition or END.fullmatch(value):
                hidden = bool(condition and not data["values"].get(condition[1]))
                body.remove(node)
                continue
        if hidden:
            body.remove(node)
            continue
        if node.tag == qn("w:p"):
            person = entries[0] if entries else None
            preview.append([paragraph(node, {}, person, 1)])
            continue
        for row in list(node.findall(qn("w:tr"))):
            kinds = {m[1] for m in TOKEN.finditer(text(row))}
            group = entries if "person" in kinds else data["rows"] if "row" in kinds else [None]
            expanded += len(group) * len(etree.tostring(row))
            require(expanded < 8_000_000, "Слишком большая таблица")
            for index, item in enumerate(group):
                person = item if isinstance(item, str) else None
                number = names[person]+1 if person else index+1
                current = deepcopy(row)
                row.addprevious(current)
                preview.append([" ".join(paragraph(p, item or {}, person, number)
                                         for p in cell.iter(qn("w:p"))).strip()
                                for cell in current.findall(qn("w:tc"))])
            node.remove(row)
    if not export:
        return preview
    output = BytesIO()
    doc.save(output)
    if export == "paper":
        return output.getvalue()
    with ZipFile(output) as z:
        return {"parts": {k: encoded(z.read(k)) for k in z.namelist()}, "markers": markers, "images": slots}


def from_text(title, content):
    """Convert an editable outline to the same restricted template as a Word upload."""
    doc = Document()
    doc.add_heading(title, 1)
    table = None
    lines = content.splitlines()
    require(len(lines) <= 100, "Разделите шаблон на части до ста строк")
    for line in lines:
        if "|" not in line:
            table = None
            doc.add_paragraph(line.strip())
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        require(2 <= len(cells) <= 10, "Допустимо от двух до десяти столбцов")
        heading = table is None
        if heading:
            table = doc.add_table(rows=0,cols=len(cells))
            table.style = "Table Grid"
        require(len(cells) == len(table.columns), "В каждой строке таблицы должно быть одинаковое число столбцов")
        for value, cell in zip(cells, table.add_row().cells):
            run = cell.paragraphs[0].add_run(value)
            run.bold = heading
    output = BytesIO()
    doc.save(output)
    return load_template(output.getvalue())
