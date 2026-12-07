import type { Entity, GlossaryEntry, Guide } from "../api/types";

export const EMPTY_GUIDE: Guide = {
  summary: "",
  style_guide: "",
  glossary: [],
  entities: [],
  cultural_references: [],
};

export const KIND_WORDS: Record<string, string> = {
  person: "Person",
  place: "Place",
  organisation: "Organisation",
  work: "Title of a work",
  other: "Other",
};

export function emptyTerm(): GlossaryEntry {
  return {
    term: "",
    rendering: "",
    notes: "",
    locked: false,
    forms: [],
    source_forms: [],
    avoid: [],
  };
}

export function sameGuide(a: Guide, b: Guide): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

const fold = (text: string) => text.trim().toLowerCase();

/** CGL-147: a translation listed both as correct (the translation or another form) and as one to
 * avoid. The API refuses it too, matching words as it does: trimmed, ignoring case. */
function avoidsAnAcceptedForm(term: GlossaryEntry): boolean {
  const accepted = new Set([term.rendering, ...term.forms].map(fold));
  return term.avoid.some((word) => word.trim() !== "" && accepted.has(fold(word)));
}

/** What stops a guide from being saved, in plain words. The API takes these entries too; they are
 * refused here because an entry without its words or translation does nothing. A summary is
 * optional: a guide started by importing a glossary has none (CGL-115). */
export function guideProblems(guide: Guide): string[] {
  const found: string[] = [];
  if (guide.glossary.some((g) => !g.term.trim())) found.push("Every term needs its words.");
  else if (guide.glossary.some((g) => !g.rendering.trim()))
    found.push("Every term needs a translation.");
  if (guide.glossary.some(avoidsAnAcceptedForm))
    found.push("A translation to avoid can't also be listed as a correct one.");
  if (guide.entities.some((e) => !e.name.trim())) found.push("Every name needs its words.");
  else if (guide.entities.some((e) => !e.rendering.trim()))
    found.push("Every name needs a translation.");
  return found;
}

export const ENTITY_KINDS = ["person", "place", "organisation", "work", "other"];

export function emptyEntity(): Entity {
  return {
    name: "",
    kind: "person",
    rendering: "",
    gender: null,
    forms_of_address: "",
    speech_style: "",
    locked: false,
    forms: [],
    source_forms: [],
  };
}
