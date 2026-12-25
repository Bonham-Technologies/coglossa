"""The JSON and RESX downloads (CGL-163): the same file, with each string's translation in
place; the shape, keys, numbers and every non-string resource as they were."""

import codecs
import json
import math
from datetime import UTC, datetime

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from lxml import etree

from coglossa.export.kept import kept_notices
from coglossa.export.office import ExportError
from coglossa.export.strings import translated_json, translated_resx
from coglossa.ingest import registry
from coglossa.ingest.base import IngestError
from coglossa.ingest.jsonfile import JsonIngestor
from coglossa.ingest.strings import ends, translatable
from coglossa.pipeline import RunOptions, run_document
from coglossa.schema import FlagCode, Report
from tests._timing import assert_scales_linearly
from tests.export.conftest import halved, make_span, translated_report
from tests.ingest.test_strings import APP_JSON, RESX


def _report(tmp_path, name, data, fmt):
    path = tmp_path / name
    path.write_bytes(data)
    doc = registry.ingest_file(path)
    return translated_report(doc.blocks, data, fmt=fmt, name=path.stem), doc


def _shape(value):
    """`value` with each string that is translated put as "T", every other leaf as it is."""
    if isinstance(value, dict):
        return {k: _shape(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_shape(v) for v in value]
    if isinstance(value, str) and translatable(ends(value)[1]):
        return "T"
    if isinstance(value, float) and math.isnan(value):
        return "NaN"
    return value


def _pairs(text):
    """The file read with every key it has, duplicates too, in order."""
    return json.loads(text, object_pairs_hook=lambda kv: [("obj", k, v) for k, v in kv])


def _pair_shape(value):
    if isinstance(value, list) and value and isinstance(value[0], tuple):
        return [(k, _pair_shape(v)) for _, k, v in value]
    if isinstance(value, list):
        return [_pair_shape(v) for v in value]
    return _shape(value)


def test_a_json_file_comes_back_with_only_its_strings_changed(tmp_path):
    report, _ = _report(tmp_path, "en.json", APP_JSON.encode(), "json")
    got = translated_json(report, APP_JSON.encode()).decode("utf-8")
    assert got == APP_JSON.replace('"My notes"', '"[en] My notes"').replace(
        '" Open a file "',
        '" [en] Open a file "',  # its spaces stay at its ends
    ).replace('"Save {0} of {1}"', '"[en] Save {0} of {1}"').replace(
        '"Delete %s?"', '"[en] Delete %s?"'
    ).replace('"Hello, {name}!"', '"[en] Hello, {name}!"')
    assert _shape(json.loads(got)) == _shape(json.loads(APP_JSON))


def test_escapes_bom_and_awkward_translations(tmp_path):
    original = codecs.BOM_UTF8 + b'{"\\u006b": "\\u00e9t\\u00e9", "n": 1.50, "x": NaN}\r\n'
    report, doc = _report(tmp_path, "fr.json", original, "json")
    spans = [make_span("p1", "s1", "s1", 'Say "hi"\\\n\ud800\x00\t 😀 </script>')]
    got = translated_json(report.model_copy(update={"spans": spans}), original)
    assert got.startswith(codecs.BOM_UTF8)
    text = got.decode("utf-8-sig")
    # the key's escape, the number as written, NaN and the line break stay; no lone surrogate
    # or NUL is written, every other character is escaped as JSON needs
    assert text == '{"\\u006b": "Say \\"hi\\"\\\\\\n\\t 😀 </script>", "n": 1.50, "x": NaN}\r\n'
    assert json.loads(text)["k"] == 'Say "hi"\\\n\t 😀 </script>'


def test_an_empty_translation_keeps_the_original(tmp_path):
    original = b'{"a": "Bonjour", "b": "Merci"}'
    report, _ = _report(tmp_path, "fr.json", original, "json")
    spans = [make_span("p1", "s1", "s1", "  "), make_span("p2", "s2", "s2", "\x00Thanks")]
    got = translated_json(report.model_copy(update={"spans": spans}), original)
    assert got == b'{"a": "Bonjour", "b": "Thanks"}'  # never an empty value


def test_a_passage_across_two_strings_is_refused(tmp_path):
    original = b'{"a": "Bonjour.", "b": "Merci."}'
    report, _ = _report(tmp_path, "fr.json", original, "json")
    joined = report.model_copy(update={"spans": [make_span("p1", "s1", "s2", "Hi. Thanks.")]})
    with pytest.raises(ExportError, match=r"translation of value at /b was joined with the"):
        translated_json(joined, original)
    resx_data = RESX.encode()
    report, _ = _report(tmp_path, "S.resx", resx_data, "resx")
    joined = report.model_copy(
        update={"spans": [make_span("p1", "s1", "s2", "x"), *report.spans[2:]]}
    )
    with pytest.raises(ExportError, match=r"translation of resource 'Total' was joined"):
        translated_resx(joined, resx_data)


def test_downloads_of_another_file_are_refused(tmp_path):
    original = b'{"a": "Bonjour"}'
    report, _ = _report(tmp_path, "fr.json", original, "json")
    with pytest.raises(ExportError, match="only a translation of a RESX file"):
        translated_resx(report, original)
    with pytest.raises(ExportError, match="stored copy of fr.json is not the file"):
        translated_json(report, b'{"a": "Bonjou"}')
    other = report.model_copy(update={"blocks": report.blocks[:0]})
    with pytest.raises(ExportError, match="does not match the text that was translated"):
        translated_json(other, original)


_KEYS = st.one_of(st.sampled_from(["", "a", "~", "/", "a/b~c", "~1", "k"]), st.text(max_size=6))
_LEAVES = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(10**20), max_value=10**20),
    st.floats(allow_nan=True, allow_infinity=True),
    st.text(max_size=12),
    st.text(alphabet='abcé 漢{}%s0~/"\\\n\t\u2028', min_size=1, max_size=10),
    st.text(alphabet='abcé 漢{}%s0~/"\\\n\t\u2028', min_size=1, max_size=10),
    st.sampled_from(["Save {0}", " Open %s ", "{count}", "00123", "été \ud83d", "a\x00b"]),
)
_VALUES = st.recursive(
    _LEAVES,
    lambda inner: st.one_of(
        st.lists(inner, max_size=4),
        # pairs, so that a key may come twice in one object
        st.lists(st.tuples(_KEYS, inner), max_size=4).map(lambda kv: ("obj", kv)),
    ),
    max_leaves=12,
)
# a whole file: mostly an object or an array, sometimes one value (a string, a number)
_FILES = st.one_of(
    _LEAVES,
    st.lists(st.tuples(_KEYS, _VALUES), min_size=1, max_size=5).map(lambda kv: ("obj", kv)),
    st.lists(_VALUES, min_size=1, max_size=5),
)


def _dump(value, *, indent: bool, ascii_only: bool) -> str:
    """JSON text of `value`, written by hand so that an object can repeat a key."""
    sep = "\n  " if indent else ""
    if isinstance(value, tuple):
        items = [
            json.dumps(k, ensure_ascii=ascii_only)
            + ": "
            + _dump(v, indent=indent, ascii_only=ascii_only)
            for k, v in value[1]
        ]
        return "{" + sep + ("," + sep).join(items) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_dump(v, indent=indent, ascii_only=ascii_only) for v in value) + "]"
    return json.dumps(value, ensure_ascii=ascii_only)


@settings(
    max_examples=200, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(value=_FILES, indent=st.booleans(), ascii_only=st.booleans())
def test_any_json_file_comes_back_with_the_same_shape(tmp_path, value, indent, ascii_only):
    """Keys (empty, duplicated, with ~ and /), numbers, NaN and Infinity, a top-level string,
    \\u escapes and every nesting come back as they were; only the strings change."""
    text = _dump(value, indent=indent, ascii_only=ascii_only)
    original = text.encode("utf-8", "surrogatepass")
    path = tmp_path / "p.json"
    path.write_bytes(original)
    try:
        doc = registry.ingest_file(path)
    except IngestError as e:
        # nothing to translate, or a lone surrogate written raw (not UTF-8)
        assert "no translatable text" in str(e) or "not valid UTF-8" in str(e)
        return
    report = translated_report(doc.blocks, original, fmt="json", name="p")
    got = translated_json(report, original).decode("utf-8")  # valid UTF-8: no lone surrogate
    assert _pair_shape(_pairs(got)) == _pair_shape(_pairs(text))
    before = JsonIngestor().ingest(path).blocks
    path.write_text(got, encoding="utf-8")
    after = registry.ingest_file(path).blocks
    assert [b.provenance.locator for b in after] == [b.provenance.locator for b in before]
    assert all(a.text.startswith("[en] ") for a in after)


def test_an_empty_json_file_is_refused(tmp_path):
    path = tmp_path / "empty.json"
    path.write_bytes(b"")
    with pytest.raises(IngestError, match="not a readable JSON file"):
        registry.ingest_file(path)


def test_a_resx_file_comes_back_with_its_strings_translated(tmp_path):
    original = RESX.encode("utf-8")
    report, _ = _report(tmp_path, "Strings.resx", original, "resx")
    got = translated_resx(report, original).decode("utf-8")
    assert got.startswith('<?xml version="1.0" encoding="utf-8"?>\n<root>\n  <xsd:schema')
    assert "<!-- the start page -->" in got  # comments stay
    assert "<value>[en] Welcome back, {0}!</value>" in got
    assert "<comment>Shown after signing in; {0} is the user's name.</comment>" in got
    assert "<value><![CDATA[[en] Total: {0,10:N2} <b>now</b>]]></value>" in got  # CDATA stays
    assert "<value>[en] A typed string</value>" in got and "<value>[en] OK</value>" in got
    for kept in (
        "<value>button1</value>",
        "<value>12, 40</value>",
        "AAEAAAD/////",
        "<value>{0}</value>",
    ):
        assert kept in got
    assert "<value>Hello <b>world</b></value>" in got
    assert got.count('xml:space="preserve"') == RESX.count('xml:space="preserve"')
    old, new = etree.fromstring(original), etree.fromstring(got.encode())
    assert [(d.get("name"), d.get("type")) for d in old.iter("data")] == [
        (d.get("name"), d.get("type")) for d in new.iter("data")
    ]
    assert etree.tostring(old.find("{http://www.w3.org/2001/XMLSchema}schema")) == etree.tostring(
        new.find("{http://www.w3.org/2001/XMLSchema}schema")
    )


def test_a_resx_file_keeps_its_encoding_line_breaks_and_surroundings(tmp_path):
    text = (
        '<?xml version="1.0" encoding="utf-16"?>\r\n<!-- made by hand -->\r\n'
        '<root>\r\n  <data name="A" xml:space="preserve">\r\n    <value> Line one\r\nline two '
        "</value>\r\n  </data>\r\n</root>\r\n<!-- end -->\r\n"
    )
    original = codecs.BOM_UTF16_LE + text.encode("utf-16-le")
    report, doc = _report(tmp_path, "U.resx", original, "resx")
    assert [b.text for b in doc.blocks] == ["Line one\nline two"]
    spans = [make_span("p1", "s1", "s1", "Ligne un\nligne deux ]]> & <x>")]
    got = translated_resx(report.model_copy(update={"spans": spans}), original)
    assert got.startswith(codecs.BOM_UTF16_LE)
    assert got.decode("utf-16") == text.replace(
        "<value> Line one\r\nline two </value>",
        "<value> Ligne un\r\nligne deux ]]&gt; &amp; &lt;x&gt; </value>",
    )


def test_a_cdata_translation_that_cannot_stay_in_cdata_is_escaped(tmp_path):
    original = b'<root><data name="A"><value><![CDATA[Hi <there>]]></value></data></root>'
    report, _ = _report(tmp_path, "C.resx", original, "resx")
    spans = [make_span("p1", "s1", "s1", "Salut ]]> <toi>")]
    got = translated_resx(report.model_copy(update={"spans": spans}), original)
    assert got == b'<root><data name="A"><value>Salut ]]&gt; &lt;toi&gt;</value></data></root>'


async def _no_sleep(_):
    return None


@pytest.mark.parametrize(("name", "data"), [("en.json", APP_JSON), ("Strings.resx", RESX)])
async def test_a_run_of_a_string_file_downloads_translated(
    tmp_path, make_config, fake_backend, name, data
):
    path = tmp_path / name
    original = data.encode("utf-8")
    path.write_bytes(original)
    report = await run_document(
        path,
        make_config(),
        {"fake": fake_backend},
        RunOptions(target_lang="en", source_lang="fr"),
        sleep=_no_sleep,
        now=lambda: datetime(2026, 12, 10, tzinfo=UTC),
    )
    assert isinstance(report, Report)
    if name.endswith(".json"):
        got = translated_json(report, original).decode("utf-8")
        assert _shape(json.loads(got)) == _shape(json.loads(data))
        assert json.loads(got)["menu"][1] == "[en] Save {0} of {1}"
    else:
        got = translated_resx(report, original).decode("utf-8")
        assert "<value>[en] Welcome back, {0}!</value>" in got


def test_a_resx_string_with_no_translation_keeps_its_text(tmp_path):
    original = codecs.BOM_UTF8 + b'<root><data name="A"><value>Oui</value></data>\n</root>'
    report, _ = _report(tmp_path, "B.resx", original, "resx")
    spans = [make_span("p1", "s1", "s1", "")]
    got = translated_resx(report.model_copy(update={"spans": spans}), original)
    assert got == original  # its byte order mark too


def test_comments_inside_and_after_root_stay_in_their_places(tmp_path):
    """The text after <root> is found from the tree, not by a pattern that could start at a
    comment inside it (which wrote the resources twice)."""
    original = (
        b'<?xml version="1.0"?>\n<root>\n  <!-- note -->\n  <data name="A"><value>Oui</value>'
        b"</data>\n</root>\n<!-- end --> <?app done?>\n<!-- last -->\n"
    )
    report, _ = _report(tmp_path, "E.resx", original, "resx")
    got = translated_resx(report, original)
    assert got == original.replace(b"<value>Oui", b"<value>[en] Oui")


def test_many_comments_in_a_row_are_written_back_quickly(tmp_path):
    """No pattern that backtracks over every way of reading a row of comments (40 in a row
    took hours)."""

    def row(size):
        data = b'<root><data name="A"><value>Oui</value></data>' + b"<!---->" * size + b"</root>"
        report, _ = _report(tmp_path, "M.resx", data, "resx")
        return lambda: translated_resx(report, data)

    assert_scales_linearly(row, 1_000)
    original = b'<root><data name="A"><value>Oui</value></data>' + b"<!---->" * 5000 + b"</root>"
    report, _ = _report(tmp_path, "M.resx", original, "resx")
    got = translated_resx(report, original)
    assert got == original.replace(b"<value>Oui", b"<value>[en] Oui")


def test_a_processing_instruction_after_root_that_cannot_be_found_is_refused(tmp_path):
    original = b'<root><data name="A"><value>Oui</value></data></root><?pi a <?pi b?>'
    report, _ = _report(tmp_path, "P.resx", original, "resx")
    with pytest.raises(ExportError, match="does not match the text that was translated"):
        translated_resx(report, original)


@pytest.mark.parametrize(
    ("name", "data", "write"),
    [
        ("fr.json", b'{"a": "Un.\\nDeux."}', translated_json),
        (
            "S.resx",
            b'<root><data name="a"><value>Un.\nDeux.</value></data></root>',
            translated_resx,
        ),
    ],
)
def test_a_line_break_between_two_passages_of_a_string_stays(tmp_path, name, data, write):
    """CGL-273: written as the file writes a line break."""
    report, doc = _report(tmp_path, name, data, name.split(".")[1])
    [segment], [block] = report.segments, doc.blocks
    assert block.text == "Un.\nDeux."
    segments = [
        segment.model_copy(update={"end": 3, "text": "Un."}),
        segment.model_copy(update={"id": "s2", "start": 4, "text": "Deux."}),
    ]
    spans = [make_span("p1", "s1", "s1", "One."), make_span("p2", "s2", "s2", "Two.")]
    report = report.model_copy(update={"segments": segments, "spans": spans})
    got = write(report, data)
    assert got.replace(b"\r\n", b"\n") == data.replace(b"Un.", b"One.").replace(b"Deux.", b"Two.")


def _notice(report):
    [notice] = kept_notices(report.document.format, report.blocks, report.segments, report.spans)
    assert notice.code is FlagCode.KEPT_IN_SAME_FILE
    return notice


@pytest.mark.parametrize(
    ("name", "data", "write", "where"),
    [
        ("fr.json", '{"a": " Un. Deux. ", "b": "Trois."}', translated_json, "value at /a"),
        (
            "S.resx",
            '<root><data name="a"><value> Un. Deux. </value></data>'
            '<data name="b"><value>Trois.</value></data></root>',
            translated_resx,
            "resource 'a'",
        ),
    ],
)
def test_a_string_with_an_untranslated_part_keeps_its_text_whole(
    tmp_path, name, data, write, where
):
    """CGL-277: never cut short to the sentences that were translated, and the notice names it."""
    fmt = name.split(".")[1]
    report, _ = _report(tmp_path, name, data.encode(), fmt)
    assert kept_notices(fmt, report.blocks, report.segments, report.spans) == []
    report = halved(report, "Un. Deux.", "Un.")
    got = write(report, data.encode()).decode()
    assert got == data.replace("Trois.", "[en] Trois.")
    assert _notice(report).explanation == (
        f"In the App text file ({fmt.upper()}) download, 1 string keeps its original words: "
        f'"Un. Deux." ({where}). It has a part that was not translated. '
        "The other downloads have what was translated."
    )


def test_strings_with_no_translation_are_counted_in_the_notice(tmp_path):
    data = json.dumps({f"k{n}": f"Mot {n}" for n in range(12)}).encode()
    report, _ = _report(tmp_path, "fr.json", data, "json")
    blank = [s.model_copy(update={"text": " "}) for s in report.spans]
    report = report.model_copy(update={"spans": blank})
    assert translated_json(report, data) == data
    notice = _notice(report)
    assert "12 strings keep their original words" in notice.explanation
    assert "; and 2 more. Each has a part that was not translated." in notice.explanation
    assert notice.evidence == {"blocks": [b.id for b in report.blocks]}
