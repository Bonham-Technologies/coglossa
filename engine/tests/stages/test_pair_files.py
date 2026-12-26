"""CGL-285: reading an original and its translation, two files, into one document of pairs."""

import pytest

from coglossa.ingest import align as aligner
from coglossa.ingest.base import IngestError
from coglossa.ingest.pairs import TWO_FILES_FORMAT
from coglossa.ingest.two_files import ORIGINAL, TRANSLATION, TwoFilesError, pack
from coglossa.schema import PairedBy
from coglossa.scoring.client import ScorerUnavailableError
from coglossa.stages.context import StageContext
from coglossa.stages.pair_files import (
    MAX_COMPARED_CHARS,
    NEEDS_SCORER,
    SCORER_DOWN,
    read_two_files,
)
from coglossa.testing.fake_scorer import FakeScorer
from tests.two_files import ENGLISH, FRENCH, MeaningScorer, word


@pytest.fixture
def read(tmp_path, make_config, make_runner):
    cfg = make_config()
    ctx = StageContext(cfg=cfg, runner=make_runner(cfg), target_lang="en")

    async def _read(original, translation, scorer, names=("histoire.docx", "story.docx")):
        path = tmp_path / "two-files.zip"
        path.write_bytes(pack((names[0], original), (names[1], translation)))
        return await read_two_files(path, names[0], ctx, scorer)

    return _read


def pairs(doc):
    return [(b.text, b.provenance.translation) for b in doc.blocks]


def unmatched(doc):
    return [(u.side, u.number, u.text) for b in doc.blocks for u in b.provenance.unmatched]


TEXTS = ("histoire.txt", "story.txt")


def text(*paragraphs: str) -> bytes:
    return "\n\n".join(paragraphs).encode()


async def test_every_paragraph_pairs_with_its_translation(read):
    doc = await read(word(*FRENCH, headings=1), word(*ENGLISH), MeaningScorer())
    assert doc.format == TWO_FILES_FORMAT and doc.notices == []
    assert pairs(doc) == list(zip(FRENCH, ENGLISH, strict=True))
    assert unmatched(doc) == []
    assert {b.provenance.similarity for b in doc.blocks} == {1.0}
    assert {b.provenance.paired_by for b in doc.blocks} == {PairedBy.MEANING}
    assert {b.provenance.source_path for b in doc.blocks} == {"histoire.docx"}


@pytest.mark.parametrize("gone", range(len(FRENCH)))
async def test_a_paragraph_deleted_from_the_translation_is_the_one_reported(read, gone):
    left = [t for k, t in enumerate(ENGLISH) if k != gone]
    doc = await read(word(*FRENCH), word(*left), MeaningScorer())
    assert pairs(doc) == [p for k, p in enumerate(zip(FRENCH, ENGLISH, strict=True)) if k != gone]
    assert unmatched(doc) == [(ORIGINAL, gone + 1, FRENCH[gone])]


async def test_an_added_paragraph_is_not_in_the_original(read):
    added = [*ENGLISH[:2], "A note from the translator.", *ENGLISH[2:]]
    doc = await read(word(*FRENCH), word(*added), MeaningScorer())
    assert pairs(doc) == list(zip(FRENCH, ENGLISH, strict=True))
    assert unmatched(doc) == [(TRANSLATION, 3, "A note from the translator.")]


async def test_a_paragraph_split_in_two_or_two_made_one_is_one_pair(read):
    class Halves(MeaningScorer):
        """The whole paragraph says what its two halves do."""

        def _line(self, line):
            if line == whole:
                left, right = super()._line(ENGLISH[1]), super()._line(ENGLISH[2])
                return [a + b for a, b in zip(left, right, strict=True)]
            return super()._line(line)

    whole = f"{FRENCH[1]} {FRENCH[2]}"
    original = [FRENCH[0], whole, *FRENCH[3:]]
    doc = await read(word(*original), word(*ENGLISH), Halves())
    assert pairs(doc)[1] == (whole, f"{ENGLISH[1]}\n{ENGLISH[2]}")
    assert unmatched(doc) == [] and doc.blocks[1].provenance.similarity == 1.0
    back = await read(word(*ENGLISH), word(*original), Halves())
    assert pairs(back)[1] == (f"{ENGLISH[1]}\n{ENGLISH[2]}", whole)
    assert unmatched(back) == []


async def test_moved_paragraphs_never_cross(read):
    moved = [ENGLISH[0], ENGLISH[2], ENGLISH[1], *ENGLISH[3:]]
    doc = await read(word(*FRENCH), word(*moved), MeaningScorer())
    right = dict(zip(FRENCH, ENGLISH, strict=True))
    assert all(right[a] == b for a, b in pairs(doc)) and len(doc.blocks) == 5
    assert {side for side, _, _ in unmatched(doc)} == {ORIGINAL, TRANSLATION}


async def test_numbers_pair_as_numbers_and_are_never_sent_to_the_scorer(read):
    scorer = MeaningScorer()
    doc = await read(
        text(FRENCH[0], "1.000,50", FRENCH[1], "12"),
        text(ENGLISH[0], "1,000.50", ENGLISH[1], "13"),
        scorer,
        names=TEXTS,
    )
    assert pairs(doc) == [
        (FRENCH[0], ENGLISH[0]),
        ("1.000,50", "1,000.50"),
        (FRENCH[1], ENGLISH[1]),
    ]
    assert unmatched(doc) == [(ORIGINAL, 4, "12"), (TRANSLATION, 4, "13")]
    assert all(any(c.isalpha() for c in t) for call in scorer.embed_calls for t in call)


async def test_each_text_is_asked_for_once_and_by_its_start(read):
    scorer = MeaningScorer()
    long = "Un très long paragraphe. " * 200
    doc = await read(text(*FRENCH, FRENCH[1], long), text(*ENGLISH, ENGLISH[1]), scorer, TEXTS)
    sent = [t for t in scorer.embed_calls[0]]
    assert len(sent) == len(set(sent)) == 13
    assert max(map(len, sent)) == MAX_COMPARED_CHARS
    assert unmatched(doc) == [(ORIGINAL, 8, long.strip())]


async def test_files_of_numbers_alone_are_compared_too(read):
    doc = await read(text("1", "2", "3"), text("1", "3"), MeaningScorer(), TEXTS)
    assert pairs(doc) == [("1", "1"), ("3", "3")] and unmatched(doc) == [(ORIGINAL, 2, "2")]


class NoEmbed:
    """A scorer kind that can't embed at all."""

    name = "other"


TOO_OLD = [404, 405]
CANT_EMBED = [
    None,
    NoEmbed(),
    FakeScorer(supports_similarity=False),
    *(FakeScorer(embed_status=s) for s in TOO_OLD),
]


@pytest.mark.parametrize("scorer", CANT_EMBED)
async def test_without_a_scorer_that_embeds_only_the_same_layout_is_paired(read, scorer):
    ours, theirs = word(*FRENCH, headings=1), word(*ENGLISH, headings=1)
    doc = await read(ours, theirs, scorer)
    assert pairs(doc) == list(zip(FRENCH, ENGLISH, strict=True))
    assert {b.provenance.paired_by for b in doc.blocks} == {PairedBy.POSITION}
    assert {b.provenance.similarity for b in doc.blocks} == {None}
    for other in (word(*ENGLISH[:-1], headings=1), word(*ENGLISH, headings=2)):
        with pytest.raises(TwoFilesError) as e:
            await read(ours, other, scorer)
        assert str(e.value) == NEEDS_SCORER
        assert not e.value.retryable  # so the web app shows the reason, not "try again"


class Failing(FakeScorer):
    def __init__(self, *answers, **kwargs):
        super().__init__(**kwargs)
        self.answers = list(answers)

    async def embed(self, texts):
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer or await super().embed(texts)


@pytest.mark.parametrize(
    "scorer",
    [
        FakeScorer(fail=True),
        FakeScorer(embed_status=500),
        FakeScorer(embed_status=503),
        FakeScorer(embed_status=422),
        Failing(ScorerUnavailableError("timeout")),
        Failing([[1.0, 0.0], [1.0]]),  # not vectors of one length
        Failing([[1.0, 0.0]]),  # one for twelve texts
        Failing([[]] * 12),
    ],
)
async def test_a_scorer_that_does_not_answer_fails_retryably_and_never_pairs_by_place(read, scorer):
    same = word(*FRENCH), word(*ENGLISH)
    with pytest.raises(IngestError) as e:
        await read(*same, scorer)
    assert str(e.value) == SCORER_DOWN and e.value.retryable


async def test_an_outage_while_neighbours_are_compared_fails_too(read):
    scorer = Failing(None, ScorerUnavailableError("gone"))
    with pytest.raises(IngestError, match="didn't answer"):
        await read(word("Un chat", "Un chien", "Fin"), word("Un chat", "Fin"), scorer)


async def test_batches_of_different_widths_are_no_answer(read, monkeypatch):
    monkeypatch.setattr("coglossa.stages.pair_files.EMBED_BATCH", 1)
    scorer = Failing([[1.0, 0.0]], [[1.0]])
    with pytest.raises(IngestError, match="didn't answer"):
        await read(text("Un chat"), text("A cat"), scorer, TEXTS)


async def test_vectors_that_are_not_numbers_match_nothing(read):
    nan, inf = float("nan"), float("inf")
    with pytest.raises(TwoFilesError, match="only 0 of the 1 passages"):
        await read(text("Un chat"), text("A cat"), Failing([[nan, inf], [nan, inf]]), TEXTS)


async def test_two_unrelated_files_are_refused(read):
    others = [f"Paragraph {k} of another document." for k in range(20)]
    with pytest.raises(TwoFilesError) as e:
        await read(word(*FRENCH), word(ENGLISH[0], *others), MeaningScorer())
    assert "only 1 of the 6 passages in the original match" in str(e.value)
    assert "don't look like the same document" in str(e.value) and not e.value.retryable
    with pytest.raises(TwoFilesError, match="only 1 of the 6 passages in the translation match"):
        await read(word(FRENCH[0], *others), word(*ENGLISH), MeaningScorer())


async def test_a_file_that_cannot_be_read_is_named_with_which_one_it_is(read):
    broken = b"not a Word file"
    with pytest.raises(IngestError) as e:
        await read(word(*FRENCH), broken, MeaningScorer(), ("été.docx", "été.docx"))
    assert str(e.value) == (
        "the translation couldn't be read: été.docx is not a readable Word file"
    )
    with pytest.raises(IngestError, match="the original couldn't be read: mon texte.docx is not"):
        await read(broken, word(*ENGLISH), MeaningScorer(), ("mon texte.docx", "b.docx"))
    with pytest.raises(IngestError, match="the translation couldn't be read: b.docx contains no"):
        await read(word(*FRENCH), word(), MeaningScorer(), ("a.docx", "b.docx"))


async def test_a_picture_that_needs_a_model_can_be_read_later(read):
    with pytest.raises(IngestError, match="the translation couldn't be read: scan.png") as e:
        await read(word(*FRENCH), b"png", MeaningScorer(), ("a.docx", "scan.png"))
    assert e.value.retryable


async def test_what_either_file_left_out_is_said_by_name(read, monkeypatch):
    from coglossa.ingest.base import UNREAD_PREFIX
    from coglossa.stages import pair_files

    real = pair_files.read_file

    async def noted(path, ctx):
        doc = await real(path, ctx)
        return doc.model_copy(update={"notices": [f"{UNREAD_PREFIX}1 chart."]})

    monkeypatch.setattr(pair_files, "read_file", noted)
    doc = await read(word(*FRENCH), word(*ENGLISH), MeaningScorer())
    assert doc.notices == [
        f"Some parts of {name} couldn't be read, so they weren't compared: 1 chart."
        for name in ("histoire.docx", "story.docx")
    ]


async def test_files_too_long_to_compare_are_refused_before_the_scorer_sees_them(read, monkeypatch):
    scorer = MeaningScorer()
    many = text(*(f"Paragraphe {k}" for k in range(aligner.MAX_PASSAGES + 1)))
    with pytest.raises(TwoFilesError, match="story.txt has 5,001 paragraphs"):
        await read(text(*FRENCH), many, scorer, TEXTS)
    assert scorer.embed_calls == []


async def test_a_file_of_one_repeated_paragraph_pairs_in_order(read):
    scorer = MeaningScorer()
    scorer.same("Oui.", "Yes.")
    doc = await read(text(*["Oui."] * 300), text(*["Yes."] * 298), scorer, TEXTS)
    assert len(doc.blocks) == 298 and len(unmatched(doc)) == 2
    assert [len(call) for call in scorer.embed_calls][0] == 2
