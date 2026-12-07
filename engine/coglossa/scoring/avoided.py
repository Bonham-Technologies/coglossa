"""Avoided-terms check (CGL-147): a glossary entry may list renderings of its term that must never
be used, such as the ones a termbase marks deprecated, superseded or obsolete. A passage whose
source has the term, or one of its source forms, and whose translation has one of those renderings
is flagged `avoided_term`. Words are found as locked terms are (`rules.term_in`): ignoring case,
not inside other words, and as substrings in scripts written without spaces. A rendering to avoid
found only inside the entry's own rendering or an accepted form ("Benutzer" in "Benutzerkonto",
"user" in "end user") is not a use of it. It only flags: scores never change and nothing is
rewritten. Pure functions; no I/O."""

from dataclasses import dataclass

from coglossa.schema import GlossaryEntry, Guide
from coglossa.scoring.rules import any_in, term_in, without_terms


@dataclass(frozen=True)
class AvoidedTerm:
    term: str
    rendering: str  # the rendering the guide asks for instead
    used: tuple[str, ...]  # the renderings to avoid that the translation has


@dataclass(frozen=True)
class AvoidedUse:
    source: str
    translation: str
    terms: tuple[AvoidedTerm, ...]

    def as_evidence(self) -> dict[str, object]:
        return {
            "source": self.source,
            "translation": self.translation,
            "terms": [
                {"term": t.term, "rendering": t.rendering, "avoid": list(t.used)}
                for t in self.terms
            ],
        }

    def explanation(self) -> str:
        """Plain words for a reviewer (the web app and the Word comments show them as they are)."""
        items = [
            f"“{used}” for “{t.term}”, where the guide asks for “{t.rendering}”"
            for t in self.terms
            for used in t.used
        ]
        head = (
            "This passage uses a term the guide says to avoid: "
            if len(items) == 1
            else "This passage uses terms the guide says to avoid: "
        )
        return head + "; ".join(items) + "."


def avoided_check(source_text: str, final_text: str, guide: Guide) -> AvoidedUse | None:
    """The guide's renderings to avoid that the translation uses where the source has their term;
    None when it uses none."""
    found = []
    for g in guide.glossary:
        if not g.avoid or not any_in(g.source_words, source_text):
            continue
        if used := tuple(a for a in g.avoid if _uses(g, a, final_text)):
            found.append(AvoidedTerm(g.term, g.rendering, used))
    if not found:
        return None
    return AvoidedUse(source=source_text, translation=final_text, terms=tuple(found))


def _uses(entry: GlossaryEntry, avoided: str, text: str) -> bool:
    """`text` has `avoided` other than inside the entry's rendering or an accepted form that
    contains it."""
    containing = [w for w in entry.target_words if term_in(avoided, w)]
    return term_in(avoided, without_terms(containing, text) if containing else text)
