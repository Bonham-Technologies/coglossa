import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";
import { useNavigate } from "react-router";
import { projectKeys } from "../api/projects";
import { createSet } from "../api/sets";
import { useMe, useTiers } from "../api/system";
import type { CreateProject, Me, PipelineProfile } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import { languageOk } from "../components/LanguageInput";
import { InstructionsField, InstructionsProblem, instructionsFit } from "../guide/Instructions";
import { sameLanguage } from "../set/languages";
import { useTabs } from "../components/useTabs";
import { languageName, lessPractised, rememberLanguage } from "../lib/languages";
import { pastedFile, setNameFor } from "../lib/names";
import { rememberedTeam, rememberTeam } from "../lib/teams";
import { enqueueUploads } from "../upload/queue";
import {
  ACCEPTED,
  CHECK_ACCEPTED,
  CHECK_KINDS,
  DropArea,
  FILE_KINDS,
  fileProblem,
  MB,
  sizeText,
  TWO_FILES_ACCEPTED,
  TWO_FILES_KINDS,
} from "./DropArea";
import { LanguagePicker } from "./LanguagePicker";

/** Spec §3.3: the length setting in plain words. */
export const LENGTHS: { value: PipelineProfile | ""; label: string }[] = [
  { value: "", label: "Automatic (recommended)" },
  { value: "short", label: "Short" },
  { value: "standard", label: "Standard" },
  { value: "long-form", label: "Long document" },
];

/** api.max_upload_mb, when the server's settings could be read. */
export function uploadLimit(me: Me | undefined): number | null {
  return me?.max_upload_mb ?? null;
}

/** CGL-160: whether the server reads pictures of text; an older server never does. */
export function readsPictures(me: Me | undefined): boolean {
  return me?.reads_pictures ?? false;
}

/** CGL-198: whether the server turns recordings of speech into text; an older server never does. */
export function readsAudio(me: Me | undefined): boolean {
  return me?.reads_audio ?? false;
}

type Mode = "files" | "paste" | "check";
const MODES: Mode[] = ["files", "paste", "check"];
const MODE_LABELS: Record<Mode, string> = {
  files: "Files",
  paste: "Paste text",
  check: "Check a translation",
};

/** CGL-145: what "Check a translation" does, in plain words. */
export const CHECK_INTRO =
  "Already have a translation? Coglossa checks it as it checks its own and shows what to look at. It doesn't change it.";

/** CGL-285: what is checked: files that hold each original beside its translation, or the two
 * as separate files. */
type CheckKind = "pairs" | "two";
const CHECK_KIND_LABELS: Record<CheckKind, string> = {
  pairs: "One file of pairs",
  two: "The original and its translation",
};
export const TWO_FILES_INTRO =
  "Add the original and its translation as two files. Coglossa finds which passages belong together, checks each pair and lists any passage it can't find in the other file.";

/** Spec §4.1: drop files or paste text, pick the languages, Translate; or (CGL-145) drop a
 * translation made elsewhere and Check it. */
export function NewTranslationPage() {
  const tiers = useTiers();
  const me = useMe();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const { selected: mode, tabProps, panelProps } = useTabs(MODES);
  const [files, setFiles] = useState<File[]>([]);
  const [checkFiles, setCheckFiles] = useState<File[]>([]);
  const [checkKind, setCheckKind] = useState<CheckKind>("pairs");
  const [original, setOriginal] = useState<File[]>([]);
  const [translation, setTranslation] = useState<File[]>([]);
  const [text, setText] = useState("");
  const [source, setSource] = useState("");
  const [target, setTarget] = useState("");
  const [length, setLength] = useState<PipelineProfile | "">("");
  const [instructions, setInstructions] = useState("");
  const headingId = useId();
  const pasteId = useId();
  const pasteNoteId = useId();
  const lengthId = useId();
  const checkKindName = useId();
  const teamId = useId();
  // CGL-26: a person in two or more teams chooses; one team is used without asking; none: personal
  const teams = me.data?.teams ?? [];
  const [team, setTeam] = useState<string | null>(null); // null: not chosen on this visit
  const chosenTeam = team ?? rememberedTeam(teams);
  const sendTeam = teams.length === 1 ? teams[0]! : teams.length > 1 ? chosenTeam || null : null;
  const create = useMutation({ mutationFn: (body: CreateProject) => createSet(body) });

  const maxMb = uploadLimit(me.data);
  const checking = mode === "check";
  const two = checking && checkKind === "two";
  const chosen = two
    ? [...original, ...translation]
    : mode === "files"
      ? files
      : checking
        ? checkFiles
        : text.trim()
          ? [pastedFile(text)]
          : [];
  // Pasted text is sent as a file, so the upload limit is its limit.
  const pasted = mode === "paste" ? chosen[0] : undefined;
  const tooLong = pasted !== undefined && maxMb !== null && pasted.size > maxMb * MB;
  // CGL-96: translating a language into itself would only paraphrase it. Regional variants
  // (en-US to en-GB) are different codes, so they stay allowed; "Detect automatically" is empty.
  const sameLang = source !== "" && target !== "" && sameLanguage(source, target);
  const pictures = readsPictures(me.data);
  const audio = readsAudio(me.data);
  const usable = chosen.filter((file) =>
    two
      ? fileProblem(file, maxMb, TWO_FILES_ACCEPTED, TWO_FILES_KINDS, pictures) === null
      : checking
        ? fileProblem(file, maxMb, CHECK_ACCEPTED, CHECK_KINDS) === null
        : fileProblem(file, maxMb, ACCEPTED, FILE_KINDS, pictures, audio) === null,
  );
  // CGL-285: the two files are sent together, so the limit is for both.
  const bothSize = original.concat(translation).reduce((sum, file) => sum + file.size, 0);
  const bothTooLarge =
    two && usable.length === 2 && maxMb !== null && bothSize > maxMb * MB
      ? `Together the two files are ${sizeText(bothSize)}, and the limit is ${maxMb} MB.`
      : null;
  // CGL-31: the team to send comes from /api/me, so wait for it.
  const ready =
    me.isSuccess &&
    (two ? usable.length === 2 && bothTooLarge === null : usable.length > 0) &&
    languageOk(target, true) &&
    // a translation's original language is never detected: the file's columns name no language
    languageOk(source, checking) &&
    !sameLang &&
    (checking || instructionsFit(instructions)) &&
    !create.isPending;
  const sourceOrNull = source || null;
  const options = {
    target_lang: target,
    source_lang: sourceOrNull,
    pipeline_profile: length || null,
  };

  function translate() {
    const uploads = two ? original : usable;
    create.mutate(
      { name: setNameFor(uploads), ...options, ...(sendTeam !== null ? { team: sendTeam } : {}) },
      {
        onSuccess: (set) => {
          rememberLanguage(target);
          if (teams.length > 1) rememberTeam(chosenTeam);
          void queryClient.invalidateQueries({ queryKey: projectKeys.all, exact: true });
          enqueueUploads(
            set.id,
            uploads,
            checking
              ? {
                  ...options,
                  pipeline_profile: null,
                  check: true,
                  ...(two ? { translation: translation[0] } : {}),
                }
              : {
                  ...options,
                  ...(instructions.trim() ? { instructions: instructions.trim() } : {}),
                },
            queryClient,
          );
          navigate(`/t/${set.id}`);
        },
      },
    );
  }

  return (
    <section className="new-translation" aria-labelledby={headingId}>
      <h1 id={headingId}>New translation</h1>
      <div role="tablist" aria-label="What to translate" className="tabs">
        {MODES.map((m) => (
          <button key={m} {...tabProps(m)}>
            {MODE_LABELS[m]}
          </button>
        ))}
      </div>
      <div {...panelProps("files")}>
        <DropArea
          files={files}
          onFiles={setFiles}
          maxMb={maxMb}
          active={mode === "files"}
          pictures={pictures}
          audio={audio}
        />
      </div>
      <div {...panelProps("check")}>
        <p className="muted">{CHECK_INTRO}</p>
        <fieldset className="check-kind">
          <legend>What do you have?</legend>
          {(["pairs", "two"] as const).map((kind) => (
            <label key={kind}>
              <input
                type="radio"
                name={checkKindName}
                checked={checkKind === kind}
                onChange={() => setCheckKind(kind)}
              />{" "}
              {CHECK_KIND_LABELS[kind]}
            </label>
          ))}
        </fieldset>
        {checkKind === "pairs" ? (
          <DropArea
            files={checkFiles}
            onFiles={setCheckFiles}
            maxMb={maxMb}
            active={checking}
            types={CHECK_ACCEPTED}
            kinds={CHECK_KINDS}
            chooseLabel="Choose translations to check"
          />
        ) : (
          <>
            <p className="muted">{TWO_FILES_INTRO}</p>
            <div className="two-files">
              <DropArea
                files={original}
                onFiles={setOriginal}
                maxMb={maxMb}
                types={TWO_FILES_ACCEPTED}
                kinds={TWO_FILES_KINDS}
                pictures={pictures}
                chooseLabel="Choose the original"
                single={{
                  prompt: "Drop the original here, or click to choose",
                  listLabel: "The original",
                }}
              />
              <DropArea
                files={translation}
                onFiles={setTranslation}
                maxMb={maxMb}
                types={TWO_FILES_ACCEPTED}
                kinds={TWO_FILES_KINDS}
                pictures={pictures}
                chooseLabel="Choose the translation"
                single={{
                  prompt: "Drop its translation here, or click to choose",
                  listLabel: "The translation",
                }}
              />
            </div>
          </>
        )}
        {/* Always mounted, so the message is announced when it appears. */}
        <p role="status" className="error">
          {bothTooLarge}
        </p>
      </div>
      <div {...panelProps("paste")}>
        <div className="field">
          <label htmlFor={pasteId}>Text to translate</label>
          <textarea
            id={pasteId}
            aria-describedby={tooLong ? pasteNoteId : undefined}
            dir="auto"
            rows={12}
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
          {/* Always mounted, so the message is announced when it appears. */}
          <p id={pasteNoteId} role="status" className="error">
            {tooLong
              ? `This text is too long (the limit is ${maxMb} MB). Split it into shorter parts and translate each one.`
              : null}
          </p>
        </div>
      </div>
      <div className="row languages">
        <LanguagePicker
          label="From"
          value={source}
          onChange={setSource}
          tiers={tiers.data}
          allowDetect={!checking}
        />
        <span aria-hidden="true">→</span>
        <LanguagePicker label="To" value={target} onChange={setTarget} tiers={tiers.data} />
      </div>
      {/* Outside the tab panels, so it is seen and announced in both. Always mounted, so the
          message is announced when it appears. */}
      <p role="status" className="error">
        {sameLang
          ? "From and To are the same language. Choose a different language to translate into."
          : null}
      </p>
      {teams.length > 1 ? (
        <div className="field">
          <label htmlFor={teamId}>Team</label>
          <select id={teamId} value={chosenTeam} onChange={(e) => setTeam(e.target.value)}>
            {teams.map((t) => (
              <option key={t} value={t}>
                {t}
              </option>
            ))}
            <option value="">Only me</option>
          </select>
        </div>
      ) : null}
      {lessPractised(tiers.data, target, sourceOrNull) ? (
        <p className="notice">
          Coglossa has less practice with {languageName(target)}, so check carefully.
        </p>
      ) : null}
      {checking ? null : (
        <details className="more-options">
          <summary>More options</summary>
          <div className="field">
            <label htmlFor={lengthId}>Length</label>
            <select
              id={lengthId}
              value={length}
              onChange={(e) => setLength(e.target.value as PipelineProfile | "")}
            >
              {LENGTHS.map((l) => (
                <option key={l.value} value={l.value}>
                  {l.label}
                </option>
              ))}
            </select>
          </div>
          <InstructionsField
            value={instructions}
            onChange={setInstructions}
            language={target ? languageName(target) : ""}
          />
        </details>
      )}
      <InstructionsProblem text={checking ? "" : instructions} />
      {!two && usable.length > 0 && usable.length < chosen.length ? (
        <p className="muted">Files marked in red will be left out.</p>
      ) : null}
      <button type="button" className="primary translate" disabled={!ready} onClick={translate}>
        {create.isPending ? "Starting…" : checking ? "Check" : "Translate"}
      </button>
      {me.isError ? <ErrorMessage error={me.error} /> : null}
      {create.isError ? <ErrorMessage error={create.error} /> : null}
    </section>
  );
}
