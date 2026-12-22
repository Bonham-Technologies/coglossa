"""CGL-244: which passages of a file's earlier version its new one keeps. Pure functions: no
database, no model."""

import time
from datetime import UTC, datetime

import pytest

from coglossa.schema import (
    Agreement,
    Block,
    BlockKind,
    CarriedFrom,
    Chunk,
    Entity,
    Flag,
    FlagCode,
    FlagStatus,
    GlossaryEntry,
    Guide,
    InlineMark,
    KeepReason,
    MarkKind,
    Provenance,
    Segment,
    Span,
    SpanFormatting,
    SpanScore,
)
from coglossa.versions import (
    MAX_REMOVED,
    CarryPlan,
    Check,
    EarlierPassage,
    EarlierVersion,
    normalise,
    pair_passages,
    plan_carry,
)

CHECKED_AT = datetime(2026, 12, 1, tzinfo=UTC)
NO_GUIDE = Guide(summary="", style_guide="")


def _each(texts: list[str]) -> list[tuple[int, int]]:
    """One passage per segment."""
    return [(i, i) for i in range(len(texts))]


def _pair(old: list[str], new: list[str], passages: list[tuple[int, int]] | None = None):
    return pair_passages(old, new, _each(old) if passages is None else passages)


def test_unchanged_originals_pair_and_changed_new_and_removed_ones_do_not():
    old = ["The first.", "The second.", "The third.", "The fourth."]
    new = ["The first.", "The second, changed.", "Quite new.", "The fourth."]
    paired = _pair(old, new)
    assert paired.places == {0: (0,), 3: (3,)}
    assert paired.removed == [1, 2]


@pytest.mark.parametrize(
    ("old", "new", "same"),
    [
        ("You are coming.", "You are coming?", False),
        ("You are coming.", "You are coming", False),
        ("You are coming.", "You are coming.\u201d", False),
        ("You are coming.", "you are coming.", False),
        ("Il  est\u00a0là.", "Il est là.", True),
        ("Il est la\u0300.", "Il est là.", True),
    ],
)
def test_only_spacing_and_unicode_composition_are_set_aside(old, new, same):
    """The owner's term 3: a changed final punctuation mark is a change."""
    assert (normalise(old) == normalise(new)) is same
    assert _pair([old], [new]).places == ({0: (0,)} if same else {})


def test_a_repeated_original_is_placed_by_its_neighbours():
    old = ["A.", "Yes.", "B.", "Yes.", "C."]
    new = ["A.", "B.", "Yes.", "C.", "Yes."]
    paired = _pair(old, new)
    assert paired.places == {0: (0,), 2: (1,), 3: (2,), 4: (3,)}
    assert paired.removed == []  # the first "Yes." is still in the file, only elsewhere


def test_a_repeated_original_with_nothing_unchanged_beside_it_is_not_paired():
    """It could be either of them, and each may have its own translation."""
    old = ["Ready?", "Yes.", "Sure?", "Yes.", "Go."]
    paired = _pair(old, ["Hungry?", "Yes.", "Really?", "Yes.", "Stop."])
    assert paired.places == {} and paired.removed == [0, 2, 4]
    assert _pair(old, ["Hungry?", "Yes.", "Really?", "Yes.", "Go."]).places == {3: (3,), 4: (4,)}
    # an original that is there once in each needs no neighbour
    assert _pair(["A.", "Yes.", "B."], ["C.", "Yes.", "D."]).places == {1: (1,)}
    # an unchanged file is paired whole, however much it repeats
    assert len(_pair(["Yes."] * 4, ["Yes."] * 4).places) == 4


def test_repeated_originals_together_do_not_say_which_they_are():
    """ "Yes." and "No." stand beside each other in both answers of the old file, so neither says
    whose answer the new one's is: only an original that is there once, or an end, does."""
    old = ["Ready?", "Yes.", "No.", "Sure?", "Yes.", "No.", "Go."]
    assert _pair(old, ["Hungry?", "Yes.", "No.", "Stop."]).places == {}
    assert _pair(old, ["Hungry?", "Sure?", "Yes.", "No.", "Stop."]).places == {
        3: (1,),
        4: (2,),
        5: (3,),
    }


def test_a_long_table_of_repeated_cells_is_compared_in_no_time():
    """Every other cell of a table is the same and all the rest changed: a comparison that tries
    every pair of the same cells would keep the worker busy for hours."""
    rows = 20_000
    old = [cell for n in range(rows) for cell in (f"Old {n}.", "Yes.")]
    new = [cell for n in range(rows) for cell in (f"New {n}.", "Yes.")]
    started = time.monotonic()
    paired = _pair([*old, "One."], [*new, "Two."])
    assert time.monotonic() - started < 30
    assert paired.places == {} and len(paired.removed) == rows + 1


def test_a_repeated_original_that_is_there_once_less_is_removed_once():
    assert _pair(["Yes.", "A.", "Yes."], ["A.", "Yes."]).removed == [0]


def test_a_passage_that_only_moved_is_neither_kept_nor_removed():
    paired = _pair(["A.", "B.", "C."], ["B.", "C.", "A."])
    assert paired.places == {1: (0,), 2: (1,)}
    assert paired.removed == []


def test_a_passage_of_several_originals_needs_them_together_and_in_order():
    old = ["A.", "B.", "C.", "D."]
    passages = [(0, 1), (2, 3)]
    paired = _pair(old, ["A.", "B.", "C.", "New.", "D."], passages)
    assert paired.places == {0: (0, 1)}
    assert paired.removed == []  # its text is all there, split up
    assert _pair(old, ["A.", "B.", "C."], passages).removed == [1]


def test_a_long_file_with_one_change_pairs_all_the_rest():
    old = ["Same." if n % 2 else f"Line {n}." for n in range(6000)]
    new = [*old[:3000], "Added.", *old[3000:]]
    paired = _pair(old, new)
    assert paired.places == {n: (n + (n >= 3000),) for n in range(6000)}


# What is kept of a version: plan_carry


def _blocks(*texts: str, **provenance) -> list[Block]:
    return [
        Block(
            id=f"b{n}",
            kind=BlockKind.PARAGRAPH,
            text=text,
            provenance=Provenance(source_path="f", index=n, **provenance),
        )
        for n, text in enumerate(texts, start=1)
    ]


def _segments(blocks: list[Block], prefix: str = "s") -> list[Segment]:
    """A block's text is one segment, or one for each of its lines."""
    out: list[Segment] = []
    for b in blocks:
        start = 0
        for line in b.text.split("\n"):
            end = start + len(line)
            out.append(
                Segment(
                    id=f"{prefix}{len(out) + 1}", block_id=b.id, start=start, end=end, text=line
                )
            )
            start = end + 1
    return out


def _passage(n: int, start: str, end: str, text: str, *, check=True, **span) -> EarlierPassage:
    return EarlierPassage(
        span_id=f"row{n}",
        number=n,
        span=Span(
            id=f"p{n}",
            chunk_id="c1",
            start=start,
            end=end,
            text=text,
            agreement=Agreement.AGREE,
            chosen_from="literal",
            rationale="why",
            score=SpanScore(signals={"qe": 0.9}, meaning=90.0, style=80.0),
            **span,
        ),
        check=Check(text, 1, by="ana", at=CHECKED_AT) if check else None,
        scores_version=1,
    )


def _earlier(blocks: list[Block], passages=None) -> EarlierVersion:
    segments = _segments(blocks)
    if passages is None:
        passages = [_passage(n, s.id, s.id, f"T {s.text}") for n, s in enumerate(segments, 1)]
    return EarlierVersion(1, "run1", passages, segments, blocks)


def _plan(earlier, blocks, *, cuts=(), guide=NO_GUIDE) -> CarryPlan:
    """`cuts`: the places a new chunk starts at."""
    segments = _segments(blocks, "n")
    edges = [0, *cuts, len(segments)]
    chunks = [
        Chunk(id=f"c{k}", segment_ids=[s.id for s in segments[a:b]])
        for k, (a, b) in enumerate(zip(edges, edges[1:], strict=False), start=1)
    ]
    return plan_carry(earlier, segments, blocks, chunks, guide)


def _kept(plan: CarryPlan) -> list[tuple[str, str, str]]:
    return [(p.start, p.end, p.text) for ps in plan.carried.values() for p in ps]


def test_a_checked_passage_is_kept_with_its_text_scores_and_origin():
    plan = _plan(_earlier(_blocks("A.", "B.")), _blocks("New.", "B."))
    (kept,) = plan.carried["c1"]
    assert (kept.start, kept.end, kept.text) == ("n2", "n2", "T B.")
    assert kept.score == SpanScore(signals={"qe": 0.9}, meaning=90.0, style=80.0)
    assert (kept.rationale, kept.agreement) == ("why", Agreement.AGREE)
    assert kept.origin == CarriedFrom(
        from_version=1,
        origin_version=1,
        checked_version=1,
        checked_by="ana",
        checked_at=CHECKED_AT,
        from_run_id="run1",
        from_span_id="row2",
    )
    assert [(r.number, r.source) for r in plan.removed] == [(1, "A.")]
    assert plan.removed_total == 1


def test_only_text_a_person_checked_is_kept():
    """The owner's term 1."""
    blocks = _blocks("A.", "B.", "C.")
    passages = [
        _passage(1, "s1", "s1", "T A.", check=False),
        _passage(2, "s2", "s2", "T B."),
        _passage(3, "s3", "s3", "  "),  # approved, but there is no text to keep
    ]
    assert _kept(_plan(_earlier(blocks, passages), blocks)) == [("n2", "n2", "T B.")]


def test_the_text_kept_is_the_text_checked_not_a_later_change():
    blocks = _blocks("A.")
    passage = _passage(1, "s1", "s1", "Checked.")
    swept = passage.span.model_copy(update={"text": "Changed since."})
    earlier = _earlier(
        blocks, [EarlierPassage("row1", 1, swept, passage.check, 1, scored_before_edit=True)]
    )
    (kept,) = _plan(earlier, blocks).carried["c1"]
    assert kept.text == "Checked." and kept.origin.scored_before_edit


CAT = GlossaryEntry(term="chat", rendering="cat", locked=True)


@pytest.mark.parametrize(
    ("guide", "text", "kept"),
    [
        ({"glossary": [CAT]}, "The feline sleeps.", False),
        ({"glossary": [CAT]}, "The cat sleeps.", True),
        ({"glossary": [CAT.model_copy(update={"locked": False})]}, "The feline sleeps.", True),
        (
            {
                "entities": [
                    Entity(name="Marie", kind="person", rendering="Mary", locked=True, gender="f")
                ]
            },
            "Marie's feline sleeps.",
            False,
        ),
    ],
)
def test_every_locked_entry_is_checked_whenever_it_was_locked(guide, text, kept):
    """The owner's term 2 and criterion 4."""
    blocks = _blocks("Le chat de Marie dort.")
    plan = _plan(
        _earlier(blocks, [_passage(1, "s1", "s1", text)]),
        blocks,
        guide=NO_GUIDE.model_copy(update=guide),
    )
    assert bool(_kept(plan)) is kept
    assert plan.sent_back_for_guide == (0 if kept else 1)


def test_a_rendering_the_guide_says_to_avoid_sends_a_passage_back():
    """The locked entries alone don't cover it: the term isn't even locked."""
    guide = Guide(
        summary="",
        style_guide="",
        glossary=[GlossaryEntry(term="chat", rendering="cat", avoid=["kitty"])],
    )
    blocks = _blocks("Le chat dort.")
    for text, sent_back in (("The kitty sleeps.", 1), ("The cat sleeps.", 0)):
        plan = _plan(_earlier(blocks, [_passage(1, "s1", "s1", text)]), blocks, guide=guide)
        assert plan.sent_back_for_guide == sent_back
        assert len(_kept(plan)) == 1 - sent_back


def test_a_term_across_two_originals_is_checked_in_the_text_the_sweep_reads():
    """The originals are joined as the sweep joins them, so what is kept is not then swept."""
    guide = Guide(
        summary="",
        style_guide="",
        glossary=[GlossaryEntry(term="chat noir", rendering="black cat", locked=True)],
    )
    blocks = _blocks("Voici le chat\nnoir.")
    passage = _passage(1, "s1", "s2", "Here is the dark cat.")
    plan = _plan(_earlier(blocks, [passage]), blocks, guide=guide)
    assert plan.sent_back_for_guide == 1 and plan.carried == {}


def test_a_passage_of_several_originals_is_kept_whole():
    earlier = _earlier(
        _blocks("A.\nB.\nC."), [_passage(1, "s1", "s2", "T AB."), _passage(2, "s3", "s3", "T C.")]
    )
    plan = _plan(earlier, _blocks("A.\nB.\nChanged."))
    assert _kept(plan) == [("n1", "n2", "T AB.")]


def test_a_passage_whose_originals_fall_in_two_chunks_is_not_kept():
    earlier = _earlier(_blocks("A.\nB."), [_passage(1, "s1", "s2", "T AB.")])
    assert _kept(_plan(earlier, _blocks("A.\nB."), cuts=[1])) == []
    assert _kept(_plan(earlier, _blocks("A.\nB."))) == [("n1", "n2", "T AB.")]


def test_a_passage_over_a_paragraph_break_that_is_new_or_gone_is_not_kept():
    joined, apart = _blocks("A.\nB."), _blocks("A.", "B.")
    passage = [_passage(1, "s1", "s2", "T AB.")]
    assert _kept(_plan(_earlier(joined, passage), apart)) == []
    assert _kept(_plan(_earlier(apart, passage), joined)) == []
    assert _kept(_plan(_earlier(apart, passage), apart)) == [("n1", "n2", "T AB.")]
    # each block is now translated on its own, so no passage may join the two
    assert _kept(_plan(_earlier(apart, passage), _blocks("A.", "B.", separate=True))) == []


def test_text_left_as_written_in_either_version_is_not_kept():
    code, plain = _blocks("x = 1", keep=KeepReason.CODE), _blocks("x = 1")
    assert _kept(_plan(_earlier(plain), code)) == []
    was_code = [_passage(1, "s1", "s1", "x = 1", kept=KeepReason.CODE)]
    assert _kept(_plan(_earlier(code, was_code), plain)) == []


def test_text_that_must_now_come_back_as_written_is_not_kept():
    plain, literal = _blocks("Run make now."), _blocks("Run make now.", literals=["make"])
    assert _kept(_plan(_earlier(plain), literal)) == []
    assert len(_kept(_plan(_earlier(literal), plain))) == 1


def test_removed_passages_are_counted_in_full_and_listed_up_to_a_limit():
    many = MAX_REMOVED + 20
    plan = _plan(_earlier(_blocks(*(f"Old {n}." for n in range(many)))), _blocks("New."))
    assert plan.removed_total == many and len(plan.removed) == MAX_REMOVED


BOLD = InlineMark(start=3, end=7, kind=MarkKind.BOLD)
TEXT = "Le chat dort."
FORMATTED = SpanFormatting(
    text="The cat sleeps.", marks=[InlineMark(start=4, end=7, kind=MarkKind.BOLD)]
)


def _formatting(old_marks, new_marks, *, text="The cat sleeps.", flags=()):
    passage = _passage(1, "s1", "s1", text, formatting=FORMATTED, flags=list(flags))
    earlier = _earlier(_blocks(TEXT, marks=old_marks), [passage])
    (kept,) = _plan(earlier, _blocks(TEXT, marks=new_marks)).carried["c1"]
    return kept.formatting, [(f.code, f.status, f.evidence) for f in kept.flags]


LOST = (FlagCode.FORMATTING_LOST, FlagStatus.OPEN, {})


def test_formatting_is_kept_only_for_the_same_marks_and_the_same_text():
    assert _formatting([BOLD], [BOLD]) == (FORMATTED, [])
    italic = BOLD.model_copy(update={"kind": MarkKind.ITALIC})
    assert _formatting([BOLD], [italic]) == (None, [LOST])
    assert _formatting([BOLD], [BOLD], text="A person's text.") == (None, [LOST])
    # the new original has no formatting left to lose
    assert _formatting([BOLD], []) == (None, [])


def test_a_decision_about_lost_formatting_holds_only_while_the_same_is_lost():
    dismissed = Flag(
        code=FlagCode.FORMATTING_LOST,
        explanation="lost",
        status=FlagStatus.DISMISSED,
        dismiss_reason="fine",
    )
    edited = {"text": "A person's text.", "flags": [dismissed]}
    link = InlineMark(start=0, end=2, kind=MarkKind.LINK, href="https://example.org/")
    assert _formatting([BOLD], [BOLD], **edited)[1] == [
        (FlagCode.FORMATTING_LOST, FlagStatus.DISMISSED, {})
    ]
    assert _formatting([BOLD], [link], **edited)[1] == [LOST]


def _flag(code: FlagCode, status: FlagStatus = FlagStatus.OPEN, **evidence) -> Flag:
    return Flag(code=code, explanation="x", status=status, evidence=evidence)


def test_flags_that_say_nothing_about_the_new_version_are_not_copied():
    """Repeat and subtitle flags name the earlier file's passages and cues; a resolved one would
    be reopened by a retry's undo of the sweep, and one the sweep raised deleted by it."""
    flags = [
        _flag(FlagCode.LOW_MEANING, FlagStatus.ACCEPTED, score=50),
        _flag(FlagCode.STYLE_DRIFT, FlagStatus.DISMISSED),
        _flag(FlagCode.CULTURAL_OR_WORDPLAY, FlagStatus.ACCEPTED, raised_by="sweep", kind="pun"),
        _flag(FlagCode.INCONSISTENT_REPEAT, FlagStatus.ACCEPTED, passages=["p9"]),
        _flag(FlagCode.SUBTITLE_TOO_LONG, FlagStatus.DISMISSED),
        _flag(FlagCode.NUMBER_MISMATCH, FlagStatus.RESOLVED),
        _flag(FlagCode.TERMINOLOGY_VIOLATION),
        _flag(FlagCode.AVOIDED_TERM),
        _flag(FlagCode.READ_FROM_PICTURE, FlagStatus.ACCEPTED),
    ]
    blocks = _blocks("A.")
    plan = _plan(_earlier(blocks, [_passage(1, "s1", "s1", "T A.", flags=flags)]), blocks)
    (kept,) = plan.carried["c1"]
    assert [(f.code, f.status, f.evidence) for f in kept.flags] == [
        (FlagCode.LOW_MEANING, FlagStatus.ACCEPTED, {"score": 50}),
        (FlagCode.STYLE_DRIFT, FlagStatus.DISMISSED, {}),
        (FlagCode.CULTURAL_OR_WORDPLAY, FlagStatus.ACCEPTED, {"kind": "pun"}),
    ]


@pytest.mark.parametrize(
    ("source", "code"),
    [
        ("from_picture", FlagCode.READ_FROM_PICTURE),
        ("from_audio", FlagCode.TRANSCRIBED_FROM_AUDIO),
    ],
)
def test_text_now_read_from_a_picture_or_a_recording_says_so(source, code):
    (kept,) = _plan(_earlier(_blocks("A.")), _blocks("A.", **{source: True})).carried["c1"]
    assert [(f.code, f.status) for f in kept.flags] == [(code, FlagStatus.OPEN)]


def test_the_plan_takes_kept_originals_out_of_the_chunks_and_comes_back_from_storage():
    blocks = _blocks("A.", "B.", "C.")
    earlier = _earlier(blocks, [_passage(1, "s1", "s1", "T A."), _passage(3, "s3", "s3", "T C.")])
    plan = _plan(earlier, blocks, cuts=[2])
    chunks = [Chunk(id="c1", segment_ids=["n1", "n2"]), Chunk(id="c2", segment_ids=["n3"])]
    assert plan.to_translate(chunks) == [Chunk(id="c1", segment_ids=["n2"])]
    assert CarryPlan.load({"plan": plan.model_dump(mode="json")}) == plan
    assert CarryPlan.load({"plan": None}) is None and CarryPlan.load(None) is None
