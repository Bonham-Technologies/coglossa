import { useIsMutating } from "@tanstack/react-query";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { ApiError } from "../api/client";
import { memoryKeys, useImportMemory, useMemoryPairs, useRemoveMemory } from "../api/memory";
import { useTiers } from "../api/system";
import type { MemoryImportResult, MemoryPair, MemoryRemoveResult, ProjectInfo } from "../api/types";
import { Dialog } from "../components/Dialog";
import { messageOf } from "../components/ErrorMessage";
import { languageOk } from "../components/LanguageInput";
import { plural } from "../lib/flags";
import { languageName } from "../lib/languages";
import { LanguagePicker } from "../translate/LanguagePicker";

export const MEMORY_FILES = [".tmx"];

function pairText(pair: { source_lang: string; target_lang: string }): string {
  return `from ${languageName(pair.source_lang)} into ${languageName(pair.target_lang)}`;
}

/** CGL-208: one pair's count, in plain words. */
function pairCount(pair: MemoryPair): string {
  return `${plural(pair.units, "past translation")} ${pairText(pair)}`;
}

/** CGL-92: what the set holds, in plain words. */
export function heldText(pairs: MemoryPair[]): string {
  if (pairs.length === 0) return "This set has no past translations yet.";
  return `This set has ${pairs.map(pairCount).join(", ")}.`;
}

/** CGL-208: what a removal did, in plain words. */
function removedText(result: MemoryRemoveResult): string {
  if (result.removed === 0) return `There were no past translations ${pairText(result)} left.`;
  return `Removed ${plural(result.removed, "past translation")} ${pairText(result)}.`;
}

/** CGL-92: what an import did, in plain words. */
export function memorySummary(result: MemoryImportResult): string {
  const sentences = [
    result.added > 0
      ? `Added ${plural(result.added, "past translation")} ${pairText(result)}.`
      : "Nothing new to add.",
  ];
  if (result.already_there > 0) {
    sentences.push(`${plural(result.already_there, "translation")} the set already had.`);
  }
  if (result.other_languages > 0) {
    sentences.push(`${plural(result.other_languages, "translation")} in other languages skipped.`);
  }
  if (result.left_out > 0) {
    sentences.push(
      `${plural(result.left_out, "translation")} left out: one side was empty or very long.`,
    );
  }
  return sentences.join(" ");
}

function problemText(error: unknown): string {
  if (error instanceof ApiError && (error.status === 413 || error.status === 422)) {
    return `This file can't be used: ${error.message}`;
  }
  return messageOf(error);
}

type Props = { project: ProjectInfo; lang: string; open: boolean; onClose: () => void };

/** CGL-208: asks before a pair's past translations are removed. Focus starts on Cancel and goes
 * back where `focusBack` says when it closes (not to its Remove button once that is gone). Cancel
 * and Remove do nothing while the removal is under way. */
function RemoveQuestion({
  pair,
  focusBack,
  pending,
  onCancel,
  onRemove,
}: {
  pair: MemoryPair;
  focusBack: () => void;
  pending: boolean;
  onCancel: () => void;
  onRemove: () => void;
}) {
  const cancel = useRef<HTMLButtonElement>(null);
  const questionId = useId();
  useEffect(() => {
    cancel.current?.focus();
    return focusBack;
  }, [focusBack]);
  return (
    <div
      role="alertdialog"
      aria-label="Remove past translations"
      aria-describedby={questionId}
      className="notice"
    >
      <p id={questionId}>
        Remove {pairCount(pair)}? Later translations in this set won&apos;t use them. This
        can&apos;t be undone.
      </p>
      {pending ? <p role="status">Removing…</p> : null}
      <div className="row end">
        <button ref={cancel} type="button" onClick={onCancel}>
          Cancel
        </button>
        <button type="button" className="danger" aria-disabled={pending} onClick={onRemove}>
          Remove
        </button>
      </div>
    </div>
  );
}

type FormProps = Omit<Props, "open"> & {
  asking: MemoryPair | null; // the pair whose removal is being asked about
  onAsk: (pair: MemoryPair | null) => void;
};

function MemoryImportForm({ project, lang, onClose, asking, onAsk }: FormProps) {
  const input = useRef<HTMLInputElement>(null);
  const pairs = useMemoryPairs(project.id);
  const upload = useImportMemory(project.id);
  const remove = useRemoveMemory(project.id);
  const opener = useRef<HTMLElement | null>(null);
  const removedLine = useRef<HTMLParagraphElement>(null);
  const focusRemoved = useRef(false);
  useEffect(() => {
    // After a removal its Remove button is gone with its row: focus goes to what it did, once
    // the question has closed and the form is reachable again.
    if (focusRemoved.current && asking === null && remove.data) {
      focusRemoved.current = false;
      removedLine.current?.focus();
    }
  });
  // the Remove button that asked, until the removal goes through and takes its row away
  const focusBack = useCallback(() => {
    if (opener.current?.isConnected) opener.current.focus();
  }, []);
  const ask = (pair: MemoryPair, button: HTMLElement) => {
    opener.current = button;
    remove.reset();
    onAsk(pair);
  };
  const confirm = () => {
    if (asking === null || remove.isPending) return;
    remove.mutate(asking, {
      onSuccess: () => {
        upload.reset();
        opener.current = null;
        focusRemoved.current = true;
        onAsk(null);
      },
      // close the question first, so the alert below is not behind it
      onError: () => onAsk(null),
    });
  };
  const tiers = useTiers();
  // The picker reads its list once on mount, so start it again when the languages arrive.
  const pickerKey = tiers.data ? "ready" : "loading";
  const [source, setSource] = useState(project.source_lang ?? "");
  const [target, setTarget] = useState(lang || project.target_lang || "");
  const ready = languageOk(source, true) && languageOk(target, true);
  const result = upload.data;
  return (
    <div>
      {/* The form waits, unreachable, while the question is open. */}
      <div inert={asking !== null}>
        <h2>Add past translations</h2>
        <p className="muted">
          Choose a translation memory (TMX) with translations you approved before. When a passage is
          like one of them, the translators see it as an example, and a passage that matches one
          exactly says so.
        </p>
        {pairs.data?.length === 0 ? <p>{heldText(pairs.data)}</p> : null}
        {pairs.data?.length ? (
          <ul className="memory-pairs">
            {pairs.data.map((pair) => (
              <li key={`${pair.source_lang} ${pair.target_lang}`} className="row between">
                <span>{pairCount(pair)}</span>
                <button
                  type="button"
                  aria-label={`Remove past translations ${pairText(pair)}`}
                  onClick={(e) => ask(pair, e.currentTarget)}
                >
                  Remove
                </button>
              </li>
            ))}
          </ul>
        ) : null}
        <LanguagePicker
          key={`source-${pickerKey}`}
          label="Language of the originals"
          value={source}
          tiers={tiers.data}
          onChange={(code) => {
            upload.reset();
            setSource(code);
          }}
        />
        <LanguagePicker
          key={`target-${pickerKey}`}
          label="Language they were translated into"
          value={target}
          tiers={tiers.data}
          onChange={(code) => {
            upload.reset();
            setTarget(code);
          }}
        />
        <input
          ref={input}
          type="file"
          accept={MEMORY_FILES.join(",")}
          aria-label="Choose a TMX file"
          className="visually-hidden"
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = "";
            if (file) {
              remove.reset();
              upload.mutate({ file, source_lang: source, target_lang: target });
            }
          }}
        />
        {upload.isPending ? <p role="status">Reading the file…</p> : null}
        {upload.isError ? (
          <p role="alert" className="error">
            {problemText(upload.error)}
          </p>
        ) : null}
        {result ? (
          <p role="status" className="notice">
            {memorySummary(result)}
          </p>
        ) : null}
        {remove.isError ? (
          <p role="alert" className="error">
            {messageOf(remove.error)}
          </p>
        ) : null}
        {remove.data ? (
          <p ref={removedLine} tabIndex={-1} role="status" className="notice">
            {removedText(remove.data)}
          </p>
        ) : null}
        <div className="row end">
          <button type="button" onClick={onClose}>
            Close
          </button>
          <button
            type="button"
            className="primary"
            disabled={!ready || upload.isPending}
            onClick={() => input.current?.click()}
          >
            {result || upload.isError ? "Choose another file…" : "Choose file…"}
          </button>
        </div>
      </div>
      {asking ? (
        <RemoveQuestion
          pair={asking}
          focusBack={focusBack}
          pending={remove.isPending}
          onCancel={() => {
            if (!remove.isPending) onAsk(null);
          }}
          onRemove={confirm}
        />
      ) : null}
    </div>
  );
}

/** CGL-92: add a TMX file's past approved translations to the set; CGL-208: remove a pair's. */
export function MemoryImportDialog({ open, onClose, ...rest }: Props) {
  const [asking, setAsking] = useState<MemoryPair | null>(null);
  const removing = useIsMutating({ mutationKey: memoryKeys.remove(rest.project.id) }) > 0;
  // A question never outlives the dialog, so it never reopens mid-question.
  if (!open && asking !== null) setAsking(null);
  const requestClose = () => {
    // Esc with the question open answers Cancel, and waits while the removal is under way.
    if (asking !== null) {
      if (!removing) setAsking(null);
      return;
    }
    onClose();
  };
  return (
    <Dialog open={open} label="Add past translations" onClose={requestClose}>
      <MemoryImportForm {...rest} asking={asking} onAsk={setAsking} onClose={onClose} />
    </Dialog>
  );
}
