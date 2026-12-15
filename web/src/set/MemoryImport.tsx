import { useRef, useState } from "react";
import { ApiError } from "../api/client";
import { useImportMemory, useMemoryPairs } from "../api/memory";
import { useTiers } from "../api/system";
import type { MemoryImportResult, MemoryPair, ProjectInfo } from "../api/types";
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

/** CGL-92: what the set holds, in plain words. */
export function heldText(pairs: MemoryPair[]): string {
  if (pairs.length === 0) return "This set has no past translations yet.";
  const each = pairs.map((p) => `${plural(p.units, "past translation")} ${pairText(p)}`);
  return `This set has ${each.join(", ")}.`;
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

function MemoryImportForm({ project, lang, onClose }: Omit<Props, "open">) {
  const input = useRef<HTMLInputElement>(null);
  const pairs = useMemoryPairs(project.id);
  const upload = useImportMemory(project.id);
  const tiers = useTiers();
  // The picker reads its list once on mount, so start it again when the languages arrive.
  const pickerKey = tiers.data ? "ready" : "loading";
  const [source, setSource] = useState(project.source_lang ?? "");
  const [target, setTarget] = useState(lang || project.target_lang || "");
  const ready = languageOk(source, true) && languageOk(target, true);
  const result = upload.data;
  return (
    <div>
      <h2>Add past translations</h2>
      <p className="muted">
        Choose a translation memory (TMX) with translations you approved before. When a passage is
        like one of them, the translators see it as an example, and a passage that matches one
        exactly says so.
      </p>
      {pairs.data ? <p>{heldText(pairs.data)}</p> : null}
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
          if (file) upload.mutate({ file, source_lang: source, target_lang: target });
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
  );
}

/** CGL-92: add a TMX file's past approved translations to the set. */
export function MemoryImportDialog({ open, onClose, ...rest }: Props) {
  return (
    <Dialog open={open} label="Add past translations" onClose={onClose}>
      <MemoryImportForm {...rest} onClose={onClose} />
    </Dialog>
  );
}
