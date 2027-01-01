"""CGL-287: how past translations render a term, and the ones a guide is drafted with."""

import pytest

from coglossa import concordance
from coglossa.concordance import GuideMemory, Rendering, TermView, phrases


def rows(*pairs: tuple[str, str]):
    return [(str(i), source, target) for i, (source, target) in enumerate(pairs, 1)]


OTHERS = rows(
    *(
        [
            ("Le chat dort bien.", "The cat sleeps well."),
            ("La pluie tombe.", "The rain falls."),
            ("Il est tard.", "It is late."),
            ("Un bon livre.", "A good book of the day."),
        ]
        * 3
    )
)


def view(term: str, pairs, others=OTHERS) -> TermView:
    v = TermView(term)
    v.add(pairs)
    v.compare(others)
    return v


def test_phrases_are_runs_of_words_with_nothing_else_between_them():
    found = [p.key for p in phrases("Le contrat-cadre, l'État")]
    assert found == [
        "le",
        "le contrat",
        "le contrat cadre",
        "contrat",
        "contrat cadre",
        "cadre",
        "l",
        "l état",
        "état",
    ]
    assert max(p.words for p in phrases("un deux trois quatre cinq six")) == concordance.MAX_WORDS
    assert list(phrases("…!")) == []
    # only those made of the words given
    assert {p.key for p in phrases("le contrat de bail", {"contrat", "bail"})} == {
        "contrat",
        "bail",
    }


def test_phrases_of_a_script_without_spaces_are_runs_of_its_characters():
    assert {p.key for p in phrases("合同法 EU")} == {"合同", "同法", "合同法", "eu"}


def test_marks_stay_with_their_letters():
    assert [p.key for p in phrases("हिन्दी।")] == ["हिन्दी"]
    assert [p.key for p in phrases("e\u0301tat")] == ["e\u0301tat"]


def test_the_rendering_most_past_translations_share():
    pairs = rows(
        ("Le contrat est signé.", "The Contract is signed."),
        ("Un contrat de bail", "A lease contract"),
        ("Ce contrat prend fin.", "This contract ends."),
        ("Sans contrat", "With nothing signed"),
        ("Le chat", "The cat"),  # no such term
    )
    v = view("contrat", pairs)
    assert v.count == 4
    assert v.rendering() == Rendering("contract", count=3, of=4, exact=False)
    assert [i for i, _, _ in v.pairs] == ["1", "2", "3", "4"]


def test_a_rendering_of_several_words_has_no_everyday_words_at_its_ends():
    pairs = rows(
        ("La Commission décide.", "The European Commission decides."),
        ("Avis de la Commission", "Opinion of the European Commission"),
    )
    assert view("Commission", pairs).rendering() == Rendering("European Commission", 2, 2, False)


def test_the_units_that_are_the_term_alone_say_most():
    pairs = rows(
        ("contrat", "agreement"),
        ("un contrat de vente", "a contract of sale"),
        ("Contrat", "contract"),
        ("contrat", "Contract"),
    )
    v = view("contrat", pairs)
    assert v.count == 4
    assert v.rendering() == Rendering("contract", count=2, of=3, exact=True)
    assert [i for i, _, _ in v.pairs] == ["1", "3", "4", "2"]  # those first, then the newest


def test_two_renderings_as_common_as_each_other_are_no_rendering():
    alone = rows(("contrat", "agreement"), ("Contrat", "contract"))
    assert view("contrat", alone).rendering() is None
    within = rows(
        ("le contrat ici", "deal signed here, plainly"),
        ("le contrat là", "signed plainly, a deal there"),
    )
    assert view("contrat", within).rendering() is None


def test_words_common_everywhere_or_seen_once_render_nothing():
    pairs = rows(("le contrat", "the agreement"), ("le contrat ici", "the deal here"))
    v = view("contrat", pairs)
    assert v.count == 2
    assert v.rendering() is None
    assert view("contrat", []).rendering() is None
    assert view("contrat", rows(("le contrat ici", "the deal"))).rendering() is None


def test_too_few_other_translations_to_compare_with_render_nothing():
    """Nothing then tells the term's own words from everyday ones such as "the"."""
    pairs = rows(("le contrat", "the agreement"), ("le contrat ici", "the deal here"))
    few = rows(*[("Eau", "Water")] * (concordance.MIN_OTHERS - 1))
    for others in ([], few):
        assert view("contrat", pairs, others).rendering() is None
    # the term alone needs no comparison
    alone = rows(("contrat", "agreement"))
    assert view("contrat", alone, []).rendering() == Rendering("agreement", 1, 1, True)


def test_a_term_is_found_as_the_guides_checks_find_it():
    pairs = rows(
        ("L'été arrive", "Summer comes"),
        ("Il a ete ici", "He was here"),  # without the accents it is another word
        ("RÉÉTÉ", "x"),  # inside a longer word
        ("Un  long   été", "A long summer"),
    )
    assert view("été", pairs).count == 2
    assert view("long été", pairs).count == 1


def test_a_script_without_spaces():
    pairs = rows(
        ("The contract ends", "合同到期"),
        ("sign the contract", "签署合同"),
        ("contract law", "合同法"),
    )
    assert view("contract", pairs, rows(*[("Hello", "你好")] * 4)).rendering() == Rendering(
        "合同", 3, 3, False
    )


def test_only_the_newest_are_looked_at(monkeypatch):
    monkeypatch.setattr(concordance, "LOOKED_AT", 3)
    monkeypatch.setattr(concordance, "CANDIDATES_FROM", 2)
    monkeypatch.setattr(concordance, "OTHERS", 4)
    pairs = rows(
        ("contrat un", "contract one"),
        ("contrat deux", "contract two"),
        ("contrat trois", "pact contract"),
        ("contrat quatre", "pact pact"),
        ("contrat cinq", "pact"),
    )
    others = rows(("x", "a b"), ("contrat", "contract"), *[("y", "c d")] * 3, ("z", "contract"))
    v = view("contrat", pairs, others)
    assert v.count == 5
    assert v.rendering() == Rendering("contract", count=3, of=3, exact=False)
    assert len(v.pairs) == 5


def test_the_same_units_always_give_the_same_rendering():
    pairs = rows(*[(f"contrat {w}", f"{w} Contract deed") for w in ("un", "deux", "trois")])
    first = view("contrat", pairs).rendering()
    assert all(view("contrat", pairs).rendering() == first for _ in range(5))


# The guide's examples ----------------------------------------------------------------------

MEMORY = rows(
    ("Le contrat de bail", "The lease"),
    ("contrat de bail commercial", "commercial lease"),
    ("Le chat", "The cat"),
    ("de la maison", "of the house"),
)
TEXT = "Le contrat de bail est signé. Le contrat de bail finit. Un chat."


def test_the_pairs_are_those_of_the_texts_terms():
    given = GuideMemory.build(MEMORY, [TEXT]).examples(TEXT)
    # "contrat de bail" is no oftener in the text than the longer phrase it is part of
    assert [(e.id, e.terms) for e in given] == [("1", ("Le contrat de bail",)), ("3", ("chat",))]
    assert given[0].prompt_dump() == {
        "source": given[0].source,
        "translation": given[0].target,
        "terms": list(given[0].terms),
    }
    assert "4" not in {e.id for e in given}  # shares only "de"


def test_nothing_shared_gives_nothing():
    assert GuideMemory.build(MEMORY, ["Bonjour."]).examples("Bonjour.") == []
    assert GuideMemory.build([], [TEXT]).examples(TEXT) == []


def test_of_one_original_only_the_newest_translation_is_given():
    memory = GuideMemory.build(rows(("Le chat", "The cat"), ("Le  chat", "Old Tom")), [TEXT])
    assert memory.units == 1
    assert [e.target for e in memory.examples(TEXT)] == ["The cat"]


def test_an_everyday_word_of_the_memory_is_no_term():
    many = rows(*[(f"La maison numéro {i}", f"House number {i}") for i in range(30)])
    memory = GuideMemory.build([*many, ("99", "Le bail", "The lease")], ["maison bail"])
    assert {e.id for e in memory.examples("maison bail")} == {"99"}
    # unless the guide the file starts from has it
    assert len(memory.examples("maison bail", ["Maison"])) == 1 + concordance.GUIDE_TERM_PAIRS


def test_an_earlier_guides_terms_come_first():
    memory = GuideMemory.build(MEMORY, [TEXT])
    assert memory.examples(TEXT, ["chat", "absent", "…"], terms=1)[0].id == "3"


def test_short_words_are_no_terms_but_initials_are():
    memory = GuideMemory.build(rows(("à la", "at the"), ("UE 27", "EU 27")), ["UE à la 27"])
    given = memory.examples("UE à la 27")
    assert {t for e in given for t in e.terms} == {"à la", "UE"}
    for text, other, terms in (
        ("Le chat", "Le bail", []),  # a capital at the start of a sentence makes no initials
        ("계약 이 2024", "계약 이 2024 x", ["계약 이 2024"]),
        ("계약", "새 계약", ["계약"]),  # words of two letters, in a script without capitals
        ("이", "이 집", []),
    ):
        memory = GuideMemory.build(rows((other, "x")), [text])
        assert [list(e.terms) for e in memory.examples(text)] == ([terms] if terms else [])


@pytest.mark.parametrize("chars", [0, 40, 200])
def test_the_pairs_stay_inside_their_limits(chars):
    words = [f"terme{i}" for i in range(40)]
    memory_rows = rows(*[(f"{w} {n}", f"term {w} {n}") for n in "abcd" for w in words])
    text = " ".join(words)
    memory = GuideMemory.build(memory_rows, [text])
    given = memory.examples(text, chars=chars)
    assert sum(len(e.source) + len(e.target) for e in given) <= chars
    assert len(given) <= concordance.GUIDE_PAIRS
    every = memory.examples(text)
    assert len(every) == concordance.GUIDE_PAIRS
    assert len({t for e in every for t in e.terms}) == concordance.GUIDE_TERMS
    assert len(memory.examples(text, terms=2)) == 2 * concordance.GUIDE_TERM_PAIRS


def test_pairs_are_given_only_while_they_fit():
    memory = GuideMemory.build(MEMORY, [TEXT])
    assert memory.examples(TEXT, fits=lambda _: False) == []
    assert len(memory.examples(TEXT, fits=lambda given: len(given) <= 1)) == 1
    # a pair already given is not named for a second term that would not fit
    one_term = memory.examples(TEXT, fits=lambda g: sum(len(e.terms) for e in g) <= 1)
    assert [len(e.terms) for e in one_term] == [1]


def test_a_text_in_a_script_without_spaces():
    memory = GuideMemory.build(
        rows(("合同法", "contract law"), ("你好", "hello")), ["这是合同法。"]
    )
    given = memory.examples("这是合同法。")
    assert [(e.id, e.terms) for e in given] == [("1", ("合同法",))]
