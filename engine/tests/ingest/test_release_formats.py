"""site/release-formats.json, which coglossa.tech's check compares the docs with, lists the
formats this engine reads (CGL-250). When a test here fails after a format change, run
`uv run python ../site/tools/release_formats.py` in engine/ and commit the file."""

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "site" / "tools" / "release_formats.py"
spec = importlib.util.spec_from_file_location("release_formats", SCRIPT)
assert spec is not None and spec.loader is not None
release_formats = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release_formats)

TEXT = release_formats.FILE.read_text(encoding="utf-8")
DATA = json.loads(TEXT)


def test_main_lists_every_format_the_engine_reads():
    assert DATA["main"] == release_formats.read_by_the_engine()
    assert {".docx", ".xliff", ".png", ".wav"} <= set(DATA["main"])  # registry, picture, recording


def test_the_file_is_as_the_script_writes_it():
    assert release_formats.dump(release_formats.updated(DATA)) == TEXT


def test_every_listed_extension_belongs_to_one_format_that_has_words():
    named = [e for f in DATA["formats"] for e in f["extensions"]]
    assert len(named) == len(set(named))
    assert set(named) == {
        e for listed in [DATA["main"], *DATA["releases"].values()] for e in listed
    }
    assert all(f["name"] and f["words"] for f in DATA["formats"])


def test_v0_1_1_reads_no_app_text_xliff_or_recordings():
    """Read from the v0.1.1 tag's own registry; a released list never changes."""
    unread = {".json", ".resx", ".xlf", ".xliff", ".wav", ".mp3", ".m4a"}
    assert set(DATA["releases"]["0.1.1"]).isdisjoint(unread)
    assert len(DATA["releases"]["0.1.1"]) == 21


def test_a_new_release_gets_a_copy_of_main():
    cut = release_formats.updated(DATA, "99.0.0")
    assert cut["releases"] == {**DATA["releases"], "99.0.0": DATA["main"]}


@pytest.mark.parametrize(
    ("release", "why"), [("0.1.1", "never changes"), ("v99.0.0", "not a version")]
)
def test_a_released_list_is_not_rewritten_and_a_tag_name_is_refused(release, why):
    with pytest.raises(ValueError, match=why):
        release_formats.updated(DATA, release)


def test_a_format_with_no_entry_is_refused(monkeypatch):
    read = [*DATA["main"], ".new"]
    monkeypatch.setattr(release_formats, "read_by_the_engine", lambda: read)
    with pytest.raises(ValueError, match=r"add \.new to"):
        release_formats.updated(DATA)
