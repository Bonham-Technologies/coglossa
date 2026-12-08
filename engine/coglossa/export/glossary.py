"""A set guide's terms and names as a glossary file (CGL-150): a CSV spreadsheet or a TBX
termbase, so the terms reviewers settled in Coglossa can go back into a customer's termbase or
CAT tool. Both are written so that the glossary importer (`coglossa.glossary_import`, CGL-88)
reads them back as they were: the terms, translations, other accepted forms, other forms of
the term and translations to avoid. (In the CSV, a form holding ",", ";" or "|" comes back
split, as the importer splits forms on those; the TBX keeps it.)

The terms come first, then the names; an entry whose term or name another entry already has
(the guide's own rule: one key, one rendering) is left out, as the importer would.

CSV: UTF-8 with a byte order mark, so Excel reads the accents. The header names the two
languages by their codes when the importer would know them as languages (else "term" and
"translation"), then "source forms", "forms", "avoid", "notes", "type" (term, or the name's
kind) and "locked" (yes or no). Several forms in a cell are separated by "; ". A cell a
spreadsheet would run as a formula starts with an apostrophe, as in the review summary's CSV
(`review_summary.csv_cell`); the importer takes it off again.

TBX: TBX-Basic (TBX v2, ISO 30042:2008), one termEntry per entry with a langSet in each
language; the root's xml:lang is the source language ("und" when the set's is not known).
The term and translation of a locked entry are preferred terms, of any other entry admitted
terms; other forms are admitted variants (termType "variant"), and translations to avoid
deprecated terms. A name's terms are proper nouns, and a term's notes its definition. As in
the TMX export, characters XML 1.0 cannot hold are dropped."""

import csv
import io
from typing import Literal

from lxml import etree

import coglossa
from coglossa.export.tmx import UNDETERMINED, XML_LANG, tmx_lang, xml_text
from coglossa.glossary_import import language_rank
from coglossa.languages import LANGUAGE_NAMES, label
from coglossa.schema import Entity, GlossaryEntry, Guide
from coglossa.text import csv_cell, entry_key

GlossaryItem = GlossaryEntry | Entity
GlossaryDownloadFormat = Literal["csv", "tbx"]
DOCTYPE = '<!DOCTYPE martif SYSTEM "TBXBasiccoreStructV02.dtd">'
CSV_COLUMNS = ["source forms", "forms", "avoid", "notes", "type", "locked"]
FORM_SEPARATOR = "; "
PREFERRED = "preferredTerm-admn-sts"
ADMITTED = "admittedTerm-admn-sts"
DEPRECATED = "deprecatedTerm-admn-sts"


def glossary_entries(guide: Guide, *, only_locked: bool) -> list[GlossaryItem]:
    """The guide's terms, then its names, each key once; with `only_locked`, the locked ones."""
    seen: set[str] = set()
    found: list[GlossaryItem] = []
    for item in [*guide.glossary, *guide.entities]:
        key = entry_key(_term(item))
        if key in seen:
            continue
        seen.add(key)
        if item.locked or not only_locked:
            found.append(item)
    return found


def _term(item: GlossaryItem) -> str:
    return item.term if isinstance(item, GlossaryEntry) else item.name


def _avoid(item: GlossaryItem) -> list[str]:
    return item.avoid if isinstance(item, GlossaryEntry) else []


def _notes(item: GlossaryItem) -> str:
    return item.notes if isinstance(item, GlossaryEntry) else ""


# CSV ---------------------------------------------------------------------------------------


def _known(code: str) -> bool:
    return code.strip().casefold().replace("_", "-").split("-")[0] in LANGUAGE_NAMES


def _header(source_lang: str | None, target_lang: str) -> list[str]:
    """The two languages' codes when the importer reads them back as these two languages."""
    codes = (
        source_lang is not None
        and _known(source_lang)
        and _known(target_lang)
        and language_rank(source_lang, target_lang) is None
        and language_rank(target_lang, source_lang) is None
    )
    return [source_lang, target_lang] if codes and source_lang else ["term", "translation"]


def glossary_csv(entries: list[GlossaryItem], source_lang: str | None, target_lang: str) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(_header(source_lang, target_lang) + CSV_COLUMNS)
    for item in entries:
        cells = [
            _term(item),
            item.rendering,
            FORM_SEPARATOR.join(item.source_forms),
            FORM_SEPARATOR.join(item.forms),
            FORM_SEPARATOR.join(_avoid(item)),
            _notes(item),
            item.kind if isinstance(item, Entity) else "term",
            "yes" if item.locked else "no",
        ]
        writer.writerow([csv_cell(c) for c in cells])
    return out.getvalue().encode("utf-8-sig")


# TBX ---------------------------------------------------------------------------------------


def _tig(lang_set: etree._Element, text: str, status: str, *, variant: bool, name: bool) -> None:
    tig = etree.SubElement(lang_set, "tig")
    etree.SubElement(tig, "term").text = xml_text(text)
    if name:
        etree.SubElement(tig, "termNote", type="partOfSpeech").text = "properNoun"
    if variant:
        etree.SubElement(tig, "termNote", type="termType").text = "variant"
    etree.SubElement(tig, "termNote", type="administrativeStatus").text = status


def _lang_set(
    entry: etree._Element, lang: str, main: str, forms: list[str], item: GlossaryItem, notes: str
) -> etree._Element:
    name = isinstance(item, Entity)
    lang_set = etree.SubElement(entry, "langSet", {XML_LANG: lang})
    if notes:  # TBX-Basic: a language section's descriptions come before its terms
        etree.SubElement(lang_set, "descrip", type="definition").text = xml_text(notes)
    _tig(lang_set, main, PREFERRED if item.locked else ADMITTED, variant=False, name=name)
    for form in forms:
        _tig(lang_set, form, ADMITTED, variant=True, name=name)
    return lang_set


def _language(tag: str) -> str:
    return "an unknown language" if tag == UNDETERMINED else label(tag)


def glossary_tbx(
    entries: list[GlossaryItem], source_lang: str | None, target_lang: str, *, title: str
) -> bytes:
    source = tmx_lang(source_lang) if source_lang else UNDETERMINED
    target = tmx_lang(target_lang)
    root = etree.Element("martif", {"type": "TBX-Basic", XML_LANG: source})
    header = etree.SubElement(root, "martifHeader")
    file_desc = etree.SubElement(header, "fileDesc")
    etree.SubElement(etree.SubElement(file_desc, "titleStmt"), "title").text = xml_text(title)
    etree.SubElement(
        etree.SubElement(file_desc, "sourceDesc"), "p"
    ).text = f"Coglossa {coglossa.__version__}: {_language(source)} to {_language(target)}"
    encoding = etree.SubElement(header, "encodingDesc")
    etree.SubElement(encoding, "p", type="XCSURI").text = "TBXBasicXCSV02.xcs"
    body = etree.SubElement(etree.SubElement(root, "text"), "body")
    for number, item in enumerate(entries, start=1):
        entry = etree.SubElement(body, "termEntry", id=f"c{number}")
        _lang_set(entry, source, _term(item), item.source_forms, item, _notes(item))
        target_set = _lang_set(entry, target, item.rendering, item.forms, item, "")
        for avoid in _avoid(item):
            _tig(target_set, avoid, DEPRECATED, variant=False, name=False)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", doctype=DOCTYPE)
