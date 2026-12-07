"""CGL-147: renderings a guide entry says to avoid are flagged, found as locked terms are."""

from coglossa.schema import Entity, GlossaryEntry, Guide
from coglossa.scoring.avoided import AvoidedTerm, AvoidedUse, avoided_check

CONTRACT = GlossaryEntry(
    term="contract",
    rendering="Vertrag",
    forms=["Verträge"],
    source_forms=["contracts"],
    avoid=["Kontrakt", "Abkommen"],
)


def _guide(*entries: GlossaryEntry) -> Guide:
    return Guide(summary="", style_guide="", glossary=list(entries))


def test_a_passage_using_a_rendering_to_avoid_is_found_with_both_texts():
    source, text = "The contract holds.", "Der Kontrakt gilt."
    found = avoided_check(source, text, _guide(CONTRACT))
    assert found == AvoidedUse(
        source=source,
        translation=text,
        terms=(AvoidedTerm("contract", "Vertrag", ("Kontrakt",)),),
    )
    assert found.as_evidence() == {
        "source": source,
        "translation": text,
        "terms": [{"term": "contract", "rendering": "Vertrag", "avoid": ["Kontrakt"]}],
    }
    assert found.explanation() == (
        "This passage uses a term the guide says to avoid: “Kontrakt” for “contract”, where the "
        "guide asks for “Vertrag”."
    )


def test_a_source_form_makes_the_entry_apply():
    assert avoided_check("Both contracts hold.", "Beide Abkommen gelten.", _guide(CONTRACT))


def test_nothing_is_found_without_the_term_in_the_source_or_the_rendering_in_the_text():
    guide = _guide(CONTRACT)
    assert avoided_check("The deal holds.", "Der Kontrakt gilt.", guide) is None
    assert avoided_check("The contract holds.", "Der Vertrag gilt.", guide) is None
    assert avoided_check("The contract holds.", "Der Kontrakt gilt.", _guide()) is None


def test_matching_follows_the_locked_term_rules():
    rat = GlossaryEntry(term="rat", rendering="Ratte", avoid=["rat"])
    guide = _guide(rat)
    # ignoring case, never inside another word, short words matched whole on both sides
    assert avoided_check("A rat ran.", "Ein RAT lief.", guide) is not None
    assert avoided_check("A rat ran.", "Der Pirat lief.", guide) is None
    assert avoided_check("A rat ran.", "Die Ratte rat-los.", guide) is not None
    assert avoided_check("A rat ran.", "Die Ratten liefen.", guide) is None
    # scripts written without spaces are searched as substrings
    cjk = GlossaryEntry(term="contract", rendering="合同", avoid=["契约"])
    assert avoided_check("The contract holds.", "这份契约有效。", _guide(cjk)) is not None


def test_several_renderings_to_avoid_are_all_named():
    found = avoided_check("The contract and the deal.", "Kontrakt und Abkommen.", _guide(CONTRACT))
    assert found is not None
    assert found.terms == (AvoidedTerm("contract", "Vertrag", ("Kontrakt", "Abkommen")),)
    assert found.explanation().startswith("This passage uses terms the guide says to avoid: ")
    assert "“Kontrakt” for “contract”" in found.explanation()
    assert "“Abkommen” for “contract”" in found.explanation()


def test_names_and_entries_without_an_avoid_list_are_not_checked():
    guide = Guide(
        summary="",
        style_guide="",
        glossary=[GlossaryEntry(term="contract", rendering="Vertrag")],
        entities=[Entity(name="Anna", rendering="Anna", kind="person")],
    )
    assert avoided_check("Anna's contract.", "Annas Kontrakt.", guide) is None


def test_a_rendering_to_avoid_inside_an_accepted_one_is_not_a_use_of_it():
    """A rendering to avoid matches from the start of a word, so it would be found in every
    correct translation that contains it; only a use outside the accepted words is flagged."""
    account = GlossaryEntry(
        term="account", rendering="Benutzerkonto", forms=["Benutzerkonten"], avoid=["Benutzer"]
    )
    guide = _guide(account)
    assert avoided_check("Open the account.", "Öffnen Sie das Benutzerkonto.", guide) is None
    assert avoided_check("Both accounts.", "Beide Benutzerkonten.", guide) is None
    found = avoided_check("The account.", "Der Benutzer und das Benutzerkonto.", guide)
    assert found is not None and found.terms[0].used == ("Benutzer",)
    end_user = GlossaryEntry(term="utilisateur final", rendering="end user", avoid=["user"])
    assert avoided_check("L'utilisateur final.", "The END USER.", _guide(end_user)) is None
    assert avoided_check("L'utilisateur final.", "The user.", _guide(end_user)) is not None
    # an accepted word inside the rendering to avoid is not taken out of the search
    user = GlossaryEntry(term="utilisateur", rendering="user", avoid=["end user"])
    assert avoided_check("L'utilisateur.", "The end user.", _guide(user)) is not None
