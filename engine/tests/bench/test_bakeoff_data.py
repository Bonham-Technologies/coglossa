"""The bake-off suite's committed data and candidates (CGL-230): fixed, aligned, attributed."""

import hashlib
from pathlib import Path

import pytest

from coglossa.bench.bakeoff import load_suite

BAKEOFF = Path(__file__).resolve().parents[3] / "bench" / "bakeoff"
DATA = BAKEOFF / "v1"
# The digest of suite v1: manifest.json, suite.yaml and v1/SHA256SUMS. A change to any of them
# is a new suite version (docs/model-bakeoff.md): raise suite_version, then pin the new digest.
V1_DIGEST = "6cc99d32d3bcd73939d253fe16d5f1965f26c8c8941dc04d090a4963fd94e9ab"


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
        "https://creativecommons.org/licenses/by/2.5/",
        "https://en.wikinews.org/wiki/SARS-CoV-2_surpasses_one_million_infections_worldwide",
        "https://en.wikinews.org/wiki/World_Health_Organization_declares_COVID-19_pandemic",
        "https://creativecommons.org/publicdomain/zero/1.0/",
        "Anastasopoulos",
        "0e82fc7ceaa877606c8934f32ead185716c9d2c54b3818f2a7ae655f5e7a08d8",
        "Wikinews_3:1107 to Wikinews_3:1121 (15 lines)",
        "Wikinews_6:1156 to Wikinews_6:1168 (13 lines)",
    ):
        assert needed in text, needed


def test_the_attribution_covers_every_document_and_language(suite):
    text = (DATA / "ATTRIBUTION.txt").read_text("utf-8")
    ids = suite.config.documents.ids
    assert sorted(p.name for p in (DATA / "documents").iterdir()) == sorted(ids)
    for doc in ids:
        assert f"  {doc}  " in text
        for path in (DATA / "documents" / doc).iterdir():
            assert f"  {path.name} " in text, path


def test_the_documents_are_plain_sentences(suite):
    """The TSV files' quoting and padding are gone, and no text of the replaced set is left."""
    for doc in suite.config.documents.ids:
        for path in (DATA / "documents" / doc).iterdir():
            for line in path.read_text("utf-8").splitlines():
                assert line == line.strip() and '""' not in line and "\t" not in line, path
    everything = [p for p in BAKEOFF.rglob("*") if p.is_file()]
    everything.append(BAKEOFF.parents[1] / "docs" / "model-bakeoff.md")
    for path in everything:
        assert "NTREX" not in path.read_text("utf-8"), path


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
