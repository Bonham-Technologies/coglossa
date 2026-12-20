"""The bake-off suite's committed data and candidates (CGL-230): fixed, aligned, attributed."""

import hashlib
from pathlib import Path

import pytest

from coglossa.bench.bakeoff import load_suite

BAKEOFF = Path(__file__).resolve().parents[3] / "bench" / "bakeoff"
DATA = BAKEOFF / "v1"
# The digest of suite v1: manifest.json, suite.yaml and v1/SHA256SUMS. A change to any of them
# is a new suite version (docs/model-bakeoff.md): raise suite_version, then pin the new digest.
V1_DIGEST = "db0f4146f2705821f4872d56a72974e2c4743d2f341e80e16ad404d98421a727"


@pytest.fixture(scope="module")
def suite():
    return load_suite(BAKEOFF / "suite.yaml")


def test_the_suite_digest_is_pinned(suite):
    assert suite.version == 1
    assert suite.digest == V1_DIGEST


def test_every_data_file_matches_its_checksum():
    listed = {}
    for line in (DATA / "SHA256SUMS").read_text("utf-8").splitlines():
        digest, _, name = line.partition("  ")
        listed[name] = digest
    files = {p.relative_to(DATA).as_posix() for p in DATA.rglob("*") if p.is_file()}
    assert set(listed) == files - {"SHA256SUMS"}
    for name, digest in listed.items():
        assert hashlib.sha256((DATA / name).read_bytes()).hexdigest() == digest, name


def test_the_pairs_keep_the_targets_that_separated_models(suite):
    sentences = suite.config.sentences.pairs
    for tgt in ("am", "ha", "km", "sw", "es", "zh-Hans", "ar", "ja"):
        assert f"en>{tgt}" in sentences
    assert any(p.endswith(">en") for p in sentences)  # into English too
    assert {"en>am", "en>ha", "en>km", "en>sw"} <= set(suite.config.documents.pairs)


def test_every_language_file_is_aligned_and_has_no_blank_line(suite):
    for group in suite.groups:
        src = group.source_file.read_text("utf-8").splitlines()
        ref = group.reference_file.read_text("utf-8").splitlines()
        assert len(src) == len(ref) == group.lines, group.label
        assert all(line.strip() for line in src + ref), group.label
    assert len(suite.groups) == 22
    assert {g.lines for g in suite.groups if g.part == "sentences"} == {20}
    # the documents are long enough to be cut into several chunks of about 100 words
    assert all(g.words > 250 for g in suite.groups if g.part == "documents")


def test_the_attribution_names_licence_sources_and_lines():
    text = (DATA / "ATTRIBUTION.txt").read_text("utf-8")
    for needed in (
        "https://creativecommons.org/licenses/by-sa/4.0/",
        "not covered by the Apache License 2.0",
        "NLLB Team",
        "Excerpt of 20 of 1,012 devtest lines, text unchanged",
        "b8b0b76783024b85797e5cc75064eb83fc5288b41e9654dabc7be6ae944011f6",
        "Federmann",
        "468c6b69c7f6a75d31d4743d9daba2af566cc18d",
        "WMT19",
        "bbc.381736  lines 1885 to 1898",
        "bbc.381705  lines 1731 to 1744",
    ):
        assert needed in text, needed


def test_open_weight_candidates_use_only_the_suites_hosts(suite):
    allowed = set(suite.settings["provider_routing"]["open_weight_providers"])
    assert suite.candidates
    for cand in suite.candidates:
        if cand.open_weight == "yes":
            assert set(cand.providers) <= allowed, cand.model
        else:
            assert len(cand.providers) == 1, cand.model


def test_every_candidate_fact_names_its_page_and_date(suite):
    for cand in suite.candidates:
        if cand.open_weight or cand.self_hostable or any(cand.weights.model_dump().values()):
            assert cand.sources and cand.checked, cand.model
        if cand.price.input_usd_per_mtok is not None:
            assert cand.price.listed() and cand.price.source.startswith("https://"), cand.model
            assert cand.price.provider in cand.providers
