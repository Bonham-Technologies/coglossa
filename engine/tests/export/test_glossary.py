"""CGL-150: a set guide's terms and names as a CSV spreadsheet or a TBX termbase, which the
glossary importer (CGL-88) reads back as they were."""

import codecs
import csv
import io

import pytest
from lxml import etree

import coglossa
from coglossa.export.glossary import glossary_csv, glossary_entries, glossary_tbx
from coglossa.glossary_import import merge_import, parse_glossary, plan_import
from coglossa.schema import Entity, GlossaryEntry, Guide

XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"

GUIDE = Guide(
    summary="A story.",
    style_guide="Plain.",
    glossary=[
        GlossaryEntry(
            term="Fin",
            rendering="The End",
            notes="the last screen",
            locked=True,
            forms=["Ends", "Ending"],
            source_forms=["Fins"],
            avoid=["Finish"],
        ),
        GlossaryEntry(term="pluie", rendering="rain"),
        # cells a spreadsheet would run as formulas
        GlossaryEntry(
            term="=SUM(A1)",
            rendering="@home",
            forms=["-minus", "+plus"],
            source_forms=["@at"],
            avoid=["=bad"],
            locked=True,
        ),
        GlossaryEntry(term="café <noir> & co", rendering="black “coffee”"),
    ],
    entities=[
        Entity(
            name="Marie",
            rendering="Mary",
            kind="person",
            locked=True,
            forms=["Mary's"],
            source_forms=["Mariette"],
        ),
        Entity(name="Paris", rendering="Paris", kind="place"),
        Entity(name="PLUIE", rendering="Rain", kind="other"),  # the term's key: left out
    ],
)


def _rows(data: bytes) -> list[list[str]]:
    assert data.startswith(codecs.BOM_UTF8)  # Excel reads the accents
    return list(csv.reader(io.StringIO(data.decode("utf-8-sig"), newline="")))


def _xml(data: bytes) -> etree._Element:
    return etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True))


def test_entries_are_the_terms_then_the_names_each_key_once():
    entries = glossary_entries(GUIDE, only_locked=False)
    assert [e.rendering for e in entries] == [
        "The End",
        "rain",
        "@home",
        "black “coffee”",
        "Mary",
        "Paris",
    ]
    locked = glossary_entries(GUIDE, only_locked=True)
    assert [e.rendering for e in locked] == ["The End", "@home", "Mary"]
    assert glossary_entries(Guide(summary="", style_guide=""), only_locked=False) == []


def test_the_csv_has_a_header_naming_the_languages_and_a_row_per_entry():
    rows = _rows(glossary_csv(glossary_entries(GUIDE, only_locked=False), "fr", "en"))
    assert rows[0] == ["fr", "en", "source forms", "forms", "avoid", "notes", "type", "locked"]
    assert rows[1] == [
        "Fin",
        "The End",
        "Fins",
        "Ends; Ending",
        "Finish",
        "the last screen",
        "term",
        "yes",
    ]
    assert rows[2] == ["pluie", "rain", "", "", "", "", "term", "no"]
    assert rows[5] == ["Marie", "Mary", "Mariette", "Mary's", "", "", "person", "yes"]
    assert rows[6][-2:] == ["place", "no"]
    assert len(rows) == 7


def test_csv_cells_that_would_start_a_formula_are_defused():
    rows = _rows(glossary_csv(glossary_entries(GUIDE, only_locked=True), "fr", "en"))
    assert rows[2][:5] == ["'=SUM(A1)", "'@home", "'@at", "'-minus; +plus", "'=bad"]


@pytest.mark.parametrize(
    ("source", "target", "header"),
    [
        (None, "en", ["term", "translation"]),  # the set's language is not known
        ("fr", "x-klingon", ["term", "translation"]),  # a code the importer can't name
        ("pt", "pt-BR", ["term", "translation"]),  # one language's code would name both
        ("fr_FR", "pt-br", ["fr_FR", "pt-br"]),
    ],
)
def test_the_csv_header_uses_words_where_codes_would_not_read_back(source, target, header):
    rows = _rows(glossary_csv([], source, target))
    assert rows == [[*header, "source forms", "forms", "avoid", "notes", "type", "locked"]]


def test_the_tbx_declares_both_languages():
    data = glossary_tbx(glossary_entries(GUIDE, only_locked=False), "fr", "en-gb", title="Novel")
    assert data.startswith(b"<?xml version='1.0' encoding='UTF-8'?>\n<!DOCTYPE martif SYSTEM")
    root = _xml(data)
    assert root.tag == "martif" and root.get("type") == "TBX-Basic"
    assert root.get(XML_LANG) == "fr"
    assert root.findtext("martifHeader/fileDesc/titleStmt/title") == "Novel"
    source_desc = root.findtext("martifHeader/fileDesc/sourceDesc/p")
    assert source_desc == f"Coglossa {coglossa.__version__}: French (fr) to English (en-GB)"
    entries = root.findall("text/body/termEntry")
    assert len(entries) == 6
    for entry in entries:
        assert [ls.get(XML_LANG) for ls in entry.findall("langSet")] == ["fr", "en-GB"]


def _terms(lang_set: etree._Element) -> list[tuple[str, dict[str, str]]]:
    return [
        (tig.findtext("term"), {n.get("type"): n.text for n in tig.findall("termNote")})
        for tig in lang_set.findall("tig")
    ]


def test_tbx_locked_entries_are_preferred_and_other_forms_admitted():
    root = _xml(glossary_tbx(glossary_entries(GUIDE, only_locked=False), "fr", "en", title="x"))
    fin, pluie, _, _, marie, _ = root.findall("text/body/termEntry")
    preferred = {"administrativeStatus": "preferredTerm-admn-sts"}
    admitted = {"administrativeStatus": "admittedTerm-admn-sts"}
    variant = {"termType": "variant", **admitted}
    source, target = fin.findall("langSet")
    assert _terms(source) == [("Fin", preferred), ("Fins", variant)]
    assert source.findtext("descrip[@type='definition']") == "the last screen"
    assert _terms(target) == [
        ("The End", preferred),
        ("Ends", variant),
        ("Ending", variant),
        ("Finish", {"administrativeStatus": "deprecatedTerm-admn-sts"}),
    ]
    assert [_terms(ls) for ls in pluie.findall("langSet")] == [
        [("pluie", admitted)],
        [("rain", admitted)],
    ]
    assert pluie.find(".//descrip") is None
    noun = {"partOfSpeech": "properNoun"}
    assert [_terms(ls) for ls in marie.findall("langSet")] == [
        [("Marie", {**noun, **preferred}), ("Mariette", {**noun, **variant})],
        [("Mary", {**noun, **preferred}), ("Mary's", {**noun, **variant})],
    ]


def test_tbx_without_a_known_source_language_says_so():
    root = _xml(glossary_tbx(glossary_entries(GUIDE, only_locked=True), None, "en", title="x"))
    assert root.get(XML_LANG) == "und"
    assert root.findtext("martifHeader/fileDesc/sourceDesc/p").endswith(
        ": an unknown language to English (en)"
    )
    assert {ls.get(XML_LANG) for ls in root.iter("langSet")} == {"und", "en"}


def test_tbx_drops_characters_xml_cannot_hold():
    entry = GlossaryEntry(term="a\x01b", rendering="c￾d")
    root = _xml(glossary_tbx([entry], "fr", "en", title="t\x02"))
    assert [t.text for t in root.iter("term")] == ["ab", "cd"]
    assert root.findtext(".//title") == "t"


def _round_trip(data: bytes, name: str, source: str | None, target: str) -> list[tuple]:
    parsed = parse_glossary(data, name, target_lang=target, source_lang=source)
    merged, counts = merge_import(
        None, plan_import(None, parsed.terms), lock_all=False, overwrite_conflicts=False
    )
    assert counts.added == len(merged.glossary)
    return [
        (g.term, g.rendering, g.forms, g.source_forms, g.avoid, g.notes) for g in merged.glossary
    ]


def _expected(entries, *, notes: bool) -> list[tuple]:
    return [
        (
            e.term if isinstance(e, GlossaryEntry) else e.name,
            e.rendering,
            e.forms,
            e.source_forms,
            e.avoid if isinstance(e, GlossaryEntry) else [],
            e.notes if notes and isinstance(e, GlossaryEntry) else "",
        )
        for e in entries
    ]


@pytest.mark.parametrize("only_locked", [False, True])
@pytest.mark.parametrize(("source", "known"), [("fr", "fr"), ("fr", None), (None, None)])
def test_an_import_of_the_csv_into_an_empty_guide_gives_the_same_entries(
    only_locked, source, known
):
    """The importer reads the file back: the terms, translations, forms, source forms and
    renderings to avoid, the defused cells as they were. A spreadsheet's notes column is not
    read, as for any spreadsheet (CGL-88)."""
    entries = glossary_entries(GUIDE, only_locked=only_locked)
    data = glossary_csv(entries, source, "en")
    assert _round_trip(data, "g.csv", known, "en") == _expected(entries, notes=False)


@pytest.mark.parametrize("only_locked", [False, True])
@pytest.mark.parametrize(("source", "known"), [("fr", "fr"), ("fr", None), (None, None)])
def test_an_import_of_the_tbx_into_an_empty_guide_gives_the_same_entries(
    only_locked, source, known
):
    """TBX keeps the notes too, as each entry's definition."""
    entries = glossary_entries(GUIDE, only_locked=only_locked)
    data = glossary_tbx(entries, source, "en", title="x")
    assert _round_trip(data, "g.tbx", known, "en") == _expected(entries, notes=True)
