"""CGL-163: each string of a software string file is translated on its own: no passage may
join two of them. Every other document is read and prompted exactly as before."""

from datetime import UTC, datetime

from coglossa.ingest.base import make_blocks
from coglossa.pipeline import RunOptions, run_document
from coglossa.schema import BlockKind, Chunk, Report, SourceDocument, SpanText
from coglossa.segment.segmenter import segment_document
from coglossa.stages import translate
from coglossa.stages.translate import build_chunk_inputs, check_coverage, with_blocks


def _doc(separate: bool, texts=("Le chat dort. Il pleut.", "Bonjour.", "Merci.")):
    blocks = make_blocks("f", [(BlockKind.PARAGRAPH, t, f"l{i}") for i, t in enumerate(texts)])
    blocks = [
        b.model_copy(update={"provenance": b.provenance.model_copy(update={"separate": True})})
        if separate
        else b
        for b in blocks
    ]
    return SourceDocument(source_path="f", format="json", sha256="x", blocks=blocks)


def _inputs(doc):
    segments = segment_document(doc)
    chunks = [Chunk(id="c1", segment_ids=[s.id for s in segments])]
    return segments, build_chunk_inputs(chunks, segments, doc.blocks)


def test_strings_of_a_string_file_start_their_own_passages():
    segments, [ci] = _inputs(_doc(separate=True))
    assert [(s.id, s.block_id) for s in segments] == [
        ("s1", "b1"),
        ("s2", "b1"),
        ("s3", "b2"),
        ("s4", "b3"),
    ]
    assert ci.gaps == {"s3", "s4"}  # sentences of one string may still be joined
    ids = [s.id for s in segments]
    joined = [SpanText(start="s1", end="s3", text="x"), SpanText(start="s4", end="s4", text="y")]
    assert check_coverage(joined, ids, ci.gaps) == [
        "spans[0]: s1..s3 joins text on both sides of a part that is not translated; start a "
        "new span at s3"
    ]
    apart = [
        SpanText(start="s1", end="s2", text="x"),
        SpanText(start="s3", end="s3", text="y"),
        SpanText(start="s4", end="s4", text="z"),
    ]
    assert check_coverage(apart, ids, ci.gaps) == []


def test_a_block_next_to_a_string_is_kept_apart_too():
    doc = _doc(separate=False)
    blocks = list(doc.blocks)
    blocks[1] = blocks[1].model_copy(
        update={"provenance": blocks[1].provenance.model_copy(update={"separate": True})}
    )
    _, [ci] = _inputs(doc.model_copy(update={"blocks": blocks}))
    assert ci.gaps == {"s3", "s4"}


def test_separate_is_inert_for_every_other_document():
    doc = _doc(separate=False)
    segments, [ci] = _inputs(doc)
    assert ci.gaps == frozenset()
    bare = build_chunk_inputs([ci.chunk], segments)[0]
    assert with_blocks(bare, {b.id: b for b in doc.blocks}) == ci
    # stored blocks are as before: the field is left out of their dumps when false
    assert "separate" not in doc.blocks[0].provenance.model_dump()
    assert _doc(separate=True).blocks[0].provenance.model_dump()["separate"] is True


async def _no_sleep(_):
    return None


async def _prompts(path, make_config, fake_backend):
    report = await run_document(
        path,
        make_config(),
        {"fake": fake_backend},
        RunOptions(target_lang="en", source_lang="fr"),
        sleep=_no_sleep,
        now=lambda: datetime(2026, 12, 10, tzinfo=UTC),
    )
    assert isinstance(report, Report)
    prompts = [[m.model_dump() for m in r.messages] for r in fake_backend.requests]
    fake_backend.requests.clear()
    return prompts


async def test_prompts_of_other_documents_are_unchanged(
    tmp_path, make_config, fake_backend, monkeypatch
):
    """The same text file, with and without the CGL-163 boundary: the same prompts."""
    path = tmp_path / "story.txt"
    path.write_text("Le chat dort. Il pleut.\n\nBonjour.\n\nMerci.\n", encoding="utf-8")
    with_boundaries = await _prompts(path, make_config, fake_backend)
    monkeypatch.setattr(translate, "_separate_starts", lambda *_: frozenset())
    without = await _prompts(path, make_config, fake_backend)
    assert with_boundaries and with_boundaries == without
