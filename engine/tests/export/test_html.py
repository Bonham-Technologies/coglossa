import re

from coglossa.export.html import render_html
from coglossa.export.rows import FLAG_TITLES
from coglossa.schema import BlockKind, Flag, FlagCode, GlossaryEntry, Guide, KeepReason
from coglossa.scoring.avoided import avoided_check
from coglossa.scoring.literals import literal_check
from coglossa.scoring.untranslated import untranslated_check
from tests.export.conftest import make_cjk_report, make_report, make_span


def test_html_is_self_contained(report):
    page = render_html(report)
    assert page.startswith('<!doctype html>\n<html lang="en">')
    for forbidden in ("<script", "<link", "http://", "https://", "@import", "url("):
        assert forbidden not in page
    assert '<meta charset="utf-8">' in page


def test_html_escapes_text_and_marks_direction(report):
    page = render_html(report)
    assert "Fin &lt;du&gt; &amp; monde." in page
    assert "The end &lt;of&gt; &amp; world." in page
    assert "<of>" not in page
    assert "The cat sleeps.<br>It rains." in page
    # every source and translation cell lets the browser pick the direction
    assert page.count('<td dir="auto" lang="fr">') == 3
    assert page.count('<td dir="auto" lang="en">') == 3


def test_html_lists_open_flags_scores_and_notices(report):
    page = render_html(report)
    assert "<b>The meaning may have shifted</b>: Meaning score 55 is below 70." in page
    assert "Style drifts." not in page and "The style doesn" not in page  # dismissed
    rows = re.findall(r'<tr id="p(\d)"( class="flagged")?>', page)
    assert rows == [("1", ""), ("2", ' class="flagged"'), ("3", "")]
    assert "<td>92</td><td>88</td>" in page
    assert "<td>55</td><td>70</td>" in page
    assert "<td>—</td><td>—</td>" in page
    assert "Scores for fr→en are less reliable — review more broadly." in page
    assert "A cat sleeps while it rains." in page
    assert "<title>story.txt (fr → en)</title>" in page
    assert "3 passages · 1 open flag" in page


def test_html_without_summary_or_notices():
    report = make_report()
    report.guide.summary = ""
    report.notices = []
    page = render_html(report)
    assert "<h2>Summary</h2>" not in page
    assert 'class="notice"' not in page


def test_html_lists_a_passage_left_untranslated():
    found = untranslated_check("Le chat dort. Il pleut.", "Le chat dort. Il pleut.", "en")
    flag = Flag(
        code=FlagCode.UNTRANSLATED, explanation=found.explanation(), evidence=found.as_evidence()
    )
    report = make_report(
        spans=[
            make_span("p1", "s1", "s1", "Chapter One"),
            make_span("p2", "s2", "s3", "Le chat dort. Il pleut.", flags=[flag]),
            make_span("p3", "s4", "s4", "The end."),
        ]
    )
    page = render_html(report)
    assert (
        "<b>This passage may not have been translated</b>: This passage may not have been "
        "translated: the translation is the same as the original." in page
    )
    assert '<tr id="p2" class="flagged">' in page


def test_html_lists_a_placeholder_that_was_dropped():
    found = literal_check("Bonjour {name} !", "Hello!")
    flag = Flag(
        code=FlagCode.LITERAL_MISMATCH,
        explanation=found.explanation(),
        evidence=found.as_evidence(),
    )
    report = make_report(
        spans=[
            make_span("p1", "s1", "s1", "Chapter One"),
            make_span("p2", "s2", "s3", "Hello!", flags=[flag]),
            make_span("p3", "s4", "s4", "The end."),
        ]
    )
    page = render_html(report)
    assert (
        "<b>A link, email or placeholder was changed</b>: A placeholder is missing: the original "
        "has {name}; the translation doesn&#x27;t." in page
    )
    assert '<tr id="p2" class="flagged">' in page


def test_html_keeps_the_indentation_of_text_left_as_written():
    """CGL-111: code keeps its spacing; translated passages wrap as before."""
    code = make_span("p2", "s2", "s3", "for x in y:\n    print(x)").model_copy(
        update={"kept": KeepReason.CODE}
    )
    report = make_report(
        spans=[
            make_span("p1", "s1", "s1", "Chapter One"),
            code,
            make_span("p3", "s4", "s4", "The end."),
        ]
    )
    page = render_html(report)
    assert "td.kept { white-space: pre-wrap; }" in page
    assert '<td dir="auto" lang="en" class="kept">for x in y:<br>    print(x)</td>' in page
    assert '<td dir="auto" lang="en">The end.</td>' in page


def test_html_names_every_flag_in_plain_words_never_by_its_code():
    """CGL-113: the download shows a flag's plain title, as the passage panel does."""
    assert set(FLAG_TITLES) == set(FlagCode)
    flag = Flag(
        code=FlagCode.INCONSISTENT_REPEAT,
        explanation="The same original is translated differently elsewhere: “End” (passage 3).",
    )
    report = make_report(
        spans=[
            make_span("p1", "s1", "s1", "Chapter One"),
            make_span("p2", "s2", "s3", "The cat sleeps.", flags=[flag]),
            make_span("p3", "s4", "s4", "The end."),
        ]
    )
    page = render_html(report)
    assert "<b>Translated differently elsewhere</b>: The same original" in page
    assert "inconsistent_repeat" not in page


def test_html_shows_japanese_source_sentences_without_a_space_between_them():
    # CGL-118
    spans = [
        make_span("p1", "s1", "s1", "第一章"),
        make_span("p2", "s2", "s3", "猫在睡觉。下雨了。"),
        make_span("p3", "s4", "s4", "世界的尽头。"),
    ]
    page = render_html(make_cjk_report(spans=spans))
    assert '<td dir="auto" lang="ja">猫が寝ている。雨が降っている。</td>' in page


def test_html_names_a_term_the_guide_says_to_avoid():
    """CGL-147: the flag's plain title and its explanation, with what to use instead."""
    entry = GlossaryEntry(term="chat", rendering="cat", avoid=["kitty"])
    found = avoided_check(
        "Le chat dort.", "The kitty sleeps.", Guide(summary="", style_guide="", glossary=[entry])
    )
    flag = Flag(
        code=FlagCode.AVOIDED_TERM, explanation=found.explanation(), evidence=found.as_evidence()
    )
    report = make_report(
        spans=[
            make_span("p1", "s1", "s1", "Chapter One"),
            make_span("p2", "s2", "s3", "The kitty sleeps.", flags=[flag]),
            make_span("p3", "s4", "s4", "The end."),
        ]
    )
    page = render_html(report)
    assert (
        "<b>This passage uses a term the guide says to avoid</b>: This passage uses a term the "
        "guide says to avoid: “kitty” for “chat”, where the guide asks for “cat”." in page
    )
    assert "avoided_term" not in page


def test_html_names_an_answer_given_instead_of_a_translation():
    """CGL-162: the flag reads "This may be an answer, not a translation", never its code."""
    flag = Flag(
        code=FlagCode.NOT_A_TRANSLATION,
        explanation="The checker found that this passage may answer the text instead of "
        "translating it: It answers the question.",
    )
    report = make_report(
        spans=[
            make_span("p1", "s1", "s1", "Chapter One"),
            make_span("p2", "s2", "s3", "The answer is 42.", flags=[flag]),
            make_span("p3", "s4", "s4", "The end."),
        ]
    )
    page = render_html(report)
    assert FLAG_TITLES[FlagCode.NOT_A_TRANSLATION] == "This may be an answer, not a translation"
    assert "<b>This may be an answer, not a translation</b>: The checker found" in page
    assert "not_a_translation" not in page


def test_a_picture_description_says_so(report):
    """CGL-197: a passage that is a picture's description is named in plain words."""
    alt = report.blocks[3].model_copy(update={"kind": BlockKind.ALT_TEXT})
    page = render_html(report.model_copy(update={"blocks": [*report.blocks[:3], alt]}))
    assert (
        '<td dir="auto" lang="fr"><span class="kind">Picture description:</span> '
        "Fin &lt;du&gt; &amp; monde.</td>"
    ) in page
    assert page.count("Picture description") == 1
    assert "Picture description" not in render_html(report)


def test_chart_and_diagram_text_say_so(report):
    """CGL-201: a passage of a chart's or a diagram's text is named in plain words."""
    chart = report.blocks[0].model_copy(update={"kind": BlockKind.CHART_TEXT})
    diagram = report.blocks[3].model_copy(update={"kind": BlockKind.DIAGRAM_TEXT})
    page = render_html(report.model_copy(update={"blocks": [chart, *report.blocks[1:3], diagram]}))
    assert '<span class="kind">Chart text:</span> Chapitre un</td>' in page
    assert '<span class="kind">Diagram text:</span> Fin &lt;du&gt; &amp; monde.</td>' in page
    assert "chart_text" not in page and "diagram_text" not in page


def test_a_comment_says_so(report):
    """CGL-202: a passage that is a comment left on the file is named in plain words."""
    comment = report.blocks[3].model_copy(update={"kind": BlockKind.COMMENT})
    page = render_html(report.model_copy(update={"blocks": [*report.blocks[:3], comment]}))
    assert (
        '<td dir="auto" lang="fr"><span class="kind">Comment:</span> '
        "Fin &lt;du&gt; &amp; monde.</td>"
    ) in page
    assert page.count('class="kind"') == 1
