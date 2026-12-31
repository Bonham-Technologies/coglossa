/** Plain words for the engine's enum values shown in the passage details (CGL-66). */
import type { JudgeError, KeepReason, Reliability, RevisionEntry, SpanDetail } from "../api/types";

/** A map typed by an API enum must name every value, so a regenerated schema with a new value
 * fails the type check; an unknown value at run time (a newer engine) still shows its raw key. */
const lookup =
  <K extends string>(map: Record<K, string>) =>
  (key: string): string =>
    (Object.hasOwn(map, key) ? (map as Record<string, string>)[key] : undefined) ?? key;

/** Score signal names are free-form keys in the API; these are the engine's (scoring/aggregate.py). */
export const signalLabel = lookup({
  qe: "Quality estimate",
  xsim: "Closeness to the original",
  roundtrip: "Back translation match",
  judge: "Checker's rating",
  agreement: "Translator agreement score",
  guide_check: "Translation guide check",
});

export const revisionSourceLabel = lookup<RevisionEntry["source"]>({
  engine: "Translated",
  sweep: "Translation guide applied",
  // CGL-159: corrected after the checker found a problem, and kept because it checked out better
  refine: "Corrected after a check",
  // any reviewer's edit or choice of another version, not only the viewer's
  user: "Changed by a reviewer",
  // CGL-244: kept from an earlier version of the file
  carried: "Carried over",
  // CGL-286: a person corrected an original read from a picture or a recording
  corrected: "Translated again from the corrected original",
});

export const agreementLabel = lookup<SpanDetail["agreement"]>({
  agree: "Translators agreed",
  minor: "Wording differed",
  major: "Meaning differed",
  unknown: "Not compared",
});

export const reliabilityLabel = lookup<Reliability>({
  A: "High",
  B: "Fair",
  C: "Low",
  unscored: "Not scored",
});

export const severityLabel = lookup<JudgeError["severity"]>({
  minor: "Minor",
  major: "Major",
  critical: "Critical",
});

export const categoryLabel = lookup<JudgeError["category"]>({
  "accuracy/mistranslation": "Wrong meaning",
  "accuracy/omission": "Something left out",
  "accuracy/addition": "Something added",
  terminology: "Wrong term",
  fluency: "Reads awkwardly",
  "style/register": "Tone or style",
  locale: "Local conventions",
  "accuracy/not_a_translation": "An answer, not a translation",
});

/** CGL-111: why a passage was left as written, never translated. */
export const keptLabel = lookup<KeepReason>({
  code: "This is code, so it was left as written and not translated.",
  no_translate: "The original marks this text not to be translated, so it was left as written.",
  // CGL-195: a translation tool's file
  locked: "Your translation tool's file marks this passage as locked, so it was left as written.",
  final: "Your translation tool's file marks this passage as final, so it was left as written.",
  // a file read before CGL-203; since then such a translation is checked, not left as written
  translated:
    "Your translation tool's file already has this translation, so it was left as written.",
});

/** CGL-197: what a passage that is a picture's description (its alt text) is. */
export const PICTURE_DESCRIPTION_NOTE =
  "This describes a picture. Screen readers read it aloud in place of the picture, so it is translated too.";

/** CGL-201: what a passage of a chart's or a SmartArt diagram's text is. */
export const CHART_TEXT_NOTE =
  "This is text in a chart: a title, a label, or the name of a series or category. It is translated on its own, and the chart's numbers stay as they are.";
export const DIAGRAM_TEXT_NOTE =
  "This is text in a diagram (SmartArt). It is translated on its own, and the diagram keeps its shape.";
/** CGL-202: what the passage panel says about a comment someone left on the file. */
export const COMMENT_NOTE =
  "This is a comment someone left on the file, not part of its text. It is translated too.";
