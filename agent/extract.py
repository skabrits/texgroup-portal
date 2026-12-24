"""One disposable reader process. stdin contains bytes only, never a filename."""
import ast
import base64
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import operator
import csv
from collections import Counter
from itertools import islice
import re
import io
import json
import resource
import subprocess
import sys
import tempfile
import zipfile

from lxml import etree
from PIL import Image, ImageOps

MAX_BYTES = 8 * 1024**2
MAX_TEXT = 350_000
PDF_LIMIT = 4 * MAX_TEXT + 4096


def docx(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as doc:
        if len(doc.infolist()) > 1500:
            raise ValueError
        info = doc.getinfo("word/document.xml")
        if info.file_size > 5 * 1024**2 or info.flag_bits & 1:
            raise ValueError
        xml = doc.read(info)
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    root = etree.fromstring(xml, parser)
    if root.getroottree().docinfo.doctype:
        raise ValueError
    return "\n".join("".join(t.text or "" for t in p.iter("{*}t")) for p in root.iter("{*}p"))


def pdf(raw):
    if not raw.startswith(b"%PDF-"):
        raise ValueError
    # Bound decompressed output in the container's private tmpfs.
    with tempfile.TemporaryFile() as out:
        try:
            result = subprocess.run(["pdftotext", "-enc", "UTF-8", "-", "-"], input=raw,
                                    stdout=out, stderr=subprocess.DEVNULL, timeout=8)
        except subprocess.TimeoutExpired:
            raise ValueError from None
        if result.returncode or out.tell() >= PDF_LIMIT:
            raise ValueError
        out.seek(0)
        return out.read().decode("utf-8")


def picture(raw, ext):
    expected = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}[ext]
    with Image.open(io.BytesIO(raw), formats=[expected]) as img:
        if img.width * img.height > 25_000_000 or getattr(img, "is_animated", False):
            raise ValueError
        img.thumbnail((960, 960))
        small = ImageOps.exif_transpose(img).convert("RGB")
        small.info.clear()
        output = io.BytesIO()
        small.save(output, format="JPEG", quality=88)
    return base64.b64encode(output.getvalue()).decode("ascii")


def rectangle(rows):
    # Preserve the original column addresses, including empty margins.
    clean = []
    width = size = 0
    for raw in rows:
        row = [x.strip() for x in raw]
        while row and not row[-1]:
            row.pop()
        size += sum(len(x) for x in row)
        width = max(width, len(row))
        if len(clean) >= 5000 or width > 52 or size > MAX_TEXT:
            raise ValueError
        clean.append(row)
    while clean and not clean[-1]:
        clean.pop()
    if not clean or width * len(clean) > 80000:
        raise ValueError
    return [row + [""] * (width - len(row)) for row in clean]


def delimited(raw, ext):
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1251")
    if "\x00" in text or len(text) > MAX_TEXT:
        raise ValueError
    def rows(sep):
        return csv.reader(io.StringIO(text, newline=""), delimiter=sep, strict=True, skipinitialspace=True)

    scores = {}
    for sep in (("\t",) if ext == ".tsv" else (",", ";", "\t", "|")):
        try:
            widths = [len(row) for row in islice(rows(sep), 50) if row]
        except csv.Error:
            continue
        multi = [w for w in widths if w > 1]
        if multi:
            width, frequency = Counter(multi).most_common(1)[0]
            scores[sep] = (frequency, len(multi), width)
    sep = max(scores, key=scores.get) if scores else ","
    reader = rows(sep)
    # A tab pasted before *every* body row is a common export artefact. Only
    # remove it when the header starts with data and the whole body is shifted.
    records = list(islice(reader, 5001))
    if records and records[0] and records[0][0].strip():
        n = len(records[0])
        if all(not row or (not row[0].strip() and len(row) > n) for row in records[1:]):
            records[1:] = [row[1:] for row in records[1:]]
    return [{"name": "1", "rows": rectangle(records)}]


def workbook(raw):
    # Read visible worksheet cell values only. Never open targets, run macros or recalculate formulas.
    with zipfile.ZipFile(io.BytesIO(raw)) as doc:
        members = doc.infolist()
        if len(members) > 1024 or sum(i.file_size for i in members) > 24 * 1024**2:
            raise ValueError

        def xml(name):
            parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
            root = etree.fromstring(doc.read(name), parser)
            if root.getroottree().docinfo.doctype:
                raise ValueError
            return root

        def rich(cell):
            return "".join(t.text or "" for t in cell.iter("{*}t"))

        strings = []
        if "xl/sharedStrings.xml" in doc.namelist():
            strings = [rich(i) for i in xml("xl/sharedStrings.xml").iter("{*}si")]
        formats = []
        if "xl/styles.xml" in doc.namelist():
            styles = xml("xl/styles.xml")
            codes = {x.get("numFmtId"): x.get("formatCode","") for x in styles.iter("{*}numFmt")}
            formats = [codes.get(x.get("numFmtId"), "") for x in styles.findall("{*}cellXfs/{*}xf")]

        def value(cell):
            kind = cell.get("t", "n")
            if kind == "inlineStr":
                return rich(cell)
            data = cell.findtext("{*}v") or ""
            if kind == "e" or (cell.find("{*}f") is not None and not data):
                raise ValueError
            if kind == "s":
                if not data.isdecimal():
                    raise ValueError
                return strings[int(data)]
            if kind == "n" and data.isdigit() and formats:
                fmt = formats[int(cell.get("s", "0"))]
                if re.fullmatch("0{2,64}", fmt):
                    data = data.zfill(len(fmt))
            return data

        def cells(sheet):
            previous = 0
            for tr in sheet.findall("{*}sheetData/{*}row"):
                number = int(tr.get("r", previous+1))
                if number <= previous or number > 5000:
                    raise ValueError
                for _ in range(previous + 1, number):
                    yield []
                previous = number
                row = []
                for cell in tr.findall("{*}c"):
                    ref = re.fullmatch(r"([A-Z]{1,2})\d+", cell.get("r", ""))
                    if not ref:
                        raise ValueError
                    pos = 0
                    for ch in ref[1]:
                        pos = pos * 26 + ord(ch) - 64
                    if pos <= len(row) or pos > 52:
                        raise ValueError
                    row.extend([""] * (pos - len(row) - 1))
                    row.append(value(cell))
                yield row

        links = {x.get("Id"): x.get("Target", "") for x in xml("xl/_rels/workbook.xml.rels")
                 if x.get("TargetMode") != "External"}
        result = []
        total = 0
        for sheet in xml("xl/workbook.xml").iter("{*}sheet"):
            if sheet.get("state", "visible") != "visible":
                continue
            rid = sheet.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
            path = links[rid].removeprefix("/xl/")
            if not re.fullmatch(r"worksheets/[A-Za-z0-9_-]+\.xml", path):
                raise ValueError
            data = list(cells(xml("xl/" + path)))
            if not any(any(row) for row in data):
                continue
            grid = rectangle(data)
            total += sum(len(x)+1 for row in grid for x in row)
            if len(result) >= 12 or total > MAX_TEXT:
                raise ValueError
            result.append({"name":sheet.get("name", "")[:80], "rows":grid})
        if not result:
            raise ValueError
        return result


def calculate(raw):
    """Interpret a tiny arithmetic language. Only referenced numeric series reach this process."""
    job = json.loads(raw)
    expression = job["expression"].strip()
    if not re.fullmatch(r"[A-Z0-9.+*/() -]{1,120}", expression):
        raise ValueError
    tree = ast.parse(expression, mode="eval").body
    if sum(1 for _ in ast.walk(tree)) > 48:
        raise ValueError
    series = job["series"]
    size = job["size"]
    if not 0 < size <= 5000 or not series or any(len(col) != size for col in series.values()):
        raise ValueError
    ops = {ast.Add:operator.add, ast.Sub:operator.sub, ast.Mult:operator.mul, ast.Div:operator.truediv}

    def decimal(value):
        if not re.fullmatch(r"[-+]?[0-9]{1,14}(?:[.,][0-9]{1,8})?", value):
            raise ValueError
        return Decimal(value.replace(",", "."))

    def read(node, i):
        if isinstance(node, ast.Constant):
            return decimal(ast.get_source_segment(expression, node))
        if isinstance(node, ast.Name) and node.id in series:
            return decimal(series[node.id][i])
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -read(node.operand, i)
        if isinstance(node, ast.BinOp) and type(node.op) in ops:
            return ops[type(node.op)](read(node.left, i), read(node.right, i))
        raise ValueError

    if not 0 <= job["digits"] <= 8:
        raise ValueError
    unit = Decimal(1).scaleb(-job["digits"])
    result = []
    for i in range(size):
        try:
            value = read(tree, i).quantize(unit, rounding=ROUND_HALF_UP)
            if not value.is_finite() or abs(value) >= 10**14:
                raise ValueError
            result.append(format(value, "f"))
        except (InvalidOperation, ZeroDivisionError, ValueError):
            return {"error":"value", "index":i}
    return {"values":result}


def extract(ext, raw):
    if not 0 < len(raw) <= MAX_BYTES:
        raise ValueError
    if ext == "calc":
        return calculate(raw)
    if ext.startswith("table:"):
        extension = ext.split(":")[1]
        return {"sheets": workbook(raw) if extension == ".xlsx" else delimited(raw, extension)}
    if ext in {".txt", ".md", ".csv"}:
        text = raw.decode("utf-8-sig")
    elif ext == ".docx":
        text = docx(raw)
    elif ext == ".pdf":
        text = pdf(raw)
    else:
        return {"image": picture(raw, ext)}
    text = text.strip()
    if not text or "\x00" in text or len(text) > MAX_TEXT:
        raise ValueError
    return {"text": text}


if __name__ == "__main__":
    resource.setrlimit(resource.RLIMIT_FSIZE, (PDF_LIMIT, PDF_LIMIT))
    resource.setrlimit(resource.RLIMIT_AS, (448 * 1024**2,) * 2)
    resource.setrlimit(resource.RLIMIT_CPU, (9, 10))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        result = extract(sys.argv[1], sys.stdin.buffer.read(MAX_BYTES + 1))
    except Exception:
        sys.exit(2)
    print(json.dumps(result, ensure_ascii=False))
