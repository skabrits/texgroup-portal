"""Built-in Word layout shared by the paper list and the portal signature request."""
from functools import lru_cache
from io import BytesIO

from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor

from . import word_forms


@lru_cache(maxsize=2)
def layout(digital):
    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Mm(210), Mm(297)
    section.left_margin, section.right_margin = Mm(22), Mm(18)
    section.top_margin = section.bottom_margin = Mm(19)

    def line(paragraph, text, *, size=11, bold=False, align=WD_ALIGN_PARAGRAPH.LEFT, gap=5):
        paragraph.alignment = align
        style = paragraph.paragraph_format
        style.space_before = Pt(3)
        style.space_after = Pt(gap)
        style.line_spacing = 1.12
        run = paragraph.add_run(text)
        run.font.name = "Arial"
        run.font.size = Pt(size)
        run.bold = bold
        run.font.color.rgb = RGBColor.from_string("162C36")

    line(doc.add_paragraph(), "{{ doc.recipient }}", align=WD_ALIGN_PARAGRAPH.RIGHT, gap=16)
    line(doc.add_paragraph(), "Выдача ключей от помещений", size=17, bold=True)
    line(doc.add_paragraph(), "Техническая группа физического факультета   ·   {{ doc.date }}", gap=11)
    line(doc.add_paragraph(), "Прошу выдавать ключи перечисленным лицам в указанные сроки "
         "с учётом условий допуска.", gap=10)
    table = doc.add_table(rows=2, cols=4)
    table.style = "Table Grid"
    table.autofit = False
    widths = [10, 46, 54, 60]
    for column, width in zip(table.columns, widths):
        column.width = Mm(width)
    headings = ["№", "ФИО", "Здание и помещение", "Срок и условия"]
    values = ["{{ loop.index }}", "{{ row.name }}", "{{ row.room }}", "{{ row.term }}"]
    for index, (row, texts) in enumerate(zip(table.rows, (headings, values))):
        props = row._tr.get_or_add_trPr()
        props.append(OxmlElement("w:cantSplit"))
        if index == 0:
            props.append(OxmlElement("w:tblHeader"))
        for col, (cell, text) in enumerate(zip(row.cells, texts)):
            cell.width = Mm(widths[col])
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            if index == 0:
                fill = OxmlElement("w:shd")
                fill.set(qn("w:fill"), "E1EBEB")
                cell._tc.get_or_add_tcPr().append(fill)
            line(cell.paragraphs[0], text, size=10, bold=index == 0,
                 align=WD_ALIGN_PARAGRAPH.LEFT if col else WD_ALIGN_PARAGRAPH.CENTER)
    summary = doc.add_paragraph()
    line(summary, "Всего человек — {{ doc.count }}.   Помещений — {{ doc.rooms }}.", size=10, gap=15)
    summary.paragraph_format.keep_with_next = True
    if digital:
        responsible = doc.add_paragraph()
        line(responsible, "Ответственный   ·   {{ person.fio }}")
        responsible.paragraph_format.keep_with_next = True
        line(doc.add_paragraph(), "{{ person.signature }}")
    else:
        block = doc.add_table(rows=1, cols=3)
        block.autofit = False
        block.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        for col, width in zip(block.columns, (43, 54, 73)):
            col.width = Mm(width)
        for cell, width, label, caption in zip(block.rows[0].cells, (43, 54, 73),
                ("Ответственный", "__________________", "_______________________"),
                ("", "подпись", "расшифровка подписи")):
            cell.width = Mm(width)
            line(cell.paragraphs[0], label, align=WD_ALIGN_PARAGRAPH.CENTER, gap=1)
            if caption:
                line(cell.add_paragraph(), caption, size=9, align=WD_ALIGN_PARAGRAPH.CENTER, gap=12)
    line(doc.add_paragraph(), "Дата подписания   «_____» ________________________ 20____ г.", size=10)
    stream = BytesIO()
    doc.save(stream)
    return word_forms.load_template(stream.getvalue(), builtin=True)
