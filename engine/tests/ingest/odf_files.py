"""OpenDocument files built in the test (CGL-146), so no binary fixture is checked in: a text
document, a spreadsheet and a presentation, each with what the ingestor reads and what it
leaves alone."""

import io
import zipfile
from pathlib import Path

from tests.ingest.office_files import png

NAMESPACES = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
    "xlink": "http://www.w3.org/1999/xlink",
    "dc": "http://purl.org/dc/elements/1.1/",
    "svg": "urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0",
    "presentation": "urn:oasis:names:tc:opendocument:xmlns:presentation:1.0",
    "officeooo": "http://openoffice.org/2009/office",
    "calcext": "urn:org:documentfoundation:names:experimental:calc:xmlns:calcext:1.0",
    "of": "urn:oasis:names:tc:opendocument:xmlns:of:1.2",
    "manifest": "urn:oasis:names:tc:opendocument:xmlns:manifest:1.0",
    "loext": "urn:org:documentfoundation:names:experimental:office:xmlns:loext:1.0",
}
_DECLS = " ".join(f'xmlns:{k}="{v}"' for k, v in NAMESPACES.items() if k != "manifest")
MIMETYPES = {
    "odt": "application/vnd.oasis.opendocument.text",
    "ods": "application/vnd.oasis.opendocument.spreadsheet",
    "odp": "application/vnd.oasis.opendocument.presentation",
}
_BODIES = {"odt": "text", "ods": "spreadsheet", "odp": "presentation"}
CHART = "application/vnd.oasis.opendocument.chart"
# An encrypted part's manifest entry, as LibreOffice writes one for a password-protected file
ENCRYPTION = (
    '<manifest:encryption-data manifest:checksum-type="SHA1/1K" manifest:checksum="x">'
    '<manifest:algorithm manifest:algorithm-name="Blowfish CFB" '
    'manifest:initialisation-vector="x"/>'
    '<manifest:key-derivation manifest:key-derivation-name="PBKDF2" '
    'manifest:iteration-count="1024" '
    'manifest:salt="x"/></manifest:encryption-data>'
)

# Text styles: T1 bold, T2 italic and 14 pt (in French), T3 underlined, T4 superscript,
# T5 subscript, T6 based on a common style that is italic through the style it is based on,
# T7 not bold
AUTOMATIC_STYLES = (
    '<style:style style:name="T1" style:family="text">'
    '<style:text-properties fo:font-weight="bold"/></style:style>'
    '<style:style style:name="T2" style:family="text">'
    '<style:text-properties fo:font-style="italic" fo:font-size="14pt" fo:language="fr" '
    'fo:country="FR"/></style:style>'
    '<style:style style:name="T3" style:family="text">'
    '<style:text-properties style:text-underline-style="solid"/></style:style>'
    '<style:style style:name="T4" style:family="text">'
    '<style:text-properties style:text-position="super 58%"/></style:style>'
    '<style:style style:name="T5" style:family="text">'
    '<style:text-properties style:text-position="-33% 58%"/></style:style>'
    '<style:style style:name="T6" style:family="text" style:parent-style-name="Mise_en_avant">'
    '<style:text-properties fo:color="#000000"/></style:style>'
    '<style:style style:name="T7" style:family="text">'
    '<style:text-properties fo:font-weight="normal"/></style:style>'
    '<style:style style:name="P1" style:family="paragraph" '
    'style:parent-style-name="Heading_20_2"/>'
)
COMMON_STYLES = (
    '<style:style style:name="Emphasis" style:family="text">'
    '<style:text-properties fo:font-style="italic"/></style:style>'
    '<style:style style:name="Mise_en_avant" style:family="text" '
    'style:parent-style-name="Emphasis"/>'
    '<style:style style:name="Heading" style:family="paragraph"/>'
    '<style:style style:name="Heading_20_2" style:family="paragraph" '
    'style:parent-style-name="Heading" style:default-outline-level="2"/>'
    '<style:style style:name="Title" style:family="paragraph" style:parent-style-name="Heading"/>'
)


def package(
    fmt: str,
    body: str,
    *,
    automatic: str = AUTOMATIC_STYLES,
    common: str = COMMON_STYLES,
    masters: str = "",
    files: dict[str, bytes] | None = None,
    manifest: str = "",
    encrypted: bool = False,
    content: str | None = None,
) -> bytes:
    """An OpenDocument package: `mimetype` first and uncompressed, the manifest, content.xml
    with `body` inside office:body's own element, styles.xml with the common styles and master
    pages, a picture, and `files`."""
    kind = _BODIES[fmt]
    if content is None:
        content = (
            f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<office:document-content {_DECLS} office:version="1.3">'
            f"<office:automatic-styles>{automatic}</office:automatic-styles>"
            f"<office:body><office:{kind}>{body}</office:{kind}></office:body>"
            "</office:document-content>"
        )
    styles = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<office:document-styles {_DECLS} office:version="1.3">'
        f"<office:styles>{common}</office:styles>"
        f"<office:master-styles>{masters}</office:master-styles>"
        "</office:document-styles>"
    )
    entry = ENCRYPTION if encrypted else ""
    manifest_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<manifest:manifest xmlns:manifest="{NAMESPACES["manifest"]}" manifest:version="1.3">'
        f'<manifest:file-entry manifest:full-path="/" manifest:media-type="{MIMETYPES[fmt]}"/>'
        '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml">'
        f"{entry}</manifest:file-entry>"
        '<manifest:file-entry manifest:full-path="styles.xml" manifest:media-type="text/xml"/>'
        '<manifest:file-entry manifest:full-path="Pictures/chat.png" '
        'manifest:media-type="image/png"/>'
        f"{manifest}</manifest:manifest>"
    )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("mimetype"), MIMETYPES[fmt], zipfile.ZIP_STORED)
        z.writestr("content.xml", content)
        z.writestr("styles.xml", styles)
        z.writestr("Pictures/chat.png", png().getvalue())
        for name, data in (files or {}).items():
            z.writestr(name, data)
        z.writestr("META-INF/manifest.xml", manifest_xml)
    return out.getvalue()


def chart_object(name: str = "Object 1") -> tuple[str, dict[str, bytes]]:
    """A chart's manifest entry and its own content, which holds text of its own."""
    entry = (
        f'<manifest:file-entry manifest:full-path="{name}/" manifest:media-type="{CHART}"/>'
        f'<manifest:file-entry manifest:full-path="{name}/content.xml" '
        'manifest:media-type="text/xml"/>'
    )
    chart = (
        f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {_DECLS} '
        f'xmlns:chart="urn:oasis:names:tc:opendocument:xmlns:chart:1.0" office:version="1.3">'
        '<office:body><office:chart><chart:chart chart:class="chart:bar">'
        "<chart:title><text:p>Ventes par région</text:p></chart:title>"
        "</chart:chart></office:chart></office:body></office:document-content>"
    )
    return entry, {f"{name}/content.xml": chart.encode()}


TEXT_BODY = (
    # tracked changes: the deleted words are not read
    '<text:tracked-changes><text:changed-region text:id="ct1"><text:deletion>'
    "<office:change-info><dc:creator>A</dc:creator></office:change-info>"
    "<text:p>Texte supprimé.</text:p></text:deletion></text:changed-region></text:tracked-changes>"
    '<text:h text:outline-level="1">Rapport annuel</text:h>'
    '<text:p text:style-name="P1">Les résultats</text:p>'
    '<text:p>Le <text:span text:style-name="T1">chat</text:span> voit '
    '<text:span text:style-name="T6">vite</text:span>  '
    '<text:a xlink:type="simple" xlink:href="https://example.org/ici">ici</text:a>.'
    '<text:line-break/>Deuxième<text:s text:c="2"/>ligne<text:tab/>fin.</text:p>'
    "<text:list><text:list-item><text:p>Un élément</text:p></text:list-item></text:list>"
    '<table:table table:name="Tableau1"><table:table-column table:number-columns-repeated="3"/>'
    "<table:table-header-rows><table:table-row>"
    '<table:table-cell table:number-columns-spanned="2" office:value-type="string">'
    "<text:p>Région</text:p></table:table-cell><table:covered-table-cell/>"
    '<table:table-cell office:value-type="string"><text:p>Ventes</text:p></table:table-cell>'
    "</table:table-row></table:table-header-rows>"
    "<table:table-row>"
    '<table:table-cell office:value-type="string"><text:p>Nord</text:p></table:table-cell>'
    '<table:table-cell office:value-type="float" office:value="12"><text:p>12</text:p>'
    "</table:table-cell>"
    '<table:table-cell table:formula="ooow:&lt;B2&gt;*2" office:value-type="float" '
    'office:value="24"><text:p>24</text:p></table:table-cell>'
    "</table:table-row></table:table>"
    '<text:p>Voir la note<text:note text:id="ftn1" text:note-class="footnote">'
    "<text:note-citation>1</text:note-citation><text:note-body>"
    "<text:p>Une note de bas de page.</text:p></text:note-body></text:note> ici.</text:p>"
    "<text:p>Page <text:page-number>1</text:page-number> du rapport</text:p>"
    '<text:p><draw:frame draw:name="Image1" text:anchor-type="paragraph" svg:width="1cm" '
    'svg:height="1cm"><draw:image xlink:href="Pictures/chat.png"/>'
    "<svg:title>Un chat</svg:title></draw:frame>"
    '<draw:frame draw:name="Cadre1" text:anchor-type="paragraph"><draw:text-box>'
    "<text:p>Une note à côté.</text:p></draw:text-box></draw:frame>Sous l'image.</text:p>"
    '<text:p><office:annotation office:name="c1"><dc:creator>A</dc:creator>'
    "<text:p>Un commentaire.</text:p></office:annotation>Texte commenté"
    '<office:annotation-end office:name="c1"/>.</text:p>'
    '<text:p><draw:frame draw:name="Graphique1" text:anchor-type="paragraph">'
    '<draw:object xlink:href="./Object 1" xlink:type="simple"/></draw:frame></text:p>'
    '<text:table-of-content text:name="Sommaire"><text:table-of-content-source>'
    "<text:index-title-template>Sommaire</text:index-title-template>"
    "</text:table-of-content-source><text:index-body>"
    '<text:p><text:a xlink:type="simple" xlink:href="#__RefHeading">Rapport annuel'
    "<text:tab/>1</text:a></text:p></text:index-body></text:table-of-content>"
    "<text:p>* * *</text:p>"
)
TEXT_MASTERS = (
    '<style:master-page style:name="Standard"><style:header>'
    "<text:p>En-tête du rapport</text:p></style:header>"
    "<style:footer><text:p><text:page-number>1</text:page-number></text:p></style:footer>"
    "</style:master-page>"
    # a master page no page uses
    '<style:master-page style:name="Autre"><style:header><text:p>Jamais vu</text:p>'
    "</style:header></style:master-page>"
)


def text_document(path: Path, name: str = "rapport.odt") -> Path:
    """Headings, formatted text with a link, spaces and a tab, a list, a table with a merged
    cell, a number and a formula, a footnote, a page number field, a picture and a text box, a
    comment, a chart, a table of contents, a scene break, tracked deleted text and a page
    header."""
    entry, files = chart_object()
    out = path / name
    out.write_bytes(package("odt", TEXT_BODY, masters=TEXT_MASTERS, manifest=entry, files=files))
    return out


SHEET_BODY = (
    '<table:content-validations><table:content-validation table:name="val1">'
    "<table:help-message><text:p>Choisissez une région.</text:p></table:help-message>"
    "</table:content-validation></table:content-validations>"
    '<table:table table:name="Ventes">'
    '<table:table-column table:number-columns-repeated="4"/>'
    "<table:table-row>"
    '<table:table-cell office:value-type="string" calcext:value-type="string">'
    "<text:p>Région</text:p></table:table-cell>"
    '<table:table-cell office:value-type="float" office:value="42" calcext:value-type="float">'
    "<text:p>42</text:p></table:table-cell>"
    '<table:table-cell table:formula="of:=[.B1]*2" office:value-type="float" office:value="84">'
    "<text:p>84</text:p></table:table-cell>"
    '<table:table-cell office:value-type="string"><text:p>Remarque</text:p>'
    "<office:annotation><dc:creator>A</dc:creator><text:p>Vérifier.</text:p></office:annotation>"
    "</table:table-cell>"
    "</table:table-row>"
    "<table:table-row>"
    '<table:table-cell office:value-type="string"><text:p>Le '
    '<text:span text:style-name="T1">nord</text:span> du pays</text:p></table:table-cell>'
    '<table:table-cell office:value-type="date" office:date-value="2026-12-01">'
    "<text:p>01/12/2026</text:p></table:table-cell>"
    "<table:table-cell "
    'table:formula="of:=IF([.A1]=&quot;Région&quot;;&quot;oui&quot;;&quot;non&quot;)" '
    'office:value-type="string" office:string-value="oui"><text:p>oui</text:p></table:table-cell>'
    "<table:table-cell/>"
    "</table:table-row>"
    '<table:table-row table:number-rows-repeated="2"><table:table-cell '
    'table:number-columns-repeated="4"/></table:table-row>'
    "<table:table-row>"
    '<table:table-cell table:number-columns-repeated="2"/>'
    '<table:table-cell office:value-type="string"><text:p>Ligne un</text:p>'
    '<text:p>Ligne <text:span text:style-name="T2">deux</text:span></text:p></table:table-cell>'
    '<table:table-cell office:value-type="string"><text:p>00123</text:p></table:table-cell>'
    "</table:table-row>"
    "</table:table>"
    '<table:table table:name="Résumé"><table:shapes>'
    '<draw:frame draw:name="Graphique1"><draw:object xlink:href="./Object 1"/></draw:frame>'
    '<draw:custom-shape draw:name="Forme1"><text:p>Une forme.</text:p></draw:custom-shape>'
    "</table:shapes>"
    "<table:table-row>"
    '<table:table-cell office:value-type="string"><text:p>Total annuel</text:p>'
    "</table:table-cell></table:table-row></table:table>"
)
SHEET_MASTERS = (
    '<style:master-page style:name="Default"><style:header><style:region-left>'
    "<text:p>Rapport des ventes</text:p></style:region-left></style:header>"
    '<style:footer style:display="false"><text:p>Caché</text:p></style:footer>'
    "</style:master-page>"
)


def spreadsheet(path: Path, name: str = "ventes.ods") -> Path:
    """Two sheets: text, a number, a date, two formulas (one giving text), formatted words,
    a cell with two lines, a code with no letters, a comment, repeated empty rows and cells, a
    chart, a shape with text, a validation message and a printed page header."""
    entry, files = chart_object()
    out = path / name
    out.write_bytes(package("ods", SHEET_BODY, masters=SHEET_MASTERS, manifest=entry, files=files))
    return out


SLIDES_BODY = (
    '<presentation:footer-decl presentation:name="ftr1">Ma société</presentation:footer-decl>'
    '<draw:page draw:name="page1" presentation:use-footer-name="ftr1">'
    '<draw:frame presentation:class="title"><draw:text-box>'
    "<text:p>Rapport annuel</text:p></draw:text-box></draw:frame>"
    '<draw:frame presentation:class="subtitle"><draw:text-box>'
    "<text:p>Édition 2026</text:p></draw:text-box></draw:frame>"
    '<draw:frame presentation:class="footer"><draw:text-box>'
    "<text:p><presentation:footer/></text:p></draw:text-box></draw:frame>"
    "</draw:page>"
    '<draw:page draw:name="page2">'
    '<draw:frame presentation:class="title"><draw:text-box>'
    "<text:p>Les résultats</text:p></draw:text-box></draw:frame>"
    '<draw:frame presentation:class="outline"><draw:text-box><text:list><text:list-item>'
    '<text:p>Le <text:span text:style-name="T1">chat</text:span> voit '
    '<text:a xlink:href="https://example.org/ici">ici</text:a>.</text:p>'
    "</text:list-item></text:list></draw:text-box></draw:frame>"
    "<draw:g>"
    '<draw:custom-shape draw:name="Forme1"><text:p>Une forme.</text:p></draw:custom-shape>'
    "</draw:g>"
    '<draw:frame draw:name="Tableau1"><table:table>'
    "<table:table-row>"
    '<table:table-cell table:number-columns-spanned="2"><text:p>Région</text:p>'
    "</table:table-cell><table:covered-table-cell/></table:table-row>"
    "<table:table-row><table:table-cell><text:p>Nord</text:p></table:table-cell>"
    "<table:table-cell><text:p>Sud</text:p></table:table-cell></table:table-row>"
    "</table:table></draw:frame>"
    '<draw:frame draw:name="Graphique1"><draw:object xlink:href="./Object 1"/></draw:frame>'
    '<draw:frame draw:name="Objet1"><draw:object-ole xlink:href="./Object 2"/></draw:frame>'
    '<draw:frame presentation:class="page-number"><draw:text-box>'
    "<text:p>Diapositive <text:page-number>2</text:page-number></text:p>"
    "</draw:text-box></draw:frame>"
    "<officeooo:annotation><dc:creator>A</dc:creator><text:p>À revoir.</text:p>"
    "</officeooo:annotation>"
    "<presentation:notes><draw:page-thumbnail/>"
    '<draw:frame presentation:class="notes"><draw:text-box>'
    "<text:p>Parler lentement.</text:p></draw:text-box></draw:frame>"
    "</presentation:notes></draw:page>"
)


def presentation(path: Path, name: str = "rapport.odp") -> Path:
    """Two slides: titles, a subtitle, a bullet with bold words and a link, a shape in a group,
    a table with a merged cell, a chart, an embedded object, a footer, a slide number with
    words, a comment and speaker notes."""
    entry, files = chart_object()
    entry += (
        '<manifest:file-entry manifest:full-path="Object 2/" '
        'manifest:media-type="application/vnd.sun.star.oleobject"/>'
    )
    out = path / name
    out.write_bytes(package("odp", SLIDES_BODY, manifest=entry, files=files))
    return out


# A tracked insertion running from one paragraph into the next, a tracked deletion and a
# paragraph wholly inside the insertion, as LibreOffice records them
TRACKED_BODY = (
    "<text:tracked-changes>"
    '<text:changed-region text:id="ct1"><text:insertion><office:change-info>'
    "<dc:creator>A</dc:creator></office:change-info></text:insertion></text:changed-region>"
    '<text:changed-region text:id="ct2"><text:deletion><office:change-info>'
    "<dc:creator>A</dc:creator></office:change-info><text:p>retiré</text:p></text:deletion>"
    "</text:changed-region></text:tracked-changes>"
    '<text:p>Le début. <text:change-start text:change-id="ct1"/>Une phrase ajoutée.</text:p>'
    "<text:p>Un paragraphe ajouté.</text:p>"
    '<text:p>Encore ajouté.<text:change-end text:change-id="ct1"/> La fin.</text:p>'
    '<text:p>Un mot <text:change text:change-id="ct2"/>en moins.</text:p>'
    "<text:p>Sans changement.</text:p>"
)


def _picture(alt: str, *, name: str = "Image", extra: str = "") -> str:
    """A picture frame holding `alt` (its svg:title and svg:desc)."""
    return (
        f'<draw:frame draw:name="{name}" text:anchor-type="as-char" svg:width="1cm" '
        f'svg:height="1cm"{extra}><draw:image xlink:href="Pictures/chat.png"/>{alt}</draw:frame>'
    )


# CGL-197: pictures with alt text in a translated paragraph, alone in a paragraph, decorative,
# with only a file name, in deleted text kept by tracked changes and in a footnote
ALT_TEXT_BODY = (
    '<text:tracked-changes><text:changed-region text:id="ct1"><text:deletion>'
    "<office:change-info><dc:creator>A</dc:creator></office:change-info><text:p>"
    + _picture("<svg:desc>Une image supprimée</svg:desc>")
    + "</text:p></text:deletion></text:changed-region></text:tracked-changes>"
    "<text:p>Avant.</text:p>"
    "<text:p>"
    + _picture("<svg:title>Le chat</svg:title><svg:desc>Un chat dort sur un toit.</svg:desc>")
    + "Le chat dort.</text:p>"
    "<text:p>" + _picture("<svg:desc>Le soleil se lève.</svg:desc>") + "</text:p>"
    "<text:p>" + _picture("<svg:desc>chat.png</svg:desc>") + "</text:p>"
    "<text:p>"
    + _picture("<svg:desc>Une bordure</svg:desc>", extra=' loext:decorative="true"')
    + "</text:p>"
    '<text:p>Voir<text:note text:id="ftn1" text:note-class="footnote">'
    "<text:note-citation>1</text:note-citation><text:note-body><text:p>Une note."
    + _picture("<svg:desc>Un schéma</svg:desc>")
    + "</text:p></text:note-body></text:note>.</text:p>"
    "<text:p>Fin.</text:p>"
)
ALT_SHEET_BODY = (
    '<table:table table:name="Ventes"><table:shapes>'
    + _picture("<svg:title>Le graphique des ventes</svg:title>")
    + "</table:shapes><table:table-row>"
    '<table:table-cell office:value-type="string"><text:p>Région</text:p></table:table-cell>'
    "<table:table-cell>"
    + _picture("<svg:desc>Le logo</svg:desc>")
    + "<office:annotation><dc:creator>A</dc:creator><text:p>Vu.</text:p>"
    + _picture("<svg:desc>Dans un commentaire</svg:desc>")
    + "</office:annotation></table:table-cell></table:table-row></table:table>"
    '<table:table table:name="Notes"><table:table-row>'
    '<table:table-cell office:value-type="string"><text:p>Fin</text:p></table:table-cell>'
    "</table:table-row></table:table>"
)
ALT_SLIDES_BODY = (
    '<draw:page draw:name="page1">'
    '<draw:frame presentation:class="title"><draw:text-box>'
    "<text:p>Le bilan</text:p></draw:text-box></draw:frame>"
    + _picture("<svg:title>La mairie</svg:title><svg:desc>Une photo de la mairie.</svg:desc>")
    + "<draw:g><svg:desc>Deux logos</svg:desc>"
    + _picture("<svg:desc>Le logo de la ville</svg:desc>")
    + "</draw:g>"
    "<presentation:notes><draw:page-thumbnail/>"
    '<draw:frame presentation:class="notes"><draw:text-box>'
    "<text:p>Parler lentement.</text:p></draw:text-box></draw:frame>"
    "</presentation:notes></draw:page>"
)


def alt_text_files(path: Path) -> dict[str, Path]:
    """CGL-197: a text document, a spreadsheet and a presentation with alt text."""
    out = {}
    for fmt, body in (("odt", ALT_TEXT_BODY), ("ods", ALT_SHEET_BODY), ("odp", ALT_SLIDES_BODY)):
        out[fmt] = path / f"alt.{fmt}"
        out[fmt].write_bytes(package(fmt, body))
    return out
