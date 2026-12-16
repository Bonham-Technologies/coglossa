"""CGL-90: the XLIFF 2 file a CAT tool opens, and reading an edited one back."""

from pathlib import Path

import pytest
from lxml import etree

from coglossa.export.xliff import (
    COGLOSSA_NS,
    MAX_XLIFF_MB,
    XLIFF_NS,
    XliffError,
    passages,
    read_xliff,
    text_digest,
    xliff_bytes,
)
from coglossa.schema import Flag, FlagCode, KeepReason
from tests.export.conftest import make_report, make_span

# The XLIFF 2.1 core schema and the xml.xsd it imports, as OASIS publishes them (their source
# and copyright are in the files' opening comments), so validating needs no network.
SCHEMA = Path(__file__).parents[1] / "fixtures" / "xliff-2.1" / "xliff_core_2.0.xsd"
RUN = "6f1c1f0e-2b7a-4f7e-9a51-0d3f6b0f6a11"
X = f"{{{XLIFF_NS}}}"
BASE = f"{{{COGLOSSA_NS}}}base"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def validate(data: bytes) -> etree._Element:
    """Parses without fetching anything and validates against the vendored XLIFF 2.1 core XSD."""
    parser = etree.XMLParser(load_dtd=False, no_network=True, resolve_entities=False)
    root = etree.fromstring(data, parser)
    schema = etree.XMLSchema(etree.parse(str(SCHEMA), parser))
    assert schema.validate(root), schema.error_log.filter_from_errors()
    return root


def _units(root: etree._Element) -> list[dict]:
    return [
        {
            "id": unit.get("id"),
            "base": unit.get(BASE),
            "state": unit.find(f"{X}segment").get("state"),
            "source": unit.findtext(f"{X}segment/{X}source"),
            "target": unit.findtext(f"{X}segment/{X}target"),
            "notes": [(n.get("category"), n.text) for n in unit.iterfind(f"{X}notes/{X}note")],
        }
        for unit in root.iter(f"{X}unit")
    ]


def test_a_passage_left_as_written_is_a_unit_the_tool_must_not_translate():
    # CGL-175: code is offered to a translator as a plain unit unless the file says otherwise
    code = make_span("p2", "s2", "s2", "print('salut')")
    code.kept = KeepReason.CODE
    report = make_report(spans=[make_span("p1", "s1", "s1", "Chapter One"), code])
    root = validate(xliff_bytes(report, run_id=RUN, checked={}))  # the XLIFF 2.1 schema allows it
    assert [u.get("translate") for u in root.iter(f"{X}unit")] == [None, "no"]


def test_the_export_validates_and_has_one_unit_per_passage(report):
    data = xliff_bytes(report, run_id=RUN, checked={"p1": "Chapter One"})
    assert data.startswith(b"<?xml version='1.0' encoding='UTF-8'?>")
    root = validate(data)
    assert root.tag == f"{X}xliff"
    assert (root.get("version"), root.get("srcLang"), root.get("trgLang")) == ("2.1", "fr", "en")
    assert root.get(XML_SPACE) == "preserve"  # the line break in p2 survives
    [file] = root.findall(f"{X}file")
    assert (file.get("id"), file.get("original"), file.get("canResegment")) == (
        RUN,
        "story.txt",
        "no",
    )
    assert _units(root) == [
        {
            "id": "p1",
            "base": text_digest("Chapter One"),
            "state": "reviewed",  # a person checked exactly this text
            "source": "Chapitre un",
            "target": "Chapter One",
            "notes": [],
        },
        {
            "id": "p2",
            "base": text_digest("The cat sleeps.\nIt rains."),
            "state": "translated",
            "source": "Le chat dort. Il pleut.",
            "target": "The cat sleeps.\nIt rains.",
            # open flags only: the dismissed style flag is left out
            "notes": [
                ("low_meaning", "The meaning may have shifted: Meaning score 55 is below 70.")
            ],
        },
        {
            "id": "p3",
            "base": text_digest("The end <of> & world."),
            "state": "translated",
            "source": "Fin <du> & monde.",
            "target": "The end <of> & world.",
            "notes": [],
        },
    ]
    assert b"The end &lt;of&gt; &amp; world." in data


def test_a_passage_checked_with_other_text_is_not_reviewed_and_a_blank_one_is_initial():
    report = make_report(
        spans=[
            make_span("p1", "s1", "s1", "Chapter One"),
            make_span("p2", "s2", "s3", "  "),
            make_span("p3", "s4", "s4", "The end."),
        ]
    )
    root = validate(xliff_bytes(report, run_id=RUN, checked={"p1": "Chapter 1"}))
    units = _units(root)
    assert [u["state"] for u in units] == ["translated", "initial", "translated"]
    assert units[1]["target"] is None  # nothing to offer a translator


def test_characters_xml_cannot_hold_are_left_out_of_the_text_but_not_the_marker():
    text = "Chapter\x0cOne\x01"
    report = make_report(spans=[make_span("p1", "s1", "s4", text)])
    [unit] = _units(validate(xliff_bytes(report, run_id=RUN, checked={})))
    assert unit["target"] == "Chapter\nOne"
    assert unit["base"] == text_digest(text)  # what the passage said, as the import compares it


def test_an_unknown_language_code_is_undetermined():
    report = make_report(target_lang="not a language")
    root = validate(xliff_bytes(report, run_id=RUN, checked={}))
    assert root.get("trgLang") == "und"


def test_reading_back_the_export_gives_each_unit_its_text_and_marker(report):
    parsed = read_xliff(xliff_bytes(report, run_id=RUN, checked={}))
    assert parsed.run_id == RUN
    assert [(u.span_id, u.text, u.base) for u in parsed.units] == [
        ("p1", "Chapter One", text_digest("Chapter One")),
        ("p2", "The cat sleeps.\nIt rains.", text_digest("The cat sleeps.\nIt rains.")),
        ("p3", "The end <of> & world.", text_digest("The end <of> & world.")),
    ]


def _edited(report, edit) -> bytes:
    root = etree.fromstring(xliff_bytes(report, run_id=RUN, checked={}))
    edit(root)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8")


def test_a_cat_tools_markup_and_segmentation_are_read_as_text(report):
    def edit(root):
        unit = root.find(f".//{X}unit[@id='p1']")
        target = unit.find(f"{X}segment/{X}target")
        target.text = "Chap"
        mrk = etree.SubElement(target, f"{X}mrk", id="m1", type="comment", value="ok")
        mrk.text = "ter"
        mrk.tail = " 1"
        etree.SubElement(target, f"{X}cp", hex="0009")
        etree.SubElement(target, f"{X}ph", id="ph1")
        # a second segment and an ignorable without a target (its source counts)
        ignorable = etree.SubElement(unit, f"{X}ignorable")
        etree.SubElement(ignorable, f"{X}source").text = " "
        segment = etree.SubElement(unit, f"{X}segment", state="translated")
        etree.SubElement(segment, f"{X}source").text = "deux"
        etree.SubElement(segment, f"{X}target").text = "two"
        # p2 is untranslated: no target at all
        p2 = root.find(f".//{X}unit[@id='p2']/{X}segment")
        p2.remove(p2.find(f"{X}target"))
        # a tool may put units in groups
        file = root.find(f"{X}file")
        group = etree.SubElement(file, f"{X}group", id="g1")
        group.append(root.find(f".//{X}unit[@id='p3']"))

    parsed = read_xliff(_edited(report, edit))
    assert [(u.span_id, u.text) for u in parsed.units] == [
        ("p1", "Chapter 1\t two"),
        ("p2", None),
        ("p3", "The end <of> & world."),
    ]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"not xml", "isn't an XLIFF file"),
        (b"<html><body/></html>", "isn't an XLIFF file"),
        (
            b'<xliff xmlns="urn:oasis:names:tc:xliff:document:1.2" version="1.2"/>',
            "XLIFF 1.2",
        ),
        (
            b'<?xml version="1.0"?>\n<!DOCTYPE x [<!ENTITY a "aaaa">]>\n'
            b'<xliff xmlns="urn:oasis:names:tc:xliff:document:2.0" version="2.1">&a;</xliff>',
            "isn't an XLIFF file",
        ),
        (
            b'<xliff xmlns="urn:oasis:names:tc:xliff:document:2.0" version="2.1" srcLang="fr"/>',
            "one translation",
        ),
    ],
)
def test_a_file_that_is_not_a_coglossa_xliff_is_refused_in_plain_words(data, message):
    with pytest.raises(XliffError) as e:
        read_xliff(data)
    assert message in str(e.value)


def test_a_file_with_two_documents_is_refused(report):
    def edit(root):
        second = etree.fromstring(etree.tostring(root.find(f"{X}file")))
        second.set("id", "other")
        root.append(second)

    with pytest.raises(XliffError, match="one translation"):
        read_xliff(_edited(report, edit))


def test_a_unit_without_its_marker_is_refused_with_its_passage(report):
    def edit(root):
        for unit in root.iter(f"{X}unit"):
            if unit.get("id") != "p1":
                del unit.attrib[BASE]

    with pytest.raises(XliffError) as e:
        read_xliff(_edited(report, edit))
    assert "passages 2 and 3" in str(e.value) and "Download the file again" in str(e.value)


def test_a_repeated_unit_is_refused(report):
    def edit(root):
        root.find(f"{X}file").append(
            etree.fromstring(etree.tostring(root.find(f".//{X}unit[@id='p2']")))
        )

    with pytest.raises(XliffError, match="passage 2 more than once"):
        read_xliff(_edited(report, edit))


def test_a_file_over_the_limit_is_refused(monkeypatch, report):
    monkeypatch.setattr("coglossa.export.xliff.MAX_XLIFF_MB", 0)
    with pytest.raises(XliffError, match="larger than 0 MB"):
        read_xliff(xliff_bytes(report, run_id=RUN, checked={}))
    assert MAX_XLIFF_MB >= 1


def test_an_odd_but_well_formed_unit_reads_as_untranslated_or_plain_text():
    data = (
        f'<xliff xmlns="{XLIFF_NS}" xmlns:cg="{COGLOSSA_NS}" version="2.0" srcLang="fr">'
        f'<file id="{RUN}">'
        '<unit id="p1" cg:base="x"><notes><note>n</note></notes></unit>'
        '<unit id="p2" cg:base="y"><segment><source>a</source>'
        '<target>b<cp hex="zz"/>c</target></segment>'
        "<ignorable/></unit>"
        "</file></xliff>"
    ).encode()
    parsed = read_xliff(data)
    assert [(u.span_id, u.text) for u in parsed.units] == [("p1", None), ("p2", "bc")]


def test_passages_are_named_as_people_number_them():
    assert passages(["p2"]) == "passage 2"
    assert passages(["p2", "x"]) == "passages 2 and x"
    assert passages([f"p{n}" for n in range(1, 9)]) == "passages 1, 2, 3, 4, 5 and 3 more"


def test_passages_from_an_uploaded_file_are_named_once_and_cut_short():
    assert passages(["p2", "p2", "p2"]) == "passage 2"
    assert passages(["q" * 5000]) == "passage " + "q" * 19 + "…"
    assert passages([""]) == "passage (unnamed)"


def test_a_note_reads_as_the_web_app_words_the_flag_and_keeps_the_code_in_the_category():
    """CGL-185: no raw score or engine sentence in the note; the code only filters."""
    flag = Flag(
        code=FlagCode.LOW_MEANING,
        explanation="Meaning score 61.9 is below the 86 threshold. Wrong tense.",
        evidence={
            "meaning": 61.9,
            "threshold": 86,
            "judge_errors": [{"severity": "critical", "explanation": "Wrong tense."}],
        },
    )
    report = make_report(spans=[make_span("p1", "s1", "s1", "Chapter One", flags=[flag])])
    root = validate(xliff_bytes(report, run_id=RUN, checked={}))
    [note] = root.iter(f"{X}note")
    assert note.get("category") == "low_meaning"
    assert note.text == (
        "The meaning may have shifted: The checker rated the meaning 62 out of 100; "
        "passages under 86 get a second look. Wrong tense."
    )
    assert "61.9" not in note.text and "threshold" not in note.text


def test_flag_wording_matches_the_web_app_for_rounding_and_judge_notes():
    from coglossa.export.rows import flag_wording

    near = Flag(
        code=FlagCode.STYLE_DRIFT,
        explanation="x",
        evidence={"style": 85.6, "threshold": 86, "judge_errors": [{"explanation": "Stiff."}]},
    )
    assert flag_wording(near) == (
        "The style doesn't match the rest: The checker rated the style 85 out of 100; "
        "passages under 86 get a second look. Stiff."
    )
    plain = Flag(code=FlagCode.NUMBER_MISMATCH, explanation="3 became 4.")
    assert flag_wording(plain) == "A number doesn't match the original: 3 became 4."


def test_the_xliff_1_2_refusal_says_to_upload_the_downloaded_file_once():
    """CGL-180: one sentence, not the same instruction twice."""
    with pytest.raises(XliffError) as e:
        read_xliff(b'<xliff xmlns="urn:oasis:names:tc:xliff:document:1.2" version="1.2"/>')
    assert str(e.value) == (
        "This is an XLIFF 1.2 file, which Coglossa can't take back. "
        "Upload the XLIFF file you downloaded from Coglossa for this translation."
    )
