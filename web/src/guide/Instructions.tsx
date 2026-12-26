import { useId } from "react";

/** CGL-284: the server's limit (service.MAX_INSTRUCTIONS). */
export const MAX_INSTRUCTIONS = 2000;

/** Counted as the server counts them: without blank edges, an emoji as one character. */
const lengthOf = (text: string) => [...text.trim()].length;

export function instructionsFit(text: string): boolean {
  return lengthOf(text) <= MAX_INSTRUCTIONS;
}

/** CGL-284: what people tell the translators, sent to them word for word. `language`: the name of
 * the language they are for, once it is known. Text over the limit is kept, and said to be too
 * long, rather than cut. */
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
  const limit = MAX_INSTRUCTIONS.toLocaleString("en");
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
        {length.toLocaleString("en")} of {limit} characters
      </p>
      {/* Always mounted, so the message is announced when it appears. */}
      <p role="status" className="error">
        {length > MAX_INSTRUCTIONS
          ? `The instructions are too long. Keep them to ${limit} characters or fewer.`
          : null}
      </p>
    </div>
  );
}
