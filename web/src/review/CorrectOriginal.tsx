import { useEffect, useEffectEvent, useId, useRef, useState } from "react";
import { isGone, passageChangedTo } from "../api/client";
import { useCorrectOriginal, useRefreshPassages, useSpanDetail } from "../api/review";
import type { SpanDetail } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import { useRunLanguages } from "./languages";

export const TRANSLATING_AGAIN =
  "This passage is being translated again from the corrected original. It can't be changed until that is done; you can carry on with other passages meanwhile.";
export const NOT_TRANSLATED_AGAIN =
  "The passage could not be translated again from the corrected original, so it still shows the translation it had. Try again, or edit the translation yourself.";
/** The person's own change or acceptance puts the corrected original beside the translation. */
export const FOLLOWS_YOUR_CHECK =
  "If you change the translation or mark it as checked, downloads will show the corrected original with it.";
/** How long a passage is translated again before the panel offers to ask once more. */
export const TRANSLATING_SLOW_MS = 120_000;
export const TRANSLATING_SLOWLY =
  "This is taking longer than usual. If it doesn't finish, you can ask for it again.";
export const TRANSLATED_AGAIN = "Translated again from the corrected original.";

/** Whether what had the focus is gone, so it can be moved without taking it from anything. */
export const focusIsLost = () =>
  document.activeElement === null || document.activeElement === document.body;

/** CGL-286: the original as it was read, once a person has corrected it. */
export function AsRead({ text }: { text: string }) {
  const { source } = useRunLanguages();
  return (
    <p className="muted" role="note">
      A person corrected this original. It was read as: “
      <span dir="auto" lang={source}>
        {text}
      </span>
      ”
    </p>
  );
}

/** CGL-286: the passage is being translated again from a corrected original; nothing to do here
 * until that is done, unless it takes so long that the work may have been lost: then the same
 * correction can be sent again. It takes the focus the sent form had. */
export function TranslatingAgain({
  runId,
  spanId,
  text,
  takeFocus,
}: {
  runId: string;
  spanId: string;
  text: string;
  takeFocus: boolean;
}) {
  const again = useCorrectOriginal(runId);
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    if (slow) return;
    const timer = setTimeout(() => setSlow(true), TRANSLATING_SLOW_MS);
    return () => clearTimeout(timer);
  }, [slow]);
  const note = useRef<HTMLParagraphElement>(null);
  const focus = useEffectEvent(() => {
    if (takeFocus) note.current?.focus();
  });
  useEffect(() => focus(), []);
  return (
    <>
      <p ref={note} role="status" tabIndex={-1} className="notice">
        {TRANSLATING_AGAIN}
        {slow ? ` ${TRANSLATING_SLOWLY}` : null}
      </p>
      {slow ? (
        <button
          type="button"
          onClick={() => {
            note.current?.focus(); // the button goes until it is slow once more
            again.mutate({ spanId, text }, { onError: () => setSlow(true) });
            setSlow(false);
          }}
        >
          Ask again
        </button>
      ) : null}
      {again.isError ? <ErrorMessage error={again.error} /> : null}
    </>
  );
}

/**
 * CGL-286: a passage read from a picture or a recording can be misread. The person writes what it
 * really says, and the passage alone is translated again from that. After a failure the same
 * correction can be sent again, or changed first.
 */
export function CorrectOriginal({
  runId,
  detail,
  busy,
  takeFocus,
  onSent,
}: {
  runId: string;
  detail: SpanDetail;
  busy: boolean;
  /** A correction sent from this panel ended: a failure is told where the focus was. */
  takeFocus: boolean;
  onSent: () => void;
}) {
  const correct = useCorrectOriginal(runId);
  const { source } = useRunLanguages();
  const failed = detail.correction?.state === "failed" ? detail.correction.text : null;
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(detail.source);
  // the original the correction started from; another reviewer's correction since is refused
  const [base, setBase] = useState(detail.source);
  const id = useId();
  const hintId = useId();
  const field = useRef<HTMLTextAreaElement>(null);
  const openButton = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef(false);
  const failure = useRef<HTMLDivElement>(null);
  const tell = useEffectEvent(() => {
    if (takeFocus && focusIsLost()) failure.current?.focus();
  });
  useEffect(() => tell(), []);
  useEffect(() => {
    if (editing) field.current?.focus();
    else if (returnFocus.current) {
      returnFocus.current = false;
      openButton.current?.focus();
    }
  }, [editing]);
  const send = (body: string, from: string) =>
    correct.mutate({ spanId: detail.id, text: body, base: from }, { onSuccess: onSent });
  const theirs = correct.isError ? passageChangedTo(correct.error) : null;
  const problem =
    theirs !== null ? (
      <p role="alert" className="error">
        Someone else corrected this original just now, so yours was not saved. It now reads: “
        <span dir="auto" lang={source}>
          {theirs}
        </span>
        ”. Send yours again if you still want to replace it.
      </p>
    ) : correct.isError ? (
      <ErrorMessage error={correct.error} />
    ) : null;
  return (
    <>
      {failed !== null ? (
        <div ref={failure} className="notice" role="note" tabIndex={-1}>
          <p>{NOT_TRANSLATED_AGAIN}</p>
          <p>
            The corrected original: “
            <span dir="auto" lang={source}>
              {failed}
            </span>
            ”
          </p>
          <p>{FOLLOWS_YOUR_CHECK}</p>
        </div>
      ) : null}
      {editing ? (
        <div className="edit">
          <label htmlFor={id}>What the original really says</label>
          <textarea
            id={id}
            ref={field}
            dir="auto"
            lang={source}
            rows={4}
            value={text}
            aria-describedby={hintId}
            onChange={(e) => setText(e.target.value)}
          />
          <p id={hintId} className="muted">
            This passage is then translated again from your text. The rest of the file stays as it
            is.
          </p>
          <div className="row">
            <button
              type="button"
              className="primary"
              disabled={
                busy ||
                correct.isPending ||
                text.trim() === "" ||
                (failed === null && text.trim() === detail.source.trim())
              }
              onClick={() => {
                // after a refusal the panel's original is theirs: sending again replaces it
                const from = theirs ?? base;
                setBase(from);
                send(text, from);
              }}
            >
              Save and translate again
            </button>
            <button
              type="button"
              aria-label="Cancel the correction"
              disabled={correct.isPending}
              onClick={() => {
                returnFocus.current = true;
                correct.reset();
                setEditing(false);
              }}
            >
              Cancel
            </button>
          </div>
          {problem}
        </div>
      ) : (
        <>
          <div className="row">
            {failed !== null ? (
              <button
                type="button"
                disabled={busy || correct.isPending}
                onClick={() => send(failed, detail.source)}
              >
                Try again
              </button>
            ) : null}
            <button
              ref={openButton}
              type="button"
              disabled={busy || correct.isPending}
              onClick={() => {
                correct.reset();
                setText(failed ?? detail.source);
                setBase(detail.source);
                setEditing(true);
              }}
            >
              Correct the original
            </button>
          </div>
          {problem}
        </>
      )}
    </>
  );
}

/** CGL-286: watches a passage being translated again, also once its panel is closed, and has the
 * document and the counts fetched again when that is done. Shows nothing. */
export function FollowCorrection({
  runId,
  spanId,
  onDone,
}: {
  runId: string;
  spanId: string;
  onDone: () => void;
}) {
  const detail = useSpanDetail(runId, spanId);
  const refresh = useRefreshPassages(runId);
  const state = isGone(detail.error)
    ? null
    : detail.data === undefined
      ? undefined
      : (detail.data.correction?.state ?? null);
  const done = useEffectEvent(() => {
    refresh();
    onDone();
  });
  useEffect(() => {
    if (state !== undefined && state !== "translating") done();
  }, [state]);
  return null;
}
