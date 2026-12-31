"""Import an editable subset of OOXML. Only our own relationships reach the output."""
from base64 import b64decode, b64encode
from io import BytesIO
import json
import posixpath
import re
from zipfile import ZipFile

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from lxml import etree
from PIL import Image, ImageOps

from .db import Problem, pack, require

WORD = qn("w:body").split("}")[0] + "}"
REL = qn("r:id").split("}")[0] + "}"
DRAW = qn("a:blip").split("}")[0] + "}"
STORIES = {"headerReference": "hdr", "footerReference": "ftr"}
# Generated placeholders belong only to the sanitized, stored representation.
PHOTO = "{urn:texgroup:forms}picture"
REMOVE = set("""proofErr lastRenderedPageBreak commentRangeStart commentRangeEnd commentReference
             bookmarkStart bookmarkEnd permStart permEnd printerSettings rsids""".split())
REVISIONS = set("""del ins delText moveFrom moveTo moveFromRangeStart moveToRangeStart
                 rPrChange pPrChange sectPrChange tblPrChange tcPrChange trPrChange""".split())
BLOCKED = set("""altChunk subDoc control object pict txbxContent dataBinding customXml
               footnoteReference endnoteReference framePr mailMerge fldData delInstrText""".split())
PAGE_FIELD = re.compile(r"(?:PAGE|NUMPAGES|SECTIONPAGES)(?:\s+\\\*\s+(?:Arabic|Roman|Alphabetic|MERGEFORMAT|CHARFORMAT))*", re.I)
NS = {"w":WORD[1:-1], "a":DRAW[1:-1], "wp":qn("wp:inline")[1:].split("}")[0]}
WORD_2013 = "http://schemas.microsoft.com/office/word/2012/wordml"
COMPAT_URI = "http://schemas.microsoft.com/office/word"
COMPAT_FLAGS = ("noColumnBalance", "doNotExpandShiftReturn", "doNotUseHTMLParagraphAutoSpacing",
                "useWord97LineBreakRules", "doNotSnapToGridInCell", "useFELayout")
COMPAT_OPTIONS = {"overrideTableStyleFontSizeAndJustification", "enableOpenTypeFeatures",
                  "doNotFlipMirrorIndents", "differentiateMultirowTableHeaders",
                  "useWord2013TrackBottomHyphenation"}


def xml(blob):
    node = etree.fromstring(blob, etree.XMLParser(resolve_entities=False, no_network=True,
                                                load_dtd=False, remove_comments=True, remove_pis=True))
    require(not node.getroottree().docinfo.doctype, "DTD в шаблоне запрещён")
    return node


def string(node):
    return etree.tostring(node, encoding="unicode")


def unwrap(node, contents):
    pos = node.getparent().index(node)
    parent = node.getparent()
    parent.remove(node)
    parent[pos:pos] = list(contents)


def check_fields(root):
    """Field switches can be split over several runs. Only allow page counters."""
    error = "Поддерживаются поля Word PAGE, NUMPAGES и SECTIONPAGES. Остальные замените обычным текстом или метками {{ doc.date }}."
    for p in root.iter(qn("w:p")):
        code = None
        result = False
        for e in p.iter(qn("w:fldChar"), qn("w:instrText"), qn("w:fldSimple")):
            if e.tag == qn("w:fldSimple"):
                require(code is None and PAGE_FIELD.fullmatch(e.get(qn("w:instr"), "").strip()), error)
            elif e.tag == qn("w:instrText"):
                require(code is not None and not result, error)
                code.append(e.text or "")
            else:
                kind = e.get(qn("w:fldCharType"))
                if kind == "begin":
                    require(code is None, error)
                    code, result = [], False
                else:
                    require(code is not None and PAGE_FIELD.fullmatch("".join(code).strip()), error)
                    if kind == "end":
                        code = None
                    else:
                        require(kind == "separate" and not result, error)
                        result = True
        require(code is None, error)


def relationships(z, path):
    relfile = posixpath.join(posixpath.dirname(path), "_rels", posixpath.basename(path) + ".rels")
    if relfile not in z.namelist():
        return {}
    links = {}
    for item in xml(z.read(relfile)):
        if item.get("TargetMode", "Internal") != "Internal":
            continue
        target = posixpath.normpath(posixpath.join(posixpath.dirname(path), item.get("Target", ""))).lstrip("/")
        kind = item.get("Type", "").rsplit("/", 1)[-1]
        if target.startswith("word/") and target in z.namelist():
            links[item.get("Id")] = kind, target
    return links


def picture(drawing, links, z, photos):
    """Keep inline logos, discard input drawing instructions and image metadata."""
    inline = drawing.find(qn("wp:inline"))
    require(inline is not None, "Для рисунка выберите обтекание «В тексте» и сохраните DOCX.")
    size = inline.find(qn("wp:extent"))
    blips = inline.findall(".//" + qn("a:blip"))
    require(size is not None and len(blips) == 1, "Вставьте рисунок как PNG или JPEG в тексте.")
    kind, target = links.get(blips[0].get(qn("r:embed")), ("", ""))
    require(kind == "image" and target.startswith("word/media/"), "Вставьте изображение из файла вместо ссылки.")
    width, height = int(size.get("cx", "0")), int(size.get("cy", "0"))
    require(0 < width <= 20_000_000 and 0 < height <= 20_000_000, "Проверьте размеры рисунка.")
    if target not in photos:
        require(len(photos) < 16, "В шаблоне допустимо до 16 рисунков.")
        with Image.open(BytesIO(z.read(target)), formats=("PNG", "JPEG")) as im:
            require(im.width * im.height <= 8_000_000, "Сократите разрешение рисунка до 8 Мп.")
            pixels = ImageOps.exif_transpose(im).convert("RGBA")
            pixels.thumbnail((2000, 2000))
            pixels.info.clear()
            data = BytesIO()
            pixels.save(data, "PNG")
            photos[target] = b64encode(data.getvalue()).decode()
        require(sum(map(len, photos.values())) <= 6_000_000, "Уменьшите размер изображений бланка.")
    drawing.getparent().replace(drawing, etree.Element(PHOTO, name=target, cx=str(width), cy=str(height)))


def clean(root, *, path=None, z=None, photos=None):
    formatting = path is None
    links = relationships(z, path) if path else {}
    for node in list(root.iter()):
        tag = etree.QName(node).localname
        require(node.tag != PHOTO, "Посторонняя разметка в DOCX.")
        if node.tag.startswith(WORD):
            if tag in REMOVE:
                node.getparent().remove(node)
            elif tag == "hyperlink":
                unwrap(node, node)
            elif tag == "sdt":
                content = node.find(qn("w:sdtContent"))
                require(content is not None and node.find(".//" + qn("w:dataBinding")) is None,
                        "Замените связанные элементы управления обычным текстом.")
                unwrap(node, content)
            elif tag == "drawing" and not formatting:
                picture(node, links, z, photos)
            elif tag in ("vanish", "webHidden", "specVanish"):
                require(formatting or node.get(qn("w:val")) in ("0", "false", "off"), "Снимите атрибут «Скрытый» с текста.")
                node.getparent().remove(node)
        elif (node.getparent() is not None and node.getparent().tag in
              (qn("w:rPr"), qn("w:pPr"), qn("w:sectPr"), qn("w:tblPr"), qn("w:tcPr"))):
            # Optional editor-specific effects. Never copy unknown active parts.
            node.getparent().remove(node)
    check_fields(root)
    for node in root.iter():
        if node.tag == PHOTO:
            continue
        name = etree.QName(node)
        tag = name.localname
        require(tag not in REVISIONS, "Завершите рецензирование в редакторе. Примите или отклоните исправления.")
        require(node.tag.startswith(WORD) and tag not in BLOCKED and tag != "drawing",
                f"Элемент «{tag}» в DOCX не поддерживается. Замените его текстом или рисунком в строке.")
        if tag in ("instrText", "fldChar", "fldSimple"):
            require(not formatting and node.xpath("ancestor::w:p", namespaces=NS) and
                    not node.xpath("ancestor::w:fldSimple", namespaces=NS), "Проверьте поля Word в абзаце.")
        if tag == "tcW" and node.get(qn("w:type")) == "dxa":
            require(re.fullmatch("[0-9]{1,8}", node.get(qn("w:w"), "")), "Проверьте ширину ячейки таблицы.")
        if tag == "textDirection":
            require(node.get(qn("w:val")) in ("lrTb", "tbRl", "btLr", "lrTbV", "tbRlV", "tbLrV"),
                    "Выберите стандартное направление текста в свойствах страницы или ячейки.")
        if tag in STORIES:
            require(path == "word/document.xml" and node.getparent().tag == qn("w:sectPr"),
                    "Проверьте расположение колонтитула.")
        for key in node.attrib:
            require(not key.startswith(REL) or (tag in STORIES and key == qn("r:id")),
                    f"Внешняя связь в «{tag}». Удалите привязку к файлу и сохраните DOCX.")
    if not formatting:
        require(not root.findall(".//w:tbl//w:tbl", NS), "Вложенные таблицы не поддерживаются")
        require(all(x.tag in {qn("w:p"), qn("w:tbl"), qn("w:sectPr")} for x in root),
                "В основном тексте и колонтитулах поддерживаются абзацы и таблицы.")
        require(not any("⟦" in (t.text or "") or "⟧" in (t.text or "") for t in root.iter(qn("w:t"))),
                "Знаки ⟦ ⟧ зарезервированы для просмотра полей")
    return links


def layout_settings(settings):
    """Keep scalar typesetting options only. Settings can also link to external templates."""
    layout = {}
    tab = settings.find("w:defaultTabStop", NS)
    if tab is not None:
        value = tab.get(qn("w:val"), "")
        if re.fullmatch("[0-9]{1,5}", value) and 0 < int(value) <= 31680:
            layout["defaultTabStop"] = value
    spacing = settings.find("w:characterSpacingControl", NS)
    if spacing is not None:
        value = spacing.get(qn("w:val"))
        if value in ("doNotCompress", "compressPunctuation", "compressPunctuationAndJapaneseKana"):
            layout["characterSpacingControl"] = value
    compat = settings.find("w:compat", NS)
    if compat is None:
        return layout
    options = {}
    for flag in COMPAT_FLAGS:
        node = compat.find(qn("w:" + flag))
        if node is not None and node.get(qn("w:val"), "1") in ("1", "true", "on"):
            options[flag] = True
    for option in compat.iterfind("w:compatSetting", NS):
        if option.get(qn("w:uri")) != COMPAT_URI:
            continue
        name, value = option.get(qn("w:name")), option.get(qn("w:val"))
        if name == "compatibilityMode" and value in ("11", "12", "14", "15"):
            options[name] = value
        elif name in COMPAT_OPTIONS and value in ("0", "1"):
            options[name] = value
    layout["compat"] = options
    return layout


def restore_layout(doc, layout):
    settings = doc.settings.element
    compat = settings.find(qn("w:compat"))
    if layout is None:
        # Older imports discarded settings. A Word 2013+ namespace is a hint
        # for those records only. Never override a freshly imported mode.
        if WORD_2013 in doc._element.body.nsmap.values():
            mode = compat.find("w:compatSetting[@w:name='compatibilityMode']", NS)
            mode.set(qn("w:val"), "15")
        return
    for key in ("defaultTabStop", "characterSpacingControl"):
        if key in layout:
            settings.find(qn("w:" + key)).set(qn("w:val"), layout[key])
    if "compat" in layout:
        # Replace python-docx's mode 14 and its implicit useFELayout together.
        compat.clear()
        for name, value in layout["compat"].items():
            if name in COMPAT_FLAGS:
                etree.SubElement(compat, qn("w:" + name))
            else:
                etree.SubElement(compat, qn("w:compatSetting"), {
                    qn("w:name"): name, qn("w:uri"): COMPAT_URI, qn("w:val"): value,
                })


def read_package(z, *, builtin):
    entries = z.infolist()
    require(len(entries) <= 180 and sum(p.file_size for p in entries) <= 10_000_000,
            "Превышен лимит распакованного DOCX")
    require(len(set(z.namelist())) == len(entries), "В DOCX повторяются имена частей.")
    require(z.getinfo("word/document.xml").file_size <= 600_000, "Слишком большой текст шаблона")
    require(not any(p.lower().endswith((".exe", ".bin")) and not p.startswith("word/printerSettings/")
                    or "/embeddings/" in p.lower() or "/activex/" in p.lower() for p in z.namelist()),
            "Удалите макросы и встроенные объекты.")
    body = xml(z.read("word/document.xml")).find(qn("w:body"))
    require(body is not None and len(body) <= 600, "Проверьте структуру документа")
    photos, stories = {}, {}
    links = clean(body, path="word/document.xml", z=z, photos=photos)
    if builtin:
        # Key-list stamps include the exact XML produced by older releases.
        return string(body)
    for ref in list(body.iter(qn("w:headerReference"), qn("w:footerReference"))):
        key = ref.get(qn("r:id"))
        if not key:
            ref.getparent().remove(ref)
            continue
        kind, target = links.get(key, ("", ""))
        require(kind + "Reference" == etree.QName(ref).localname, "Недоступен колонтитул. Вставьте его из этого документа.")
        if key not in stories:
            require(len(stories) < 60 and sum(map(len, stories.values())) + z.getinfo(target).file_size <= 2_000_000,
                    "Сократите количество или объём колонтитулов.")
            story = xml(z.read(target))
            require(story.tag == qn("w:" + STORIES[kind + "Reference"]), "Проверьте тип колонтитула.")
            clean(story, path=target, z=z, photos=photos)
            stories[key] = string(story)
    parts = {"body": string(body), "stories": stories, "images": photos}
    for part in ("styles", "numbering"):
        path = f"word/{part}.xml"
        if path in z.namelist():
            node = xml(z.read(path))
            require(node.tag == qn("w:" + part), "Некорректная часть DOCX · " + part)
            clean(node)
            parts[part] = string(node)
    parts["layout"] = {}
    if "word/settings.xml" in z.namelist():
        settings = xml(z.read("word/settings.xml"))
        parts["layout"] = layout_settings(settings)
        setting = settings.find(qn("w:evenAndOddHeaders"))
        parts["even"] = setting is not None and setting.get(qn("w:val")) not in ("0", "false", "off")
    if "word/theme/theme1.xml" in z.namelist():
        theme = xml(z.read("word/theme/theme1.xml")).find(qn("a:themeElements"))
        if theme is not None:
            for key in ("fontScheme", "clrScheme"):
                node = theme.find(qn("a:" + key))
                if node is not None and all(el.tag.startswith(DRAW) and not any(k.startswith(REL) for k in el.attrib)
                                            for el in node.iter()):
                    parts[key] = string(node)
    return pack(parts)


def unpack(source):
    # Existing templates and signed drafts store just the Word body.
    if source.startswith("{"):
        return json.loads(source)
    return {"body":source, "stories":{}, "images":{}}


def restore_images(part, photos):
    for node in list(part.element.iter(PHOTO)):
        drawing = etree.Element(qn("w:drawing"))
        drawing.append(part.new_pic_inline(BytesIO(b64decode(photos[node.get("name")])),
                                           int(node.get("cx")), int(node.get("cy"))))
        node.getparent().replace(node, drawing)


def document(source):
    parts = unpack(source)
    result = Document()
    result._element.replace(result._element.body, parse_xml(parts["body"].encode()))
    for name in ("styles", "numbering"):
        if name in parts:
            target = result.styles.element if name == "styles" else result.part.numbering_part.element
            target[:] = list(parse_xml(parts[name].encode()))
    if "fontScheme" in parts or "clrScheme" in parts:
        theme = result.part.part_related_by(RT.THEME)
        root = xml(theme.blob)
        elements = root.find(qn("a:themeElements"))
        for name in ("fontScheme", "clrScheme"):
            if name in parts:
                elements.replace(elements.find(qn("a:" + name)), xml(parts[name].encode()))
        theme._blob = etree.tostring(root, encoding="utf-8", xml_declaration=True)
    result.settings.odd_and_even_pages_header_footer = parts.get("even", False)
    restore_layout(result, parts.get("layout"))
    refs = {}
    for ref in result._element.body.iter(qn("w:headerReference"), qn("w:footerReference")):
        key = ref.get(qn("r:id"))
        if key not in refs:
            create = result.part.add_header_part if ref.tag == qn("w:headerReference") else result.part.add_footer_part
            part, refs[key] = create()
            part.element[:] = list(parse_xml(parts["stories"][key].encode()))
            restore_images(part, parts["images"])
        ref.set(qn("r:id"), refs[key])
    restore_images(result.part, parts["images"])
    return result


def load_template(raw, *, builtin=False):
    try:
        with ZipFile(BytesIO(raw)) as z:
            source = read_package(z, builtin=builtin)
        document(source)
        return source
    except Problem:
        raise
    except Exception:
        raise Problem(422, "Не удалось прочитать DOCX. Сохраните документ в формате Word (.docx).") from None
