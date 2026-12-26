import { useId } from "react";

/** CGL-284: the server's limit (service.MAX_INSTRUCTIONS). */
export const MAX_INSTRUCTIONS = 2000;
const LIMIT = MAX_INSTRUCTIONS.toLocaleString("en");

/** Counted as the server counts them: without blank edges, an emoji as one character. */
const lengthOf = (text: string) => [...text.trim()].length;

export function instructionsFit(text: string): boolean {
  return lengthOf(text) <= MAX_INSTRUCTIONS;
}

/** CGL-284: what people tell the translators, sent to them word for word. `language`: the name of
 * the language they are for, once it is known. Text over the limit is kept, and said to be too
 * long (InstructionsProblem), rather than cut. */
export function InstructionsField({
  value,
  onChange,
  language,
}: {
  value: string;
  onChange: (text: string) => void;
  language: string;
}) {
  const id = useId();
  const length = lengthOf(value);
  return (
    <div className="field">
      <label htmlFor={id}>Instructions for the translators</label>
      <textarea
        id={id}
        aria-describedby={`${id}-hint ${id}-count`}
        dir="auto"
        rows={4}
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
      <p id={`${id}-hint`} className="muted">
        For example: use polite forms, keep sentences short.{" "}
        {language ? `Used for new translations into ${language} in this set.` : null}
      </p>
      <p id={`${id}-count`} className="muted">
        {length.toLocaleString("en")} of {LIMIT} characters
      </p>
    </div>
  );
}

/** Says why text over the limit can't be sent. Kept apart from the box, which a closed section or
 * another tab hides; always mounted, so the message is announced when it appears. */
export function InstructionsProblem({ text }: { text: string }) {
  return (
    <p role="status" className="error">
      {instructionsFit(text)
        ? null
        : `The instructions for the translators are too long. Keep them to ${LIMIT} characters or fewer.`}
    </p>
  );
}
