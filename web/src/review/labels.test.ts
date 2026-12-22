import {
  agreementLabel,
  categoryLabel,
  keptLabel,
  reliabilityLabel,
  revisionSourceLabel,
  severityLabel,
  signalLabel,
} from "./labels";

const cases: [string, (k: string) => string, [string, string][]][] = [
  [
    "keptLabel",
    keptLabel,
    [
      ["code", "This is code, so it was left as written and not translated."],
      [
        "no_translate",
        "The original marks this text not to be translated, so it was left as written.",
      ],
      [
        "locked",
        "Your translation tool's file marks this passage as locked, so it was left as written.",
      ],
      [
        "final",
        "Your translation tool's file marks this passage as final, so it was left as written.",
      ],
      [
        "translated",
        "Your translation tool's file already has this translation, so it was left as written.",
      ],
    ],
  ],
  [
    "signalLabel",
    signalLabel,
    [
      ["qe", "Quality estimate"],
      ["xsim", "Closeness to the original"],
      ["roundtrip", "Back translation match"],
      ["judge", "Checker's rating"],
      ["agreement", "Translator agreement score"],
      ["guide_check", "Translation guide check"],
    ],
  ],
  [
    "revisionSourceLabel",
    revisionSourceLabel,
    [
      ["engine", "Translated"],
      ["sweep", "Translation guide applied"],
      ["refine", "Corrected after a check"],
      ["user", "Changed by a reviewer"],
      ["carried", "Carried over"],
    ],
  ],
  [
    "agreementLabel",
    agreementLabel,
    [
      ["agree", "Translators agreed"],
      ["minor", "Wording differed"],
      ["major", "Meaning differed"],
      ["unknown", "Not compared"],
    ],
  ],
  [
    "reliabilityLabel",
    reliabilityLabel,
    [
      ["A", "High"],
      ["B", "Fair"],
      ["C", "Low"],
      ["unscored", "Not scored"],
    ],
  ],
  [
    "severityLabel",
    severityLabel,
    [
      ["minor", "Minor"],
      ["major", "Major"],
      ["critical", "Critical"],
    ],
  ],
  [
    "categoryLabel",
    categoryLabel,
    [
      ["accuracy/mistranslation", "Wrong meaning"],
      ["accuracy/omission", "Something left out"],
      ["accuracy/addition", "Something added"],
      ["terminology", "Wrong term"],
      ["fluency", "Reads awkwardly"],
      ["style/register", "Tone or style"],
      ["locale", "Local conventions"],
      ["accuracy/not_a_translation", "An answer, not a translation"],
    ],
  ],
];

describe.each(cases)("%s", (_name, fn, known) => {
  it.each(known)("maps %s", (key, label) => {
    expect(fn(key)).toBe(label);
  });
  it("falls back to the raw key", () => {
    expect(fn("something_new")).toBe("something_new");
  });
});
