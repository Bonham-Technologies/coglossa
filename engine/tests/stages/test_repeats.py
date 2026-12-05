"""CGL-113: the same original translated two different ways is flagged on each passage, with the
other versions and where they are. Exact, no model call, never a score change."""

from coglossa.schema import Agreement, Flag, FlagCode, KeepReason, Span, SpanScore
from coglossa.stages.repeats import (
    Passage,
    flag_repeats,
    normalise,
    repeat_flags,
    same_ending_as,
)
from coglossa.stages.score import unscored
from tests.conftest import make_segments


def _span(n: int, text: str, *, kept: KeepReason | None = None, score: SpanScore | None = None):
    return Span(
        id=f"p{n}",
        chunk_id="c1",
        start=f"s{n}",
        end=f"s{n}",
        text=text,
        agreement=Agreement.AGREE,
        chosen_from="literal",
        score=score or unscored(),
        kept=kept,
    )


def _passage(n: int, source: str, text: str, origin: str = "a", file: str | None = None):
    return Passage(
        key=(origin, n), source=source, text=text, place={"number": n}, origin=origin, file=file
    )


def test_two_translations_of_one_original_flag_both_with_the_other_version_and_where():
    segments = make_segments("Attention !", "Le chat dort.", "Attention !")
    spans = [_span(1, "Warning!"), _span(2, "The cat sleeps."), _span(3, "Caution!")]
    out = flag_repeats(spans, segments)
    first, middle, last = (s.flags for s in out)
    assert middle == []
    [flag] = first
    assert flag.code is FlagCode.INCONSISTENT_REPEAT
    assert flag.explanation == (
        "The same original is translated differently elsewhere: “Caution!” (passage 3)."
    )
    assert flag.evidence == {
        "source": "Attention !",
        "others": [{"text": "Caution!", "count": 1, "places": [{"number": 3, "span_id": "p3"}]}],
    }
    [flag] = last
    assert flag.evidence["others"] == [
        {"text": "Warning!", "count": 1, "places": [{"number": 1, "span_id": "p1"}]}
    ]
    assert "inconsistent_repeat" not in flag.explanation


def test_identical_translations_and_spacing_or_final_punctuation_differences_are_not_flagged():
    segments = make_segments("Nom", "Nom :", " Nom", "Nom", "Nom")
    spans = [
        _span(1, "Name"),
        _span(2, "Name:"),
        _span(3, "Name "),
        _span(4, "Name."),
        _span(5, "Name !"),
    ]
    assert all(s.flags == [] for s in flag_repeats(spans, segments))


def test_a_difference_in_case_or_inside_the_sentence_counts():
    segments = make_segments("Nom", "Nom")
    assert all(s.flags for s in flag_repeats([_span(1, "Name"), _span(2, "name")], segments))
    segments = make_segments("Le chat dort.", "Le chat dort.")
    spans = [_span(1, "The cat sleeps."), _span(2, "The cat, sleeps.")]
    assert all(s.flags for s in flag_repeats(spans, segments))


def test_number_only_text_left_as_written_and_empty_passages_are_skipped():
    segments = make_segments("1.", "1.", "x = 1", "x = 1", "Fin", "Fin")
    spans = [
        _span(1, "1."),
        _span(2, "1)"),
        _span(3, "x = 1", kept=KeepReason.CODE),
        _span(4, "x=1", kept=KeepReason.CODE),
        _span(5, ""),
        _span(6, "End"),
    ]
    assert all(s.flags == [] for s in flag_repeats(spans, segments))


def test_scores_and_other_flags_stay_as_they_were():
    score = SpanScore(signals={"qe": 0.9}, meaning=91.0, style=80.0, reliability="A")
    other = Flag(code=FlagCode.LOW_MEANING, explanation="low")
    segments = make_segments("Nom", "Nom")
    spans = [_span(1, "Name", score=score), _span(2, "Surname", score=score)]
    spans[0] = spans[0].model_copy(update={"flags": [other]})
    out = flag_repeats(spans, segments)
    assert [s.score for s in out] == [score, score]
    assert out[0].flags[0] == other
    assert [f.code for f in out[0].flags] == [FlagCode.LOW_MEANING, FlagCode.INCONSISTENT_REPEAT]


def test_versions_in_another_file_name_the_file_and_long_lists_are_cut():
    passages = [
        _passage(1, "Nom", "Name", origin="a", file="a.docx"),
        _passage(4, "Nom", "Surname", origin="b", file="b.docx"),
        *(_passage(n, "Nom", "Last name", origin="b", file="b.docx") for n in range(10, 17)),
    ]
    found = repeat_flags(passages)
    flag = found[("a", 1)]
    assert flag.explanation == (
        "The same original is translated differently elsewhere: “Surname” (passage 4 of b.docx); "
        "“Last name” (passage 10 of b.docx, passage 11 of b.docx, passage 12 of b.docx, "
        "passage 13 of b.docx, passage 14 of b.docx and 2 more)."
    )
    surname, last = flag.evidence["others"]
    assert surname == {
        "text": "Surname",
        "count": 1,
        "places": [{"number": 4, "file": "b.docx"}],
    }
    assert last["count"] == 7 and len(last["places"]) == 5
    # a passage of the same file is named without its file
    flag = found[("b", 4)]
    assert "“Last name” (passage 10, passage 11" in flag.explanation
    assert "“Name” (passage 1 of a.docx)" in flag.explanation
    # every passage of a group that disagrees is flagged, those that agree with each other too
    assert len(found) == 9


def test_at_most_five_other_versions_are_listed_with_a_count_of_the_rest():
    # CGL-153: a heading translated eight ways names five other versions and counts the rest
    passages = [_passage(n, "Nom", f"Name {n}", file="a.docx") for n in range(1, 9)]
    found = repeat_flags(passages)
    flag = found[("a", 1)]
    assert flag.explanation == (
        "The same original is translated differently elsewhere: “Name 2” (passage 2); "
        "“Name 3” (passage 3); “Name 4” (passage 4); “Name 5” (passage 5); "
        "“Name 6” (passage 6); and 2 other versions."
    )
    assert [o["text"] for o in flag.evidence["others"]] == [f"Name {n}" for n in range(2, 7)]
    assert flag.evidence["more_versions"] == 2
    # one left over is named in the singular
    flag = repeat_flags(passages[:7])[("a", 1)]
    assert flag.explanation.endswith("“Name 6” (passage 6); and 1 other version.")
    assert flag.evidence["more_versions"] == 1
    # five or fewer: all are listed and the evidence has no count of the rest
    flag = repeat_flags(passages[:6])[("a", 1)]
    assert flag.explanation.endswith("“Name 6” (passage 6).")
    assert len(flag.evidence["others"]) == 5 and "more_versions" not in flag.evidence


def test_a_long_version_is_shortened_in_the_explanation_only():
    long = "word " * 40
    found = repeat_flags([_passage(1, "Phrase", "Short"), _passage(2, "Phrase", long)])
    flag = found[("a", 1)]
    assert flag.evidence["others"][0]["text"] == long
    assert "…”" in flag.explanation and len(flag.explanation) < 200


def test_normalise_collapses_spacing_and_drops_final_punctuation_only():
    assert normalise("  Hello,\n world ! ") == "Hello, world"
    assert normalise("Fin。") == "Fin"
    assert normalise("¿Qué?") == "¿Qué"
    assert normalise("“Quoted.”") == "“Quoted.”"


def test_a_version_used_elsewhere_keeps_that_passages_own_spacing_and_final_punctuation():
    assert same_ending_as("Achtung!", "Warnung") == "Achtung"
    assert same_ending_as("Achtung", "Warnung :") == "Achtung :"
    assert same_ending_as(" Achtung.", "  Warnung") == "  Achtung"
