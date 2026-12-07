"""Avoided-terms check (CGL-147): a glossary entry may list renderings of its term that must never
be used, such as the ones a termbase marks deprecated, superseded or obsolete. A passage whose
source has the term, or one of its source forms, and whose translation has one of those renderings
is flagged `avoided_term`. Words are found as locked terms are (`rules.term_in`): ignoring case,
not inside other words, and as substrings in scripts written without spaces. It only flags:
scores never change and nothing is rewritten. Pure functions; no I/O."""

from dataclasses import dataclass

from coglossa.schema import Guide
from coglossa.scoring.rules import any_in, term_in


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
        if used := tuple(a for a in g.avoid if term_in(a, final_text)):
            found.append(AvoidedTerm(g.term, g.rendering, used))
    if not found:
        return None
    return AvoidedUse(source=source_text, translation=final_text, terms=tuple(found))
