"""A translation tool's own XLIFF file as a document (CGL-195): XLIFF 1.2 and 2.x read unit by
unit (segment by segment), with inline codes as numbered tokens the literals check expects back,
units marked not to translate, locked or final left as written, the translations the file
already holds given to be checked (CGL-203), and DTDs, entities, Coglossa's own export and files
in other languages refused in plain words."""

import codecs

import pytest

from coglossa.export.xliff import xliff_bytes
from coglossa.ingest import registry, xliff
from coglossa.ingest.base import IngestError
from coglossa.schema import KeepReason
from coglossa.segment.segmenter import segment_document
from tests.export.conftest import make_report

XLIFF12 = """<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2" xmlns:mq="MQXliff">
  <file original="guide.docx" source-language="en-US" target-language="de-DE" datatype="plain">
    <header><note>Made in a translation tool</note></header>
    <body>
      <trans-unit id="1">
        <source>Click <g id="1">Save</g> to keep your work.</source>
      </trans-unit>
      <trans-unit id="2">
        <source>Press <x id="2"/> then <ph id="3">&lt;br/&gt;</ph> done.</source>
        <target state="new"/>
      </trans-unit>
      <trans-unit id="3" translate="no">
        <source>ACME Turbo</source>
      </trans-unit>
      <trans-unit id="4" mq:locked="locked">
        <source>Locked line.</source>
        <target>Gesperrte Zeile.</target>
      </trans-unit>
      <trans-unit id="5">
        <source>Approved line.</source>
        <target state="final">Freigegebene Zeile.</target>
      </trans-unit>
      <trans-unit id="6">
        <source>Already <g id="7">done</g>.</source>
        <target state="translated">Schon <g id="7">fertig</g>.</target>
        <alt-trans><source>Other</source><target>Andere</target></alt-trans>
      </trans-unit>
      <trans-unit id="7">
        <source>42</source>
      </trans-unit>
      <group id="g1" translate="no">
        <trans-unit id="8"><source>Inside a group not to translate.</source></trans-unit>
      </group>
      <trans-unit id="9">
        <source>First sentence. Second sentence.</source>
        <seg-source><mrk mtype="seg" mid="1">First sentence.</mrk> <mrk mtype="seg" mid="2">Second <g id="1">one</g>.</mrk></seg-source>
      </trans-unit>
    </body>
  </file>
</xliff>
"""  # noqa: E501

XLIFF20 = """<?xml version="1.0" encoding="UTF-8"?>
<xliff xmlns="urn:oasis:names:tc:xliff:document:2.0" version="2.0" srcLang="en" trgLang="fr">
  <file id="f1">
    <unit id="u1">
      <segment><source>Hello <pc id="1">world</pc><ph id="2"/>!</source></segment>
      <ignorable><source> </source></ignorable>
      <segment id="s2" state="final"><source>Done.</source><target>Fini.</target></segment>
    </unit>
    <unit id="u2" translate="no"><segment><source>Brand name</source></segment></unit>
    <unit id="u3"><segment state="translated"><source>Yes</source><target>Oui</target></segment></unit>
    <unit id="u4">
      <segment><source>Use <sc id="1"/>bold<ec startRef="1"/> and <mrk id="m1" translate="no">ACME</mrk> now.</source></segment>
    </unit>
  </file>
</xliff>
"""  # noqa: E501


def _ingest(tmp_path, text: str, name: str = "job.xlf", encoding: str = "utf-8"):
    path = tmp_path / name
    path.write_bytes(text.encode(encoding) if isinstance(text, str) else text)
    return registry.ingest_file(path)


def _rows(doc):
    return [
        (
            b.provenance.locator,
            b.text,
            b.provenance.keep,
            b.provenance.translation,
            b.provenance.literals,
        )
        for b in doc.blocks
    ]


def test_an_xliff_12_file_is_read_unit_by_unit(tmp_path):
    doc = _ingest(tmp_path, XLIFF12)
    assert doc.format == "xlf"
    assert _rows(doc) == [
        ("unit '1'", "Click ⟦1⟧Save⟦/1⟧ to keep your work.", None, None, ["⟦1⟧", "⟦/1⟧"]),
        ("unit '2'", "Press ⟦1⟧ then ⟦2⟧ done.", None, None, ["⟦1⟧", "⟦2⟧"]),
        ("unit '3'", "ACME Turbo", KeepReason.NO_TRANSLATE, None, []),
        ("unit '4'", "Locked line.", KeepReason.LOCKED, "Gesperrte Zeile.", []),
        ("unit '5'", "Approved line.", KeepReason.FINAL, "Freigegebene Zeile.", []),
        # a translation the file holds is given, to be checked (CGL-203); the target's code is
        # the source's, by its element and id: the same token
        ("unit '6'", "Already ⟦1⟧done⟦/1⟧.", None, "Schon ⟦1⟧fertig⟦/1⟧.", ["⟦1⟧", "⟦/1⟧"]),
        # unit 7 has no letters: no passage
        ("unit '8'", "Inside a group not to translate.", KeepReason.NO_TRANSLATE, None, []),
        ("unit '9', segment '1'", "First sentence.", None, None, []),
        ("unit '9', segment '2'", "Second ⟦1⟧one⟦/1⟧.", None, None, ["⟦1⟧", "⟦/1⟧"]),
    ]
    assert all(b.provenance.separate for b in doc.blocks)


def test_an_xliff_2_file_is_read_segment_by_segment(tmp_path):
    doc = _ingest(tmp_path, XLIFF20, name="job.xliff")
    assert doc.format == "xliff"
    assert _rows(doc) == [
        ("unit 'u1', segment 1", "Hello ⟦1⟧world⟦/1⟧⟦2⟧!", None, None, ["⟦1⟧", "⟦/1⟧", "⟦2⟧"]),
        ("unit 'u1', segment 's2'", "Done.", KeepReason.FINAL, "Fini.", []),
        ("unit 'u2'", "Brand name", KeepReason.NO_TRANSLATE, None, []),
        ("unit 'u3'", "Yes", None, "Oui", []),
        # a mark not to translate is a code: kept whole
        ("unit 'u4'", "Use ⟦1⟧bold⟦2⟧ and ⟦3⟧ now.", None, None, ["⟦1⟧", "⟦2⟧", "⟦3⟧"]),
    ]


@pytest.mark.parametrize("name", ["job.xlf", "job.xliff"])
def test_a_unit_of_several_sentences_is_one_passage(tmp_path, name):
    text = XLIFF20.replace("Yes", "One sentence. Another sentence! A third?")
    doc = _ingest(tmp_path, text, name=name)
    segments = segment_document(doc)
    assert len(segments) == len(doc.blocks)


def test_a_prefixed_namespace_and_utf16_are_read(tmp_path):
    text = (
        XLIFF20.replace("<xliff xmlns=", "<x:xliff xmlns:x=")
        .replace("</xliff>", "</x:xliff>")
        .replace("<file", "<x:file")
        .replace("</file>", "</x:file>")
    )
    for tag in ("unit", "segment", "source", "target", "ignorable", "pc", "ph", "sc", "ec", "mrk"):
        text = text.replace(f"<{tag} ", f"<x:{tag} ").replace(f"<{tag}>", f"<x:{tag}>")
        text = text.replace(f"</{tag}>", f"</x:{tag}>")
    text = text.replace('encoding="UTF-8"', 'encoding="UTF-16"')
    doc = _ingest(tmp_path, codecs.BOM_UTF16_LE + text.encode("utf-16-le"))
    assert [b.text for b in doc.blocks][0] == "Hello ⟦1⟧world⟦/1⟧⟦2⟧!"


def test_a_seg_source_unit_s_segments_are_given_or_new_by_their_own_marks(tmp_path):
    """CGL-203: a segment whose mark in the target has text is given; one whose mark is empty
    is translated."""
    text = XLIFF12.replace(
        "</seg-source>",
        '</seg-source><target><mrk mtype="seg" mid="1">Erster Satz.</mrk> '
        '<mrk mtype="seg" mid="2"/></target>',
    )
    rows = _rows(_ingest(tmp_path, text))
    assert rows[-2:] == [
        ("unit '9', segment '1'", "First sentence.", None, "Erster Satz.", []),
        ("unit '9', segment '2'", "Second ⟦1⟧one⟦/1⟧.", None, None, ["⟦1⟧", "⟦/1⟧"]),
    ]


UNMATCHED = "1 unit whose translation doesn't match its segments."


@pytest.mark.parametrize(
    "target",
    [
        # a mark for one segment only
        '<target><mrk mtype="seg" mid="1">Erster Satz.</mrk></target>',
        # a translation with no marks at all
        "<target>Erster Satz. Zweiter Satz.</target>",
        # marks, and text outside them
        '<target><mrk mtype="seg" mid="1">Erster Satz.</mrk> Und <mrk mtype="seg" mid="2"/>'
        "</target>",
        # a mark for a segment the seg-source doesn't have
        '<target><mrk mtype="seg" mid="1">Erster Satz.</mrk> <mrk mtype="seg" mid="2"/> '
        '<mrk mtype="seg" mid="3">Dritter.</mrk></target>',
        # a segment's mark twice
        '<target><mrk mtype="seg" mid="1">Erster Satz.</mrk> <mrk mtype="seg" mid="1">Noch '
        'einer.</mrk> <mrk mtype="seg" mid="2"/></target>',
        # the marks in another order
        '<target><mrk mtype="seg" mid="2"/> <mrk mtype="seg" mid="1">Erster Satz.</mrk></target>',
        # a code of the target's own around a mark
        '<target><g id="5"><mrk mtype="seg" mid="1">Erster Satz.</mrk></g> '
        '<mrk mtype="seg" mid="2"/></target>',
    ],
)
def test_a_translation_that_doesn_t_match_the_segments_is_left_out_and_counted(tmp_path, target):
    """CGL-203: which text translates which segment is unknown, so the unit is neither checked
    nor translated (and so never overwritten): it is left out, and the notice says so."""
    doc = _ingest(tmp_path, XLIFF12.replace("</seg-source>", f"</seg-source>{target}"))
    assert not [b for b in doc.blocks if b.provenance.locator.startswith("unit '9'")]
    assert doc.notices == [
        f"Some parts of this file couldn't be read, so they aren't translated: {UNMATCHED}"
    ]


def test_a_target_before_the_seg_source_is_left_out_too(tmp_path):
    text = XLIFF12.replace(
        "<seg-source>", "<target>Erster Satz. Zweiter Satz.</target><seg-source>"
    )
    doc = _ingest(tmp_path, text)
    assert not [b for b in doc.blocks if b.provenance.locator.startswith("unit '9'")]
    assert doc.notices[0].endswith(UNMATCHED)


def test_a_target_code_with_no_match_in_the_source_has_a_number_of_its_own(tmp_path):
    """CGL-203: a target's codes are the source's by element and id; one the source doesn't
    have gets a number of its own, which the literals check then flags."""
    text = XLIFF12.replace(
        '<source>Click <g id="1">Save</g> to keep your work.</source>',
        '<source>Click <g id="1">Save</g> to keep your work.</source>'
        '<target>Klicken Sie <g id="1">Sichern</g><x id="9"/>.</target>',
    )
    row = _rows(_ingest(tmp_path, text))[0]
    assert row == (
        "unit '1'",
        "Click ⟦1⟧Save⟦/1⟧ to keep your work.",
        None,
        "Klicken Sie ⟦1⟧Sichern⟦/1⟧⟦2⟧.",
        ["⟦1⟧", "⟦/1⟧"],
    )


def test_a_target_with_the_token_brackets_in_its_text_is_left_out_and_counted(tmp_path):
    text = XLIFF12.replace(
        '<target state="translated">Schon <g id="7">fertig</g>.</target>',
        '<target state="translated">Schon ⟦<g id="7">fertig</g>⟧.</target>',
    )
    doc = _ingest(tmp_path, text)
    assert "unit '6'" not in [b.provenance.locator for b in doc.blocks]
    assert doc.notices[0].endswith("1 unit with ⟦ or ⟧ in its text.")


SAME_12 = "<source>Same text.</source><target{attrs}>{text}</target>"


@pytest.mark.parametrize(
    ("attrs", "text", "given"),
    [
        # a copy of the source a tool prefilled, in a state that says it isn't translated
        (' state="new"', "Same text.", None),
        (' state="needs-translation"', " Same text. ", None),
        (' state="new"', "", None),  # an empty target
        # with no state, or another one, the same text is a translation to check
        ("", "Same text.", "Same text."),
        (' state="translated"', "Same text.", "Same text."),
        # a prefilled translation that isn't a copy is checked whatever its state
        (' state="new"', "Autre texte.", "Autre texte."),
        (' state="needs-translation"', "Autre texte.", "Autre texte."),
    ],
)
def test_an_xliff_12_target_copied_from_the_source_counts_as_untranslated(
    tmp_path, attrs, text, given
):
    unit = SAME_12.format(attrs=attrs, text=text)
    doc = _ingest(
        tmp_path,
        XLIFF12.replace("<source>ACME Turbo</source>", unit, 1).replace(' translate="no"', "", 1),
    )
    row = next(r for r in _rows(doc) if r[0] == "unit '3'")
    assert row[1:4] == ("Same text.", None, given)


@pytest.mark.parametrize(
    ("state", "text", "given"),
    [
        (' state="initial"', "Yes", None),
        (' state="initial"', "", None),
        ("", "Yes", "Yes"),  # no state: the same text is a translation to check
        (' state="translated"', "Yes", "Yes"),
        (' state="initial"', "Oui", "Oui"),
    ],
)
def test_an_xliff_2_target_copied_from_the_source_counts_as_untranslated(
    tmp_path, state, text, given
):
    unit = f"<segment{state}><source>Yes</source><target>{text}</target></segment>"
    doc = _ingest(
        tmp_path,
        XLIFF20.replace(
            '<segment state="translated"><source>Yes</source><target>Oui</target></segment>', unit
        ),
        name="job.xliff",
    )
    row = next(r for r in _rows(doc) if r[0] == "unit 'u3'")
    assert row[1:4] == ("Yes", None, given)


def test_a_unit_with_the_token_brackets_in_its_text_is_left_out_and_counted(tmp_path):
    text = XLIFF12.replace("ACME Turbo", "ACME ⟦Turbo⟧").replace(' translate="no"', "", 1)
    doc = _ingest(tmp_path, text)
    assert "unit '3'" not in [b.provenance.locator for b in doc.blocks]
    assert doc.notices == [
        "Some parts of this file couldn't be read, so they aren't translated: "
        "1 unit with ⟦ or ⟧ in its text."
    ]


def test_the_languages_are_read_from_the_file():
    assert xliff.languages(XLIFF12.encode(), "job.xlf") == ("en-US", "de-DE")
    assert xliff.languages(XLIFF20.encode(), "job.xlf") == ("en", "fr")
    # XLIFF 1.2 may leave the target language out
    no_target = XLIFF12.replace(' target-language="de-DE"', "")
    assert xliff.languages(no_target.encode(), "job.xlf") == ("en-US", None)


def test_files_in_different_languages_are_refused():
    two = XLIFF12.replace(
        "</file>",
        '</file><file original="b" source-language="en-US" target-language="fr-FR" '
        'datatype="plain"><body/></file>',
    )
    with pytest.raises(IngestError, match="more than one pair of languages"):
        xliff.languages(two.encode(), "job.xlf")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (
            '<?xml version="1.0"?>\n<!DOCTYPE xliff [<!ENTITY x "y">]>\n'
            + XLIFF12.split("\n", 1)[1],
            "document type or entity declaration",
        ),
        (
            XLIFF12.replace("<body>", '<body><!ENTITY a "b">'),
            "document type or entity declaration",
        ),
        (XLIFF12.replace("Locked line.", "Locked &secret; line."), "not a readable XLIFF file"),
        (XLIFF12.replace("</xliff>", ""), "not a readable XLIFF file"),
        (XLIFF12.replace('version="1.2"', 'version="1.1"'), "XLIFF 1.2 or 2"),
        (XLIFF20.replace(' trgLang="fr"', ""), "doesn't say which language"),
        (XLIFF20.replace(' srcLang="en"', ""), "doesn't say which language"),
        ("<root><data/></root>", "not an XLIFF file"),
        (XLIFF12.replace('encoding="UTF-8"', 'encoding="ISO-8859-1"'), "re-save it as UTF-8"),
    ],
)
def test_unreadable_xliff_is_refused_in_plain_words(tmp_path, text, message):
    with pytest.raises(IngestError, match=message):
        _ingest(tmp_path, text)


def test_coglossa_s_own_xliff_is_told_apart_from_a_translation_tool_s(tmp_path):
    report = make_report()
    own = xliff_bytes(report, run_id="2f1e0c1a-6a7b-4a43-9a52-8f8e4a6b7c11", checked={})
    with pytest.raises(IngestError, match="Bring back edits"):
        _ingest(tmp_path, own)
    # a tool that dropped Coglossa's namespace still leaves the run's file as it was made
    stripped = own.replace(b' xmlns:cg="urn:coglossa:xliff:1"', b"")
    stripped = stripped.replace(b"cg:base", b"base")
    with pytest.raises(IngestError, match="Bring back edits"):
        _ingest(tmp_path, stripped)


def test_a_file_with_nothing_left_to_translate_says_why(tmp_path):
    # a translation to check is something to do (CGL-203): here every unit is final or not to
    # translate
    text = (
        XLIFF20.replace('<unit id="u4">', '<unit id="u4" translate="no">')
        .replace("<segment><source>Hello", '<segment state="final"><source>Hello')
        .replace('state="translated"', 'state="final"')
    )
    with pytest.raises(IngestError, match="every unit is final, locked or marked not to"):
        _ingest(tmp_path, text)


def test_an_xliff_file_too_large_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr("coglossa.ingest.strings.MAX_STRING_FILE_BYTES", 100)
    with pytest.raises(IngestError, match="too large"):
        _ingest(tmp_path, XLIFF12)


EDGES = """<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2"
    xmlns:sdl="http://sdl.com/FileTypes/SdlXliff/1.0" xmlns:o="urn:other">
<file original="a" source-language="en" target-language="de" datatype="plain"><body>
<trans-unit id="a">
<source>One. Two. Three.</source>
<seg-source><mrk mtype="seg" mid="1">One.</mrk> <mrk mtype="seg" mid="2">Two.</mrk> <mrk mtype="seg" mid="3">Three.</mrk></seg-source>
<note>A note to the translator.</note>
<sdl:seg-defs><sdl:seg id="1" locked="true"/><sdl:seg id="3" conf="ApprovedSignOff"><sdl:value key="k">v</sdl:value></sdl:seg></sdl:seg-defs>
<o:extra>Not read.</o:extra>
</trans-unit>
<trans-unit id="b"><source>Tap <ph id="1">&lt;b&gt;<sub>bold</sub></ph><g id="2"/> <o:span>x</o:span> now<!-- c --><?pi x?>.</source></trans-unit>
<trans-unit id="c"><target>Only a target.</target></trans-unit>
</body></file></xliff>
"""  # noqa: E501


def test_trados_segments_codes_inside_codes_comments_and_other_markup(tmp_path):
    assert [(loc, text, keep) for loc, text, keep, _, _ in _rows(_ingest(tmp_path, EDGES))] == [
        ("unit 'a', segment '1'", "One.", KeepReason.LOCKED),
        ("unit 'a', segment '2'", "Two.", None),
        ("unit 'a', segment '3'", "Three.", KeepReason.FINAL),
        # a code holding text, an empty pair, another namespace's element, a comment and a
        # processing instruction are each a code kept whole; a unit with no source is none
        ("unit 'b'", "Tap ⟦1⟧⟦2⟧ ⟦3⟧ now⟦4⟧⟦5⟧.", None),
    ]


def test_xliff_2_2_with_notes_and_original_data(tmp_path):
    text = (
        '<xliff xmlns="urn:oasis:names:tc:xliff:document:2.2" version="2.2" srcLang="en" '
        'trgLang="de"><file id="f"><notes><note>n</note></notes><unit id="u"><notes><note>x'
        '</note></notes><segment><source>Hi there</source><o:x xmlns:o="urn:o"/></segment>'
        '<originalData><data id="d">x</data></originalData></unit></file></xliff>'
    )
    assert [b.text for b in _ingest(tmp_path, text).blocks] == ["Hi there"]


def test_deep_nesting_a_missing_source_language_and_size_are_refused(monkeypatch):
    with pytest.raises(IngestError, match="doesn't say which language"):
        xliff.languages(XLIFF12.replace(' source-language="en-US"', "").encode(), "j.xlf")
    monkeypatch.setattr(xliff, "MAX_DEPTH", 4)
    with pytest.raises(IngestError, match="more than 4 deep"):
        xliff.languages(XLIFF12.encode(), "j.xlf")
    monkeypatch.setattr("coglossa.ingest.strings.MAX_STRING_FILE_BYTES", 100)
    with pytest.raises(IngestError, match="too large"):
        xliff.languages(XLIFF12.encode(), "j.xlf")


def test_the_parser_itself_refuses_a_declaration():
    """Behind the check on the text: the parser's own handlers refuse one too."""
    with pytest.raises(IngestError, match="document type or entity declaration"):
        xliff._Scanner(b"", "j.xlf").run('<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>')
    assert xliff.is_xliff("Job.XLF") and not xliff.is_xliff("job.sdlxliff")


SDLXLIFF = """<?xml version="1.0" encoding="utf-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2" xmlns:sdl="http://sdl.com/FileTypes/SdlXliff/1.0">
<file original="a.docx" source-language="en-US" target-language="de-DE" datatype="x-sdlfilterframework2"><body>
<trans-unit id="u1"><source><g id="1">One. Two. Three.</g></source><seg-source><g id="1"><mrk mtype="seg" mid="1">One.</mrk> <mrk mtype="seg" mid="2">Two.</mrk> <mrk mtype="seg" mid="3">Three.</mrk></g></seg-source><target><g id="1"><mrk mtype="seg" mid="1"/> <mrk mtype="seg" mid="2"></mrk> <mrk mtype="seg" mid="3"/></g></target>
<sdl:seg-defs><sdl:seg id="1"/><sdl:seg id="2" locked="true"/><sdl:seg id="3" conf="Draft"/></sdl:seg-defs></trans-unit>
</body></file></xliff>
"""  # noqa: E501


def test_a_trados_target_of_empty_segment_marks_inside_a_code_is_no_translation(tmp_path):
    # Trados writes an untranslated unit's target as its segments' empty marks, often inside
    # the paragraph's own code: each segment is still a passage to translate
    assert [
        (loc, text, keep, shown) for loc, text, keep, shown, _ in _rows(_ingest(tmp_path, SDLXLIFF))
    ] == [
        ("unit 'u1', segment '1'", "One.", None, None),
        ("unit 'u1', segment '2'", "Two.", KeepReason.LOCKED, None),
        ("unit 'u1', segment '3'", "Three.", None, None),
    ]
    # one segment with a translation: that segment is given, the others are as they were
    filled = SDLXLIFF.replace('<mrk mtype="seg" mid="1"/>', '<mrk mtype="seg" mid="1">Eins.</mrk>')
    parts = xliff.scan(filled.encode(), "job.xlf").parts
    assert [(p.keep, p.target_text) for p in parts] == [
        (None, "Eins."),
        (KeepReason.LOCKED, None),
        (None, None),
    ]
