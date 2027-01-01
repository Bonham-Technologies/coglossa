import { useId, useState } from "react";
import { Link, useNavigate } from "react-router";
import { exportUrl, reportUrl } from "../api/client";
import { useProjectGuide } from "../api/guide";
import { useRun } from "../api/runs";
import { useSetBusy, useSetDocuments, useTranslateAgain } from "../api/sets";
import { useMe } from "../api/system";
import type { Me, ProjectInfo, RunDetail } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import { Menu } from "../components/Menu";
import { RenameDialog } from "../components/SetDialogs";
import { whenText } from "../lib/dates";
import { languageName } from "../lib/languages";
import { teamKey } from "../lib/teams";
import { runsIn } from "./languages";
import { MemoryImportDialog } from "./MemoryImport";
import { NewVersionDialog } from "./NewVersionDialog";
import { RemoveVersionDialog } from "./RemoveVersionDialog";
import type { Picked } from "./SetPage";
import { XliffImportDialog } from "./XliffImport";

type OwnFormat = {
  kind:
    | "docx-file"
    | "html-file"
    | "md-file"
    | "epub"
    | "pptx"
    | "xlsx"
    | "odt"
    | "ods"
    | "odp"
    | "srt"
    | "vtt"
    | "json-file"
    | "resx"
    | "xliff-file";
  label: string;
};

/** CGL-198: a recording, translated as subtitles, downloads as either kind of subtitle file. */
const RECORDING = /\.(wav|mp3|m4a)$/;

/** CGL-110, CGL-131, CGL-146, CGL-163, CGL-195, CGL-198, CGL-240, CGL-270, CGL-280, CGL-281: a
 * Word, PowerPoint, Excel, OpenDocument, web page, Markdown, EPUB, subtitle, app text or
 * translation tool (XLIFF) file also downloads in its own format, translated in place; a recording, as subtitles. */
function ownFormats(filename: string): OwnFormat[] {
  if (RECORDING.test(filename.toLowerCase())) {
    return [
      { kind: "srt", label: "Subtitle file (SRT)" },
      { kind: "vtt", label: "Subtitle file (WebVTT)" },
    ];
  }
  const own = ownFormat(filename);
  return own ? [own] : [];
}

function ownFormat(filename: string): OwnFormat | null {
  const name = filename.toLowerCase();
  if (name.endsWith(".docx")) return { kind: "docx-file", label: "Same file (Word)" };
  if (/\.(html?|xhtml)$/.test(name)) return { kind: "html-file", label: "Same file (web page)" };
  if (/\.(md|markdown)$/.test(name)) return { kind: "md-file", label: "Same file (Markdown)" };
  if (name.endsWith(".epub")) return { kind: "epub", label: "EPUB book" };
  if (name.endsWith(".pptx")) return { kind: "pptx", label: "PowerPoint file" };
  if (name.endsWith(".xlsx")) return { kind: "xlsx", label: "Excel file" };
  if (name.endsWith(".odt")) return { kind: "odt", label: "OpenDocument text" };
  if (name.endsWith(".ods")) return { kind: "ods", label: "OpenDocument spreadsheet" };
  if (name.endsWith(".odp")) return { kind: "odp", label: "OpenDocument presentation" };
  if (name.endsWith(".srt")) return { kind: "srt", label: "Subtitle file" };
  if (name.endsWith(".vtt")) return { kind: "vtt", label: "Subtitle file" };
  if (name.endsWith(".json")) return { kind: "json-file", label: "App text file (JSON)" };
  if (name.endsWith(".resx")) return { kind: "resx", label: "App text file (RESX)" };
  if (name.endsWith(".xlf") || name.endsWith(".xliff"))
    return { kind: "xliff-file", label: "Translation tool file, filled in (XLIFF)" };
  return null;
}

/** CGL-285: why a check of two files has no translation memory to give, or null when it has. */
function noSurePairs(pairing: RunDetail["pairing"]): string | null {
  if (!pairing) return null;
  if (pairing.paired_by === "position") {
    return "Not available: the passages were matched by their place in the two files, not by what they say";
  }
  return pairing.below_floor === pairing.pairs
    ? "Not available: no translation surely matches its original"
    : null;
}

/** Spec §5.1: shown once the file has a finished translation. */
export function DownloadMenu({ runId }: { runId: string }) {
  const run = useRun(runId);
  const formatsId = useId();
  const uncheckedId = useId();
  const unsureId = useId();
  const [importing, setImporting] = useState(false);
  if (!run.data?.report_available || run.data.run.state === "sweeping") return null;
  // CGL-145: a file of pairs checked here (say pairs.xlsx) is not translated in place, so it
  // has no own-format download
  const owns = run.data.run.translated_elsewhere ? [] : ownFormats(run.data.run.filename);
  // CGL-121: with nothing checked the memory would have no passages. A run detail without the
  // count (an older server) offers it as before.
  const unchecked = run.data.stats.approved_spans === 0;
  const unsure = noSurePairs(run.data.pairing);
  return (
    <>
      <Menu
        label="Download"
        button={
          <>
            Download <span aria-hidden="true">▾</span>
          </>
        }
        className="download"
      >
        {(close) => (
          <>
            {owns.map((own) => (
              <a
                key={own.kind}
                role="menuitem"
                href={exportUrl(runId, own.kind)}
                download
                onClick={close}
              >
                {own.label}
              </a>
            ))}
            <a role="menuitem" href={exportUrl(runId, "docx")} download onClick={close}>
              Word document
            </a>
            <a role="menuitem" href={exportUrl(runId, "bilingual-docx")} download onClick={close}>
              Side-by-side Word file with reviewer notes
            </a>
            <a role="menuitem" href={exportUrl(runId, "html")} download onClick={close}>
              Web page
            </a>
            <div role="group" aria-labelledby={formatsId} className="menu-group">
              <p id={formatsId} role="none" className="menu-heading">
                Other formats
              </p>
              <a role="menuitem" href={exportUrl(runId, "json")} download onClick={close}>
                Data file (JSON)
              </a>
              {unsure !== null ? (
                <>
                  <button
                    role="menuitem"
                    type="button"
                    aria-disabled="true"
                    aria-describedby={unsureId}
                  >
                    Translation memory (TMX)
                  </button>
                  <p id={unsureId} role="none" className="menu-note">
                    {unsure}
                  </p>
                </>
              ) : (
                <a role="menuitem" href={exportUrl(runId, "tmx")} download onClick={close}>
                  Translation memory (TMX)
                </a>
              )}
              {unsure !== null ? null : unchecked ? (
                <>
                  {/* A button, dimmed like the other unavailable items; aria-disabled, not
                      disabled, so it stays focusable and its reason is read */}
                  <button
                    role="menuitem"
                    type="button"
                    aria-disabled="true"
                    aria-describedby={uncheckedId}
                  >
                    Translation memory, only passages a person checked (TMX)
                  </button>
                  <p id={uncheckedId} role="none" className="menu-note">
                    No passages checked yet
                  </p>
                </>
              ) : (
                <a
                  role="menuitem"
                  href={exportUrl(runId, "tmx", { reviewedOnly: true })}
                  download
                  onClick={close}
                >
                  Translation memory, only passages a person checked (TMX)
                </a>
              )}
              <a role="menuitem" href={exportUrl(runId, "xliff")} download onClick={close}>
                File for a translation tool (XLIFF)
              </a>
              <button
                role="menuitem"
                type="button"
                onClick={() => {
                  close();
                  setImporting(true);
                }}
              >
                Bring back edits from a translation tool…
              </button>
              <a role="menuitem" href={reportUrl(runId)} download onClick={close}>
                Quality report
              </a>
            </div>
          </>
        )}
      </Menu>
      <XliffImportDialog runId={runId} open={importing} onClose={() => setImporting(false)} />
    </>
  );
}

function MoreMenu({
  project,
  picked,
  lang,
  admin,
  onAddFiles,
  onAddLanguage,
  onMoveTeam,
}: {
  project: ProjectInfo;
  picked: Picked | null;
  lang: string;
  admin: boolean;
  onAddFiles: () => void;
  onAddLanguage: () => void;
  onMoveTeam: () => void;
}) {
  const again = useTranslateAgain(project.id);
  const { busy, reason } = useSetBusy(project.id);
  const navigate = useNavigate();
  const earlierId = useId();
  const [remembering, setRemembering] = useState(false);
  // CGL-244: a file that brings its own translations has no versions, and any other one new
  // version at most, added once its translation is there to compare with
  const [versioning, setVersioning] = useState(false);
  const versionId = useId();
  const replaced = useSetDocuments(project.id).data?.some((d) => d.replaces === picked?.doc.id);
  const versionable =
    picked !== null &&
    picked.doc.runs.length > 0 &&
    !picked.doc.runs.some((r) => r.translated_elsewhere) &&
    !/\.(xlf|xliff)$/i.test(picked.doc.filename);
  // CGL-293: a file's first version goes with its set only
  const [removing, setRemoving] = useState(false);
  const removable = picked !== null && Boolean(picked.doc.replaces);
  const earlier = picked ? runsIn(picked.doc, lang).slice(1) : [];
  return (
    <>
      <Menu label="More actions" button="⋯">
        {(close) => (
          <>
            {picked ? (
              <button
                role="menuitem"
                type="button"
                disabled={again.isPending}
                aria-disabled={busy || undefined}
                aria-describedby={busy ? "again-reason" : undefined}
                onClick={() => {
                  if (busy) return; // stays focusable so its reason is read
                  close();
                  again.mutate(
                    { documentId: picked.doc.id, targetLang: lang },
                    {
                      onSuccess: (run) => navigate(`/t/${project.id}/${run.id}`),
                    },
                  );
                }}
              >
                {/* CGL-145: a translation made elsewhere is checked, not translated, again */}
                {runsIn(picked.doc, lang)[0]?.translated_elsewhere
                  ? "Check again"
                  : "Translate again"}
              </button>
            ) : null}
            {picked && busy ? (
              <p id="again-reason" role="none" className="menu-note">
                {reason}
              </p>
            ) : null}
            {versionable ? (
              <button
                role="menuitem"
                type="button"
                aria-disabled={replaced || busy || undefined}
                aria-describedby={replaced ? versionId : busy ? "again-reason" : undefined}
                onClick={() => {
                  if (replaced || busy) return; // stays focusable so its reason is read
                  close();
                  setVersioning(true);
                }}
              >
                Add a new version…
              </button>
            ) : null}
            {picked && removable ? (
              <button
                role="menuitem"
                type="button"
                aria-disabled={replaced || undefined}
                aria-describedby={replaced ? versionId : undefined}
                onClick={() => {
                  if (replaced) return; // stays focusable so its reason is read
                  close();
                  setRemoving(true);
                }}
              >
                Remove this version…
              </button>
            ) : null}
            {versionable && replaced ? (
              <p id={versionId} role="none" className="menu-note">
                This file already has a newer version
              </p>
            ) : null}
            <button
              role="menuitem"
              type="button"
              onClick={() => {
                close();
                onAddFiles();
              }}
            >
              + Add files
            </button>
            {/* a picked file means the set has files; the set's own count lags a new upload */}
            {picked ? (
              <button
                role="menuitem"
                type="button"
                onClick={() => {
                  close();
                  onAddLanguage();
                }}
              >
                Translate into another language…
              </button>
            ) : null}
            <button
              role="menuitem"
              type="button"
              onClick={() => {
                close();
                setRemembering(true);
              }}
            >
              Add past translations…
            </button>
            {admin ? (
              <button
                role="menuitem"
                type="button"
                onClick={() => {
                  close();
                  onMoveTeam();
                }}
              >
                Move to team…
              </button>
            ) : null}
            {earlier.length > 0 ? (
              <div role="group" aria-labelledby={earlierId} className="menu-group">
                <p id={earlierId} role="none" className="menu-heading">
                  Earlier versions
                </p>
                {earlier.map((run) => (
                  <Link
                    key={run.id}
                    role="menuitem"
                    to={`/t/${project.id}/${run.id}`}
                    onClick={close}
                  >
                    Started {whenText(run.created_at)}
                  </Link>
                ))}
              </div>
            ) : null}
          </>
        )}
      </Menu>
      {again.isError ? <ErrorMessage error={again.error} /> : null}
      <MemoryImportDialog
        project={project}
        lang={lang}
        open={remembering}
        onClose={() => setRemembering(false)}
      />
      {picked ? (
        <NewVersionDialog
          projectId={project.id}
          doc={picked.doc}
          lang={lang}
          open={versioning}
          onClose={() => setVersioning(false)}
        />
      ) : null}
      {picked && removable ? (
        <RemoveVersionDialog
          projectId={project.id}
          doc={picked.doc}
          lang={lang}
          open={removing}
          onClose={() => setRemoving(false)}
        />
      ) : null}
    </>
  );
}

type Props = {
  project: ProjectInfo;
  picked: Picked | null;
  lang: string; // CGL-24: the language shown
  onOpenGuide: () => void;
  onAddFiles: () => void;
  onAddLanguage: () => void;
  onMoveTeam: () => void;
};

/** CGL-26: whose set this is, for people who see more than one team's sets. */
export function teamLabel(project: ProjectInfo, me: Me): string | null {
  if (me.user === null) return null; // no sign-in: there are no teams, everyone sees everything
  if (!me.admin && me.teams.length < 2) return null;
  if (project.team) return project.team;
  if (project.created_by === null) return "No team";
  const own = teamKey(project.created_by) === teamKey(me.user); // as the server compares them
  return own ? "Only you" : `Personal to ${project.created_by}`;
}

export function SetHeader({
  project,
  picked,
  lang,
  onOpenGuide,
  onAddFiles,
  onAddLanguage,
  onMoveTeam,
}: Props) {
  const [renaming, setRenaming] = useState(false);
  const me = useMe();
  const label = me.data ? teamLabel(project, me.data) : null;
  const run = picked?.run ?? null;
  const source = run?.source_lang ?? project.source_lang;
  const target = run?.target_lang ?? (lang || project.target_lang);
  const guide = useProjectGuide(project.id, lang);
  const count = guide.data
    ? guide.data.guide.entities.length + guide.data.guide.glossary.length
    : 0;
  return (
    <header className="set-header">
      <div>
        <h1 aria-label={project.name}>
          <button
            type="button"
            className="title-button"
            aria-label={`Rename ${project.name}`}
            onClick={() => setRenaming(true)}
          >
            <span dir="auto">{project.name}</span>
          </button>
        </h1>
        <p className="muted">
          {label ? `${label} · ` : null}
          {source ? languageName(source) : "Detected language"} →{" "}
          {target ? languageName(target) : "—"}
          {run?.finished_at ? ` · finished ${whenText(run.finished_at)}` : ""}
        </p>
      </div>
      <div className="row">
        <button type="button" onClick={onOpenGuide}>
          Translation guide ({count})
        </button>
        {run ? <DownloadMenu runId={run.id} /> : null}
        <MoreMenu
          project={project}
          picked={picked}
          lang={lang}
          admin={me.data?.admin === true}
          onAddFiles={onAddFiles}
          onAddLanguage={onAddLanguage}
          onMoveTeam={onMoveTeam}
        />
      </div>
      <RenameDialog project={project} open={renaming} onClose={() => setRenaming(false)} />
    </header>
  );
}
