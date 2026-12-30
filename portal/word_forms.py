"""Restricted Word template language. Imported OPC relationships are never copied."""
from base64 import b64encode
from copy import deepcopy
from io import BytesIO
import re
from secrets import token_bytes
from zipfile import ZipFile

from docx import Document
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.shared import Mm
from docx.text.paragraph import Paragraph
from docx.text.run import Run
from lxml import etree
from PIL import Image, ImageDraw

from .db import Problem, require, uid
from .word_import import document, load_template, unpack

NAME = r"[a-z][a-z0-9_]{0,39}"
TOKEN = re.compile(r"{{\s*(doc|row|person|loop)\.(" + NAME + r")\s*}}")
START = re.compile(r"{%\s*if\s+doc\.(" + NAME + r")\s*%}")
END = re.compile(r"{%\s*endif\s*%}")
BLOCK = {qn("w:p"), qn("w:tbl")}


def encoded(raw):
    return b64encode(raw).decode("ascii")


def fragments(node):
    # Tabs in a paragraph's formatting are tab stops, not text.
    for part in node.iter(qn("w:t"), qn("w:tab"), qn("w:br"), qn("w:cr")):
        if part.tag == qn("w:t"):
            yield part, part.text or ""
        elif part.getparent().tag == qn("w:r"):
            yield part, "\t" if part.tag == qn("w:tab") else "\n"


def text(node):
    return "".join(value for _, value in fragments(node))


def scan(source, available):
    parts = unpack(source)
    root = parse_xml(parts["body"])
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
    for story in parts["stories"].values():
        for paragraph in parse_xml(story).iter(qn("w:p")):
            line = text(paragraph)
            require(not re.search(r"{{|}}|{%|%}", TOKEN.sub("", line)), "Проверьте метку в колонтитуле.")
            for match in TOKEN.finditer(line):
                scope, key = match.groups()
                require(scope == "doc", "В колонтитулах доступны общие поля {{ doc.… }}. Поместите поля участников в основной текст.")
                if key not in fields["doc"]:
                    fields["doc"].append(key)
    require(0 < sum(map(len, fields.values())) <= 64, "Нужно от 1 до 64 разных полей")
    require(not any(k in {"constructor","prototype","then"} for kind in fields.values() for k in kind), "Зарезервированный код поля")
    return {**fields, "single": single}


def signature_width(run):
    cells = run._r.xpath("ancestor::w:tc")
    if not cells:
        return 24
    cell = cells[-1]
    try:
        width = cell.width
        if not width:
            # Writer may save tcW as auto or percent. Read the underlying grid.
            grid = cell.xpath("ancestor::w:tbl/w:tblGrid/w:gridCol")
            start = cell.grid_offset
            cols = grid[start:start + cell.grid_span]
            if cols and all(col.w is not None for col in cols):
                width = sum(col.w for col in cols)
    except (ValueError, TypeError, AttributeError):
        raise Problem(422, "Проверьте ширину столбца для подписи.") from None
    return min(24, max(3, width / Mm(1) - 4)) if width else 24


def image_slot(doc, run, index, slots, proof):
    # Word deduplicates identical image parts. Keep a distinct part per signer.
    output = BytesIO()
    image = Image.new("RGB", (300, 100), "white")
    # A static logo from the template must never share a private signature part.
    for x in range(6):
        image.putpixel((x, 0), tuple(token_bytes(3)))
    if proof:
        pen = ImageDraw.Draw(image)
        pen.rounded_rectangle((1, 1, 298, 98), radius=8, outline="#779890", width=3)
        pen.line((34, 72, 266, 72), fill="#779890", width=3)
        pen.polygon([(136, 55), (138, 42), (167, 13), (178, 24), (149, 53)], fill="#537a73")
    image.save(output, "PNG")
    width = signature_width(run)
    shape = run.add_picture(output, width=Mm(width), height=Mm(width / 3))
    ref = shape._inline.graphic.graphicData.pic.blipFill.blip.embed
    path = str(doc.part.related_parts[ref].partname).lstrip("/")
    slots[path] = index


def replace_text(node, value):
    # Keep the run, its font, any siblings (e.g. tabs, logos) and significant spaces.
    lines = re.split(r"([\t\n])", value)
    node.text = lines[0]
    node.set(qn("xml:space"), "preserve")
    for mark, content in zip(lines[1::2], lines[2::2]):
        control = OxmlElement("w:br" if mark == "\n" else "w:tab")
        node.addnext(control)
        node = OxmlElement("w:t")
        node.set(qn("xml:space"), "preserve")
        node.text = content
        control.addnext(node)


def repeated_fields(row, table_number):
    # Check the model row once, before expanding it to one row per person.
    columns = {}
    for number, cell in enumerate(row.findall(qn("w:tc")), 1):
        tokens = {m.groups() for p in cell.iter(qn("w:p")) for m in TOKEN.finditer(text(p))}
        for scope, key in sorted(tokens):
            if scope in ("person", "row"):
                columns.setdefault(scope+"."+key, []).append(number)
    return [{"table":table_number, "field":key, "columns":numbers}
            for key,numbers in columns.items() if len(numbers) > 1]


def render(source, data, *, participant=None, export=False, proof=None):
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
    table_number = 0
    repeated = []
    empty = set()

    def paragraph(node, values, person, number):
        nonlocal count
        line = text(node)
        if not TOKEN.search(line):
            return line
        spans = []
        pos = 0
        for part, value in fragments(node):
            spans.append((pos, pos + len(value), part))
            pos += len(value)
        display = line
        for match in reversed(list(TOKEN.finditer(line))):
            scope, key = match.groups()
            if scope == "loop":
                value = str(number)
            elif scope == "person":
                value = f"⟦{key}⟧"
                if proof is not None and key != "signature":
                    value = proof.get(person, {}).get(key, "")
            else:
                value = (data["values"] if scope == "doc" else values).get(key, "")
                if scope == "doc" and not value:
                    empty.add(key)
            display = display[:match.start()] + value + display[match.end():]
            image = False
            if export and scope == "person":
                image = key == "signature"
                if proof is None and not image:
                    value = f"__TG_{serial}_{names[person]}_{key}__"
                    markers[value] = [names[person], key]
            for start, end, part in reversed(spans):
                if end <= match.start() or start >= match.end():
                    continue
                require(part.tag == qn("w:t") and part.getparent().tag == qn("w:r"),
                        "Напишите метку в одну строку без переноса или табуляции внутри неё.")
                before = (part.text or "")[:max(0, match.start()-start)]
                after = (part.text or "")[max(0, match.end()-start):]
                if start > match.start():
                    replace_text(part, after)
                elif image:
                    require(line.strip() == match[0] and not node.xpath(".//w:drawing"),
                            "Подпись должна занимать отдельный абзац или ячейку")
                    replace_text(part, "")
                    run = Run(part.getparent(), Paragraph(node, doc))
                    image_slot(doc, run, names.get(person, 0), slots, proof is not None)
                else:
                    replace_text(part, before + value + after)
        count += len(display)
        require(count < 300_000, "Итоговый текст слишком велик")
        return display

    footers = []
    for rel in doc.part.rels.values():
        if rel.reltype in (RT.HEADER, RT.FOOTER):
            lines = preview if rel.reltype == RT.HEADER else footers
            for p in rel.target_part.element.iter(qn("w:p")):
                content = paragraph(p, {}, None, 1)
                if content.strip():
                    lines.append([content])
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
        table_number += 1
        for row in list(node.findall(qn("w:tr"))):
            if export == "preview":
                repeated.extend(repeated_fields(row, table_number))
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
        return preview + footers
    # A copied row can contain a template image as well as a signature.
    for i, shape in enumerate(body.iter(qn("wp:docPr")), 1):
        shape.set("id", str(i))
    output = BytesIO()
    doc.save(output)
    if export == "preview":
        return output.getvalue(), {"text":preview + footers, "repeated":repeated, "empty":sorted(empty)}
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
