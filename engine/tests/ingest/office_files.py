"""PowerPoint and Excel files built in the test (CGL-110), so no binary fixture is checked in."""

import datetime
import io
import zipfile
from pathlib import Path

import xlsxwriter
from openpyxl import Workbook
from openpyxl.worksheet.table import Table
from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.oxml import parse_xml
from pptx.oxml.ns import nsdecls, qn
from pptx.util import Inches, Pt

# An OLE compound file's first bytes: how Office saves a password-protected file
OLE_HEADER = bytes.fromhex("d0cf11e0a1b11ae1") + bytes(504)


def png() -> io.BytesIO:
    out = io.BytesIO()
    Image.new("RGB", (4, 4), (200, 30, 30)).save(out, format="PNG")
    out.seek(0)
    return out


def deck(path: Path) -> Path:
    """A title slide, then a slide with a title, formatted body text, a text box, a table with
    a merged cell, a picture, a chart, a slide number and speaker notes."""
    prs = Presentation()
    cover = prs.slides.add_slide(prs.slide_layouts[0])
    cover.shapes.title.text = "Rapport annuel"
    cover.placeholders[1].text = "Édition 2026"

    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Les résultats"
    body = slide.placeholders[1].text_frame
    body.text = "Le chiffre d'affaires augmente."
    p = body.add_paragraph()
    p.level = 1
    for text, bold, link in (
        ("Le ", False, None),
        ("chat", True, None),
        (" voit ", False, None),
        ("ici", False, "https://example.org/ici"),
    ):
        run = p.add_run()
        run.text = text
        if bold:
            run.font.bold = True
        if link:
            run.hyperlink.address = link
    p.add_line_break()
    p.add_run().text = "Deuxième ligne."
    body.add_paragraph()  # an empty paragraph is no block
    box = slide.shapes.add_textbox(Inches(5), Inches(5), Inches(3), Inches(1))
    box.text_frame.text = "Une note à côté."
    box.text_frame.paragraphs[0].runs[0].font.size = Pt(28)
    table = slide.shapes.add_table(2, 3, Inches(1), Inches(4), Inches(6), Inches(1)).table
    table.cell(0, 0).merge(table.cell(0, 1))
    table.cell(0, 0).text = "Région"
    table.cell(0, 2).text = "Ventes"
    table.cell(1, 0).text = "Nord"
    table.cell(1, 1).text = "12"
    table.cell(1, 2).text = "Sud"
    slide.shapes.add_picture(png(), Inches(8), Inches(1), Inches(1), Inches(1))
    data = CategoryChartData()
    data.categories = ["Nord", "Sud"]
    data.add_series("Ventes", (12, 7))
    slide.shapes.add_chart(
        XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(5.5), Inches(3), Inches(2), data
    )
    slide.notes_slide.notes_text_frame.text = "Parler lentement."
    path = path / "deck.pptx"
    prs.save(path)
    return path


def workbook(path: Path) -> Path:
    """Two sheets of text, numbers, a date, a boolean, formulas, a number stored as text, rich
    text, a merged range, a comment and a chart. Written with XlsxWriter (which python-pptx
    depends on), which stores text as Excel does, in a shared strings part."""
    path = path / "budget.xlsx"
    wb = xlsxwriter.Workbook(path)
    bold = wb.add_format({"bold": True})
    dates = wb.add_format({"num_format": "yyyy-mm-dd"})
    ws = wb.add_worksheet("Budget")
    ws.write_row("A1", ["Poste", "Montant", "Date"], bold)
    ws.write("A2", "Loyer du bureau")
    ws.write_number("B2", 1200)
    ws.write_datetime("C2", datetime.datetime(2026, 1, 31), dates)
    ws.write_rich_string("A3", "Frais ", bold, "urgents", " à payer")
    ws.write_number("B3", 80.5)
    ws.write_boolean("D3", True)
    ws.write("A4", "Total")
    ws.write_formula("B4", "=SUM(B2:B3)", None, 1280.5)
    ws.write_formula("C4", '="Mois "&TEXT(C2,"mm")', None, "Mois 01")
    ws.write_string("E1", "00123")
    ws.write_string("E2", "   ")
    ws.merge_range("A6:C6", "Validé par la direction")
    ws.write_comment("A6", "À vérifier")
    chart = wb.add_chart({"type": "column"})
    chart.add_series({"values": "=Budget!$B$2:$B$3"})
    ws.insert_chart("G2", chart)
    other = wb.add_worksheet("Notes")
    other.write("B2", "Total")
    other.write_formula("B3", "=Budget!B4*2", None, 2561)
    wb.close()
    return path


def odd_deck(path: Path) -> Path:
    """A slide with a shape python-pptx has no type for (no outline, not a text box), ink (a
    bare p:contentPart), a text box whose paragraph has words and a slide-number field, one with
    only a date field, and an ordinary text box."""
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    shapeless = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1))
    shapeless.text_frame.text = "Bonjour"
    sp = shapeless._element
    del sp.nvSpPr.cNvSpPr.attrib["txBox"]
    sp.spPr.remove(sp.spPr.find(qn("a:prstGeom")))
    slide.shapes._spTree.append(parse_xml(f'<p:contentPart {nsdecls("p", "r")} r:id="rId99"/>'))
    for words, field, text in (("Page ", "slidenum", "3"), ("", "datetime1", "25/11/2026")):
        box = slide.shapes.add_textbox(Inches(1), Inches(3), Inches(3), Inches(1))
        p = box.text_frame.paragraphs[0]
        if words:
            p.add_run().text = words
        p._p.append(
            parse_xml(
                f'<a:fld {nsdecls("a")} id="{{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}}" '
                f'type="{field}"><a:t>{text}</a:t></a:fld>'
            )
        )
    slide.shapes.add_textbox(Inches(5), Inches(5), Inches(3), Inches(1)).text_frame.text = "Fin"
    path = path / "odd.pptx"
    prs.save(path)
    return path


DECORATIVE_EXT = (
    '<a:extLst {ns}><a:ext uri="{{C183D7F6-B498-43B3-948B-1728B52AA6E4}}">'
    '<adec:decorative xmlns:adec="http://schemas.microsoft.com/office/drawing/2017/decorative" '
    'val="1"/></a:ext></a:extLst>'
)


def alt_deck(path: Path) -> Path:
    """CGL-197: a slide with a text box, a picture with a description and a title, a picture
    whose description is its file name (as python-pptx and Office fill it in), a decorative
    picture, a picture with an empty description, and a group with a description holding a
    picture with one; then a second slide with a described picture and speaker notes."""
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1)).text_frame.text = "Bonjour"
    described = slide.shapes.add_picture(png(), Inches(5), Inches(1), Inches(1), Inches(1))
    described._element.nvPicPr.cNvPr.set("descr", "Un chat dort\nsur un toit rouge.")
    described._element.nvPicPr.cNvPr.set("title", "Le chat")
    slide.shapes.add_picture(png(), Inches(6), Inches(1), Inches(1), Inches(1))  # "image.png"
    decorative = slide.shapes.add_picture(png(), Inches(7), Inches(1), Inches(1), Inches(1))
    c_nv_pr = decorative._element.nvPicPr.cNvPr
    c_nv_pr.set("descr", "Une bordure")
    c_nv_pr.append(parse_xml(DECORATIVE_EXT.format(ns=nsdecls("a"))))
    empty = slide.shapes.add_picture(png(), Inches(8), Inches(1), Inches(1), Inches(1))
    empty._element.nvPicPr.cNvPr.set("descr", "  ")
    group = slide.shapes.add_group_shape()
    group._element.nvGrpSpPr.cNvPr.set("descr", "Deux logos")
    inner = group.shapes.add_picture(png(), Inches(1), Inches(4), Inches(1), Inches(1))
    inner._element.nvPicPr.cNvPr.set("descr", "Le logo de la ville")
    second = prs.slides.add_slide(prs.slide_layouts[6])
    photo = second.shapes.add_picture(png(), Inches(1), Inches(1), Inches(1), Inches(1))
    photo._element.nvPicPr.cNvPr.set("descr", "Une photo de la mairie")
    second.notes_slide.notes_text_frame.text = "Parler lentement."
    path = path / "alt.pptx"
    prs.save(path)
    return path


_MC = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
_ANCHOR = (
    '<xdr:absoluteAnchor><xdr:pos x="0" y="0"/><xdr:ext cx="9525" cy="9525"/>{}'
    "<xdr:clientData/></xdr:absoluteAnchor>"
)
_PIC = (
    '<xdr:pic><xdr:nvPicPr><xdr:cNvPr id="{id}" name="Picture {id}" descr="{descr}"/>'
    "<xdr:cNvPicPr/></xdr:nvPicPr>"
    '<xdr:blipFill><a:blip xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/'
    'relationships" r:embed="rId1"/></xdr:blipFill><xdr:spPr/></xdr:pic>'
)
_GROUP = (
    '<xdr:grpSp><xdr:nvGrpSpPr><xdr:cNvPr id="20" name="Group 20" descr="Deux plans"/>'
    "<xdr:cNvGrpSpPr/></xdr:nvGrpSpPr><xdr:grpSpPr/>"
    + _PIC.format(id=21, descr="Le plan du site")
    + "</xdr:grpSp>"
)
_SHAPE = (
    '<xdr:sp><xdr:nvSpPr><xdr:cNvPr id="{id}" name="Arrow" descr="Une flèche"/><xdr:cNvSpPr/>'
    "</xdr:nvSpPr><xdr:spPr/></xdr:sp>"
)


def alt_workbook(path: Path) -> Path:
    """CGL-197: a sheet with text, a picture with a description and a title, a picture whose
    description is its file name, a decorative picture, a chart with a description, a group of
    pictures and a shape with a fallback copy (mc:AlternateContent); a second sheet with a
    picture; and a chartsheet whose chart has a description (left as written)."""
    raw = path / "raw.xlsx"
    wb = xlsxwriter.Workbook(raw)
    ws = wb.add_worksheet("Plan d'été")
    ws.write("A1", "Bonjour")
    ws.write_number("B1", 3)
    ws.write_number("B2", 4)
    ws.insert_image("C2", "logo.png", {"image_data": png(), "description": "Le logo"})
    ws.insert_image("C8", "photo.png", {"image_data": png()})
    ws.insert_image(
        "C12", "x.png", {"image_data": png(), "decorative": True, "description": "Bord"}
    )
    chart = wb.add_chart({"type": "column"})
    chart.add_series({"values": "='Plan d''été'!$B$1:$B$2"})
    ws.insert_chart("E2", chart, {"description": "Ventes par mois"})
    other = wb.add_worksheet("Notes")
    other.write("A1", "Fin")
    other.insert_image("C2", "mairie.png", {"image_data": png(), "description": "La mairie"})
    sheet = wb.add_chartsheet("Graphique")
    line = wb.add_chart({"type": "line"})
    line.add_series({"values": "='Plan d''été'!$B$1:$B$2"})
    sheet.set_chart(line)
    wb.close()
    out = path / "alt.xlsx"
    with zipfile.ZipFile(raw) as z, zipfile.ZipFile(out, "w") as w:
        for info in z.infolist():
            data = z.read(info)
            if info.filename == "xl/drawings/drawing1.xml":
                text = (
                    data.decode()
                    .replace('descr="Le logo"', 'descr="Le logo" title="Notre logo"')
                    # XlsxWriter writes no description for a decorative picture; Excel keeps it
                    .replace('name="Picture 3"', 'name="Picture 3" descr="Bord"')
                )
                fallback = (
                    f'<mc:AlternateContent {_MC}><mc:Choice Requires="a14">'
                    + _ANCHOR.format(_SHAPE.format(id=30))
                    + "</mc:Choice><mc:Fallback>"
                    + _ANCHOR.format(_SHAPE.format(id=30))
                    + "</mc:Fallback></mc:AlternateContent>"
                )
                more = _ANCHOR.format(_GROUP) + fallback
                data = text.replace("</xdr:wsDr>", more + "</xdr:wsDr>").encode()
            elif info.filename == "xl/drawings/drawing3.xml":  # the chartsheet's
                data = data.replace(b'name="Chart 1"', b'name="Chart 1" descr="Une courbe"')
            w.writestr(info, data)
    return out


def table_workbook(path: Path) -> Path:
    """A sheet with a table ("Format as Table") that has a heading row and a totals row."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Clients"
    ws.append(["Nom", "Ville"])
    ws.append(["Dupont", "Paris"])
    ws.append(["Martin", "Lyon"])
    ws.append(["Total général", "2"])
    ws["D1"] = "Hors du tableau"
    table = Table(displayName="Clients", ref="A1:B4")
    table.totalsRowCount = 1
    ws.add_table(table)
    path = path / "clients.xlsx"
    wb.save(path)
    return path
