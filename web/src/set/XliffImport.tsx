import { useId, useRef } from "react";
import { ApiError } from "../api/client";
import { useImportXliff } from "../api/review";
import type { XliffImport } from "../api/types";
import { Dialog } from "../components/Dialog";
import { messageOf } from "../components/ErrorMessage";
import { plural } from "../lib/flags";

export const XLIFF_FILES = [".xlf", ".xliff", ".xml"];

/** CGL-90: what taking the file back did, in plain words. */
export function xliffSummary(result: XliffImport): string {
  const saved =
    result.changed > 0
      ? `Saved your changes to ${plural(result.changed, "passage")}.`
      : result.refused.length > 0
        ? "None of your changes were saved."
        : "Nothing to save: the file has no changes.";
  const same =
    result.unchanged > 0 && result.changed > 0
      ? ` ${plural(result.unchanged, "passage")} stayed as they were.`
      : "";
  return saved + same;
}

function problemText(error: unknown): string {
  if (error instanceof ApiError && (error.status === 413 || error.status === 422)) {
    return `This file can't be used: ${error.message}`;
  }
  return messageOf(error);
}

/** CGL-90: upload an XLIFF file downloaded from this translation and edited in a translation tool
 * (Trados, memoQ, OmegaT); its changes become edits by the person signed in. */
export function XliffImportDialog({
  runId,
  open,
  onClose,
}: {
  runId: string;
  open: boolean;
  onClose: () => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const refusedId = useId();
  const writtenId = useId();
  const translatingId = useId();
  const upload = useImportXliff(runId);
  const result = upload.data;
  const changedHere = result?.refused.filter((p) => p.code === "passage_changed") ?? [];
  const asWritten = result?.refused.filter((p) => p.code === "kept_as_written") ?? [];
  const translating = result?.refused.filter((p) => p.code === "being_translated") ?? []; // CGL-286
  const close = () => {
    upload.reset();
    onClose();
  };
  return (
    <Dialog open={open} label="Bring back edits from a translation tool" onClose={close}>
      <h2>Bring back edits from a translation tool</h2>
      <p className="muted">
        Choose the XLIFF file you downloaded from this translation and edited in your translation
        tool. Each passage you changed is saved as your edit.
      </p>
      <input
        ref={input}
        type="file"
        accept={XLIFF_FILES.join(",")}
        aria-label="Choose an XLIFF file"
        className="visually-hidden"
        onChange={(e) => {
          const file = e.target.files?.[0];
          e.target.value = "";
          if (file) upload.mutate(file);
        }}
      />
      {upload.isPending ? <p role="status">Reading the file…</p> : null}
      {upload.isError ? (
        <p role="alert" className="error">
          {problemText(upload.error)}
        </p>
      ) : null}
      {result ? (
        <div className="notice spaced">
          <p role="status">{xliffSummary(result)}</p>
          {changedHere.length > 0 ? (
            <>
              <p id={refusedId}>
                Not saved: someone changed{" "}
                {changedHere.length === 1 ? "this passage" : "these passages"} here after you
                downloaded the file. Compare the texts and make your change in the review.
              </p>
              <ul aria-labelledby={refusedId}>
                {changedHere.map((p) => (
                  <li key={p.span_id}>
                    Passage {p.number}: yours “<span dir="auto">{p.text}</span>”, now “
                    <span dir="auto">{p.current_text}</span>”
                  </li>
                ))}
              </ul>
            </>
          ) : null}
          {asWritten.length > 0 ? (
            <>
              <p id={writtenId}>
                Not saved: {asWritten.length === 1 ? "this passage is" : "these passages are"} left
                as written, such as code, so your translation tool's change was not taken back. To
                change {asWritten.length === 1 ? "it" : "one"}, edit it in the review.
              </p>
              <ul aria-labelledby={writtenId}>
                {asWritten.map((p) => (
                  <li key={p.span_id}>
                    Passage {p.number}: yours “<span dir="auto">{p.text}</span>”, still “
                    <span dir="auto">{p.current_text}</span>”
                  </li>
                ))}
              </ul>
            </>
          ) : null}
          {translating.length > 0 ? (
            <>
              <p id={translatingId}>
                Not saved: {translating.length === 1 ? "this passage is" : "these passages are"}{" "}
                being translated again from a corrected original. Compare the texts when that is
                done, and make your change in the review.
              </p>
              <ul aria-labelledby={translatingId}>
                {translating.map((p) => (
                  <li key={p.span_id}>
                    Passage {p.number}: yours “<span dir="auto">{p.text}</span>”
                  </li>
                ))}
              </ul>
            </>
          ) : null}
        </div>
      ) : null}
      <div className="row end">
        {result ? null : (
          <button type="button" onClick={close}>
            Close
          </button>
        )}
        <button
          type="button"
          className={result ? undefined : "primary"}
          disabled={upload.isPending}
          onClick={() => input.current?.click()}
        >
          {result || upload.isError ? "Choose another file…" : "Choose file…"}
        </button>
        {result ? (
          <button type="button" className="primary" onClick={close}>
            Done
          </button>
        ) : null}
      </div>
    </Dialog>
  );
}
