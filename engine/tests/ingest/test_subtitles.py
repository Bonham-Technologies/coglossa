"""Subtitle files (CGL-131): one block per cue with text, its times and everything else left
out of the blocks."""

import pytest

from coglossa.ingest import registry
from coglossa.ingest.base import IngestError
from coglossa.ingest.subtitles import read_cues
from coglossa.schema import BlockKind, InlineMark, MarkKind

SRT = (
    "﻿1\r\n"
    "00:00:01,000 --> 00:00:04,000\r\n"
    "<i>Bonjour,</i>\r\n"
    "mon ami.\r\n"
    "\r\n"
    "2\r\n"
    "00:00:05,000 --> 00:00:06,500 X1:10 X2:20 Y1:30 Y2:40\r\n"
    "{\\an8}- Salut.\r\n"
    "- Ça va ?\r\n"
    "\r\n"
    "3\r\n"
    "00:00:07,000 --> 00:00:08,000\r\n"
    "\r\n"
    "4\r\n"
    "00:00:09,000 --> 00:00:10,000\r\n"
    '<b>Le chat</b> dort <font color="#ff0000">ici</font>.\r\n'
)

VTT = (
    "WEBVTT - Le chat\n"
    "Kind: captions\n"
    "Language: fr\n"
    "\n"
    "STYLE\n"
    "::cue(.loud) { color: red }\n"
    "\n"
    "NOTE Une note\n"
    "qui ne se traduit pas\n"
    "\n"
    "intro\n"
    "00:01.000 --> 00:04.000 align:start position:10%\n"
    "<v Roger Bingham>Tom &amp; Jerry\n"
    "<b>dorment</b> bien.</v>\n"
    "\n"
    "00:00:05.000 --> 00:00:06.000\n"
    "<v Anne>Oui.</v> <v Paul>Non.</v>\n"
    "\n"
    "00:07.000 --> 00:08.000\n"
    "<c.loud>Attention</c> &lt;ici&gt; <00:07.500>maintenant\n"
)


def _ingest(tmp_path, name: str, text: str):
    path = tmp_path / name
    path.write_bytes(text.encode("utf-8"))
    return registry.ingest_file(path)


def test_an_srt_file_is_one_block_per_cue_with_text(tmp_path):
    doc = _ingest(tmp_path, "Film.SRT", SRT)
    assert doc.format == "srt"
    assert [b.kind for b in doc.blocks] == [BlockKind.PARAGRAPH] * 3
    # a cue of two lines is one passage; the times, numbers and the {\an8} position are left out
    assert [b.text for b in doc.blocks] == [
        "Bonjour,\nmon ami.",
        "- Salut.\n- Ça va ?",
        'Le chat dort <font color="#ff0000">ici</font>.',
    ]
    # the empty cue 3 is no block, but keeps its place in the numbering
    assert [b.provenance.locator for b in doc.blocks] == [
        "cue 1 at 00:00:01,000",
        "cue 2 at 00:00:05,000",
        "cue 4 at 00:00:09,000",
    ]
    assert doc.blocks[0].provenance.marks == [InlineMark(start=0, end=8, kind=MarkKind.ITALIC)]
    assert doc.blocks[2].provenance.marks == [InlineMark(start=0, end=7, kind=MarkKind.BOLD)]
    # tags inside the text are kept as written (CGL-111)
    assert doc.blocks[2].provenance.literals == ['<font color="#ff0000">', "</font>"]


def test_a_webvtt_file_leaves_out_its_heading_notes_and_styles(tmp_path):
    doc = _ingest(tmp_path, "film.vtt", VTT)
    assert doc.format == "vtt"
    assert [b.text for b in doc.blocks] == [
        "Tom & Jerry\ndorment bien.",  # the voice around the whole cue stays outside
        "<v Anne>Oui.</v> <v Paul>Non.</v>",
        "<c.loud>Attention</c> <ici> <00:07.500>maintenant",
    ]
    assert [b.provenance.locator for b in doc.blocks] == [
        "cue 1 at 00:01.000",
        "cue 2 at 00:00:05.000",
        "cue 3 at 00:07.000",
    ]
    assert doc.blocks[0].provenance.marks == [InlineMark(start=12, end=19, kind=MarkKind.BOLD)]
    assert doc.blocks[1].provenance.literals == ["<v Anne>", "</v>", "<v Paul>", "</v>"]
    assert doc.blocks[2].provenance.literals == ["<c.loud>", "</c>", "<00:07.500>"]


def test_a_cue_after_one_with_no_blank_line_is_its_own(tmp_path):
    text = "1\n00:00:01,000 --> 00:00:02,000\nUn.\n2\n00:00:03,000 --> 00:00:04,000\nDeux.\n"
    doc = _ingest(tmp_path, "a.srt", text)
    assert [(b.text, b.provenance.locator) for b in doc.blocks] == [
        ("Un.", "cue 1 at 00:00:01,000"),
        ("Deux.", "cue 2 at 00:00:03,000"),
    ]


def test_odd_spacing_and_cues_with_only_tags(tmp_path):
    srt = (
        "1\n00:00:01,000 --> 00:00:02,000\n  Un.  \n\n\n\n"  # spaces and blank lines
        "2\n00:00:03,000 --> 00:00:04,000\n{\\an8}\n\n"  # only a position: nothing to read
        "00:00:05,000 --> 00:00:06,000\nTrois.\n"
        "00:00:07,000 --> 00:00:08,000\nQuatre.\n\n\n"  # no number, no blank line before
    )
    doc = _ingest(tmp_path, "a.srt", srt)
    assert [(b.text, b.provenance.locator) for b in doc.blocks] == [
        ("Un.", "cue 1 at 00:00:01,000"),
        ("Trois.", "cue 3 at 00:00:05,000"),
        ("Quatre.", "cue 4 at 00:00:07,000"),
    ]
    vtt = "WEBVTT\n\n00:01.000 --> 00:02.000\nUn.\n00:03.000 --> 00:04.000\nDeux.\n"
    doc = _ingest(tmp_path, "a.vtt", vtt)
    assert [b.text for b in doc.blocks] == ["Un.", "Deux."]


def test_an_srt_file_without_cue_numbers_is_read(tmp_path):
    doc = _ingest(tmp_path, "a.srt", "00:00:01,000 --> 00:00:02,000\nUn.\n")
    assert [b.text for b in doc.blocks] == ["Un."]


@pytest.mark.parametrize(
    ("name", "text", "message"),
    [
        (
            "film.srt",
            "1\n00:00:01,000 -> 00:00:04,000\nBonjour.\n",
            "film.srt is not a readable SRT subtitle file: line 2 should give the cue's start "
            "and end times, as in 00:00:01,000 --> 00:00:04,000, but reads "
            "“00:00:01,000 -> 00:00:04,000”",
        ),
        (
            "film.srt",
            "1\n00:00:01,000 --> 00:00:04,000\nBonjour.\n\n2\n00:00:61,000 --> 00:00:62,000\nOui.",
            "line 6 should give the cue's start and end times",
        ),
        (
            "film.srt",
            "Bonjour.\n",
            "line 1 should give the cue's start and end times",
        ),
        (
            "film.srt",
            "1\n00:00:01,000 --> 00:00:04,000\nBonjour.\n\n2\n",
            "line 5 should be followed by the cue's start and end times",
        ),
        (
            "film.vtt",
            "WEBVTT\n\n00:00:01,000 --> 00:00:04,000\nBonjour.\n",
            "film.vtt is not a readable WebVTT subtitle file: line 3 should give the cue's start "
            "and end times, as in 00:00:01.000 --> 00:00:04.000, but reads "
            "“00:00:01,000 --> 00:00:04,000”",
        ),
        (
            "film.vtt",
            "WEBVTT\n\nintro\nBonjour, ceci est une très longue ligne qui ne finit jamais vraiment",
            "but reads “Bonjour, ceci est une très longue ligne qui ne finit jamais…”",
        ),
        (
            "film.vtt",
            "1\n00:00:01.000 --> 00:00:04.000\nBonjour.\n",
            "film.vtt is not a readable WebVTT subtitle file: its first line should be WEBVTT",
        ),
        (
            "film.vtt",
            "WEBVTT\n00:01.000 --> 00:04.000\nBonjour.\n",
            "line 2 is a cue's times; leave a blank line after the WEBVTT heading",
        ),
    ],
)
def test_a_malformed_file_fails_with_a_plain_message(tmp_path, name, text, message):
    with pytest.raises(IngestError) as e:
        _ingest(tmp_path, name, text)
    assert message in str(e.value)


def test_a_file_with_no_cue_text_has_nothing_to_translate(tmp_path):
    with pytest.raises(IngestError, match="contains no translatable text"):
        _ingest(tmp_path, "empty.vtt", "WEBVTT\n\n00:01.000 --> 00:02.000\n<i></i>\n")


def _ingest_bytes(tmp_path, name: str, data: bytes):
    path = tmp_path / name
    path.write_bytes(data)
    return registry.ingest_file(path)


# CGL-138: an SRT file older tools saved as Windows-1252, with letters (é, €, …) that are
# not valid UTF-8 and, for € and …, not Latin-1 either
LEGACY = "1\r\n00:00:01,000 --> 00:00:02,000\r\nÇa coûte 5 € à Noël…\r\n\r\n"
LEGACY += "2\r\n00:00:03,000 --> 00:00:04,000\r\n<i>Déjà</i> vu.\r\n"


@pytest.mark.parametrize(
    ("data", "encoding"),
    [
        (b"\xff\xfe" + LEGACY.encode("utf-16-le"), "utf-16-le"),
        (b"\xfe\xff" + LEGACY.encode("utf-16-be"), "utf-16-be"),
        (LEGACY.encode("cp1252"), "cp1252"),
    ],
)
def test_an_srt_file_saved_as_utf16_or_windows_1252_is_read(tmp_path, data, encoding):
    """CGL-138: UTF-16 with its byte order mark, and Windows-1252, are read like UTF-8, and
    each block notes the encoding, so the download is written back in it."""
    doc = _ingest_bytes(tmp_path, "vieux.srt", data)
    utf8 = _ingest(tmp_path, "neuf.srt", LEGACY)
    assert [b.text for b in doc.blocks] == ["Ça coûte 5 € à Noël…", "Déjà vu."]
    assert [b.provenance.marks for b in doc.blocks] == [b.provenance.marks for b in utf8.blocks]
    assert {b.provenance.encoding for b in doc.blocks} == {encoding}
    assert {b.provenance.encoding for b in utf8.blocks} == {None}


@pytest.mark.parametrize(
    ("name", "data"),
    [
        # 0x81 is no letter in Windows-1252 either, and Ç in Latin-1 is not UTF-8
        ("latin.srt", "1\n00:00:01,000 --> 00:00:02,000\nÇa va.\x81\n".encode("latin-1")),
        # WebVTT is UTF-8 by its standard (CGL-138 is about SRT)
        ("latin.vtt", "WEBVTT\n\n00:01.000 --> 00:02.000\nÇa va.\n".encode("cp1252")),
        ("wide.vtt", b"\xff\xfe" + "WEBVTT\n\n00:01.000 --> 00:02.000\nOui.\n".encode("utf-16-le")),
    ],
)
def test_a_file_that_is_not_utf8_is_refused(tmp_path, name, data):
    with pytest.raises(IngestError, match=f"{name} is not valid UTF-8 \\(byte \\d+\\); re-save"):
        _ingest_bytes(tmp_path, name, data)


def test_a_broken_utf16_file_is_refused(tmp_path):
    data = b"\xff\xfe" + "1\n00:00:01,000 --> 00:00:02,000\nOui.\n".encode("utf-16-le")
    with pytest.raises(IngestError, match=r"odd\.srt is not valid UTF-16 \(byte \d+\); re-save"):
        _ingest_bytes(tmp_path, "odd.srt", data + b"\x00")


@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be"])
@pytest.mark.parametrize("name", ["wide.srt", "wide.vtt"])
def test_utf16_without_a_byte_order_mark_is_refused_in_plain_words(tmp_path, codec, name):
    """CGL-184: not the misleading "line 1 should give the cue's times" message."""
    body = "1\n00:00:01,000 --> 00:00:02,000\nOui.\n"
    if name.endswith(".vtt"):
        body = "WEBVTT\n\n00:01.000 --> 00:02.000\nOui.\n"
    with pytest.raises(IngestError) as e:
        _ingest_bytes(tmp_path, name, body.encode(codec))
    assert str(e.value) == (
        f"{name} looks like UTF-16 saved without its byte-order marker; "
        "re-save it as UTF-8 and try again"
    )


# CGL-157: a UTF-8 file with a stray byte (cut in the middle of a letter, or two files joined)
# is refused, not read as Windows-1252 with every accent turned into two wrong letters
_CUT = (LEGACY + "3\r\n00:00:05,000 --> 00:00:06,000\r\nÀ bientôt…").encode("utf-8")[:-1]
_STRAY = LEGACY.encode("utf-8").replace(b"vu.", b"v\xe9u.")
_JOINED = LEGACY.encode("utf-8") + "\r\n3\r\n00:00:05,000 --> 00:00:06,000\r\nÉté\r\n".encode(
    "cp1252"
)


@pytest.mark.parametrize(
    ("data", "first"),
    [
        # one stray byte in the middle of the file: é in Windows-1252, then an ASCII letter
        (_STRAY, _STRAY.index(b"\xe9u.")),
        # cut in the middle of its last letter: two of the three bytes of …, one mistake
        (_CUT, len(_CUT) - 2),
        # a UTF-8 file joined to a Windows-1252 one: É and é
        (_JOINED, _JOINED.index(b"\xc9t")),
    ],
)
def test_a_utf8_srt_file_with_stray_bytes_is_refused(tmp_path, data, first):
    data.decode("cp1252")  # every one of them would read as Windows-1252, garbled
    with pytest.raises(IngestError, match=rf"^mixed\.srt is not valid UTF-8 \(byte {first}\); "):
        _ingest_bytes(tmp_path, "mixed.srt", data)


@pytest.mark.parametrize(
    "text",
    [
        # ß then “ and É then … are each a valid two-byte UTF-8 letter; one such pair, or a few
        # among letters such as é that are not UTF-8, leave the file Windows-1252
        "„Spaß“, sagte er.",
        "ÉTÉ…",
        "„Spaß“ im ÉTÉ… Ça coûte 5 € à Noël, déjà.",
        # plain ASCII but for one letter: nothing in it looks like UTF-8
        "Café.",
    ],
)
def test_a_windows_1252_srt_file_with_utf8_like_pairs_is_read(tmp_path, text):
    data = f"1\r\n00:00:01,000 --> 00:00:02,000\r\n{text}\r\n".encode("cp1252")
    doc = _ingest_bytes(tmp_path, "alt.srt", data)
    assert [b.text for b in doc.blocks] == [text]
    assert {b.provenance.encoding for b in doc.blocks} == {"cp1252"}


def test_a_webvtt_line_of_spaces_does_not_end_a_cue(tmp_path):
    """Only an empty line ends a WebVTT cue: YouTube's automatic captions put a line holding
    one space before the words."""
    vtt = (
        "WEBVTT\n"
        "Kind: captions\n"
        "Language: en\n"
        "\n"
        "00:00:00.000 --> 00:00:02.000 align:start position:0%\n"
        " \n"
        "hello<00:00:00.480><c> there</c>\n"
        "\n"
        " \n"  # a block of spaces alone: nothing to read
        "\n"
        "00:00:02.000 --> 00:00:04.000 align:start position:0%\n"
        "hello there\n"
        " \n"
        "general<00:00:02.900><c> Kenobi</c>\n"
    )
    doc = _ingest(tmp_path, "auto.en.vtt", vtt)
    assert [(b.text, b.provenance.locator) for b in doc.blocks] == [
        ("hello<00:00:00.480><c> there</c>", "cue 1 at 00:00:00.000"),
        ("hello there\n \ngeneral<00:00:02.900><c> Kenobi</c>", "cue 2 at 00:00:02.000"),
    ]


def test_an_srt_line_of_spaces_ends_a_cue(tmp_path):
    """SRT players take a line of spaces for a blank line."""
    srt = "1\n00:00:01,000 --> 00:00:02,000\nUn.\n \n2\n00:00:03,000 --> 00:00:04,000\nDeux.\n"
    doc = _ingest(tmp_path, "a.srt", srt)
    assert [b.text for b in doc.blocks] == ["Un.", "Deux."]


def test_webvtt_regions_header_lines_and_numbered_cues(tmp_path):
    vtt = (
        "WEBVTT\n"
        "Kind: subtitles\n"
        "Language: fr\n"
        "\n"
        "REGION\n"
        "id:bas\n"
        "width:40% lines:3 regionanchor:0%,100% viewportanchor:10%,90%\n"
        "\n"
        "1\n"
        "00:01.000 --> 00:02.000 region:bas\n"
        "Un.\n"
        "\n"
        "2\n"
        "01:00:03.000 --> 01:00:04.000\n"
        "Deux.\n"
    )
    doc = _ingest(tmp_path, "a.vtt", vtt)
    assert [(b.text, b.provenance.locator) for b in doc.blocks] == [
        ("Un.", "cue 1 at 00:01.000"),
        ("Deux.", "cue 2 at 01:00:03.000"),
    ]


@pytest.mark.parametrize("text", ["1 < 2 et 3 > 2", "<< Bonjour >>", "a <- b -> c"])
def test_angle_brackets_that_are_not_tags_are_srt_text(tmp_path, text):
    doc = _ingest(tmp_path, "a.srt", f"1\n00:00:01,000 --> 00:00:02,000\n{text}\n")
    assert doc.blocks[0].text == text
    assert doc.blocks[0].provenance.literals == []


def test_a_one_line_cue_keeps_the_files_line_breaks():
    srt = "1\r\n00:00:01,000 --> 00:00:02,000\r\nUn.\r\n"
    assert read_cues(srt, "a.srt", "srt")[0].newline == "\r\n"
    vtt = "WEBVTT\r\n\r\n00:01.000 --> 00:02.000\r\nUn.\r\n"
    assert read_cues(vtt, "a.vtt", "vtt")[0].newline == "\r\n"


def test_a_webvtt_cue_named_by_a_line_of_spaces_is_read(tmp_path):
    doc = _ingest(tmp_path, "a.vtt", "WEBVTT\n\n \n00:01.000 --> 00:02.000\nUn.\n\nNOTE\nfin\n")
    assert [b.text for b in doc.blocks] == ["Un."]


def test_a_webvtt_cue_right_after_a_note_with_no_blank_line_is_read():
    """CGL-158: the ticket's probe; "Lost" used to be left out with the note."""
    cues = read_cues("WEBVTT\n\nNOTE\nfoo\n00:01.000 --> 00:02.000\nLost\n", "a.vtt", "vtt")
    assert [(c.text, c.locator) for c in cues] == [("Lost", "cue 1 at 00:01.000")]


@pytest.mark.parametrize(
    "block",
    [
        "NOTE\nfoo",
        "NOTE une note\nsur deux\nlignes",
        "STYLE\n::cue { color: lime }",
        "REGION\nid:a",
    ],
)
def test_a_webvtt_cue_right_after_a_note_style_or_region_is_read(tmp_path, block):
    """CGL-158: as in WebVTT's parsing algorithm, a line with --> after a NOTE, STYLE or REGION
    block's second line ends the block and starts a cue, even with no blank line before it."""
    text = f"WEBVTT\n\n{block}\n00:01.000 --> 00:02.000\nLost\n\n00:03.000 --> 00:04.000\nBye\n"
    doc = _ingest(tmp_path, "a.vtt", text)
    assert [b.text for b in doc.blocks] == ["Lost", "Bye"]
    assert [b.provenance.locator for b in doc.blocks] == [
        "cue 1 at 00:01.000",
        "cue 2 at 00:03.000",
    ]


def test_the_line_before_a_cue_right_after_a_note_stays_in_the_note():
    """CGL-158: WebVTT takes a cue's identifier only from the line before a timing line that
    opens a block, so here `id` is the note's, and cues that follow without a blank line are
    each read."""
    text = "WEBVTT\n\nNOTE\nfoo\nid\n00:01.000 --> 00:02.000\nLost\n00:03.000 --> 00:04.000\nToo\n"
    cues = read_cues(text, "a.vtt", "vtt")
    assert [(c.text, c.locator) for c in cues] == [
        ("Lost", "cue 1 at 00:01.000"),
        ("Too", "cue 2 at 00:03.000"),
    ]
    assert text[: cues[0].start] == "WEBVTT\n\nNOTE\nfoo\nid\n00:01.000 --> 00:02.000\n"


def test_a_cue_right_after_a_note_with_broken_times_fails(tmp_path):
    """CGL-158: the line with --> that ends a note is a cue's, so broken times there make the
    file unreadable, as for any other cue, instead of its text being left out as the note's."""
    text = "WEBVTT\n\nNOTE\nfoo\n00:01 --> 00:02\nLost\n"
    with pytest.raises(IngestError, match="line 5 should give the cue's start and end times"):
        _ingest(tmp_path, "a.vtt", text)


@pytest.mark.parametrize("name", ["NOTE 1", "NOTE", "STYLE intro", "REGION\tleft"])
def test_a_webvtt_cue_named_like_a_note_style_or_region_is_read(tmp_path, name):
    """CGL-144: a block whose next line is a timing line is a cue, whatever its identifier;
    real NOTE, STYLE and REGION blocks are still left out."""
    text = (
        "WEBVTT\n\n"
        "NOTE a real note\nover two lines\n\n"
        "STYLE\n::cue { color: lime }\n\n"
        f"{name}\n00:01.000 --> 00:04.000\nHi\n\n"
        "NOTE\n00:05.000 is mentioned here but this is a note\n\n"
        "2\n00:06.000 --> 00:07.000\nBye\n"
    )
    doc = _ingest(tmp_path, "a.vtt", text)
    assert [b.text for b in doc.blocks] == ["Hi", "Bye"]
    assert doc.blocks[0].provenance.locator == "cue 1 at 00:01.000"


def test_a_webvtt_cue_named_like_a_note_with_broken_times_fails(tmp_path):
    """CGL-144: a block whose next line has --> is a cue, so its broken times make the file
    unreadable, as for any other cue, instead of its text being left out as a note's."""
    text = "WEBVTT\n\nNOTE 1\n00:01 --> 00:04\nHi\n"
    with pytest.raises(IngestError, match="line 4 should give the cue's start and end times"):
        _ingest(tmp_path, "a.vtt", text)
