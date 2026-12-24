import pytest

from coglossa.export.rows import export_basename, export_rows, is_rtl, translated_blocks
from coglossa.schema import (
    Block,
    BlockKind,
    FlagCode,
    InlineMark,
    MarkKind,
    Provenance,
    Segment,
    SpanFormatting,
)
from tests.export.conftest import make_cjk_report, make_report, make_span


def test_rows_pair_each_span_with_its_source(report):
    rows = export_rows(report)
    assert [(r.number, r.source, r.span.id) for r in rows] == [
        (1, "Chapitre un", "p1"),
        (2, "Le chat dort. Il pleut.", "p2"),
        (3, "Fin <du> & monde.", "p3"),
    ]
    assert [f.code for f in rows[1].open_flags] == [FlagCode.LOW_MEANING]
    assert rows[0].open_flags == []


def test_translated_blocks_keep_structure(report):
    blocks = translated_blocks(report)
    assert [(b.block.kind, b.text) for b in blocks] == [
        (BlockKind.HEADING, "Chapter One"),
        (BlockKind.PARAGRAPH, "The cat sleeps.\nIt rains."),
        (BlockKind.BREAK, "* * *"),
        (BlockKind.LIST_ITEM, "The end <of> & world."),
    ]


def test_a_span_across_blocks_belongs_to_the_block_it_starts_in():
    report = make_report(
        spans=[
            make_span("p1", "s1", "s2", "Chapter One. The cat sleeps."),
            make_span("p2", "s3", "s3", "It rains."),
            make_span("p3", "s4", "s4", "   "),
        ]
    )
    assert [(b.block.id, b.text) for b in translated_blocks(report)] == [
        ("b1", "Chapter One. The cat sleeps."),
        ("b2", "It rains."),
        ("b3", "* * *"),
    ]


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/data/story.txt", "story.en"),
        ("C:\\docs\\Mon livre.docx", "Mon livre.en"),
        ("", "document.en"),
    ],
)
def test_export_basename(path, expected):
    report = make_report()
    report.document.source_path = path
    assert export_basename(report) == expected


@pytest.mark.parametrize(
    ("lang", "rtl"),
    [
        ("ar", True),
        ("he-IL", True),
        ("fa", True),
        ("ur", True),
        ("az-Arab", True),
        ("ku-Arab-IQ", True),
        ("en", False),
        ("az-Latn", False),
        ("pt_BR", False),
    ],
)
def test_is_rtl(lang, rtl):
    assert is_rtl(lang) is rtl


# CGL-118: languages written without spaces join their sentences with nothing


def test_chinese_and_japanese_translations_join_sentences_with_nothing():
    for target in ("zh", "zh-Hant", "ja", "ja_JP"):
        report = make_cjk_report(target_lang=target)
        assert [b.text for b in translated_blocks(report)][1] == "猫在睡觉。下雨了。"


def test_a_spaced_language_still_joins_sentences_with_a_space():
    for target in ("en", "fr", "ko", "th", "lo", "km", "my"):
        # the same CJK passages: only the target language decides
        report = make_cjk_report(target_lang=target)
        assert [b.text for b in translated_blocks(report)][1] == "猫在睡觉。 下雨了。"


def test_chinese_dialogue_is_joined_without_a_space_on_both_sides():
    report = make_cjk_report(
        source_lang="zh",
        target_lang="zh",
        spans=[
            make_span("p1", "s1", "s1", "第一章"),
            make_span("p2", "s2", "s2", "他说：“你好。”"),
            make_span("p3", "s3", "s3", "她笑了。"),
            make_span("p4", "s4", "s4", "完。"),
        ],
    )
    segments = [
        report.segments[0],
        report.segments[1].model_copy(update={"text": "他说：“下雨了。”"}),
        report.segments[2].model_copy(update={"text": "她笑了。"}),
        report.segments[3],
    ]
    merged = report.model_copy(
        update={
            "segments": segments,
            "spans": [
                report.spans[0],
                make_span("p2", "s2", "s3", "他说：“你好。”她笑了。"),
                report.spans[3],
            ],
        }
    )
    assert [b.text for b in translated_blocks(report)][1] == "他说：“你好。”她笑了。"
    assert [r.source for r in export_rows(merged)][1] == "他说：“下雨了。”她笑了。"


def test_inline_formatting_keeps_its_place_across_an_unspaced_join():
    report = make_cjk_report(target_lang="ja")
    bold = InlineMark(kind=MarkKind.BOLD, start=0, end=2)
    p3 = report.spans[2].model_copy(
        update={"formatting": SpanFormatting(text="下雨了。", marks=[bold])}
    )
    report = report.model_copy(update={"spans": [*report.spans[:2], p3, *report.spans[3:]]})
    block = translated_blocks(report)[1]
    assert block.text == "猫在睡觉。下雨了。"
    [mark] = block.marks
    assert block.text[mark.start : mark.end] == "下雨"


def test_a_sentence_in_latin_letters_keeps_its_space_in_a_japanese_translation():
    report = make_cjk_report(
        target_lang="ja",
        spans=[
            make_span("p1", "s1", "s1", "第一章"),
            make_span("p2", "s2", "s2", "Version 2.0 is out."),
            make_span("p3", "s3", "s3", "See the notes."),
            make_span("p4", "s4", "s4", "おわり。"),
        ],
    )
    assert [b.text for b in translated_blocks(report)][1] == "Version 2.0 is out. See the notes."


def test_the_source_language_decides_how_the_source_sentences_join():
    spans = [
        make_span("p1", "s1", "s1", "Chapter One"),
        make_span("p2", "s2", "s3", "The cat sleeps. It rains."),
        make_span("p3", "s4", "s4", "The end of the world."),
    ]
    report = make_cjk_report(source_lang="ja", target_lang="en", spans=spans)
    assert [r.source for r in export_rows(report)][1] == "猫が寝ている。雨が降っている。"
    # the English translation is joined as before
    assert [b.text for b in translated_blocks(report)][1] == "The cat sleeps. It rains."


def _lined(fmt: str, source: str, *sentences: str, target_lang: str = "en"):
    """A report of one paragraph of `sentences`, each a passage of its own."""
    block = Block(
        id="b1",
        kind=BlockKind.PARAGRAPH,
        text=source,
        provenance=Provenance(source_path=f"a.{fmt}", index=0),
    )
    segments, at = [], 0
    for n, sentence in enumerate(sentences, 1):
        at = source.index(sentence, at)
        segments.append(
            Segment(id=f"s{n}", block_id="b1", start=at, end=at + len(sentence), text=sentence)
        )
        at += len(sentence)
    report = make_report(
        target_lang=target_lang,
        spans=[make_span(f"p{n}", s.id, s.id, f"T{n}.") for n, s in enumerate(segments, 1)],
    )
    document = report.document.model_copy(update={"format": fmt})
    return report.model_copy(update={"document": document, "blocks": [block], "segments": segments})


@pytest.mark.parametrize("fmt", ["docx", "pptx", "xlsx", "odt", "html", "json", "srt"])
def test_a_line_break_between_two_passages_stays(fmt):
    """CGL-273: two lines of one paragraph stay two lines."""
    report = _lined(fmt, "Un.\nDeux. Trois.\n\nQuatre.", "Un.", "Deux.", "Trois.", "Quatre.")
    assert [b.text for b in translated_blocks(report)] == ["T1.\nT2. T3.\n\nT4."]


@pytest.mark.parametrize("fmt", ["txt", "md"])
def test_a_wrapped_line_of_plain_text_is_no_break(fmt):
    report = _lined(fmt, "Un.\nDeux.", "Un.", "Deux.")
    assert [b.text for b in translated_blocks(report)] == ["T1. T2."]


def test_a_line_break_stays_in_a_language_without_spaces():
    report = _lined("pptx", "Un.\nDeux. Trois.", "Un.", "Deux.", "Trois.", target_lang="zh")
    spans = [s.model_copy(update={"text": f"{n}。"}) for n, s in enumerate(report.spans, 1)]
    [block] = translated_blocks(report.model_copy(update={"spans": spans}))
    assert block.text == "1。\n2。3。"


def test_a_line_break_beside_a_passage_without_a_translation_is_kept_once():
    """The gap runs from the last passage with text, over the one without."""
    report = _lined("pptx", "Un.\nDeux. Trois.", "Un.", "Deux.", "Trois.")
    spans = [report.spans[0], report.spans[1].model_copy(update={"text": " "}), report.spans[2]]
    [block] = translated_blocks(report.model_copy(update={"spans": spans}))
    assert block.text == "T1.\nT3."


def test_marks_move_with_the_line_break():
    report = _lined("pptx", "Un.\nDeux.", "Un.", "Deux.")
    formatting = SpanFormatting(text="T2.", marks=[InlineMark(start=0, end=2, kind=MarkKind.BOLD)])
    spans = [report.spans[0], report.spans[1].model_copy(update={"formatting": formatting})]
    [block] = translated_blocks(report.model_copy(update={"spans": spans}))
    assert block.text == "T1.\nT2."
    assert [(m.start, m.end, m.kind) for m in block.marks] == [(4, 6, MarkKind.BOLD)]
