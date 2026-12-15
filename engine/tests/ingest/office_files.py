"""PowerPoint and Excel files built in the test (CGL-110), so no binary fixture is checked in."""

import copy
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
from pptx.enum.shapes import PP_PLACEHOLDER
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


# CGL-201: SmartArt, which no library here can make: a diagram's data model and the drawing
# PowerPoint and Excel cache of it, as Office writes them
_DGM_NS = (
    'xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
)
_DSP_NS = 'xmlns:dsp="http://schemas.microsoft.com/office/drawing/2008/diagram"'
DIAGRAM_URI = "http://schemas.openxmlformats.org/drawingml/2006/diagram"
DIAGRAM_RELS = {  # what a diagram's parts are: (relationship type, content type, root)
    "data": (
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/diagramData",
        "application/vnd.openxmlformats-officedocument.drawingml.diagramData+xml",
    ),
    "layout": (
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/diagramLayout",
        "application/vnd.openxmlformats-officedocument.drawingml.diagramLayout+xml",
    ),
    "quickStyle": (
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/diagramQuickStyle",
        "application/vnd.openxmlformats-officedocument.drawingml.diagramStyle+xml",
    ),
    "colors": (
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/diagramColors",
        "application/vnd.openxmlformats-officedocument.drawingml.diagramColors+xml",
    ),
    "drawing": (
        "http://schemas.microsoft.com/office/2007/relationships/diagramDrawing",
        "application/vnd.ms-office.drawingml.diagramDrawing+xml",
    ),
}


def _dgm_text(*runs: str) -> str:
    body = "".join(runs) or '<a:endParaRPr lang="fr-FR"/>'
    return f"<dgm:t><a:bodyPr/><a:lstStyle/><a:p>{body}</a:p></dgm:t>"


def diagram_data(drawing_rid: str) -> str:
    """A diagram's data model: the document point, two nodes ("Planifier", and "Agir vite"
    with "Agir" bold), a connector without text, a node with no words ("2026") and the
    presentation points that place the nodes in the drawing."""
    run = '<a:r><a:rPr lang="fr-FR"{}/><a:t>{}</a:t></a:r>'
    points = [
        '<dgm:pt modelId="{D0}" type="doc"><dgm:prSet/><dgm:spPr/>' + _dgm_text() + "</dgm:pt>",
        '<dgm:pt modelId="{N1}"><dgm:prSet phldrT="[Texte]"/><dgm:spPr/>'
        + _dgm_text(run.format("", "Planifier"))
        + "</dgm:pt>",
        '<dgm:pt modelId="{T1}" type="parTrans" cxnId="{C1}"><dgm:prSet/><dgm:spPr/>'
        + _dgm_text()
        + "</dgm:pt>",
        '<dgm:pt modelId="{N2}"><dgm:prSet/><dgm:spPr/>'
        + _dgm_text(run.format(' b="1"', "Agir"), run.format("", " vite"))
        + "</dgm:pt>",
        '<dgm:pt modelId="{N3}"><dgm:prSet/><dgm:spPr/>'
        + _dgm_text(run.format("", "2026"))
        + "</dgm:pt>",
        '<dgm:pt modelId="{P1}" type="pres"><dgm:prSet presAssocID="{N1}" presName="node"/>'
        "<dgm:spPr/></dgm:pt>",
        '<dgm:pt modelId="{P2}" type="pres"><dgm:prSet presAssocID="{N2}" presName="node"/>'
        "<dgm:spPr/></dgm:pt>",
    ]
    return (
        f"<dgm:dataModel {_DGM_NS}><dgm:ptLst>{''.join(points)}</dgm:ptLst>"
        '<dgm:cxnLst><dgm:cxn modelId="{C1}" srcId="{D0}" destId="{N1}" srcOrd="0" destOrd="0"/>'
        "</dgm:cxnLst><dgm:bg/><dgm:whole/>"
        '<dgm:extLst><a:ext uri="http://schemas.microsoft.com/office/drawing/2008/diagram">'
        f'<dsp:dataModelExt {_DSP_NS} relId="{drawing_rid}" '
        'minVer="http://schemas.openxmlformats.org/drawingml/2006/diagram"/></a:ext>'
        "</dgm:extLst></dgm:dataModel>"
    )


def diagram_drawing() -> str:
    """The drawing Office caches of `diagram_data`: one shape per node, with its text."""

    def shape(model: str, *runs: str) -> str:
        return (
            f'<dsp:sp modelId="{model}"><dsp:nvSpPr><dsp:cNvPr id="0" name=""/><dsp:cNvSpPr/>'
            "</dsp:nvSpPr><dsp:spPr/><dsp:txBody><a:bodyPr/><a:lstStyle/>"
            f"<a:p>{''.join(runs)}</a:p></dsp:txBody><dsp:txXfrm/></dsp:sp>"
        )

    run = '<a:r><a:rPr lang="fr-FR" sz="2400"{}/><a:t>{}</a:t></a:r>'
    return (
        f"<dsp:drawing {_DSP_NS} {_DGM_NS}><dsp:spTree><dsp:nvGrpSpPr>"
        '<dsp:cNvPr id="0" name=""/><dsp:cNvGrpSpPr/></dsp:nvGrpSpPr><dsp:grpSpPr/>'
        + shape("{P1}", run.format("", "Planifier"))
        + shape("{P2}", run.format(' b="1"', "Agir"), run.format("", " vite"))
        + shape("{P3}", run.format("", "2026"))
        + "</dsp:spTree></dsp:drawing>"
    )


def _diagram_part(kind: str) -> str:
    roots = {"layout": "layoutDef", "quickStyle": "styleDef", "colors": "colorsDef"}
    return f"<dgm:{roots[kind]} {_DGM_NS}/>"


def add_diagram(slide, shape_id: int = 20) -> None:
    """A SmartArt diagram on a python-pptx slide (`diagram_data`, `diagram_drawing`)."""
    from pptx.opc.package import Part
    from pptx.opc.packuri import PackURI

    package = slide.part.package

    def part(kind: str, blob: str) -> str:
        reltype, content_type = DIAGRAM_RELS[kind]
        name = PackURI(f"/ppt/diagrams/{kind}{shape_id}.xml")
        return slide.part.relate_to(Part(name, content_type, package, blob.encode()), reltype)

    drawing = part("drawing", diagram_drawing())
    rids = {"data": part("data", diagram_data(drawing))}
    rids |= {kind: part(kind, _diagram_part(kind)) for kind in ("layout", "quickStyle", "colors")}
    frame = parse_xml(
        f"<p:graphicFrame {nsdecls('p', 'a', 'r')}><p:nvGraphicFramePr>"
        f'<p:cNvPr id="{shape_id}" name="Diagram {shape_id}"/><p:cNvGraphicFramePr/><p:nvPr/>'
        '</p:nvGraphicFramePr><p:xfrm><a:off x="0" y="0"/><a:ext cx="914400" cy="914400"/>'
        f'</p:xfrm><a:graphic><a:graphicData uri="{DIAGRAM_URI}">'
        '<dgm:relIds xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram" '
        f'r:dm="{rids["data"]}" r:lo="{rids["layout"]}" r:qs="{rids["quickStyle"]}" '
        f'r:cs="{rids["colors"]}"/></a:graphicData></a:graphic></p:graphicFrame>'
    )
    slide.shapes._spTree.append(frame)


def chart_deck(path: Path) -> Path:
    """CGL-201: a slide with a text box and a chart with a title, axis titles, a data label of
    its own, two series and categories (one of them only a number) and percentages; a second
    chart with categories on two levels; and a SmartArt diagram."""
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1)).text_frame.text = "Bonjour"
    data = CategoryChartData(number_format="0.0%")
    data.categories = ["Nord", "Sud", "2026"]
    data.add_series("Ventes", (0.1, 0.2, 0.3))
    data.add_series("Coûts", (0.05, 0.1, 0.2))
    frame = slide.shapes.add_chart(
        XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(2), Inches(4), Inches(3), data
    )
    chart = frame.chart
    chart.has_title = True
    chart.chart_title.text_frame.text = "Ventes par région"
    chart.category_axis.has_title = True
    chart.category_axis.axis_title.text_frame.text = "Région"
    chart.value_axis.has_title = True
    chart.value_axis.axis_title.text_frame.text = "Part"
    label = chart.plots[0].series[0].points[1].data_label.text_frame
    label.text = "Record"
    label.paragraphs[0].runs[0].font.bold = True
    levels = CategoryChartData()
    north = levels.add_category("Nord")
    north.add_sub_category("Lille")
    north.add_sub_category("Amiens")
    levels.add_category("Sud").add_sub_category("Nice")
    levels.add_series("Habitants", (1, 2, 3))
    slide.shapes.add_chart(
        XL_CHART_TYPE.BAR_CLUSTERED, Inches(5), Inches(2), Inches(4), Inches(3), levels
    )
    add_diagram(slide)
    path = path / "charts.pptx"
    prs.save(path)
    return path


_CHARTEX_REL = "http://schemas.microsoft.com/office/2014/relationships/chartEx"
_CHARTEX_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<cx:chartSpace xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:cx="http://schemas.microsoft.com/office/drawing/2014/chartex">'
    '<cx:chartData><cx:data id="0"><cx:strDim type="cat"><cx:lvl ptCount="2">'
    '<cx:pt idx="0">Nord</cx:pt><cx:pt idx="1">Sud</cx:pt></cx:lvl></cx:strDim></cx:data>'
    "</cx:chartData><cx:chart><cx:title><cx:tx><cx:txData><cx:v>Ventes par région</cx:v>"
    "</cx:txData></cx:tx></cx:title><cx:plotArea><cx:plotAreaRegion><cx:series "
    'layoutId="waterfall"/></cx:plotAreaRegion></cx:plotArea></cx:chart></cx:chartSpace>'
)
_CHARTEX_FRAME = (
    '<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
    '<mc:Choice xmlns:cx1="http://schemas.microsoft.com/office/drawing/2015/9/8/chartex" '
    'Requires="cx1"><p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="30" name="Chart 29"/>'
    "<p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>"
    '<p:xfrm><a:off x="914400" y="1828800"/><a:ext cx="3657600" cy="2743200"/></p:xfrm>'
    '<a:graphic><a:graphicData uri="http://schemas.microsoft.com/office/drawing/2014/chartex">'
    '<cx:chart xmlns:cx="http://schemas.microsoft.com/office/drawing/2014/chartex" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:id="rId9"/>'
    "</a:graphicData></a:graphic></p:graphicFrame></mc:Choice>"
    '<mc:Fallback><p:sp><p:nvSpPr><p:cNvPr id="31" name="Chart 29"/><p:cNvSpPr/><p:nvPr/>'
    "</p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/><a:p><a:r><a:t>This chart isn't available in "
    "your version of PowerPoint</a:t></a:r></a:p></p:txBody></p:sp></mc:Fallback>"
    "</mc:AlternateContent>"
)


def chartex_deck(path: Path) -> Path:
    """CGL-234: a slide with a text box and a waterfall chart as PowerPoint stores one: a
    graphic frame in `mc:AlternateContent` (with a fallback shape) naming a chartEx part, whose
    title and categories are words."""
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1)).text_frame.text = "Bonjour"
    path = path / "chartex.pptx"
    prs.save(path)
    out = path.with_name("chartex-linked.pptx")
    with zipfile.ZipFile(path) as a, zipfile.ZipFile(out, "w") as b:
        for info in a.infolist():
            raw = a.read(info)
            if info.filename == "ppt/slides/slide1.xml":
                text = raw.decode().replace("</p:spTree>", _CHARTEX_FRAME + "</p:spTree>")
                raw = text.encode()
            elif info.filename == "ppt/slides/_rels/slide1.xml.rels":
                link = (
                    f'<Relationship Id="rId9" Type="{_CHARTEX_REL}" '
                    'Target="../charts/chartEx1.xml"/>'
                )
                raw = raw.decode().replace("</Relationships>", link + "</Relationships>").encode()
            elif info.filename == "[Content_Types].xml":
                override = (
                    '<Override PartName="/ppt/charts/chartEx1.xml" '
                    'ContentType="application/vnd.ms-office.chartex+xml"/>'
                )
                raw = raw.decode().replace("</Types>", override + "</Types>").encode()
            b.writestr(info, raw)
        b.writestr("ppt/charts/chartEx1.xml", _CHARTEX_XML)
    return out


# How `broken_chart_deck` breaks its first chart's relationship: (old, new) in the slide's rels
_CHART_REL = '<Relationship Id="rId2" Type="{}/chart" Target="../charts/chart1.xml"/>'.format(
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
)
BROKEN_CHARTS = {
    "missing": "",
    "external": _CHART_REL.replace(
        'Target="../charts/chart1.xml"', 'Target="https://example.org/c.xml" TargetMode="External"'
    ),
    "not a chart": _CHART_REL.replace("../charts/chart1.xml", "../diagrams/colors20.xml"),
}


def broken_chart_deck(path: Path, how: str) -> Path:
    """`chart_deck` whose first chart's frame names a chart the deck does not hold: its
    relationship is missing, goes outside the deck, or leads to a part that is not a chart."""
    source = chart_deck(path)
    out = path / f"broken-{how.replace(' ', '-')}.pptx"
    rels = "ppt/slides/_rels/slide1.xml.rels"
    with zipfile.ZipFile(source) as a, zipfile.ZipFile(out, "w") as b:
        for info in a.infolist():
            raw = a.read(info)
            if info.filename == rels:
                assert _CHART_REL.encode() in raw
                raw = raw.replace(_CHART_REL.encode(), BROKEN_CHARTS[how].encode())
            b.writestr(info, raw)
    return out


def chart_workbook(path: Path, *, extras: bool = False) -> Path:
    """CGL-201: a sheet of sales with a chart whose title and axis titles are its own, whose
    categories and first series name come from the sheet's cells and whose second series is
    named in the chart; a SmartArt diagram on that sheet; and a chartsheet whose chart has a
    title. `extras` adds a note and a printed header to the sheet (CGL-202)."""
    raw = path / "raw.xlsx"
    wb = xlsxwriter.Workbook(raw)
    ws = wb.add_worksheet("Ventes")
    ws.write_row("A1", ["Région", "Ventes"])
    ws.write_column("A2", ["Nord", "Sud"])
    ws.write_string("A4", "2026")
    ws.write_column("B2", [12, 7, 3])
    if extras:
        ws.write_comment("A3", "Chiffres provisoires")
        ws.set_header("&CVentes annuelles")
    chart = wb.add_chart({"type": "column"})
    for name in ("=Ventes!$B$1", "Prévision"):
        chart.add_series(
            {"name": name, "categories": "=Ventes!$A$2:$A$4", "values": "=Ventes!$B$2:$B$4"}
        )
    chart.set_title({"name": "Ventes par région"})
    chart.set_x_axis({"name": "Région"})
    chart.set_y_axis({"name": "Montant", "num_format": "0.0"})
    ws.insert_chart("D2", chart)
    ws.insert_image("D20", "logo.png", {"image_data": png()})  # a drawing to put a diagram in
    sheet = wb.add_chartsheet("Graphique")
    line = wb.add_chart({"type": "line"})
    line.add_series({"categories": "=Ventes!$A$2:$A$4", "values": "=Ventes!$B$2:$B$4"})
    line.set_title({"name": "Évolution"})
    sheet.set_chart(line)
    wb.close()
    out = path / "charts.xlsx"
    diagram = (
        '<xdr:graphicFrame macro=""><xdr:nvGraphicFramePr><xdr:cNvPr id="20" name="Diagram 1"/>'
        '<xdr:cNvGraphicFramePr/></xdr:nvGraphicFramePr><xdr:xfrm><a:off x="0" y="0"/>'
        f'<a:ext cx="0" cy="0"/></xdr:xfrm><a:graphic><a:graphicData uri="{DIAGRAM_URI}">'
        '<dgm:relIds xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'r:dm="rId90" r:lo="rId91" r:qs="rId92" r:cs="rId93"/></a:graphicData></a:graphic>'
        "</xdr:graphicFrame>"
    )
    rids = {"data": "rId90", "layout": "rId91", "quickStyle": "rId92", "colors": "rId93"}
    rids["drawing"] = "rId94"
    with zipfile.ZipFile(raw) as z, zipfile.ZipFile(out, "w") as w:
        for info in z.infolist():
            data = z.read(info)
            if info.filename == "xl/drawings/drawing1.xml":
                data = data.replace(
                    b"</xdr:wsDr>", _ANCHOR.format(diagram).encode() + b"</xdr:wsDr>"
                )
            elif info.filename == "xl/drawings/_rels/drawing1.xml.rels":
                rels = "".join(
                    f'<Relationship Id="{rid}" Type="{DIAGRAM_RELS[kind][0]}" '
                    f'Target="../diagrams/{kind}1.xml"/>'
                    for kind, rid in rids.items()
                )
                data = data.replace(b"</Relationships>", rels.encode() + b"</Relationships>")
            elif info.filename == "[Content_Types].xml":
                types = "".join(
                    f'<Override PartName="/xl/diagrams/{kind}1.xml" ContentType="{ct}"/>'
                    for kind, (_, ct) in DIAGRAM_RELS.items()
                )
                data = data.replace(b"</Types>", types.encode() + b"</Types>")
            w.writestr(info, data)
        parts = {kind: _diagram_part(kind) for kind in ("layout", "quickStyle", "colors")}
        parts |= {"data": diagram_data("rId94"), "drawing": diagram_drawing()}
        for kind, xml in parts.items():
            w.writestr(f"xl/diagrams/{kind}1.xml", xml)
    return out


_COMMENTS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<comments xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    "<authors><author>Marie</author><author>tc={id}</author></authors><commentList>"
    '<comment ref="A1" authorId="0"><text><r><rPr><b/><sz val="9"/></rPr><t>Marie:</t></r>'
    '<r><rPr><sz val="9"/></rPr><t xml:space="preserve">\nÀ vérifier </t></r>'
    '<r><rPr><i/><sz val="9"/></rPr><t>avant lundi</t></r></text></comment>'
    '<comment ref="A2" authorId="0"><text><t>Prix hors taxes</t></text></comment>'
    '<comment ref="B1" authorId="0"><text><t>123</t></text></comment>'
    '<comment ref="C1" authorId="1"><text><t>[Threaded comment]\n\nComment:\n    Qui paie ?'
    "</t></text></comment></commentList></comments>"
)
_THREADS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<ThreadedComments xmlns="http://schemas.microsoft.com/office/spreadsheetml/2018/'
    'threadedcomments">'
    '<threadedComment ref="C1" dT="2026-12-01T10:00:00.00" personId="{{P1}}" id="{{T1}}">'
    "<text>Qui paie ?</text></threadedComment>"
    '<threadedComment ref="C1" dT="2026-12-01T11:00:00.00" personId="{{P1}}" id="{{T2}}" '
    'parentId="{{T1}}"><text>La mairie.</text></threadedComment>'
    '<threadedComment ref="D1" dT="2026-12-01T12:00:00.00" personId="{{P1}}" id="{{T3}}">'
    '<text>@Paul peux-tu voir ?</text><mentions><mention mentionpersonId="{{P2}}" '
    'mentionId="{{M1}}" startIndex="0" length="5"/></mentions></threadedComment>'
    "</ThreadedComments>"
)
THREADED_REL = "http://schemas.microsoft.com/office/2017/10/relationships/threadedComment"


def notes_workbook(path: Path) -> Path:
    """CGL-202: a sheet with notes (one starting with its author's name, as Excel writes it,
    one without letters, and the copy of a threaded comment Excel keeps for its older
    versions), threaded comments (a reply, and one that mentions someone), and printed headers
    and footers with codes; and a chart sheet with a printed header."""
    raw = path / "raw.xlsx"
    wb = xlsxwriter.Workbook(raw)
    ws = wb.add_worksheet("Budget")
    ws.write("A1", "Bonjour")
    ws.write("A2", "Loyer")
    for cell in ("A1", "A2", "B1", "C1"):
        ws.write_comment(cell, "x")
    ws.set_header('&L&"Arial,Bold"Confidentiel&CPage &P sur &N&R&D')
    ws.set_footer("&CR&&D interne &A")
    sheet = wb.add_chartsheet("Graphique")
    line = wb.add_chart({"type": "line"})
    line.add_series({"values": "=Budget!$B$1:$B$2"})
    sheet.set_chart(line)
    sheet.set_header("&CVentes")
    wb.close()
    out = path / "notes.xlsx"
    with zipfile.ZipFile(raw) as z, zipfile.ZipFile(out, "w") as w:
        for info in z.infolist():
            data = z.read(info)
            if info.filename == "xl/comments1.xml":
                data = _COMMENTS.replace("{id}", "{T1}").encode()
            elif info.filename == "xl/worksheets/sheet1.xml":
                data = data.replace(
                    b"</headerFooter>",
                    b"<firstHeader>&amp;C&amp;14 2026</firstHeader></headerFooter>",
                )
            elif info.filename == "xl/worksheets/_rels/sheet1.xml.rels":
                rel = f'<Relationship Id="rId9" Type="{THREADED_REL}" '
                rel += 'Target="../threadedComments/threadedComment1.xml"/>'
                data = data.replace(b"</Relationships>", rel.encode() + b"</Relationships>")
            elif info.filename == "[Content_Types].xml":
                override = (
                    '<Override PartName="/xl/threadedComments/threadedComment1.xml" '
                    'ContentType="application/vnd.ms-excel.threadedcomments+xml"/>'
                )
                data = data.replace(b"</Types>", override.encode() + b"</Types>")
            w.writestr(info, data)
        w.writestr(
            "xl/threadedComments/threadedComment1.xml",
            _THREADS.replace("{{", "{").replace("}}", "}"),
        )
    return out


_PML = "http://schemas.openxmlformats.org/presentationml/2006/main"
_LEGACY_COMMENTS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    f'<p:cmLst xmlns:p="{_PML}">'
    '<p:cm authorId="0" dt="2026-12-01T10:00:00.000" idx="1"><p:pos x="10" y="10"/>'
    "<p:text>Vérifier le titre.</p:text></p:cm>"
    '<p:cm authorId="0" dt="2026-12-01T10:05:00.000" idx="2"><p:pos x="10" y="10"/>'
    "<p:text>42</p:text></p:cm></p:cmLst>"
)
_MODERN_COMMENTS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<p188:cmLst xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:p188="http://schemas.microsoft.com/office/powerpoint/2018/8/main">'
    '<p188:cm id="{A1}" authorId="{B1}" created="2026-12-01T10:00:00.000">'
    '<p188:replyLst><p188:reply id="{A2}" authorId="{B1}" created="2026-12-01T11:00:00.000">'
    '<p188:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="fr-FR"/>'
    "<a:t>D'accord.</a:t></a:r></a:p></p188:txBody></p188:reply></p188:replyLst>"
    '<p188:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="fr-FR"/>'
    "<a:t>Le chiffre est faux.</a:t></a:r></a:p><a:p><a:r><a:t>Voir page 3.</a:t></a:r></a:p>"
    "</p188:txBody></p188:cm>"
    '<p188:cm id="{A3}" authorId="{B1}" created="2026-12-01T12:00:00.000">'
    "<p188:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>@Paul tu peux voir ?</a:t></a:r>"
    '</a:p></p188:txBody><p188:extLst><p188:ext uri="{X}"><p223:userMentions '
    'xmlns:p223="http://schemas.microsoft.com/office/powerpoint/2022/03/main">'
    '<p223:userMention start="0" len="5" userId="u"/></p223:userMentions></p188:ext>'
    "</p188:extLst></p188:cm></p188:cmLst>"
)
_HANDOUT = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    f'<p:handoutMaster xmlns:p="{_PML}" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:cSld><p:spTree>'
    '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'
    '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Footer"/><p:cNvSpPr/><p:nvPr><p:ph type="ftr"/>'
    "</p:nvPr></p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/><a:p><a:r><a:t>Pour la réunion</a:t>"
    "</a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:handoutMaster>"
)
MODERN_COMMENTS_REL = "http://schemas.microsoft.com/office/2018/10/relationships/comments"


def comments_deck(path: Path) -> Path:
    """CGL-202: a slide with a text box, a date placeholder with words and a slide number
    placeholder without; comments of the kind older versions write (one without words) and
    modern ones (a reply, and one that mentions someone); a footer on the master and on a
    layout; and handout pages with a footer."""
    prs = Presentation()
    master = prs.slide_master
    layout = prs.slide_layouts[6]

    def placeholder(holder, kind):
        return next(s for s in holder.placeholders if s.placeholder_format.type == kind)

    placeholder(master, PP_PLACEHOLDER.FOOTER).text_frame.text = "Confidentiel"
    placeholder(layout, PP_PLACEHOLDER.FOOTER).text_frame.text = "Usage interne"
    slide = prs.slides.add_slide(layout)
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1)).text_frame.text = "Bonjour"
    for kind, text in (
        (PP_PLACEHOLDER.DATE, "Brouillon de décembre"),
        (PP_PLACEHOLDER.SLIDE_NUMBER, "7"),
    ):
        sp = copy.deepcopy(placeholder(layout, kind)._element)
        sp.nvSpPr.cNvPr.set("id", str(slide.shapes._next_shape_id))
        slide.shapes._spTree.append(sp)
        slide.shapes[-1].text_frame.text = text
    raw = path / "raw.pptx"
    prs.save(raw)
    out = path / "comments.pptx"
    with zipfile.ZipFile(raw) as z, zipfile.ZipFile(out, "w") as w:
        for info in z.infolist():
            data = z.read(info)
            if info.filename == "ppt/slides/_rels/slide1.xml.rels":
                rels = (
                    '<Relationship Id="rId90" Type="http://schemas.openxmlformats.org/'
                    'officeDocument/2006/relationships/comments" '
                    'Target="../comments/comment1.xml"/>'
                    f'<Relationship Id="rId91" Type="{MODERN_COMMENTS_REL}" '
                    'Target="../comments/modernComment_100_1.xml"/>'
                )
                data = data.replace(b"</Relationships>", rels.encode() + b"</Relationships>")
            elif info.filename == "ppt/_rels/presentation.xml.rels":
                rel = (
                    '<Relationship Id="rId99" Type="http://schemas.openxmlformats.org/'
                    'officeDocument/2006/relationships/handoutMaster" '
                    'Target="handoutMasters/handoutMaster1.xml"/>'
                )
                data = data.replace(b"</Relationships>", rel.encode() + b"</Relationships>")
            elif info.filename == "[Content_Types].xml":
                overrides = (
                    '<Override PartName="/ppt/comments/comment1.xml" ContentType="application/'
                    'vnd.openxmlformats-officedocument.presentationml.comments+xml"/>'
                    '<Override PartName="/ppt/comments/modernComment_100_1.xml" '
                    'ContentType="application/vnd.ms-powerpoint.comments+xml"/>'
                    '<Override PartName="/ppt/handoutMasters/handoutMaster1.xml" ContentType='
                    '"application/vnd.openxmlformats-officedocument.presentationml.'
                    'handoutMaster+xml"/>'
                )
                data = data.replace(b"</Types>", overrides.encode() + b"</Types>")
            w.writestr(info, data)
        w.writestr("ppt/comments/comment1.xml", _LEGACY_COMMENTS)
        w.writestr("ppt/comments/modernComment_100_1.xml", _MODERN_COMMENTS)
        w.writestr("ppt/handoutMasters/handoutMaster1.xml", _HANDOUT)
    return out


def chart_comments_deck(path: Path) -> Path:
    """CGL-201 with CGL-202: `chart_deck`, whose slide also has comments of both kinds."""
    source = chart_deck(path)
    out = path / "charts-comments.pptx"
    with zipfile.ZipFile(source) as z, zipfile.ZipFile(out, "w") as w:
        for info in z.infolist():
            data = z.read(info)
            if info.filename == "ppt/slides/_rels/slide1.xml.rels":
                rels = (
                    '<Relationship Id="rId90" Type="http://schemas.openxmlformats.org/'
                    'officeDocument/2006/relationships/comments" '
                    'Target="../comments/comment1.xml"/>'
                    f'<Relationship Id="rId91" Type="{MODERN_COMMENTS_REL}" '
                    'Target="../comments/modernComment_100_1.xml"/>'
                )
                data = data.replace(b"</Relationships>", rels.encode() + b"</Relationships>")
            elif info.filename == "[Content_Types].xml":
                overrides = (
                    '<Override PartName="/ppt/comments/comment1.xml" ContentType="application/'
                    'vnd.openxmlformats-officedocument.presentationml.comments+xml"/>'
                    '<Override PartName="/ppt/comments/modernComment_100_1.xml" '
                    'ContentType="application/vnd.ms-powerpoint.comments+xml"/>'
                )
                data = data.replace(b"</Types>", overrides.encode() + b"</Types>")
            w.writestr(info, data)
        w.writestr("ppt/comments/comment1.xml", _LEGACY_COMMENTS)
        w.writestr("ppt/comments/modernComment_100_1.xml", _MODERN_COMMENTS)
    return out


def views_workbook(path: Path, view_header: str) -> Path:
    """CGL-202: a sheet and a chart sheet, each with a printed header and a saved custom view
    that keeps a printed header of its own (`view_header`, as the file writes it)."""
    raw = path / "raw.xlsx"
    wb = xlsxwriter.Workbook(raw)
    ws = wb.add_worksheet("Budget")
    ws.write("A1", "Bonjour")
    ws.write("B1", 1)
    ws.set_header("&LRapport annuel&CPage &P&R&D")
    sheet = wb.add_chartsheet("Graphique")
    line = wb.add_chart({"type": "line"})
    line.add_series({"values": "=Budget!$B$1:$B$1"})
    sheet.set_chart(line)
    sheet.set_header("&CVentes")
    wb.close()
    view = (
        "<customSheetViews>"
        '<customSheetView guid="{11111111-1111-1111-1111-111111111111}" scale="100">'
        '<pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" header="0.3" '
        f'footer="0.3"/><headerFooter><oddHeader>{view_header}</oddHeader></headerFooter>'
        "</customSheetView></customSheetViews>"
    ).encode()
    out = path / "views.xlsx"
    with zipfile.ZipFile(raw) as z, zipfile.ZipFile(out, "w") as w:
        for info in z.infolist():
            data = z.read(info)
            if info.filename in ("xl/worksheets/sheet1.xml", "xl/chartsheets/sheet1.xml"):
                data = data.replace(b"<pageMargins", view + b"<pageMargins", 1)
            w.writestr(info, data)
    return out
