"""CGL-148: a subtitle cue whose translation is over the configured characters per line, lines or
characters per second is flagged "This subtitle may be too long to read", with the measured and
allowed values; an exact check that never changes the scores, for subtitle files only."""

from datetime import UTC, datetime

import pytest

from coglossa.config import SubtitlesConfig
from coglossa.export.html import render_html
from coglossa.export.rows import FLAG_TITLES
from coglossa.ingest import registry
from coglossa.pipeline import RunOptions, run_document
from coglossa.schema import FlagCode, Report, Segment
from coglossa.stages.subtitle_length import flag_long_cues, long_cue_flags, measure, width
from tests.export.conftest import make_span, translated_report

DEFAULTS = SubtitlesConfig()
# cue 1 is on screen for 3 seconds, cue 2 for 1 second
SRT = "1\n00:00:01,000 --> 00:00:04,000\nBonjour.\n\n2\n00:00:05,000 --> 00:00:06,000\nNon.\n"
LONG_LINE = "Hello and welcome to all of you, my dear old friends."  # 53 characters


def _cues(tmp_path, text: str, fmt: str = "srt"):
    """The blocks of `text` as the ingestor reads them, one segment per cue."""
    path = tmp_path / f"f.{fmt}"
    path.write_text(text, encoding="utf-8")
    blocks = registry.ingest_file(path).blocks
    segments = [
        Segment(id=f"s{n}", block_id=b.id, start=0, end=len(b.text), text=b.text)
        for n, b in enumerate(blocks, start=1)
    ]
    return blocks, segments


def _flags(tmp_path, text, translations, fmt="srt", limits=DEFAULTS):
    blocks, segments = _cues(tmp_path, text, fmt)
    spans = [
        make_span(f"p{n}", s.id, s.id, t)
        for n, (s, t) in enumerate(zip(segments, translations, strict=True), start=1)
    ]
    return long_cue_flags(fmt, blocks, segments, spans, limits)


def test_the_defaults_are_42_characters_a_line_2_lines_and_20_a_second():
    assert (DEFAULTS.max_chars_per_line, DEFAULTS.max_lines) == (42, 2)
    assert DEFAULTS.max_chars_per_second == 20
    assert FLAG_TITLES[FlagCode.SUBTITLE_TOO_LONG] == "This subtitle may be too long to read"


def test_the_cue_times_are_read_into_the_blocks(tmp_path):
    blocks, _ = _cues(tmp_path, SRT)
    assert [b.provenance.duration_ms for b in blocks] == [3000, 1000]
    vtt = "WEBVTT\n\n01:02.5 --> 01:04.000\nx\n\n01:00:00.000 --> 01:00:01.250\ny\n"
    blocks, _ = _cues(tmp_path, vtt.replace("01:02.5", "01:02.500"), "vtt")
    assert [b.provenance.duration_ms for b in blocks] == [1500, 1250]
    # an SRT time with fewer digits after the comma is a fraction of a second
    blocks, _ = _cues(tmp_path, "1\n0:00:01,5 --> 0:00:02,75\nx\n")
    assert blocks[0].provenance.duration_ms == 1250


def test_a_cue_that_ends_before_it_starts_has_no_reading_speed(tmp_path):
    text = "1\n00:00:04,000 --> 00:00:04,000\nOui.\n"
    blocks, _ = _cues(tmp_path, text)
    assert blocks[0].provenance.duration_ms is None
    assert _flags(tmp_path, text, ["Yes, that is right, yes, I think so."]) == {}


def test_a_line_over_the_limit_is_flagged_with_what_was_measured_and_allowed(tmp_path):
    found = _flags(tmp_path, SRT, [LONG_LINE, "No."])
    assert list(found) == ["p1"]
    flag = found["p1"]
    assert flag.code is FlagCode.SUBTITLE_TOO_LONG
    assert flag.evidence == {
        "cues": [
            {
                "cue": "cue 1 at 00:00:01,000",
                "over": [{"limit": "chars_per_line", "measured": 53, "allowed": 42, "original": 8}],
            }
        ]
    }
    assert flag.explanation == (
        "In cue 1 at 00:00:01,000 the translation has a line of 53 characters (42 at most)."
    )


def test_more_lines_than_allowed_are_flagged(tmp_path):
    found = _flags(tmp_path, SRT, ["One.\nTwo.\nThree.", "No."])
    [over] = found["p1"].evidence["cues"][0]["over"]
    assert over == {"limit": "lines", "measured": 3, "allowed": 2, "original": 1}
    assert "3 lines (2 at most)" in found["p1"].explanation


def test_too_many_characters_a_second_are_flagged(tmp_path):
    # 21 characters in the one second of cue 2: 21 a second
    found = _flags(tmp_path, SRT, ["Hello.", "No, no, no, no, never"])
    [over] = found["p2"].evidence["cues"][0]["over"]
    assert over == {"limit": "chars_per_second", "measured": 21, "allowed": 20, "original": 4}
    assert found["p2"].explanation == (
        "In cue 2 at 00:00:05,000 the translation has 21 characters a second to read (20 at most)."
    )


def test_a_speed_just_over_the_limit_never_reads_as_the_limit(tmp_path):
    # 401 characters in 20 seconds: 20.05 a second reads 20.1, never 20
    text = "1\n00:00:00,000 --> 00:00:20,000\nBonjour.\n"
    translation = "a" * 200 + "\n" + "b" * 201
    limits = SubtitlesConfig(max_chars_per_line=None)
    [over] = _flags(tmp_path, text, [translation], limits=limits)["p1"].evidence["cues"][0]["over"]
    assert (over["measured"], over["allowed"]) == (20.1, 20)


def test_every_limit_over_in_one_cue_is_named(tmp_path):
    found = _flags(tmp_path, SRT, ["Hello.", LONG_LINE + "\n" + LONG_LINE + "\nAnd more."])
    limits = [o["limit"] for o in found["p2"].evidence["cues"][0]["over"]]
    assert limits == ["chars_per_line", "lines", "chars_per_second"]
    assert found["p2"].explanation == (
        "In cue 2 at 00:00:05,000 the translation has a line of 53 characters (42 at most), "
        "3 lines (2 at most) and 115 characters a second to read (20 at most)."
    )


def test_a_translation_within_every_limit_is_not_flagged(tmp_path):
    assert _flags(tmp_path, SRT, ["Hello and welcome, my friends.", "No."]) == {}


def test_tags_voice_labels_and_cue_settings_do_not_count(tmp_path):
    vtt = (
        "WEBVTT\n\n"
        "00:00.000 --> 00:10.000 line:0 position:20% align:start\n"
        "<v Marie>Bonjour</v> et <c.loud>salut</c>\n"
    )
    # 38 characters a viewer sees, with 31 of tags around them
    text = "<v Marie>Hello there, my good old friend</v> and <c.loud>hi</c>"
    assert _flags(tmp_path, vtt, [text], "vtt") == {}
    # the same words over the limit are flagged, counting only what is seen
    found = _flags(tmp_path, vtt, [text.replace("old friend", "old and dear friend")], "vtt")
    [over] = found["p1"].evidence["cues"][0]["over"]
    assert (over["limit"], over["measured"], over["original"]) == ("chars_per_line", 47, 16)
    assert len(text) > 42
    # bold and italic are formatting, never characters; an SRT position tag either
    srt = "1\n00:00:00,000 --> 00:00:10,000\nBonjour {\\an8}<b>toi</b>\n"
    assert _flags(tmp_path, srt, ["a" * 20 + "{\\an8}" + "a" * 22]) == {}
    assert _flags(tmp_path, srt, ["a" * 20 + "{\\an8}" + "a" * 23]) != {}


def test_wide_characters_count_as_configured(tmp_path):
    chinese = "我们今天晚上一起去看电影吧好不好呀朋友们"  # 20 wide characters
    assert width(chinese, 2) == 40 and width(chinese, 1) == 20 and width("abc", 2) == 3
    # accents written apart and invisible characters take no room
    assert width("é​", 2) == 1
    text = "1\n00:00:00,000 --> 00:00:10,000\nBonjour.\n"
    assert _flags(tmp_path, text, [chinese + "啊"]) == {}  # 21 wide characters: 42
    assert _flags(tmp_path, text, [chinese + "啊啊"]) != {}  # 22: 44 over 42
    one = SubtitlesConfig(wide_char_width=1)
    assert _flags(tmp_path, text, [chinese + "啊啊"], limits=one) == {}
    half = SubtitlesConfig(wide_char_width=1.5)
    assert _flags(tmp_path, text, [chinese[:14] + "ab"], limits=half) == {}  # 23 counted
    found = _flags(tmp_path, text, [chinese + chinese[:9]], limits=half)  # 29: 43.5 counted
    [over] = found["p1"].evidence["cues"][0]["over"]
    assert (over["measured"], over["allowed"]) == (43.5, 42)


def test_a_cue_over_a_limit_in_the_original_is_flagged_only_when_the_translation_is_worse(
    tmp_path,
):
    original = "Bonjour à toi et à tous tes amis qui sont venus."  # 48 characters
    text = f"1\n00:00:00,000 --> 00:00:10,000\n{original}\n"
    assert _flags(tmp_path, text, ["Hello to you and all the friends who came."]) == {}
    assert _flags(tmp_path, text, ["Hello to you and to all of your friends who came!"]) != {}
    no_worse = "a" * 48
    assert _flags(tmp_path, text, [no_worse]) == {}
    found = _flags(tmp_path, text, [no_worse + "aa"])
    [over] = found["p1"].evidence["cues"][0]["over"]
    assert (over["measured"], over["original"]) == (50, 48)
    assert "a line of 50 characters (42 at most), up from 48 in the original" in (
        found["p1"].explanation
    )


def test_each_limit_can_be_turned_off(tmp_path):
    off = SubtitlesConfig(max_chars_per_line=None, max_lines=None, max_chars_per_second=None)
    assert _flags(tmp_path, SRT, ["Hello.", LONG_LINE + "\nb\nc"], limits=off) == {}
    lines_only = SubtitlesConfig(max_chars_per_line=None, max_chars_per_second=None)
    found = _flags(tmp_path, SRT, ["Hello.", LONG_LINE + "\nb\nc"], limits=lines_only)
    assert [o["limit"] for o in found["p2"].evidence["cues"][0]["over"]] == ["lines"]
    stricter = SubtitlesConfig(max_chars_per_line=5)
    assert _flags(tmp_path, SRT, ["Hello there!", "No."], limits=stricter) != {}


def test_a_passage_over_two_cues_and_two_passages_in_one_cue_are_flagged(tmp_path):
    text = (
        "1\n00:00:00,000 --> 00:00:01,000\nJe suis allé\n\n"
        "2\n00:00:01,000 --> 00:00:10,000\nau marché.\n"
    )
    blocks, segments = _cues(tmp_path, text)
    spans = [make_span("p1", "s1", "s2", "I went to the big market that was just around")]
    found = long_cue_flags("srt", blocks, segments, spans, DEFAULTS)
    # shared out by the original's length: cue 1 gets the start, 26 characters in 1 second
    assert [c["cue"] for c in found["p1"].evidence["cues"]] == ["cue 1 at 00:00:00,000"]
    # two passages written into one cue are both flagged for it
    one = "1\n00:00:00,000 --> 00:00:01,000\nIl pleut. Il vente.\n"
    blocks, _ = _cues(tmp_path, one)
    block = blocks[0]
    segments = [
        Segment(id="s1", block_id=block.id, start=0, end=9, text="Il pleut."),
        Segment(id="s2", block_id=block.id, start=10, end=19, text="Il vente."),
    ]
    spans = [
        make_span("p1", "s1", "s1", "It is raining hard."),
        make_span("p2", "s2", "s2", "The wind blows too."),
    ]
    assert set(long_cue_flags("srt", blocks, segments, spans, DEFAULTS)) == {"p1", "p2"}


def test_only_subtitle_files_are_checked_and_the_scores_never_change(tmp_path):
    blocks, segments = _cues(tmp_path, SRT)
    spans = [
        make_span("p1", "s1", "s1", LONG_LINE, meaning=91.0, style=100.0),
        make_span("p2", "s2", "s2", "No."),
    ]
    assert long_cue_flags("txt", blocks, segments, spans, DEFAULTS) == {}
    assert flag_long_cues("txt", blocks, segments, spans, DEFAULTS) == spans
    flagged = flag_long_cues("srt", blocks, segments, spans, DEFAULTS)
    assert [f.code for f in flagged[0].flags] == [FlagCode.SUBTITLE_TOO_LONG]
    assert flagged[0].score == spans[0].score
    assert flagged[1] == spans[1]


def test_passages_left_as_written_or_empty_are_not_flagged(tmp_path):
    blocks, segments = _cues(tmp_path, SRT)
    spans = [make_span("p1", "s1", "s1", "  "), make_span("p2", "s2", "s2", "No.")]
    assert long_cue_flags("srt", blocks, segments, spans, DEFAULTS) == {}


def test_measure_counts_the_longest_line_every_line_and_the_speed():
    size = measure(["Hello", "there friend"], 2000, 2)
    assert (size.chars_per_line, size.lines, size.chars_per_second) == (12, 2, 8.5)
    assert measure([], None, 2).chars_per_second is None


def test_the_html_download_names_the_flag_in_plain_words(tmp_path):
    blocks, segments = _cues(tmp_path, SRT)
    report = translated_report(blocks, SRT.encode(), fmt="srt", name="f")
    spans = flag_long_cues(
        "srt",
        blocks,
        report.segments,
        [make_span("p1", "s1", "s1", LONG_LINE), make_span("p2", "s2", "s2", "No.")],
        DEFAULTS,
    )
    page = render_html(report.model_copy(update={"spans": spans}))
    assert "<b>This subtitle may be too long to read</b>: In cue 1 at 00:00:01,000" in page
    assert "subtitle_too_long" not in page


async def _no_sleep(_):
    return None


@pytest.mark.parametrize("fmt", ["srt", "vtt"])
async def test_a_run_of_a_subtitle_file_flags_its_long_cues_in_the_report(
    tmp_path, make_config, fake_backend, fmt
):
    """The fake models translate as "[en] <original>": five characters longer."""
    line = "Bonjour à toi et à tous tes amis venus."  # 39 characters
    if fmt == "srt":
        text = (
            f"1\n00:00:01,000 --> 00:00:10,000\n{line}\n\n2\n00:00:11,000 --> 00:00:12,000\nNon.\n"
        )
    else:
        text = f"WEBVTT\n\n00:01.000 --> 00:10.000\n{line}\n\n00:11.000 --> 00:12.000\nNon.\n"
    path = tmp_path / f"film.{fmt}"
    path.write_text(text, encoding="utf-8")
    report = await run_document(
        path,
        make_config(),
        {"fake": fake_backend},
        RunOptions(target_lang="en", source_lang="fr"),
        sleep=_no_sleep,
        now=lambda: datetime(2026, 12, 7, tzinfo=UTC),
    )
    assert isinstance(report, Report)
    codes = [
        [f.code for f in s.flags if f.code is FlagCode.SUBTITLE_TOO_LONG] for s in report.spans
    ]
    assert codes == [[FlagCode.SUBTITLE_TOO_LONG], []]
    [flag] = [f for f in report.spans[0].flags if f.code is FlagCode.SUBTITLE_TOO_LONG]
    [over] = flag.evidence["cues"][0]["over"]
    assert over == {"limit": "chars_per_line", "measured": 44, "allowed": 42, "original": 39}
    # a text file of the same words is never checked
    plain = tmp_path / "film.txt"
    plain.write_text(line, encoding="utf-8")
    other = await run_document(
        plain,
        make_config(subtitles={"max_chars_per_line": 5}),
        {"fake": fake_backend},
        RunOptions(target_lang="en", source_lang="fr"),
        sleep=_no_sleep,
        now=lambda: datetime(2026, 12, 7, tzinfo=UTC),
    )
    assert all(f.code is not FlagCode.SUBTITLE_TOO_LONG for s in other.spans for f in s.flags)
