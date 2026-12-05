"""The subtitle download (CGL-131): the same file, byte for byte outside each cue's text, with
the translation in place of the text."""

import codecs
import re
from datetime import UTC, datetime

import pytest

from coglossa.export.office import ExportError
from coglossa.export.subtitles import (
    cue_texts,
    empty_cue_notices,
    split_marked,
    subtitle_notices,
    translated_subtitles,
)
from coglossa.ingest import registry
from coglossa.ingest.base import make_blocks
from coglossa.ingest.subtitles import read_cues
from coglossa.pipeline import RunOptions, run_document
from coglossa.schema import (
    BlockKind,
    FlagCode,
    InlineMark,
    MarkKind,
    Report,
    Segment,
    SpanFormatting,
)
from tests.export.conftest import make_span, translated_report
from tests.ingest.test_subtitles import LEGACY, SRT, VTT

_SRT_TIMING = re.compile(r"^\d+:\d\d:\d\d,\d{3} --> .*$")
_VTT_TIMING = re.compile(r"^(?:\d\d:)?\d\d:\d\d\.\d{3} --> .*$")


async def _no_sleep(_):
    return None


async def _translate(path, cfg, fake_backend) -> Report:
    report = await run_document(
        path,
        cfg,
        {"fake": fake_backend},
        RunOptions(target_lang="en", source_lang="fr"),
        sleep=_no_sleep,
        now=lambda: datetime(2026, 11, 26, tzinfo=UTC),
    )
    assert isinstance(report, Report)
    return report


def _frame(text: str, timing: re.Pattern[str]) -> list[str]:
    """Every line of a subtitle file but its cue text: numbers, times, headings, notes."""
    out, in_cue = [], False
    for line in text.splitlines():
        if not line.strip():
            in_cue = False
            out.append(line)
        elif timing.match(line):
            in_cue = True
            out.append(line)
        elif not in_cue:
            out.append(line)
    return out


def _outside(original: str, got: str, report: Report) -> None:
    """Both files are the same outside the text of each cue (acceptance 1)."""
    fmt = report.document.format
    name = "f." + fmt
    a, b = read_cues(original, name, fmt), read_cues(got, name, fmt)
    assert [c.locator for c in a] == [c.locator for c in b]
    pieces_a, pieces_b, pa, pb = [], [], 0, 0
    for ca, cb in zip(a, b, strict=True):
        pieces_a.append(original[pa : ca.start])
        pieces_b.append(got[pb : cb.start])
        pa, pb = ca.end, cb.end
    assert pieces_a + [original[pa:]] == pieces_b + [got[pb:]]


async def test_an_srt_file_comes_back_with_the_same_cues_translated(
    tmp_path, make_config, fake_backend
):
    path = tmp_path / "film.srt"
    original = SRT.encode("utf-8")
    path.write_bytes(original)
    report = await _translate(path, make_config(), fake_backend)
    data = translated_subtitles(report, original, "srt")
    assert data.startswith(b"\xef\xbb\xbf")  # the byte order mark stays
    got = data.decode("utf-8-sig")
    source = SRT.removeprefix("\ufeff")
    assert _frame(got, _SRT_TIMING) == _frame(source, _SRT_TIMING)
    _outside(source, got, report)
    assert got == (
        "1\r\n"
        "00:00:01,000 --> 00:00:04,000\r\n"
        "[en] <i>Bonjour,</i>\r\n"  # the line break inside a passage, and the italics
        "mon ami.\r\n"
        "\r\n"
        "2\r\n"
        "00:00:05,000 --> 00:00:06,500 X1:10 X2:20 Y1:30 Y2:40\r\n"
        "{\\an8}[en] - Salut.\r\n"  # two passages of one cue, on their own lines
        "[en] - Ça va ?\r\n"
        "\r\n"
        "3\r\n"
        "00:00:07,000 --> 00:00:08,000\r\n"
        "\r\n"
        "4\r\n"
        "00:00:09,000 --> 00:00:10,000\r\n"
        '[en] <b>Le chat</b> dort <font color="#ff0000">ici</font>.\r\n'
    )


async def test_a_webvtt_file_comes_back_with_its_heading_notes_and_voices(
    tmp_path, make_config, fake_backend
):
    path = tmp_path / "film.vtt"
    original = VTT.encode("utf-8")
    path.write_bytes(original)
    report = await _translate(path, make_config(), fake_backend)
    got = translated_subtitles(report, original, "vtt").decode("utf-8")
    assert _frame(got, _VTT_TIMING) == _frame(VTT, _VTT_TIMING)
    _outside(VTT, got, report)
    assert got.split("\n\n")[:3] == VTT.split("\n\n")[:3]  # heading, STYLE and NOTE
    assert got.split("\n\n")[3:] == [
        "intro\n"
        "00:01.000 --> 00:04.000 align:start position:10%\n"
        "<v Roger Bingham>[en] Tom &amp; Jerry\n"
        "<b>dorment</b> bien.</v>",
        "00:00:05.000 --> 00:00:06.000\n[en] <v Anne>Oui.</v> <v Paul>Non.</v>",
        "00:07.000 --> 00:08.000\n[en] <c.loud>Attention</c> &lt;ici&gt; <00:07.500>maintenant\n",
    ]


def _cues_report(fmt: str, original: str, spans) -> Report:
    """A report of `original` read as the ingestor reads it, one segment per cue."""
    cues = read_cues(original, "f." + fmt, fmt)
    blocks = make_blocks(
        "f." + fmt,
        [(BlockKind.PARAGRAPH, c.text, c.locator) for c in cues],
        [c.marks for c in cues],
        [(None, c.literals) for c in cues],
    )
    return translated_report(blocks, original.encode(), fmt=fmt, name="f").model_copy(
        update={"spans": spans}
    )


TWO_CUES = (
    "1\n00:00:01,000 --> 00:00:02,000\nJe suis allé\n\n"
    "2\n00:00:02,000 --> 00:00:04,000\nau marché hier soir.\n"
)


def test_a_sentence_over_two_cues_is_shared_between_them():
    report = _cues_report(
        "srt", TWO_CUES, [make_span("p1", "s1", "s2", "I went to the market last night.")]
    )
    got = translated_subtitles(report, TWO_CUES.encode(), "srt").decode()
    assert got == (
        "1\n00:00:01,000 --> 00:00:02,000\nI went to the\n\n"
        "2\n00:00:02,000 --> 00:00:04,000\nmarket last night.\n"
    )


def test_a_short_translation_over_two_cues_leaves_the_second_empty():
    report = _cues_report("srt", TWO_CUES, [make_span("p1", "s1", "s2", "Oui")])
    got = translated_subtitles(report, TWO_CUES.encode(), "srt").decode()
    assert got == ("1\n00:00:01,000 --> 00:00:02,000\nOui\n\n2\n00:00:02,000 --> 00:00:04,000\n\n")
    # CGL-136: the person is told, in plain words, which cue has no text
    [notice] = empty_cue_notices(
        report.document.format, report.blocks, report.segments, report.spans
    )
    assert notice.code is FlagCode.EMPTY_CUES
    assert notice.explanation == (
        "In the downloaded subtitle file, cue 2 at 00:00:02,000 has no text: it shares a "
        "sentence with the cues next to it, and the translation was too short to share out "
        "between them."
    )


def test_every_empty_cue_is_named_and_a_full_download_has_no_notice():
    three = TWO_CUES + "\n3\n00:00:05,000 --> 00:00:06,000\nIl pleut. Il fait\n\n"
    three += "4\n00:00:06,000 --> 00:00:07,000\nfroid.\n"
    report = _cues_report(
        "srt",
        three,
        [make_span("p1", "s1", "s2", "Oui"), make_span("p2", "s3", "s4", "Brr")],
    )
    [notice] = empty_cue_notices("srt", report.blocks, report.segments, report.spans)
    assert notice.explanation.startswith(
        "In the downloaded subtitle file, cue 2 at 00:00:02,000 and cue 4 at 00:00:06,000 have "
        "no text: each shares a sentence with the cues next to it,"
    )
    full = _cues_report(
        "srt", TWO_CUES, [make_span("p1", "s1", "s2", "I went to the market last night.")]
    )
    assert empty_cue_notices("srt", full.blocks, full.segments, full.spans) == []
    # nothing translated: the cue keeps its own text, so it is not empty
    none = _cues_report("srt", TWO_CUES, [make_span("p1", "s1", "s2", "")])
    assert empty_cue_notices("srt", none.blocks, none.segments, none.spans) == []
    # only a subtitle download has cues
    assert empty_cue_notices("txt", report.blocks, report.segments, report.spans) == []


def _by_sentence(report: Report) -> Report:
    """`report` with each block cut into sentences, one segment each, after ". " and "? " or at
    a line break."""
    segments: list[Segment] = []
    for block in report.blocks:
        start = 0
        for m in re.finditer(r"(?<=[.?]) |\n|$", block.text):
            if m.start() > start:
                n = len(segments) + 1
                text = block.text[start : m.start()]
                segments.append(
                    Segment(id=f"s{n}", block_id=block.id, start=start, end=m.start(), text=text)
                )
            start = m.end()
    return report.model_copy(update={"segments": segments})


TWO_SENTENCES = (
    "1\n00:00:01,000 --> 00:00:03,000\n<i>Bonjour.</i> Ça va ?\n\n"
    "2\n00:00:03,000 --> 00:00:04,000\nOui.\nMerci.\n"
)


@pytest.mark.parametrize(
    ("first", "second", "cue"),
    [
        ("", "How are you?", "<i>Bonjour.</i> How are you?"),
        ("Hello.", "", "Hello. Ça va ?"),
        ("", "\x00\x01", "<i>Bonjour.</i> Ça va ?"),  # nothing writable: the cue keeps its text
    ],
)
@pytest.mark.parametrize("fmt", ["srt", "vtt"])
def test_a_sentence_translated_to_nothing_keeps_its_source_text(first, second, cue, fmt):
    """CGL-136: a cue of two sentences, one of them translated to nothing, keeps that sentence's
    original text in its place, with its formatting, and is unchanged outside its text."""
    text = TWO_SENTENCES if fmt == "srt" else "WEBVTT\n\n" + TWO_SENTENCES.replace(",", ".")
    spans = [
        make_span("p1", "s1", "s1", first),
        make_span("p2", "s2", "s2", second),
        make_span("p3", "s3", "s3", ""),
        make_span("p4", "s4", "s4", "Thanks."),
    ]
    report = _by_sentence(_cues_report(fmt, text, spans))
    assert [s.text for s in report.segments] == ["Bonjour.", "Ça va ?", "Oui.", "Merci."]
    got = translated_subtitles(report, text.encode(), fmt).decode()
    _outside(text, got, report)
    cues = got.split("\n\n")[-2:]
    assert cues[0].split("\n")[2:] == [cue]
    assert cues[1].split("\n")[2:] == ["Oui.", "Thanks.", ""]  # the line break kept between them
    assert empty_cue_notices(fmt, report.blocks, report.segments, report.spans) == []


@pytest.mark.parametrize("fmt", ["srt", "vtt"])
def test_formatting_stays_on_its_words_when_control_characters_are_removed(fmt):
    """CGL-136: a control character the file cannot hold is removed with its place in the
    formatting, so the italics after it stay on the same word."""
    text = "1\n00:00:01,000 --> 00:00:04,000\nLe <i>chat</i> dort.\n"
    if fmt == "vtt":
        text = "WEBVTT\n\n" + text.replace(",", ".")
    translation = "\x07The \x01cat sleeps\x0b now."
    italic = make_span("p1", "s1", "s1", translation).model_copy(
        update={
            "formatting": SpanFormatting(
                text=translation, marks=[InlineMark(start=6, end=9, kind=MarkKind.ITALIC)]
            )
        }
    )
    report = _cues_report(fmt, text, [italic])
    got = translated_subtitles(report, text.encode(), fmt).decode()
    assert got.endswith("\nThe <i>cat</i> sleeps\nnow.\n")  # a vertical tab is a line break


def test_a_two_line_cue_written_on_one_line_is_broken_again():
    text = "1\n00:00:01,000 --> 00:00:04,000\nLe chat dort\nsur la table.\n"
    report = _cues_report(
        "srt", text, [make_span("p1", "s1", "s1", "The cat is sleeping on the table.")]
    )
    got = translated_subtitles(report, text.encode(), "srt").decode()
    assert got.endswith("\nThe cat is sleeping\non the table.\n")
    report = _cues_report("srt", text, [make_span("p1", "s1", "s1", "Sleeping.")])
    got = translated_subtitles(report, text.encode(), "srt").decode()
    assert got.endswith("\nSleeping.\n")  # no space to break it at


def test_formatting_comes_back_and_blank_lines_and_arrows_never_break_the_file():
    text = (
        "1\n00:00:01,000 --> 00:00:04,000\n<i>Le chat</i> dort.\n\n"
        "2\n00:00:05,000 --> 00:00:06,000\nNon.\n"
    )
    italic = make_span("p1", "s1", "s1", "The cat \n\n --> sleeps.").model_copy(
        update={
            "formatting": SpanFormatting(
                text="The cat \n\n --> sleeps.",
                marks=[InlineMark(start=4, end=7, kind=MarkKind.ITALIC)],
            )
        }
    )
    report = _cues_report("srt", text, [italic, make_span("p2", "s2", "s2", "")])
    got = translated_subtitles(report, text.encode(), "srt").decode()
    assert got == (
        "1\n00:00:01,000 --> 00:00:04,000\nThe <i>cat</i>\n-> sleeps.\n\n"
        "2\n00:00:05,000 --> 00:00:06,000\nNon.\n"  # nothing translated: it keeps its text
    )


def test_split_marked_cuts_at_spaces_or_anywhere_without_them():
    marks = [InlineMark(start=0, end=5, kind=MarkKind.BOLD)]
    assert split_marked("Hello there world", marks, [1, 1]) == [
        ("Hello", [InlineMark(start=0, end=5, kind=MarkKind.BOLD)]),
        ("there world", []),
    ]
    assert split_marked("我昨天去了市场", [], [1, 1]) == [("我昨天去", []), ("了市场", [])]
    assert split_marked("Oui", [], [1, 1, 1]) == [("Oui", []), ("", []), ("", [])]


def test_a_chinese_translation_with_a_latin_word_is_shared_evenly():
    """CGL-137: a few spaces around a Latin name or a number don't make a Chinese or Japanese
    translation a spaced one: it is still cut near the middle, not only at those spaces."""
    for text in (
        "我们 iPhone 15 的发布会上介绍了很多新的功能和服务，还有新的价格",
        "新しい iPhone の発表会では多くの新機能とサービスが紹介されました",
    ):
        first, second = (p for p, _ in split_marked(text, [], [1, 1]))
        assert first and second
        assert abs(len(first) - len(second)) <= 3, (first, second)
        assert "".join((first + second).split()) == "".join(text.split())


def test_a_mostly_chinese_text_is_never_cut_inside_a_latin_word():
    text = "我们今天在发布会上介绍了 Coglossa 这个翻译工具"
    for weights in ([1, 1], [2, 3], [3, 2], [1, 1, 1]):
        parts = [p for p, _ in split_marked(text, [], weights)]
        assert "Coglossa" in "".join(parts)
        assert not any("Coglossa" not in p and ("Cog" in p or "ossa" in p) for p in parts)


def test_a_spaced_language_with_a_chinese_name_is_still_cut_at_spaces():
    parts = [p for p, _ in split_marked("We met 王小明 at the station yesterday", [], [1, 1])]
    assert parts == ["We met 王小明 at the", "station yesterday"]


def test_a_text_without_spaces_is_still_cut_beside_its_latin_word():
    """A text with no spaces in a script without them is cut as before, even when its Latin
    words outnumber its other characters, but never inside a Latin word."""
    assert split_marked("ABCとXYZ", [], [1, 1]) == [("ABCと", []), ("XYZ", [])]


def test_formatting_in_a_later_cue_of_a_shared_sentence_stays_on_its_words():
    """CGL-136: a passage shared over two cues keeps the italics of its second share on the
    same words, not moved back by where that share starts."""
    translation = "I went to the market last night."
    italic = make_span("p1", "s1", "s2", translation).model_copy(
        update={
            "formatting": SpanFormatting(
                text=translation, marks=[InlineMark(start=26, end=31, kind=MarkKind.ITALIC)]
            )
        }
    )
    assert split_marked(translation, italic.formatting.marks, [12, 20])[1] == (
        "market last night.",
        [InlineMark(start=12, end=17, kind=MarkKind.ITALIC)],
    )
    report = _cues_report("srt", TWO_CUES, [italic])
    got = translated_subtitles(report, TWO_CUES.encode(), "srt").decode()
    assert got.endswith("\nmarket last <i>night</i>.\n")


def test_cue_texts_leave_out_blocks_nothing_was_translated_into():
    report = _cues_report("srt", TWO_CUES, [make_span("p1", "s1", "s2", "")])
    assert cue_texts(report) == {}


def test_only_a_subtitle_run_and_its_own_file_can_be_downloaded(report):
    with pytest.raises(ExportError, match="only a translation of an SRT subtitle file"):
        translated_subtitles(report, b"", "srt")
    one = _cues_report("srt", TWO_CUES, [make_span("p1", "s1", "s2", "x")])
    with pytest.raises(ExportError, match="only a translation of a WebVTT subtitle file"):
        translated_subtitles(one, TWO_CUES.encode(), "vtt")
    with pytest.raises(ExportError, match="is not the file that was translated"):
        translated_subtitles(one, TWO_CUES.encode() + b"\n", "srt")


def test_a_file_that_no_longer_matches_its_blocks_is_refused():
    one = _cues_report("srt", TWO_CUES, [make_span("p1", "s1", "s2", "x")])
    blocks = [one.blocks[0]]
    broken = one.model_copy(update={"blocks": blocks})
    with pytest.raises(ExportError, match="could not be written back as a subtitle file"):
        translated_subtitles(broken, TWO_CUES.encode(), "srt")


def test_a_registry_round_trip_reads_the_download_again(tmp_path, make_config):
    """The download is itself a readable subtitle file."""
    report = _cues_report(
        "srt", TWO_CUES, [make_span("p1", "s1", "s2", "I went to the market last night.")]
    )
    out = tmp_path / "out.srt"
    out.write_bytes(translated_subtitles(report, TWO_CUES.encode(), "srt"))
    assert [b.text for b in registry.ingest_file(out).blocks] == [
        "I went to the",
        "market last night.",
    ]


THREE_LINES = (
    "1\n00:00:01,000 --> 00:00:04,000\nUn\ndeux\ntrois.\n\n2\n00:00:05,000 --> 00:00:06,000\nNon.\n"
)


@pytest.mark.parametrize(
    "translation",
    [
        "a  b",  # two spaces in a row: two breaks there would leave a blank line
        "One ---> two ----> three",
        "One\r\rtwo\r\n\r\nthree",  # carriage returns are line breaks to a file reader
        "2\n00:00:05,000 --> 00:00:06,000",
        "\n\n",
    ],
)
@pytest.mark.parametrize("fmt", ["srt", "vtt"])
def test_no_translation_can_break_the_file(translation, fmt):
    text = THREE_LINES if fmt == "srt" else "WEBVTT\n\n" + THREE_LINES.replace(",", ".")
    spans = [make_span("p1", "s1", "s1", translation), make_span("p2", "s2", "s2", "No.")]
    report = _cues_report(fmt, text, spans)
    got = translated_subtitles(report, text.encode(), fmt).decode()
    _outside(text, got, report)
    cues = read_cues(got, "f." + fmt, fmt)
    assert [c.locator for c in cues] == [b.provenance.locator for b in report.blocks]
    assert "-->" not in cues[0].text and "\r" not in got and "\n\n\n" not in got
    assert cues[-1].text == "No."


def test_thai_is_never_cut_inside_a_letter():
    """A cut before a vowel or tone mark, or after a vowel written before its consonant,
    would leave a mark on its own at the start of the next cue."""
    for weights in ([1, 1], [1, 2], [2, 1], [1, 3], [2, 3]):
        for text in ("ที่นี่มีน้ำ", "เกเรเกเรเกเรเกเร"):
            parts = [p for p, _ in split_marked(text, [], weights)]
            assert "".join(parts) == text
            for p in parts[1:]:
                assert p and not p.startswith(("ี", "่", "้", "ั", "ี"))
            for p in parts[:-1]:
                assert not p.endswith("เ")


def test_a_cue_is_never_broken_again_inside_a_tag():
    text = '1\n00:00:01,000 --> 00:00:04,000\nIl dit <font color="#ff0000">non</font> et\npart.\n'
    report = _cues_report(
        "srt", text, [make_span("p1", "s1", "s1", 'He <font color="#ff0000">no</font>')]
    )
    got = translated_subtitles(report, text.encode(), "srt").decode()
    assert got.endswith('\nHe\n<font color="#ff0000">no</font>\n')


def test_a_line_break_in_a_one_line_cue_is_the_files_own():
    text = "1\r\n00:00:01,000 --> 00:00:02,000\r\nBonjour tout le monde.\r\n"
    report = _cues_report("srt", text, [make_span("p1", "s1", "s1", "Hello\nworld.")])
    got = translated_subtitles(report, text.encode(), "srt").decode()
    assert got == "1\r\n00:00:01,000 --> 00:00:02,000\r\nHello\r\nworld.\r\n"


def _legacy_report(tmp_path, data: bytes, translations: list[str]) -> Report:
    """A report of the SRT file `data`, read as the ingestor reads it (its blocks note its
    encoding), with one passage per cue translated as `translations`."""
    path = tmp_path / "f.srt"
    path.write_bytes(data)
    report = translated_report(registry.ingest_file(path).blocks, data, fmt="srt", name="f")
    spans = [
        make_span(f"p{n}", seg.id, seg.id, text)
        for n, (seg, text) in enumerate(zip(report.segments, translations, strict=True), 1)
    ]
    return report.model_copy(update={"spans": spans})


_CUE_1, _CUE_2 = "Ça coûte 5 € à Noël…", "<i>Déjà</i> vu."


def _replaced(original: bytes, codec: str, first: str, second: str) -> bytes:
    """`original` with the text of its two cues replaced, every other byte as it was."""
    return original.replace(_CUE_1.encode(codec), first.encode(codec)).replace(
        _CUE_2.encode(codec), second.encode(codec)
    )


@pytest.mark.parametrize(("bom", "codec"), [(b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")])
def test_a_utf16_file_comes_back_as_utf16_with_its_byte_order_mark(tmp_path, bom, codec):
    """CGL-138: the download of a UTF-16 file is UTF-16 with the same byte order mark, and
    byte for byte the same outside the cues' text (numbers, times, blank lines, CRLF)."""
    original = bom + LEGACY.encode(codec)
    report = _legacy_report(tmp_path, original, ["It costs €5 at Christmas…", "Уже видел."])
    got = translated_subtitles(report, original, "srt")
    assert got.startswith(bom)
    assert got == _replaced(original, codec, "It costs €5 at Christmas…", "Уже видел.")
    _outside(LEGACY, got[2:].decode(codec), report)
    assert subtitle_notices("srt", report.blocks, report.segments, report.spans) == []


def test_a_windows_1252_file_comes_back_as_windows_1252(tmp_path):
    """CGL-138: the download of a Windows-1252 file is Windows-1252, byte for byte the same
    outside the cues' text."""
    original = LEGACY.encode("cp1252")
    report = _legacy_report(tmp_path, original, ["It costs €5 at Christmas…", "Same old."])
    got = translated_subtitles(report, original, "srt")
    assert got == _replaced(original, "cp1252", "It costs €5 at Christmas…", "Same old.")
    _outside(LEGACY, got.decode("cp1252"), report)
    assert subtitle_notices("srt", report.blocks, report.segments, report.spans) == []


def test_a_translation_windows_1252_cannot_hold_is_downloaded_as_utf8_with_a_notice(tmp_path):
    """CGL-138: a translation with letters Windows-1252 has no place for (Russian here) is
    written as UTF-8, with its byte order mark so players know it, and the run says so in
    plain words, naming the first cue that needs it."""
    original = LEGACY.encode("cp1252")
    report = _legacy_report(tmp_path, original, ["Same price.", "Уже видел."])
    got = translated_subtitles(report, original, "srt")
    assert got.startswith(codecs.BOM_UTF8)
    text = LEGACY.replace(_CUE_1, "Same price.").replace(_CUE_2, "Уже видел.")
    assert got == codecs.BOM_UTF8 + text.encode("utf-8")
    _outside(LEGACY, got.decode("utf-8-sig"), report)
    [notice] = subtitle_notices("srt", report.blocks, report.segments, report.spans)
    assert notice.code is FlagCode.SUBTITLES_AS_UTF8
    assert notice.explanation == (
        "Some letters of the translation, first in cue 2 at 00:00:03,000, can't be written in "
        "Windows-1252, the older text format the original subtitle file was saved in, so the "
        "downloaded subtitle file is saved as UTF-8, which holds every language. Most video "
        "players read it; if yours shows odd characters, choose UTF-8 in its subtitle settings."
    )


def test_subtitle_notices_name_empty_cues_too_and_only_for_subtitle_runs(tmp_path):
    report = _cues_report("srt", TWO_CUES, [make_span("p1", "s1", "s2", "Oui")])
    args = (report.blocks, report.segments, report.spans)
    assert subtitle_notices("srt", *args) == empty_cue_notices("srt", *args) != []
    assert subtitle_notices("txt", *args) == []
    # a UTF-8 file holds every language: no notice
    utf8 = _legacy_report(tmp_path, LEGACY.encode("utf-8"), ["Цена.", "Уже видел."])
    assert subtitle_notices("srt", utf8.blocks, utf8.segments, utf8.spans) == []


def test_a_webvtt_cue_right_after_a_note_is_translated_in_the_download():
    """CGL-158: a cue that follows a note with no blank line gets its translation; the note's
    own lines, the identifier-like line among them included, stay as written."""
    text = "WEBVTT\n\nNOTE\nfoo\nid\n00:01.000 --> 00:02.000\nPerdu\n"
    report = _cues_report("vtt", text, [make_span("p1", "s1", "s1", "Lost")])
    got = translated_subtitles(report, text.encode(), "vtt").decode()
    assert got == "WEBVTT\n\nNOTE\nfoo\nid\n00:01.000 --> 00:02.000\nLost\n"
    _outside(text, got, report)


def test_a_webvtt_cue_named_note_is_translated_in_the_download():
    """CGL-144: a cue whose identifier starts with NOTE gets its translation; a real note
    stays as written."""
    text = "WEBVTT\n\nNOTE keep me\n\nNOTE 1\n00:01.000 --> 00:04.000\nSalut\n"
    report = _cues_report("vtt", text, [make_span("p1", "s1", "s1", "Hi")])
    got = translated_subtitles(report, text.encode(), "vtt").decode()
    assert got == "WEBVTT\n\nNOTE keep me\n\nNOTE 1\n00:01.000 --> 00:04.000\nHi\n"
    _outside(text, got, report)
