"""CGL-243: a plain translator's template can use the guide's terms for the sentences it is
sent, the text before them and the guide's style; the built-in templates that do not use them
send what they sent before."""

import dataclasses
import hashlib

import pytest

from coglossa.prompts.library import BUILTIN_DIR, PromptLibrary
from coglossa.schema import Entity, GlossaryEntry, Guide, KeepReason
from coglossa.segment.keep import ChunkKeep
from coglossa.stages.plain import (
    CONTEXT_CHARS,
    MAX_PLAIN_TERMS,
    _widest_terms,
    plain_terms,
    plain_vars,
    translate_plain,
)
from coglossa.stages.translate import translate_chunk
from tests.conftest import BASE_CONFIG
from tests.stages.test_plain import PROFILE, _ci, _ctx, _plain_requests

SMALL = {"backend": "fake", "context_window": 2048}  # the smallest window a model may have

TERMS = "{% for t in terms %}{{ t.source }} => {{ t.target }}\n{% endfor %}\n{{ text }}"
ALL = (
    "T:{% for t in terms %}{{ t.source }}={{ t.target }};{% endfor %}"
    "|C:{{ context_before }}|S:{{ style }}\n\n{{ text }}"
)


def _template(tmp_path, body, prompt_id="mine"):
    path = tmp_path / prompt_id / "v1.j2"
    path.parent.mkdir(parents=True)
    path.write_text(body, encoding="utf-8")
    return tmp_path


def _config(make_config, **overrides):
    return make_config(models={**BASE_CONFIG["models"], "model-c": SMALL}, **overrides)


def _seat(prompt="mine", **extra):
    seat = {"name": "mt", "prompt": prompt, "model": "model-c", "output": "plain", **extra}
    return {**BASE_CONFIG["roles"], "extra_translators": [seat]}


def _guide(*glossary, entities=(), style=""):
    return Guide(summary="s", style_guide=style, glossary=list(glossary), entities=list(entities))


def _sent(fake_backend):
    return [r.messages[0].content for r in _plain_requests(fake_backend)]


async def test_a_plain_seat_gets_the_guide_terms_of_its_sentences(
    make_config, make_runner, fake_backend, tmp_path
):
    cfg = _config(make_config, prompts_dir=str(_template(tmp_path, TERMS)), roles=_seat())
    runner = make_runner(cfg)
    guide = _guide(
        GlossaryEntry(term="Rathaus", rendering="市政厅", locked=True),
        GlossaryEntry(term="Bahnhof", rendering="火车站"),
    )
    candidates, errors = await translate_chunk(
        _ctx(runner), PROFILE, guide, _ci("Das Rathaus ist alt.")
    )
    assert errors == []
    assert _sent(fake_backend) == ["Rathaus => 市政厅\n\nDas Rathaus ist alt."]


def test_terms_are_the_entries_found_locked_first_then_in_the_guide_order():
    guide = _guide(
        GlossaryEntry(term="Bahnhof", rendering="station"),
        GlossaryEntry(term="Rathaus", rendering="town hall", locked=True),
        GlossaryEntry(term="Hafen", rendering="harbour"),  # not in the text
        GlossaryEntry(term="Brücke", rendering="  "),  # no rendering: left out
        entities=[Entity(name="Anna", rendering="Anna", kind="person", locked=True)],
    )
    text = "Anna geht vom bahnhof zum Rathaus über die Brücke."
    assert plain_terms(guide, text) == [
        {"source": "Rathaus", "target": "town hall", "locked": True},
        {"source": "Anna", "target": "Anna", "locked": True},
        {"source": "Bahnhof", "target": "station", "locked": False},
    ]
    assert plain_terms(guide, "Nichts davon.") == []
    # the literal seat's JSON prompt has the glossary alone: so do its terms
    assert [t["source"] for t in plain_terms(guide, text, names=False)] == ["Rathaus", "Bahnhof"]


def test_a_term_found_only_by_a_source_form_shows_that_form_on_one_line():
    guide = _guide(
        GlossaryEntry(
            term="Bahnhof", rendering="railway\n station", source_forms=["Bahnhöfe", "Bahnhofs"]
        )
    )
    assert plain_terms(guide, "Zwei Bahnhöfe.") == [
        {"source": "Bahnhöfe", "target": "railway station", "locked": False}
    ]
    assert plain_terms(guide, "Der Bahnhof, des Bahnhofs.")[0]["source"] == "Bahnhof"


def test_terms_are_capped():
    entries = [GlossaryEntry(term=f"w{k:02}", rendering=f"r{k}") for k in range(30)]
    entries.append(GlossaryEntry(term="w29x", rendering="locked one", locked=True))
    text = " ".join(f"w{k:02}" for k in range(30)) + " w29x"
    terms = plain_terms(_guide(*entries), text)
    assert len(terms) == MAX_PLAIN_TERMS
    assert terms[0]["target"] == "locked one"
    assert [t["source"] for t in terms[1:3]] == ["w00", "w01"]


def _locked(*pairs):
    return [GlossaryEntry(term=t, rendering=r, locked=True) for t, r in pairs]


@pytest.mark.parametrize(
    ("term", "rendering", "text"),
    [
        ("UE", "EU", "Je pense que la partie commence."),
        ("art", "Kunst", "Je pense que la partie commence."),
        ("chat", "cat", "Un achat important."),
        ("ART", "Kunst", "Die Artikel."),  # a term of three letters or fewer is a whole word
    ],
)
def test_a_term_inside_another_word_is_not_found(term, rendering, text):
    """CGL-292: a small MT model writes every rendering it is given into its answer."""
    guide = _guide(*_locked((term, rendering)))
    assert plain_terms(guide, text) == []
    assert _widest_terms(guide, text, True) == [[], [], [], []]


@pytest.mark.parametrize(
    ("term", "text"),
    [
        ("UE", "L'UE et la France."),
        ("chat", "Deux chats dorment."),  # an ending is still the same word
        ("Rathaus", "Das alte\nRathaus."),
        ("会议", "本次会议很重要。"),  # no spaces between words: anywhere in the text
        ("東京", "新東京駅で会う。"),
        ("EU", "EU는 크다."),
        ("°C", "Bei 20°C."),  # a sign ends a word by itself
        ("§", "Nach §5 BGB."),
        ("Nr.", "Siehe Nr.5."),
    ],
)
def test_a_term_that_starts_a_word_is_found(term, text):
    assert [t["source"] for t in plain_terms(_guide(*_locked((term, "r"))), text)] == [term]


def test_a_source_form_inside_another_word_is_not_shown():
    entry = GlossaryEntry(term="Rat", rendering="council", source_forms=["Räte", "Rats"])
    assert plain_terms(_guide(entry), "Der Vorrat, die Geräte.") == []
    assert plain_terms(_guide(entry), "Der Vorrat des Rats.")[0]["source"] == "Rats"


def test_terms_inside_other_words_do_not_use_up_the_cap():
    false_hits = _locked(*((f"ort{k:02}", "x") for k in range(MAX_PLAIN_TERMS)))
    guide = _guide(*false_hits, GlossaryEntry(term="Hafen", rendering="harbour"))
    text = " ".join(f"W{e.term}" for e in false_hits) + " am Hafen"
    assert [t["source"] for t in plain_terms(guide, text)] == ["Hafen"]


def test_the_room_estimate_counts_every_term_a_call_can_get():
    """Each call is sent some of a chunk's sentences: a term found in them is found in the chunk,
    whatever the sentences before and after them end and start with."""
    guide = _guide(*_locked(("Ort", "place"), ("UE", "EU"), ("Hafen", "harbour")))
    sentences = ["Am Platz", " Ort ", "UE", "Hafen", "x"]
    chunk = {t["source"] for t in _widest_terms(guide, "\n".join(sentences), True)[0]}
    calls = {t["source"] for s in sentences for t in plain_terms(guide, s.strip())}
    assert calls == chunk == {"Ort", "UE", "Hafen"}


def test_the_room_estimate_takes_the_widest_entries_and_forms():
    entries = [GlossaryEntry(term=f"w{k:02}", rendering="r") for k in range(25)]
    long = GlossaryEntry(term="lang", rendering="a much longer rendering", source_forms=["langes"])
    guide = _guide(*entries, long)
    text = " ".join(f"w{k:02}" for k in range(25)) + " langes"
    widest = _widest_terms(guide, text, True)[0]
    assert len(widest) == MAX_PLAIN_TERMS
    assert widest[0] == {"source": "langes", "target": long.rendering, "locked": True}
    # the 19 others are the next widest: one of the 25 short entries is left out
    assert sum(t["target"] == "r" for t in widest) == MAX_PLAIN_TERMS - 1


def test_the_room_estimate_bounds_a_template_that_shows_only_one_side_or_one_kind():
    # long sources with short renderings, and one short source with a long rendering: a
    # template that shows only the rendering must still be covered by the estimate
    entries = [GlossaryEntry(term=f"w{k:02}" + "x" * 40, rendering="r") for k in range(25)]
    wide = GlossaryEntry(term="kurz", rendering="t" * 100)
    text = " ".join(e.term for e in entries) + " kurz"
    sets = _widest_terms(_guide(*entries, wide), text, True)
    assert all(len(terms) == MAX_PLAIN_TERMS for terms in sets)
    assert sets[0][0]["target"] == "t" * 100 and len(sets[0][0]["source"]) == 43
    # all locked, none, and each mixed way round
    assert [[t["locked"] for t in terms[:2]] for terms in sets] == [
        [True, True],
        [False, False],
        [True, False],
        [False, True],
    ]
    assert _widest_terms(_guide(), text, True) == [[], [], [], []]


async def test_a_template_sees_the_text_before_and_the_style(
    make_config, make_runner, fake_backend, tmp_path
):
    cfg = _config(make_config, prompts_dir=str(_template(tmp_path, ALL)), roles=_seat())
    runner = make_runner(cfg)
    ci = dataclasses.replace(_ci("Eins.", "Zwei.", "Drei."), context_before="Vorher.")
    guide = _guide(GlossaryEntry(term="Zwei", rendering="二"), style="Formal.")
    _, errors = await translate_chunk(_ctx(runner), PROFILE, guide, ci)
    assert errors == []
    assert _sent(fake_backend) == [
        "T:|C:Vorher.|S:Formal.\n\nEins.",
        "T:Zwei=二;|C:Vorher.\nEins.|S:Formal.\n\nZwei.",
        "T:|C:Vorher.\nEins.\nZwei.|S:Formal.\n\nDrei.",
    ]


async def test_the_text_before_skips_text_left_as_written_and_is_capped(
    make_config, make_runner, fake_backend, tmp_path
):
    cfg = _config(make_config, prompts_dir=str(_template(tmp_path, ALL)), roles=_seat())
    runner = make_runner(cfg)
    ci = _ci("Eins.", "print(1)", "Drei.")
    ci = dataclasses.replace(
        ci, context_before="x" * CONTEXT_CHARS, keep=ChunkKeep(kept={"s2": KeepReason.CODE})
    )
    t = cfg.roles.translators()[-1]
    await translate_plain(_ctx(runner), PROFILE, _guide(), ci, t)
    third = _sent(fake_backend)[2]
    assert "print(1)" not in third
    before = third.split("|C:", 1)[1].split("|S:", 1)[0]
    assert len(before) == CONTEXT_CHARS and before.endswith("x\nEins.")


async def test_the_literal_seat_gets_terms_but_no_names_context_or_style(
    make_config, make_runner, fake_backend, tmp_path
):
    roles = {
        **BASE_CONFIG["roles"],
        "literal_translator": {"model": "model-c", "output": "plain", "prompt": "mine"},
    }
    runner = make_runner(
        _config(make_config, prompts_dir=str(_template(tmp_path, ALL)), roles=roles)
    )
    ci = dataclasses.replace(_ci("Anna sieht das Rathaus."), context_before="Vorher.")
    guide = _guide(
        GlossaryEntry(term="Rathaus", rendering="town hall"),
        entities=[Entity(name="Anna", rendering="Anna", kind="person")],
        style="Formal.",
    )
    _, errors = await translate_chunk(_ctx(runner), PROFILE, guide, ci)
    assert errors == []
    assert _sent(fake_backend) == ["T:Rathaus=town hall;|C:|S:\n\nAnna sieht das Rathaus."]


# AC2: the built-in templates that take no terms are the files they were, byte for byte
@pytest.mark.parametrize(
    ("prompt_id", "digest"),
    [
        ("plain", "376199cc9915cb1285d49d3e8298c13372dacdfec1d0f8dcdd61778048a60616"),
        ("translategemma", "8b3ad2e8aff5861feefa5e9f8296fe0443aff8056744a236261d60d3c4cbb5fc"),
    ],
)
def test_the_builtin_templates_without_terms_are_unchanged(prompt_id, digest):
    path = BUILTIN_DIR / prompt_id / "v1.j2"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    library = PromptLibrary()
    bare = library.render(prompt_id, **plain_vars("de", "fr", "Das Rathaus."))
    full = library.render(
        prompt_id,
        **plain_vars(
            "de",
            "fr",
            "Das Rathaus.",
            terms=[{"source": "Rathaus", "target": "mairie", "locked": True}],
            context_before="Vorher.",
            style="Formal.",
        ),
    )
    assert full == bare


WORDS = [f"Wort{k:02}" for k in range(MAX_PLAIN_TERMS)]
SENTENCES = [f"Satz {k}: " + " ".join(WORDS) + "." for k in range(30)]
FULL_GUIDE = _guide(
    *(
        GlossaryEntry(term=w, rendering=f"a long rendering of {w} " * 3, locked=k == 0)
        for k, w in enumerate(WORDS)
    ),
    style="Formal and plain.",
)


def _seats(prompt_id):
    return _seat(prompt_id, segments_per_call=50)  # the room, not the count, sets the groups


@pytest.mark.parametrize("prompt_id", ["plain", "translategemma"])
async def test_a_builtin_seat_sends_the_same_requests_with_a_guide_full_of_terms(
    prompt_id, make_config, make_runner, fake_backend
):
    cfg = _config(make_config, roles=_seats(prompt_id))
    sent = []
    for guide in (_guide(), FULL_GUIDE):
        fake_backend.requests.clear()
        ci = dataclasses.replace(_ci(*SENTENCES), context_before="Vorher.")
        _, errors = await translate_chunk(_ctx(make_runner(cfg)), PROFILE, guide, ci)
        assert errors == []
        sent.append(_sent(fake_backend))
    assert sent[0] == sent[1]
    assert 1 < len(sent[0]) < len(SENTENCES)  # grouped, by the room


async def test_a_template_that_uses_terms_leaves_room_for_them(
    make_config, make_runner, fake_backend, tmp_path
):
    plain = _config(make_config, roles=_seats("plain"))
    mine = _config(make_config, prompts_dir=str(_template(tmp_path, TERMS)), roles=_seats("mine"))
    counts = []
    for cfg in (plain, mine):
        fake_backend.requests.clear()
        _, errors = await translate_chunk(
            _ctx(make_runner(cfg)), PROFILE, FULL_GUIDE, _ci(*SENTENCES)
        )
        assert errors == []
        counts.append(len(_sent(fake_backend)))
    assert counts[1] > counts[0]


HY_DEFAULT = (
    "Translate the following text into Chinese, in Simplified Chinese characters. Note that you "
    "should only output the translated result without any additional explanation:\n\n"
    "Das Rathaus ist alt."
)
HY_TERMS = (
    "Reference the following translations:\n"
    "Rathaus translates to 市政厅\n"
    "Anna translates to 安娜\n"
    "\n"
    "Translate the following text into Chinese, in Simplified Chinese characters. Note that you "
    "must ONLY output the translated result without any additional explanation:\n\n"
    "Anna sieht das Rathaus."
)


async def test_a_hy_mt2_seat_sends_the_terminology_form_with_terms_and_the_default_without(
    make_config, make_runner, fake_backend
):
    runner = make_runner(_config(make_config, roles=_seat("hy-mt2")))
    guide = _guide(
        GlossaryEntry(term="Rathaus", rendering="市政厅", locked=True),
        entities=[Entity(name="Anna", rendering="安娜", kind="person")],
        style="Formal.",
    )
    _, errors = await translate_chunk(
        _ctx(runner), PROFILE, guide, _ci("Anna sieht das Rathaus.", "Das Rathaus ist alt.")
    )
    assert errors == []
    sent = _sent(fake_backend)
    assert sent[0] == HY_TERMS
    assert sent[1] == HY_TERMS.replace("Anna translates to 安娜\n", "").replace(
        "Anna sieht das Rathaus.", "Das Rathaus ist alt."
    )
    fake_backend.requests.clear()
    _, errors = await translate_chunk(_ctx(runner), PROFILE, _guide(), _ci("Das Rathaus ist alt."))
    assert errors == [] and _sent(fake_backend) == [HY_DEFAULT]


def test_the_hy_mt2_template_uses_neither_style_nor_context():
    library = PromptLibrary()
    bare = library.render("hy-mt2", **plain_vars("de", "en", "Hallo."))
    full = library.render(
        "hy-mt2", **plain_vars("de", "en", "Hallo.", context_before="Vorher.", style="Formal.")
    )
    assert (full.version, full.text) == (1, bare.text)
