import { useEffect, useEffectEvent, useId, useRef, useState } from "react";
import { useAcceptSpan, useChooseCandidate, useEditSpan, useSpanDetail } from "../api/review";
import { isBeingTranslated, passageChangedTo } from "../api/client";
import type { SpanDetail } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import { Loading } from "../components/Loading";
import { flagExplanation, flagTitle } from "../lib/flags";
import { AlwaysTranslate } from "./AlwaysTranslate";
import { byTranslator, type Choice } from "./byTranslator";
import { CarriedNote } from "./CarriedNote";
import {
  AsRead,
  CorrectOriginal,
  focusIsLost,
  TRANSLATED_AGAIN,
  TranslatingAgain,
} from "./CorrectOriginal";
import {
  CHART_TEXT_NOTE,
  COMMENT_NOTE,
  DIAGRAM_TEXT_NOTE,
  keptLabel,
  PICTURE_DESCRIPTION_NOTE,
} from "./labels";
import { useRunLanguages } from "./languages";
import { MoreDetails } from "./MoreDetails";
import { UseEverywhere } from "./UseEverywhere";

export const CHANGED = "Changed and marked as checked.";
export const CHANGED_STILL_OPEN = "Changed. The passage is still marked to check.";
export const CHECKED = "Marked as checked.";
export const FORMATTING_WILL_GO =
  "This passage has formatting, such as bold text or links. If you save this change, downloads will show the passage as plain text.";
export const SPLIT_DIFFERENTLY =
  "This version splits the text differently, so it can't replace the passage directly. Use Edit to copy in the parts you want.";
export const PAST_MATCHES =
  "This original was translated before, and this passage already matches that approved translation.";

/** Resolves to whether the change itself went through (the follow-up check may still fail). */
type Action = "choose" | "edit" | "accept" | "past";
type Change = (change: () => Promise<SpanDetail>, from: Action) => Promise<boolean>;

/** The last action that succeeded; the other actions drop their old errors (CGL-45). */
type Success = { from: Action; n: number } | null;

/**
 * Clears a refused action's error once a different action succeeds: the reviewer has acted on
 * the passage since, so the old error no longer applies. With `keepPassageChanged`, a "someone
 * else changed this passage" error stays: the edit's clash holds the reviewer's unsaved text
 * until they answer it (CGL-36).
 */
function useClearOnOtherSuccess(
  self: Action,
  success: Success,
  mutation: { error: unknown; reset: () => void },
  keepPassageChanged = false,
) {
  // reads the mutation as it is when the success lands, without re-running on every render
  const clear = useEffectEvent(() => {
    const { error, reset } = mutation;
    if (error == null) return;
    if (keepPassageChanged && passageChangedTo(error) !== null) return;
    reset();
  });
  useEffect(() => {
    if (success === null || success.from === self) return;
    clear();
  }, [success, self]);
}

/** Each text once, in the order first offered, as a version that can be used if any can: the
 * version before a correction (CGL-159) often reads as a translator's. */
function sameTextOnce(choices: Choice[]): Choice[] {
  const byText = new Map<string, Choice>();
  for (const c of choices) {
    const first = byText.get(c.text);
    if (first === undefined || (!first.usable && c.usable)) byText.set(c.text, c);
  }
  return [...byText.values()];
}

function Versions({
  runId,
  detail,
  busy,
  success,
  onChange,
}: {
  runId: string;
  detail: SpanDetail;
  busy: boolean;
  success: Success;
  onChange: Change;
}) {
  const choose = useChooseCandidate(runId);
  useClearOnOtherSuccess("choose", success, choose);
  const { target } = useRunLanguages();
  const noteId = useId();
  const formatNoticeId = useId();
  // as with Edit (CGL-169): choosing a version saves plain text, so a passage still keeping its
  // formatting loses it; the reviewer hears this before using any version (CGL-231)
  const losesFormatting = detail.formatted_text != null && detail.text === detail.formatted_text;
  // the text shown is the text Use would write (CGL-44); a version with no words is left out
  const others = sameTextOnce(
    byTranslator(detail).filter(
      (c) => c.text !== detail.text && (c.usable || c.text.trim() !== ""),
    ),
  );
  if (others.length === 0) return null;
  return (
    <section aria-label="Better versions">
      <h3>Pick a better version</h3>
      {losesFormatting ? (
        <p id={formatNoticeId} className="notice" role="note">
          {FORMATTING_WILL_GO}
        </p>
      ) : null}
      <ul className="versions">
        {others.map((c, i) => (
          <li key={c.translator}>
            <div>
              <p dir="auto" lang={target}>
                {c.text}
              </p>
              {c.usable ? null : (
                <p id={`${noteId}-${i}`} className="muted">
                  {SPLIT_DIFFERENTLY}
                </p>
              )}
            </div>
            <button
              type="button"
              aria-label={`Use version ${i + 1}`}
              aria-describedby={
                [c.usable ? null : `${noteId}-${i}`, losesFormatting ? formatNoticeId : null]
                  .filter(Boolean)
                  .join(" ") || undefined
              }
              disabled={!c.usable || busy || choose.isPending}
              onClick={() =>
                void onChange(
                  () =>
                    choose.mutateAsync({
                      spanId: detail.id,
                      translator: c.translator,
                      base: detail.text,
                    }),
                  "choose",
                )
              }
            >
              Use
            </button>
          </li>
        ))}
      </ul>
      {choose.isError ? <VersionError error={choose.error} /> : null}
    </section>
  );
}

export const CHANGED_BY_SOMEONE = "Someone else changed this passage";

/** A version picked after someone else changed the passage: the panel now shows their text. */
function VersionError({
  error,
  again = "Pick a version again if you still want to replace it.",
}: {
  error: unknown;
  again?: string;
}) {
  const theirs = passageChangedTo(error);
  if (theirs === null) return <ErrorMessage error={error} />;
  return (
    <p role="alert" className="error">
      {CHANGED_BY_SOMEONE} just now, so your choice was not saved. It now reads: “
      <span dir="auto">{theirs}</span>”. {again}
    </p>
  );
}

/**
 * CGL-92, CGL-207: the set's memory holds an approved translation of exactly this original. When
 * the passage reads differently, the reviewer can use it: it is saved as their edit, with the same
 * check that nobody else changed the passage meanwhile.
 */
function ApprovedBefore({
  runId,
  detail,
  approved,
  busy,
  success,
  onChange,
  onUsed,
}: {
  runId: string;
  detail: SpanDetail;
  approved: string;
  busy: boolean;
  success: Success;
  onChange: Change;
  onUsed: () => void;
}) {
  const edit = useEditSpan(runId);
  useClearOnOtherSuccess("past", success, edit);
  const { target } = useRunLanguages();
  const noticeId = useId();
  const same = approved === detail.text;
  // as with Edit (CGL-169): using it changes the text, so a passage still keeping its formatting
  // loses it; the reviewer hears this on the button before using it
  const losesFormatting =
    !same && detail.formatted_text != null && detail.text === detail.formatted_text;
  return (
    <div>
      {same ? (
        <p className="muted" role="note">
          {PAST_MATCHES}
        </p>
      ) : (
        <>
          <p className="muted" role="note">
            This original was translated before, and that translation was approved: “
            <span dir="auto" lang={target}>
              {approved}
            </span>
            ”
          </p>
          {losesFormatting ? (
            <p id={noticeId} className="notice" role="note">
              {FORMATTING_WILL_GO}
            </p>
          ) : null}
          <button
            type="button"
            aria-describedby={losesFormatting ? noticeId : undefined}
            disabled={busy || edit.isPending}
            onClick={() =>
              void onChange(
                () =>
                  edit.mutateAsync({
                    spanId: detail.id,
                    text: approved,
                    reason: null,
                    base: detail.text,
                  }),
                "past",
              ).then((saved) => {
                if (saved) onUsed();
              })
            }
          >
            Use this translation
          </button>
        </>
      )}
      {edit.isError ? (
        <VersionError
          error={edit.error}
          again="Use the approved translation again if you still want to replace it."
        />
      ) : null}
    </div>
  );
}

/** Someone else saved the passage while this reviewer was editing it (CGL-36). */
function Clash({
  theirs,
  busy,
  onKeepMine,
  onUseTheirs,
}: {
  theirs: string;
  busy: boolean;
  onKeepMine: () => void;
  onUseTheirs: () => void;
}) {
  const { target } = useRunLanguages();
  return (
    <section role="region" aria-label={CHANGED_BY_SOMEONE} className="clash">
      <p role="alert">
        <strong>{CHANGED_BY_SOMEONE}</strong> while you were editing it. Your text is not saved yet.
        Their version:
      </p>
      <p dir="auto" lang={target}>
        {theirs}
      </p>
      <div className="row">
        <button type="button" className="primary" disabled={busy} onClick={onKeepMine}>
          Keep my version
        </button>
        <button type="button" disabled={busy} onClick={onUseTheirs}>
          Use their version
        </button>
      </div>
    </section>
  );
}

function EditText({
  runId,
  detail,
  busy,
  translating,
  success,
  onChange,
}: {
  runId: string;
  detail: SpanDetail;
  busy: boolean;
  /** CGL-286: nothing can be saved until the passage is translated again; an open box stays. */
  translating: boolean;
  success: Success;
  onChange: Change;
}) {
  const edit = useEditSpan(runId);
  useClearOnOtherSuccess("edit", success, edit, true);
  const { target } = useRunLanguages();
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(detail.text);
  // the passage text the edit started from; another reviewer's save since then is a clash
  const [base, setBase] = useState(detail.text);
  const id = useId();
  const field = useRef<HTMLTextAreaElement>(null);
  const editButton = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef(false);
  // Edit moves focus into the text box; Save or Cancel hands it back to Edit.
  useEffect(() => {
    if (editing) field.current?.focus();
    else if (returnFocus.current) {
      returnFocus.current = false;
      editButton.current?.focus();
    }
  }, [editing]);
  const finish = () => {
    returnFocus.current = true;
    edit.reset();
    setEditing(false);
  };
  const save = async (from: string) => {
    // the box stays open until the follow-up check is done, so Save shows it is busy
    const saved = await onChange(
      () => edit.mutateAsync({ spanId: detail.id, text, reason: null, base: from }),
      "edit",
    );
    if (saved) finish();
  };
  if (!editing) {
    if (translating) return null;
    return (
      <button
        ref={editButton}
        type="button"
        onClick={() => {
          setText(detail.text);
          setBase(detail.text);
          setEditing(true);
        }}
      >
        Edit
      </button>
    );
  }
  const theirs = edit.isError ? passageChangedTo(edit.error) : null;
  // while the clash is open, its own buttons decide: Save would only meet the same clash
  const changed = text.trim() !== "" && text !== detail.text && theirs === null;
  // the downloads keep a passage's formatting only while its text stays exactly as it was
  // (CGL-169); a passage whose formatting is already gone has nothing left for a change to drop
  const losesFormatting =
    changed && detail.formatted_text != null && detail.text === detail.formatted_text;
  return (
    <div className="edit">
      <label htmlFor={id}>Your translation</label>
      <textarea
        id={id}
        ref={field}
        dir="auto"
        lang={target}
        rows={4}
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      {losesFormatting ? (
        <p className="notice" role="note">
          {FORMATTING_WILL_GO}
        </p>
      ) : null}
      <div className="row">
        <button
          type="button"
          className="primary"
          aria-label="Save edit"
          disabled={!changed || busy || translating || edit.isPending}
          onClick={() => void save(base)}
        >
          Save
        </button>
        <button type="button" aria-label="Cancel edit" disabled={busy} onClick={finish}>
          Cancel
        </button>
      </div>
      {theirs !== null ? (
        <Clash
          theirs={theirs}
          busy={busy || edit.isPending}
          onKeepMine={() => {
            field.current?.focus(); // the clash and its buttons go while the save runs
            setBase(theirs);
            void save(theirs);
          }}
          onUseTheirs={finish}
        />
      ) : edit.isError && !isBeingTranslated(edit.error) ? ( // the panel says that one itself
        <ErrorMessage error={edit.error} />
      ) : null}
    </div>
  );
}

type Props = {
  runId: string;
  projectId: string;
  spanId: string;
  prefill: string;
  onNext: () => void;
  onClose: () => void;
  /** CGL-286: this passage is being translated again; the document follows it until that is done. */
  onTranslating?: (spanId: string) => void;
};

/** Spec §5.4. */
export function PassagePanel({
  runId,
  projectId,
  spanId,
  prefill,
  onNext,
  onClose,
  onTranslating,
}: Props) {
  const detail = useSpanDetail(runId, spanId);
  const accept = useAcceptSpan(runId);
  const [status, setStatus] = useState<string | null>(null);
  // "Use this version everywhere" goes with the flag it answers, and "Use this translation" once
  // the passage reads it (CGL-207), so focus moves to Next
  const nextButton = useRef<HTMLButtonElement>(null);
  const [usedEverywhere, setUsedEverywhere] = useState(0);
  useEffect(() => {
    if (usedEverywhere) nextButton.current?.focus();
  }, [usedEverywhere]);
  const [working, setWorking] = useState(false);
  const [success, setSuccess] = useState<Success>(null);
  const succeeded = (from: Action) => setSuccess((s) => ({ from, n: (s?.n ?? 0) + 1 }));
  // CGL-286: a corrected original's translation arrives while the panel is open
  const translating = detail.data?.correction?.state === "translating";
  const [wasTranslating, setWasTranslating] = useState(false);
  const [sent, setSent] = useState(false); // from this panel, whose form had the focus
  const [arrived, setArrived] = useState(0); // what was sent from here is done, or failed
  useEffect(() => {
    if (arrived && focusIsLost()) nextButton.current?.focus();
  }, [arrived]);
  if (translating !== wasTranslating) {
    setWasTranslating(translating);
    if (!translating) {
      setSent(false);
      if (sent) setArrived((n) => n + 1);
      if (detail.data?.correction == null) setStatus(TRANSLATED_AGAIN);
    }
  }
  const follow = useEffectEvent(() => {
    if (translating) onTranslating?.(spanId);
  });
  useEffect(() => follow(), [translating]);
  if (detail.isPending || detail.isError) {
    return (
      <aside className="passage-panel" aria-label="Passage">
        {detail.isError ? <ErrorMessage error={detail.error} /> : <Loading />}
      </aside>
    );
  }
  const d = detail.data;
  const open = d.flags.filter((f) => f.status === "open");

  // Spec §5.4 step 2: using a version or saving an edit also marks the passage checked.
  const changeThenCheck: Change = async (change, from) => {
    setStatus(null);
    setWorking(true);
    try {
      let changed: SpanDetail;
      try {
        changed = await change();
      } catch {
        return false; // the form shows its own error
      }
      accept.reset();
      succeeded(from);
      if (!changed.flags.some((f) => f.status === "open")) setStatus(CHANGED);
      else {
        try {
          await accept.mutateAsync(d.id);
          setStatus(CHANGED);
        } catch {
          setStatus(CHANGED_STILL_OPEN);
        }
      }
      return true;
    } finally {
      setWorking(false);
    }
  };
  const busy = working || accept.isPending;

  return (
    <aside className="passage-panel" aria-label={`Passage ${d.number}`}>
      <div className="row between">
        <h2>
          Passage {d.number}
          {open.length > 0 ? " · worth a look" : ""}
        </h2>
        <button type="button" className="quiet" aria-label="Close the passage" onClick={onClose}>
          ×
        </button>
      </div>
      {open.length > 0 ? (
        <section aria-label="Why it's flagged">
          {open.map((flag) => {
            const { text, note } = flagExplanation(flag);
            return (
              <div key={flag.id} className="why">
                <p>
                  <span aria-hidden="true">⚠ </span>
                  <strong>{flagTitle(flag.code)}</strong>
                </p>
                <p className="muted" dir="auto">
                  {text}
                </p>
                {note ? (
                  <p className="muted" dir="auto">
                    {note}
                  </p>
                ) : null}
                {flag.code === "inconsistent_repeat" && !translating ? (
                  <UseEverywhere
                    runId={runId}
                    detail={d}
                    busy={busy}
                    onUsed={(text) => {
                      setStatus(text);
                      setUsedEverywhere((n) => n + 1);
                    }}
                  />
                ) : null}
              </div>
            );
          })}
        </section>
      ) : d.kept ? null : (
        <p className="muted">Nothing to check here.</p>
      )}
      {d.kept ? (
        <p className="muted" role="note">
          {keptLabel(d.kept)}
        </p>
      ) : null}
      {d.carried_from ? <CarriedNote origin={d.carried_from} /> : null}
      {d.picture_description ? (
        <p className="muted" role="note">
          {PICTURE_DESCRIPTION_NOTE}
        </p>
      ) : null}
      {d.chart_text ? (
        <p className="muted" role="note">
          {CHART_TEXT_NOTE}
        </p>
      ) : null}
      {d.diagram_text ? (
        <p className="muted" role="note">
          {DIAGRAM_TEXT_NOTE}
        </p>
      ) : null}
      {d.comment ? (
        <p className="muted" role="note">
          {COMMENT_NOTE}
        </p>
      ) : null}
      {d.original_as_read ? <AsRead text={d.original_as_read} /> : null}
      {translating && d.correction ? (
        <TranslatingAgain runId={runId} spanId={d.id} text={d.correction.text} takeFocus={sent} />
      ) : null}
      {d.can_correct_original && !translating ? (
        <CorrectOriginal
          runId={runId}
          detail={d}
          busy={busy}
          takeFocus={arrived > 0}
          onSent={() => {
            accept.reset();
            setStatus(null);
            setSent(true);
          }}
        />
      ) : null}
      {d.approved_before && !translating ? (
        <ApprovedBefore
          runId={runId}
          detail={d}
          approved={d.approved_before}
          busy={busy}
          success={success}
          onChange={changeThenCheck}
          // the button goes once the passage reads the approved translation: focus moves on
          onUsed={() => setUsedEverywhere((n) => n + 1)}
        />
      ) : null}
      {translating ? null : (
        <Versions
          runId={runId}
          detail={d}
          busy={busy}
          success={success}
          onChange={changeThenCheck}
        />
      )}
      <div className="row">
        <EditText
          runId={runId}
          detail={d}
          busy={busy}
          translating={translating}
          success={success}
          onChange={changeThenCheck}
        />
        {open.length > 0 && !translating ? (
          <button
            type="button"
            className="primary"
            disabled={busy}
            onClick={() =>
              accept.mutate(d.id, {
                onSuccess: () => {
                  succeeded("accept");
                  setStatus(CHECKED);
                  onNext();
                },
              })
            }
          >
            It&apos;s fine
          </button>
        ) : null}
      </div>
      {accept.isError && status === null ? <ErrorMessage error={accept.error} /> : null}
      {status ? (
        <p role="status">
          {status}{" "}
          <button type="button" className="link" ref={nextButton} onClick={onNext}>
            Next to check →
          </button>
        </p>
      ) : null}
      <AlwaysTranslate runId={runId} projectId={projectId} spanId={d.id} prefill={prefill} />
      <MoreDetails runId={runId} projectId={projectId} detail={d} />
    </aside>
  );
}
