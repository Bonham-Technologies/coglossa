"""CGL-285: an opt-in check of the matching with the real embedding model. Set
COGLOSSA_REAL_SCORER_URL to a running scorer (operator guide, "Checking a translation made
elsewhere"). The other tests use the fake scorer."""

import os

import pytest

from coglossa.ingest.two_files import pack
from coglossa.schema import PairedBy
from coglossa.scoring.client import HttpScorer
from coglossa.stages.context import StageContext
from coglossa.stages.pair_files import read_two_files
from tests.two_files import ENGLISH, FRENCH, word

URL = os.environ.get("COGLOSSA_REAL_SCORER_URL")
pytestmark = pytest.mark.skipif(URL is None, reason="set COGLOSSA_REAL_SCORER_URL to a scorer")


@pytest.mark.parametrize("gone", range(len(FRENCH)))
async def test_the_paragraph_left_out_of_the_translation_is_the_one_reported(
    tmp_path, make_config, make_runner, gone
):
    path = tmp_path / "two-files.zip"
    left = [t for k, t in enumerate(ENGLISH) if k != gone]
    path.write_bytes(pack(("original.docx", word(*FRENCH)), ("translation.docx", word(*left))))
    cfg = make_config()
    ctx = StageContext(cfg=cfg, runner=make_runner(cfg), target_lang="en")
    scorer = HttpScorer(URL)
    try:
        doc = await read_two_files(path, "original.docx", ctx, scorer)
    finally:
        await scorer.aclose()
    assert {b.provenance.paired_by for b in doc.blocks} == {PairedBy.MEANING}
    pairs = [(b.text, b.provenance.translation) for b in doc.blocks]
    assert pairs == [p for k, p in enumerate(zip(FRENCH, ENGLISH, strict=True)) if k != gone]
    assert [u.number for b in doc.blocks for u in b.provenance.unmatched] == [gone + 1]
    assert min(b.provenance.similarity for b in doc.blocks) >= cfg.scoring.alignment_floor
