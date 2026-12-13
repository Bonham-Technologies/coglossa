"""The XLIFF download (CGL-195): the translation tool's own file with its targets filled in,
every byte outside them as it was, inline codes as the original wrote them, and units left as
written untouched; a translation the file held is written only when a person edits it
(CGL-203)."""

import codecs
import hashlib

import pytest
from lxml import etree

from coglossa.export.office import ExportError
from coglossa.export.xliff import read_xliff, xliff_bytes
from coglossa.export.xliff_file import translated_xliff
from coglossa.ingest import registry
from coglossa.schema import KeepReason, Revision, RevisionSource
from tests.export.conftest import translated_report
from tests.ingest.test_xliff import XLIFF12, XLIFF20


def _report(tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data)
    doc = registry.ingest_file(path)
    return translated_report(doc.blocks, data, fmt=doc.format, name=path.stem), doc


def _with(report, texts):
    """`report` with the passage of each block named in `texts` saying that text."""
    by_seg = {s.id: s.block_id for s in report.segments}
    spans = [
        s.model_copy(update={"text": texts.get(by_seg[s.start], s.text)}) for s in report.spans
    ]
    return report.model_copy(update={"spans": spans})


def test_an_xliff_12_file_comes_back_with_its_targets_filled_in(tmp_path):
    original = XLIFF12.encode()
    report, _ = _report(tmp_path, "job.xlf", original)
    got = translated_xliff(report, original).decode("utf-8")
    expected = (
        XLIFF12.replace(
            '<source>Click <g id="1">Save</g> to keep your work.</source>',
            '<source>Click <g id="1">Save</g> to keep your work.</source>'
            '<target>[en] Click <g id="1">Save</g> to keep your work.</target>',
        )
        .replace(
            '<target state="new"/>',
            '<target state="new">[en] Press <x id="2"/> then <ph id="3">&lt;br/&gt;</ph> '
            "done.</target>",
        )
        .replace(
            "</seg-source>",
            '</seg-source><target><mrk mtype="seg" mid="1">[en] First sentence.</mrk> '
            '<mrk mtype="seg" mid="2">[en] Second <g id="1">one</g>.</mrk></target>',
        )
    )
    # units 3, 4, 5, 6 and 8 are left as written, unit 7 has no letters: all as they were
    assert got == expected


def test_an_xliff_2_file_comes_back_with_its_targets_filled_in(tmp_path):
    original = XLIFF20.encode()
    report, _ = _report(tmp_path, "job.xliff", original)
    got = translated_xliff(report, original).decode("utf-8")
    assert got == XLIFF20.replace(
        '<source>Hello <pc id="1">world</pc><ph id="2"/>!</source>',
        '<source>Hello <pc id="1">world</pc><ph id="2"/>!</source>'
        '<target>[en] Hello <pc id="1">world</pc><ph id="2"/>!</target>',
    ).replace(
        '<source>Use <sc id="1"/>bold<ec startRef="1"/> and <mrk id="m1" '
        'translate="no">ACME</mrk> now.</source>',
        '<source>Use <sc id="1"/>bold<ec startRef="1"/> and <mrk id="m1" '
        'translate="no">ACME</mrk> now.</source>'
        '<target>[en] Use <sc id="1"/>bold<ec startRef="1"/> and <mrk id="m1" '
        'translate="no">ACME</mrk> now.</target>',
    )


def test_spaces_at_a_unit_s_ends_and_awkward_text_are_kept(tmp_path):
    original = XLIFF20.replace(
        "<source>Yes</source><target>Oui</target>", "<source>  Yes </source>"
    )
    original = original.replace('state="translated"', "").encode()
    report, doc = _report(tmp_path, "job.xlf", original)
    block = next(b for b in doc.blocks if b.provenance.locator == "unit 'u3'")
    got = translated_xliff(_with(report, {block.id: "Oui & <non> ]]>"}), original).decode()
    assert "<source>  Yes </source><target>  Oui &amp; &lt;non&gt; ]]&gt; </target>" in got


TOKENS = """<?xml version="1.0" encoding="UTF-8"?>
<xliff xmlns="urn:oasis:names:tc:xliff:document:2.0" version="2.1" srcLang="en" trgLang="de">
<file id="f"><unit id="t"><segment><source><pc id="1">A</pc> <pc id="2">B</pc> <ph id="3"/></source></segment></unit></file>
</xliff>
"""  # noqa: E501
_SOURCE = '<source><pc id="1">A</pc> <pc id="2">B</pc> <ph id="3"/></source>'


@pytest.mark.parametrize(
    ("translation", "target"),
    [
        # in another order, as a translation may put them: as they are
        ("⟦3⟧ ⟦2⟧b⟦/2⟧ ⟦1⟧a⟦/1⟧", '<ph id="3"/> <pc id="2">b</pc> <pc id="1">a</pc>'),
        # pairs crossing: the one closed out of turn loses its tags and is added at the end
        ("⟦1⟧x ⟦2⟧y⟦/1⟧ z⟦/2⟧ ⟦3⟧", 'x <pc id="2">y z</pc> <ph id="3"/><pc id="1"></pc>'),
        # reversed, repeated and invented tokens; nothing raw is written
        ("⟦/1⟧a⟦1⟧ ⟦2⟧b⟦/2⟧ ⟦3⟧⟦3⟧⟦9⟧⟦/3⟧", 'a <pc id="2">b</pc> <ph id="3"/><pc id="1"></pc>'),
        # every code lost: each added once at the end, in the original's order
        ("plain", 'plain<pc id="1"></pc><pc id="2"></pc><ph id="3"/>'),
    ],
)
def test_broken_codes_still_give_valid_xliff_with_each_code_once(tmp_path, translation, target):
    original = TOKENS.encode()
    report, doc = _report(tmp_path, "job.xlf", original)
    got = translated_xliff(_with(report, {doc.blocks[0].id: translation}), original).decode()
    assert got == TOKENS.replace(_SOURCE, f"{_SOURCE}<target>{target}</target>")


def test_utf16_and_a_prefixed_namespace_come_back_as_they_were(tmp_path):
    text = TOKENS.replace('encoding="UTF-8"', 'encoding="UTF-16"').replace(
        '<xliff xmlns="', '<x:xliff xmlns:x="'
    )
    for tag in ("file", "unit", "segment", "source", "pc", "ph"):
        text = text.replace(f"<{tag}", f"<x:{tag}").replace(f"</{tag}>", f"</x:{tag}>")
    text = text.replace("</xliff>", "</x:xliff>")
    original = codecs.BOM_UTF16_BE + text.encode("utf-16-be")
    report, _ = _report(tmp_path, "job.xlf", original)
    got = translated_xliff(report, original)
    assert got.startswith(codecs.BOM_UTF16_BE)
    source = _SOURCE.replace("<", "<x:").replace("<x:/", "</x:")
    target = source.replace("source>", "target>").replace("<x:target>", "<x:target>[en] ")
    assert got.decode("utf-16") == text.replace(source, source + target)


def test_an_existing_empty_target_with_spaces_is_filled(tmp_path):
    original = TOKENS.replace("</source>", '</source><target state="initial">  </target>').encode()
    report, _ = _report(tmp_path, "job.xlf", original)
    got = translated_xliff(report, original).decode()
    assert '<target state="initial">[en] <pc id="1">A</pc>' in got


def test_another_format_or_file_is_refused(tmp_path):
    original = XLIFF20.encode()
    report, _ = _report(tmp_path, "job.xlf", original)
    with pytest.raises(ExportError, match="the stored copy"):
        translated_xliff(report, original + b" ")
    other = report.model_copy(
        update={"document": report.document.model_copy(update={"format": "resx"})}
    )
    with pytest.raises(ExportError, match="only a translation of an XLIFF file"):
        translated_xliff(other, original)
    moved = [
        b.model_copy(update={"provenance": b.provenance.model_copy(update={"locator": "x"})})
        for b in report.blocks
    ]
    with pytest.raises(ExportError, match="does not match"):
        translated_xliff(report.model_copy(update={"blocks": moved}), original)


def test_coglossa_s_own_xliff_of_such_a_run_keeps_the_tokens_as_text(tmp_path):
    """CGL-90 on a run of an XLIFF file: the tokens are text, and come back as they went."""
    original = XLIFF20.encode()
    report, _ = _report(tmp_path, "job.xlf", original)
    run_id = "2f1e0c1a-6a7b-4a43-9a52-8f8e4a6b7c11"
    back = read_xliff(xliff_bytes(report, run_id=run_id, checked={}))
    assert back.units[0].text == "[en] Hello ⟦1⟧world⟦/1⟧⟦2⟧!"


def test_a_segment_left_as_written_keeps_its_text_in_the_new_target(tmp_path):
    from tests.ingest.test_xliff import EDGES

    original = EDGES.encode()
    report, _ = _report(tmp_path, "job.xlf", original)
    got = translated_xliff(report, original).decode()
    assert got == EDGES.replace(
        "</seg-source>",
        '</seg-source><target><mrk mtype="seg" mid="1">One.</mrk> <mrk mtype="seg" mid="2">'
        '[en] Two.</mrk> <mrk mtype="seg" mid="3">Three.</mrk></target>',
    ).replace(
        "now<!-- c --><?pi x?>.</source>",
        'now<!-- c --><?pi x?>.</source><target>[en] Tap <ph id="1">&lt;b&gt;<sub>bold</sub>'
        '</ph><g id="2"/> <o:span>x</o:span> now<!-- c --><?pi x?>.</target>',
    )


def test_a_trados_target_of_empty_segment_marks_is_filled_in_place(tmp_path):
    from tests.ingest.test_xliff import SDLXLIFF

    original = SDLXLIFF.encode()
    report, _ = _report(tmp_path, "job.xlf", original)
    got = translated_xliff(report, original).decode()
    # the segments' marks and the code around them as the seg-source has them; the locked
    # segment keeps what its mark in the target held (nothing), not the original's text
    assert got == SDLXLIFF.replace(
        '<target><g id="1"><mrk mtype="seg" mid="1"/> <mrk mtype="seg" mid="2"></mrk> '
        '<mrk mtype="seg" mid="3"/></g></target>',
        '<target><g id="1"><mrk mtype="seg" mid="1">[en] One.</mrk> <mrk mtype="seg" mid="2">'
        '</mrk> <mrk mtype="seg" mid="3">[en] Three.</mrk></g></target>',
    )


def _edited(report, texts):
    """`report` with a person's edit (CGL-203) of the passage of each block named in `texts`."""
    report = _with(report, texts)
    by_seg = {s.id: s.block_id for s in report.segments}
    revisions = [
        Revision(span_id=s.id, source=RevisionSource.USER, before="", after=s.text, reason="")
        for s in report.spans
        if by_seg[s.start] in texts
    ]
    return report.model_copy(update={"revisions": revisions})


def _block(doc, locator):
    return next(b for b in doc.blocks if b.provenance.locator == locator)


HELD = """<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">
<file original="a" source-language="en" target-language="de" datatype="plain"><body>
<trans-unit id="1"><source>Already <g id="7">done</g>.</source><target state="translated">  Schon <g id="7" ctype="bold">fertig</g><x id="9"/>. </target></trans-unit>
<trans-unit id="2"><source>New line.</source></trans-unit>
</body></file></xliff>
"""  # noqa: E501
_HELD_TARGET = (
    '<target state="translated">  Schon <g id="7" ctype="bold">fertig</g><x id="9"/>. </target>'
)


def test_a_translation_the_file_held_is_untouched_unless_a_person_edits_it(tmp_path):
    """CGL-203: a unit's own translation is checked, and the download leaves it as the file had
    it, whatever its passage says, until a person edits it."""
    original = HELD.encode()
    report, doc = _report(tmp_path, "job.xlf", original)
    held = _block(doc, "unit '1'")
    assert held.provenance.translation == "Schon ⟦1⟧fertig⟦/1⟧⟦2⟧."
    got = translated_xliff(_with(report, {held.id: "Ganz anders."}), original).decode()
    assert got == HELD.replace(
        "<source>New line.</source>", "<source>New line.</source><target>[en] New line.</target>"
    )
    # a person's edit back to the file's own text changes nothing either
    same = _edited(report, {held.id: held.provenance.translation})
    assert translated_xliff(same, original).decode() == got


def test_a_person_s_edit_of_a_translation_the_file_held_is_written_with_its_codes(tmp_path):
    """CGL-203: the edit goes in the target, with the target's own codes (one the source
    doesn't have included) and the spaces at its ends."""
    original = HELD.encode()
    report, doc = _report(tmp_path, "job.xlf", original)
    held = _block(doc, "unit '1'")
    edited = _edited(report, {held.id: "Schon ⟦1⟧erledigt⟦/1⟧⟦2⟧!"})
    got = translated_xliff(edited, original).decode()
    assert (
        '<target state="translated">  Schon <g id="7" ctype="bold">erledigt</g><x id="9"/>! '
        "</target>"
    ) in got


@pytest.mark.parametrize(
    ("translation", "target"),
    [
        # a pair reversed loses its tags; the code still missing is added at the end
        ("Schon ⟦/1⟧erledigt⟦1⟧.", 'Schon erledigt.<g id="7" ctype="bold"></g>'),
        # a token neither has is left out; the target's own code, dropped, is not added back
        ("Schon ⟦1⟧erledigt⟦/1⟧⟦5⟧.", 'Schon <g id="7" ctype="bold">erledigt</g>.'),
    ],
)
def test_an_edit_with_broken_codes_is_still_valid_xliff(tmp_path, translation, target):
    original = HELD.encode()
    report, doc = _report(tmp_path, "job.xlf", original)
    held = _block(doc, "unit '1'")
    got = translated_xliff(_edited(report, {held.id: translation}), original).decode()
    assert f'<target state="translated">  {target} </target>' in got
    etree.fromstring(got.encode())


def test_a_unit_s_segments_given_and_new_are_each_written_or_kept(tmp_path):
    from tests.ingest.test_xliff import SDLXLIFF

    original = SDLXLIFF.replace(
        '<mrk mtype="seg" mid="1"/>', '<mrk mtype="seg" mid="1">Eins.</mrk>'
    ).encode()
    report, _ = _report(tmp_path, "job.xlf", original)
    got = translated_xliff(report, original).decode()
    # the given segment keeps the file's translation, the locked one its empty mark, and the
    # new one is filled in
    assert (
        '<target><g id="1"><mrk mtype="seg" mid="1">Eins.</mrk> <mrk mtype="seg" mid="2"></mrk> '
        '<mrk mtype="seg" mid="3">[en] Three.</mrk></g></target>'
    ) in got


def test_a_run_from_before_cgl_203_keeps_the_file_s_translation(tmp_path):
    """A document stored before CGL-203 kept such a unit as already translated: a person's edit
    of it still doesn't reach the file, which comes back byte for byte."""
    original = HELD.replace('<trans-unit id="2"><source>New line.</source></trans-unit>\n', "")
    original = original.encode()
    report, doc = _report(tmp_path, "job.xlf", original)
    held = _block(doc, "unit '1'")
    old = held.model_copy(
        update={"provenance": held.provenance.model_copy(update={"keep": KeepReason.TRANSLATED})}
    )
    report = report.model_copy(update={"blocks": [old]})
    edited = _edited(report, {held.id: "Ganz anders."})
    assert translated_xliff(edited, original) == original


_UNMARKED = """<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">
<file original="a" source-language="en" target-language="de" datatype="plain"><body>
<trans-unit id="1"><source>One. Two.</source><seg-source><mrk mtype="seg" mid="1">One.</mrk> <mrk mtype="seg" mid="2">Two.</mrk></seg-source><target>Eins. Zwei.</target></trans-unit>
<trans-unit id="2"><source>Bad.</source><target>Schlecht ⟦1⟧.</target></trans-unit>
<trans-unit id="3"><source>New line.</source></trans-unit>
</body></file></xliff>
"""  # noqa: E501


def test_a_run_from_before_cgl_203_with_units_now_left_out_still_downloads(tmp_path):
    """A document stored before CGL-203 has blocks, kept as already translated, for the units
    CGL-203 leaves out (a target not one mark per segment; ⟦ or ⟧ only in the target): the
    download still matches it, leaves those units as they were and fills in the rest."""
    original = _UNMARKED.encode()
    bare = _UNMARKED.replace("<target>Eins. Zwei.</target>", "")
    bare = bare.replace("<target>Schlecht ⟦1⟧.</target>", "")
    report, doc = _report(tmp_path, "job.xlf", bare.encode())
    blocks = []
    for b in doc.blocks:
        if b.provenance.locator.startswith(("unit '1'", "unit '2'")):
            old = b.provenance.model_copy(update={"keep": KeepReason.TRANSLATED})
            b = b.model_copy(update={"provenance": old})
        blocks.append(b)
    document = report.document.model_copy(update={"sha256": hashlib.sha256(original).hexdigest()})
    report = report.model_copy(update={"blocks": blocks, "document": document})
    got = translated_xliff(report, original).decode()
    assert got == _UNMARKED.replace(
        "<source>New line.</source>", "<source>New line.</source><target>[en] New line.</target>"
    )


@pytest.mark.parametrize(
    "target",
    [
        '<mrk mtype="seg" mid="1">Eins.</mrk> <mrk mtype="seg" mid="2"/> '
        '<mrk mtype="seg" mid="3">Drei.</mrk>',
        '<mrk mtype="seg" mid="1">Eins.</mrk> <mrk mtype="seg" mid="1">Uno.</mrk> '
        '<mrk mtype="seg" mid="2"/>',
        '<g id="5"><mrk mtype="seg" mid="1">Eins.</mrk></g> <mrk mtype="seg" mid="2"/>',
    ],
)
def test_a_target_that_doesn_t_match_its_segments_comes_back_as_it_was(tmp_path, target):
    """CGL-203: a unit whose target holds a mark the seg-source lacks, a mark twice, or a code
    of its own around the marks is left out, so the download never rebuilds that target from
    the seg-source (which would drop what lies outside the segments' marks); the other units
    are filled in, and that one comes back byte for byte."""
    text = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">'
        '<file original="a" source-language="en" target-language="de" datatype="plain"><body>'
        '<trans-unit id="1"><source>One. Two.</source><seg-source><mrk mtype="seg" mid="1">One.'
        '</mrk> <mrk mtype="seg" mid="2">Two.</mrk></seg-source>'
        f"<target>{target}</target></trans-unit>"
        '<trans-unit id="2"><source>New line.</source></trans-unit>'
        "</body></file></xliff>"
    )
    original = text.encode()
    report, doc = _report(tmp_path, "job.xlf", original)
    assert [b.provenance.locator for b in doc.blocks] == ["unit '2'"]
    got = translated_xliff(report, original).decode()
    assert got == text.replace(
        "<source>New line.</source>", "<source>New line.</source><target>[en] New line.</target>"
    )
