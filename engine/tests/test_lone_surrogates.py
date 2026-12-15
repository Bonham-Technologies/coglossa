"""Lone surrogates (CGL-220): a badly decoded file or a model reply can carry one; it cannot be
encoded as UTF-8 for Postgres or a download, so ingest and the store drop it, by the rule
`coglossa.text` uses for exports."""

import json

from coglossa.ingest.base import split_paragraphs, strip_nul
from coglossa.store.models import strip_nul as store_strip_nul
from coglossa.text import drop_lone_surrogates


def test_the_shared_helper_drops_only_lone_surrogates():
    assert drop_lone_surrogates("a\ud800b\udfffc 😀 é\x00") == "abc 😀 é\x00"


def test_ingest_drops_lone_surrogates_and_nul():
    assert strip_nul("Le chat\ud800 dort\x00.") == "Le chat dort."
    assert split_paragraphs("Un\udc80.\n\nDeux\x00.") == ["Un.", "Deux."]
    strip_nul("Le chat\ud800").encode("utf-8")  # no error


def test_the_store_drops_lone_surrogates_from_nested_values():
    cleaned = store_strip_nul({"a\ud800": ["b\udfff\x00", ("c", 1)], "n": None})
    assert cleaned == {"a": ["b", ["c", 1]], "n": None}
    json.dumps(cleaned).encode("utf-8")
