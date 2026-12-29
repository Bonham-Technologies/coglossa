import pytest

from coglossa.schema import Agreement, Entity, ErrorSeverity, GlossaryEntry, Guide, JudgeError
from coglossa.scoring.rules import (
    GuideViolation,
    agreement_signal,
    guide_check,
    judge_penalties,
    length_ratio,
    term_in,
    without_terms,
)

PENALTIES = {ErrorSeverity.MINOR: 1.0, ErrorSeverity.MAJOR: 5.0, ErrorSeverity.CRITICAL: 10.0}


@pytest.mark.parametrize(
    ("agreement", "sim", "expected"),
    [
        (Agreement.AGREE, None, 1.0),
        (Agreement.MINOR, None, 0.7),
        (Agreement.MAJOR, 0.6, 0.4),
        (Agreement.UNKNOWN, 0.8, 0.8),
        (Agreement.UNKNOWN, None, None),
    ],
)
def test_agreement_signal(agreement, sim, expected):
    result = agreement_signal(agreement, sim)
    assert result == pytest.approx(expected) if expected is not None else result is None


GUIDE = Guide(
    summary="s",
    style_guide="g",
    glossary=[
        GlossaryEntry(term="Gestalt", rendering="form", locked=True),
        GlossaryEntry(term="Angst", rendering="dread"),
    ],
    entities=[Entity(name="Anna", rendering="Ana", kind="person")],
)


def test_guide_check_all_satisfied():
    signal, violations = guide_check("Anna fühlt Angst.", "Ana feels dread.", GUIDE)
    assert signal == 1.0 and violations == []


def test_guide_check_reports_violations():
    signal, violations = guide_check("Anna sah die GESTALT.", "Anna saw the shape.", GUIDE)
    assert signal == 0.0
    assert violations == [
        GuideViolation(term="Gestalt", expected="form", kind="glossary", locked=True),
        GuideViolation(term="Anna", expected="Ana", kind="entity", locked=False),
    ]
    assert violations[0].as_evidence() == {
        "term": "Gestalt",
        "expected": "form",
        "kind": "glossary",
        "locked": True,
    }


def test_guide_check_not_applicable():
    assert guide_check("Nichts hier.", "Nothing here.", GUIDE) == (None, [])


@pytest.mark.parametrize(
    ("term", "text", "found"),
    [
        ("UE", "Ce que tu veux.", False),  # short terms need both word boundaries
        ("UE", "Les pays de l'UE.", True),
        ("Art", "Il faut partir.", False),
        ("Art", "Modern art.", True),
        ("Ana", "A banana.", False),
        ("Ana", "Ana's book.", True),
        ("Gestalt", "Die Gestalten tanzen.", True),  # longer terms: left boundary only
        ("Gestalt", "Urgestalt.", False),
        ("東京", "私は東京に住んでいる。", True),  # spaceless scripts: plain substring
        ("ภาษา", "เรียนภาษาไทย", True),
        ("gestalt", "GESTALT", True),
        ("Coglossa", "新しいCoglossaを使う", True),  # Latin term touching spaceless script
        ("API", "このAPIは", True),
        ("EU", "EU는 결정했다", True),  # ... or Hangul
        ("Art", "新しいpartirを使う", False),  # still not inside a longer Latin word
        ("Art", "partir 東京", False),
        ("  ", "anything", False),
        ("°C", "Bei 20°C.", True),  # an edge that is a sign needs no boundary (CGL-292)
        ("C++", "in C++17", True),
        ("§", "§5 BGB", True),
        ("Nr.", "Siehe Nr.5", True),
        ("art.", "ein Teil, part.", False),  # but its letters still do
        ("-er", "Baker-er", True),
        ("C++", "ABC++", False),
        ("दवा", "यह दवा है", True),  # a vowel sign is part of its word
        ("दवा", "दवाब बढ़ गया", False),
        ("ne\u0301", "Il est ne\u0301.", True),  # so is an accent of its own
        ("ne\u0301", "ne\u0301gocier", False),
    ],
)
def test_term_in_respects_word_boundaries(term, text, found):
    assert term_in(term, text) is found


def test_guide_check_does_not_match_inside_words():
    guide = Guide(
        summary="s",
        style_guide="g",
        glossary=[
            GlossaryEntry(term="Art", rendering="Kunst", locked=True),
            GlossaryEntry(term="Union", rendering="UE", locked=True),
        ],
    )
    # "Art" is not in "partir"; the rendering "UE" is not in "que"
    signal, violations = guide_check("Partir avec l'Union.", "Partir: ce que l'union veut.", guide)
    assert signal == 0.0
    assert violations == [GuideViolation("Union", "UE", "glossary", True)]


def test_guide_check_finds_latin_term_next_to_cjk():
    guide = Guide(
        summary="s",
        style_guide="g",
        glossary=[GlossaryEntry(term="Coglossa", rendering="Coglossa", locked=True)],
    )
    assert guide_check("Coglossa traduit.", "新しいCoglossaは翻訳する。", guide) == (1.0, [])


def test_length_ratio():
    assert length_ratio("abcd", " ab ") == 0.5
    assert length_ratio("   ", "x") is None


def test_judge_penalties_split_accuracy_and_style():
    errors = [
        JudgeError(category="accuracy/omission", severity="major", explanation="x"),
        JudgeError(category="terminology", severity="minor", explanation="x"),
        JudgeError(category="fluency", severity="critical", explanation="x"),
        JudgeError(category="locale", severity="minor", explanation="x"),
    ]
    assert judge_penalties(errors, PENALTIES) == (6.0, 11.0)
    assert judge_penalties([], PENALTIES) == (0.0, 0.0)


def test_locked_entity_violations_are_locked():
    guide = Guide(
        summary="",
        style_guide="",
        entities=[
            Entity(name="Ana", rendering="Anna", kind="person", locked=True),
            Entity(name="Rio", rendering="Rio de Janeiro", kind="place"),
        ],
    )
    _, violations = guide_check("Ana fue a Rio.", "She went to the city.", guide)
    assert [(v.term, v.kind, v.locked) for v in violations] == [
        ("Ana", "entity", True),
        ("Rio", "entity", False),
    ]


# CGL-109: accepted forms, listed by people, for inflected languages.
VERTRAG = GlossaryEntry(
    term="contract", rendering="Vertrag", forms=["Vertrags", "Verträge"], locked=True
)


def test_a_listed_form_of_the_rendering_follows_the_entry():
    guide = Guide(summary="", style_guide="", glossary=[VERTRAG])
    source = "The contracts were signed. The contract holds."
    assert guide_check(source, "Die Verträge wurden unterschrieben.", guide) == (1.0, [])
    assert guide_check(source, "Der Inhalt des Vertrags gilt.", guide) == (1.0, [])
    signal, violations = guide_check(source, "Die Abkommen wurden unterschrieben.", guide)
    assert signal == 0.0
    assert violations == [
        GuideViolation("contract", "Vertrag", "glossary", True, ("Vertrags", "Verträge"))
    ]
    assert violations[0].as_evidence()["forms"] == ["Vertrags", "Verträge"]


def test_a_listed_source_form_makes_the_entry_apply():
    guide = Guide(
        summary="",
        style_guide="",
        glossary=[GlossaryEntry(term="Vertrag", rendering="contract", source_forms=["Verträge"])],
        entities=[Entity(name="Москва", rendering="Moscow", kind="place", source_forms=["Москвы"])],
    )
    source = "Die Verträge, улицы Москвы."
    # "Vertrag" is not in "Verträge", nor "Москва" in "Москвы": without the forms, neither applied
    assert guide_check(source, "The agreements, the city's streets.", guide) == (
        0.0,
        [
            GuideViolation("Vertrag", "contract", "glossary", False),
            GuideViolation("Москва", "Moscow", "entity", False),
        ],
    )
    assert guide_check(source, "The contracts, Moscow's streets.", guide) == (1.0, [])
    plain = Guide(
        summary="", style_guide="", glossary=[GlossaryEntry(term="Vertrag", rendering="c")]
    )
    assert guide_check(source, "x", plain) == (None, [])


def test_entries_without_forms_check_as_before():
    entry = GlossaryEntry.model_validate({"term": "chat", "rendering": "cat"})
    assert (entry.forms, entry.source_forms) == ([], [])
    guide = Guide(summary="", style_guide="", glossary=[entry.model_copy(update={"locked": True})])
    _, violations = guide_check("Le chat dort.", "The feline sleeps.", guide)
    assert [v.as_evidence() for v in violations] == [
        {"term": "chat", "expected": "cat", "kind": "glossary", "locked": True}
    ]


def test_forms_are_tidied():
    entry = GlossaryEntry(term="t", rendering="r", forms=[" Verträge ", "", "verträge", "Vertrags"])
    assert entry.forms == ["Verträge", "Vertrags"]


def test_without_terms_blanks_out_what_term_in_finds():
    """CGL-147: the places term_in finds a term, blanked out, longest term first."""
    assert without_terms(["End User"], "The end user, the END USERS.") == (
        "the \x00\x00\x00\x00\x00\x00\x00\x00, the \x00\x00\x00\x00\x00\x00\x00\x00s."
    )
    assert without_terms(["rat"], "Pirat, rat.") == "pirat, \x00\x00\x00."
    assert without_terms(["契约"], "这份契约") == "这份\x00\x00"
    assert without_terms(["", " "], "Kept AS is") == "kept as is"
