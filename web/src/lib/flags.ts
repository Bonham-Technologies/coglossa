import type { FlagCode, FlagStatus } from "../api/types";

/** Spec §5.4: the plain title of each engine flag. */
export const FLAG_TITLES: Record<FlagCode, string> = {
  possible_omission: "Something may be missing",
  low_meaning: "The meaning may have shifted",
  style_drift: "The style doesn't match the rest",
  terminology_violation: "Doesn't follow your translation guide",
  number_mismatch: "A number doesn't match the original",
  untranslated: "This passage may not have been translated",
  literal_mismatch: "A link, email or placeholder was changed",
  avoided_term: "This passage uses a term the guide says to avoid",
  not_a_translation: "This may be an answer, not a translation",
  inconsistent_repeat: "Translated differently elsewhere",
  agent_disagreement: "The translators disagreed",
  cultural_or_wordplay: "Wordplay or a cultural reference",
  low_reliability_language: "Less-practised language: check carefully",
  unscored: "Couldn't be checked",
  engine_error: "Some checking didn't finish",
  unread_content: "Not everything was translated",
  formatting_lost: "Formatting couldn't be kept",
  empty_cues: "Some subtitles came back empty",
  subtitles_as_utf8: "Subtitles saved as UTF-8",
  read_from_picture: "Read from a picture of the page",
  transcribed_from_audio: "Transcribed from the recording",
  translated_elsewhere: "Translated outside Coglossa",
  pair_may_not_match: "This may not be the matching passage",
  subtitle_too_long: "This subtitle may be too long to read",
  kept_in_word_file: "Some paragraphs keep their original words in the same Word file",
  kept_in_same_file: "Some text keeps its original words in the same-file download",
};

/** One plain sentence on what each flag means, for the Help window (CGL-183). */
export const FLAG_MEANINGS: Record<FlagCode, string> = {
  possible_omission: "Part of the original may have been left out of the translation.",
  low_meaning: "The translation may not say what the original says.",
  style_drift: "The tone or style differs from the rest of the file.",
  terminology_violation: "A term in the passage differs from the one in your translation guide.",
  number_mismatch: "A number in the translation differs from the one in the original.",
  untranslated: "The passage looks like it was left in the original language.",
  literal_mismatch: "A link, email address or placeholder was changed, and should stay as it was.",
  avoided_term: "The passage uses a word your translation guide says to avoid.",
  not_a_translation: "The text reads like a reply or comment, not a translation of the original.",
  inconsistent_repeat: "The same original text was translated differently in another place.",
  agent_disagreement: "The separate translators gave different versions of this passage.",
  cultural_or_wordplay:
    "The original plays on words or refers to something that may not carry over.",
  low_reliability_language:
    "Coglossa is less sure of this language, so check the translation closely.",
  unscored: "The quality check could not rate this passage.",
  engine_error: "Part of the checking did not finish for this passage.",
  unread_content: "Some of the original could not be read, so it is not in the translation.",
  formatting_lost: "The original's formatting could not be kept in the translation.",
  empty_cues: "Some subtitles came back with no text.",
  subtitles_as_utf8:
    "The subtitle download is saved as UTF-8, because the translation uses letters the original file's older format can't hold.",
  read_from_picture: "The text was read from a picture of the page, so it may have mistakes.",
  transcribed_from_audio: "The text was typed out from a recording, so it may have mistakes.",
  translated_elsewhere:
    "This passage was translated outside Coglossa; it was checked and kept as it was.",
  pair_may_not_match:
    "The original and this passage don't seem to say the same thing, so the meaning wasn't checked.",
  subtitle_too_long: "The subtitle may be too long to read in the time it is on screen.",
  kept_in_word_file:
    "In the “Same file (Word)” download only, some paragraphs couldn't be replaced safely or were not fully translated, so they stay in the original language.",
  kept_in_same_file:
    "In the download of the file itself, some text couldn't be replaced safely or was not fully translated, so it stays as it was in the original file.",
};

/** A code a newer engine added falls back to a neutral title, never breaking the panel. */
export function flagTitle(code: string): string {
  return (FLAG_TITLES as Record<string, string>)[code] ?? "Worth a look";
}

const SCORE_KINDS: Partial<Record<string, { key: string; word: string }>> = {
  low_meaning: { key: "meaning", word: "meaning" },
  style_drift: { key: "style", word: "style" },
};

const isNumber = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);

/** The judge's note the engine appended to the flag: the first critical error, else the first. */
function judgeNote(evidence: Record<string, unknown>): string | null {
  const errors: unknown[] = Array.isArray(evidence.judge_errors) ? evidence.judge_errors : [];
  const notes = errors.filter(
    (e): e is { severity?: unknown; explanation: string } =>
      typeof e === "object" &&
      e !== null &&
      typeof (e as { explanation?: unknown }).explanation === "string",
  );
  const pick = notes.find((e) => e.severity === "critical") ?? notes[0];
  return pick?.explanation || null;
}

/**
 * What to show under a flag's title. A score-below-threshold flag is worded in plain terms from
 * its evidence (never by parsing the engine's sentence), with the judge's note, if any, kept apart
 * so it can sit on its own line; anything else, or evidence without the score or threshold, keeps
 * the engine's own text and has no separate note.
 */
export function flagExplanation(flag: {
  code: string;
  explanation: string;
  evidence?: Record<string, unknown>;
}): { text: string; note: string | null } {
  const kind = SCORE_KINDS[flag.code];
  const engine = { text: flag.explanation, note: null };
  if (!kind) return engine;
  const evidence = flag.evidence ?? {};
  const score = evidence[kind.key];
  const threshold = evidence.threshold;
  if (!isNumber(score) || !isNumber(threshold) || score >= threshold) return engine;
  // Never show a rounded score that reaches the threshold: 85.6 under 86 reads 85, not 86.
  const shown = Math.round(score) >= threshold ? Math.floor(score) : Math.round(score);
  return {
    text: `The checker rated the ${kind.word} ${shown} out of 100; passages under ${threshold} get a second look.`,
    note: judgeNote(evidence),
  };
}

/** Spec §3.3. */
export const FLAG_STATUS_WORDS: Record<FlagStatus, string> = {
  open: "to check",
  accepted: "checked",
  dismissed: "not a problem",
  resolved: "fixed by the recheck",
};

/** CGL-286: the note that a passage was read by a model is answered by correcting its original,
 * never by the recheck. */
const READ_BY_A_MODEL = new Set(["read_from_picture", "transcribed_from_audio"]);

export function flagStatusWords(flag: { code: string; status: FlagStatus }): string {
  return flag.status === "resolved" && READ_BY_A_MODEL.has(flag.code)
    ? "fixed by correcting the original"
    : FLAG_STATUS_WORDS[flag.status];
}

export function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}
