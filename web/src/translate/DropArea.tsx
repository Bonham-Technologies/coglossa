import { useId, useState } from "react";

export const ACCEPTED = [
  ".txt",
  ".md",
  ".markdown",
  ".docx",
  ".html",
  ".htm",
  ".xhtml",
  ".epub",
  ".pdf",
  ".pptx",
  ".xlsx",
  ".odt",
  ".ods",
  ".odp",
  ".srt",
  ".vtt",
  ".json",
  ".resx",
  ".xlf",
  ".xliff",
];

/** CGL-160: pictures of text, taken only when the server has a model that reads them. */
export const PICTURES = [".png", ".jpg", ".jpeg", ".tif", ".tiff"];

/** CGL-198: recordings of speech, taken only when the server has a speech model. */
export const AUDIO = [".wav", ".mp3", ".m4a"];

/** CGL-198: videos are never taken; their sound, saved as a recording, can be. */
export const VIDEO = [
  ".mp4",
  ".m4v",
  ".mov",
  ".mkv",
  ".webm",
  ".avi",
  ".wmv",
  ".flv",
  ".mpg",
  ".mpeg",
  ".3gp",
];

/** The kinds of file Coglossa reads, in words. */
export const FILE_KINDS =
  "Word, PowerPoint, Excel, OpenDocument (ODT, ODS, ODP), PDF, text, Markdown, HTML, EPUB, subtitles (SRT, VTT), app text files (JSON, RESX) or translation tool files (XLIFF)";

/** The same, with pictures of text and recordings when the server reads them. */
export function fileKinds(pictures: boolean, audio = false): string {
  const extra = [
    ...(pictures ? ["pictures of text (PNG, JPEG, TIFF)"] : []),
    ...(audio ? ["recordings of speech (WAV, MP3, M4A)"] : []),
  ];
  if (extra.length === 0) return FILE_KINDS;
  const last = extra.pop();
  const listed = [FILE_KINDS.replace(/ or translation tool/, ", translation tool"), ...extra];
  return `${listed.join(", ")} or ${last}`;
}

/** CGL-145: a translation made elsewhere, to check: a translation memory or a sheet of pairs. */
export const CHECK_ACCEPTED = [".tmx", ".csv", ".xlsx"];
export const CHECK_KINDS =
  "TMX, or CSV or Excel with the original and its translation side by side";

export const MB = 1024 * 1024;

export function sizeText(bytes: number): string {
  if (bytes < MB) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / MB).toFixed(1).replace(/\.0$/, "")} MB`;
}

function extension(name: string): string {
  const dot = name.lastIndexOf(".");
  return dot >= 0 ? name.slice(dot).toLowerCase() : "";
}

/**
 * Spec §4.1: what is wrong with a file, before it is uploaded; null when nothing is.
 * `types` and `kinds`: the files taken and their name in words (CGL-145: a translation to
 * check). `pictures`: pictures of text are taken too, since the server reads them (CGL-160).
 * `audio`: recordings are taken too, since the server has a speech model (CGL-198).
 */
export function fileProblem(
  file: File,
  maxMb: number | null,
  types: readonly string[] = ACCEPTED,
  kinds: string = FILE_KINDS,
  pictures = false,
  audio = false,
): string | null {
  const ext = extension(file.name);
  const extra = (pictures && PICTURES.includes(ext)) || (audio && AUDIO.includes(ext));
  if (!types.includes(ext) && !extra) {
    if (types === ACCEPTED && PICTURES.includes(ext)) {
      return `${file.name} is a picture, and reading text in pictures isn't set up here.`;
    }
    if (types === ACCEPTED && AUDIO.includes(ext)) {
      return `${file.name} is a recording, and turning speech into text isn't set up here.`;
    }
    if (types === ACCEPTED && VIDEO.includes(ext)) {
      return audio
        ? `${file.name} is a video. Save its sound as an audio file (WAV, MP3 or M4A) and add that instead.`
        : `${file.name} is a video, and videos aren't read here.`;
    }
    const named = pictures || audio ? fileKinds(pictures, audio) : kinds;
    return `${file.name} isn't a file type Coglossa reads (${named}).`;
  }
  if (file.size === 0) return `${file.name} is empty.`;
  if (maxMb !== null && file.size > maxMb * MB) {
    return `${file.name} is ${sizeText(file.size)}, and the limit is ${maxMb} MB.`;
  }
  return null;
}

/** The same file dropped twice has the same name, size and modified time. */
const fileKey = (file: File) => `${file.name}\n${file.size}\n${file.lastModified}`;

type Props = {
  files: File[];
  onFiles: (files: File[]) => void;
  maxMb: number | null;
  /** False while another tab is showing: the notice is stale by the time it comes back. */
  active?: boolean;
  /** The file types taken, and how they are named (CGL-145: a translation to check). */
  types?: readonly string[];
  kinds?: string;
  /** The file chooser's name, which tells two drop areas on one page apart. */
  chooseLabel?: string;
  /** CGL-160: the server reads pictures of text, so they are taken too. */
  pictures?: boolean;
  /** CGL-198: the server has a speech model, so recordings are taken too. */
  audio?: boolean;
};

export function DropArea({
  files,
  onFiles,
  maxMb,
  active = true,
  types = ACCEPTED,
  kinds = FILE_KINDS,
  chooseLabel = "Choose files",
  pictures = false,
  audio = false,
}: Props) {
  const [over, setOver] = useState(false);
  const inputId = useId();
  const [skipped, setSkipped] = useState<string[]>([]);
  // The notice is cleared when the area is hidden, during render so it never shows stale.
  const [wasActive, setWasActive] = useState(active);
  if (active !== wasActive) {
    setWasActive(active);
    if (!active) setSkipped([]);
  }
  const add = (list: FileList | File[] | null) => {
    if (!list || list.length === 0) return;
    const seen = new Set(files.map(fileKey));
    const fresh: File[] = [];
    const again: string[] = [];
    for (const file of Array.from(list)) {
      if (seen.has(fileKey(file))) {
        if (!again.includes(file.name)) again.push(file.name);
      } else {
        seen.add(fileKey(file));
        fresh.push(file);
      }
    }
    setSkipped(again);
    if (fresh.length > 0) onFiles([...files, ...fresh]);
  };
  return (
    <div className="drop">
      <label
        htmlFor={inputId}
        className={over ? "drop-area over" : "drop-area"}
        onDragOver={(e) => {
          e.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setOver(false);
          add(e.dataTransfer.files);
        }}
      >
        <strong>Drop files here, or click to choose</strong>
        <span className="muted">
          {pictures || audio ? fileKinds(pictures, audio) : kinds}
          {maxMb !== null ? ` · up to ${maxMb} MB each` : ""}
        </span>
      </label>
      <input
        id={inputId}
        type="file"
        multiple
        accept={[...types, ...(pictures ? PICTURES : []), ...(audio ? AUDIO : [])].join(",")}
        aria-label={chooseLabel}
        className="visually-hidden"
        onChange={(e) => {
          add(e.target.files);
          e.target.value = "";
        }}
      />
      {/* Always mounted, so screen readers announce what is added to the live regions. */}
      <p role="status" aria-live="polite" className="muted drop-status">
        {skipped.length > 0 ? `Already added: ${skipped.join(", ")}` : null}
      </p>
      <ul aria-label="Chosen files" aria-live="polite" aria-relevant="additions" className="chips">
        {files.map((file, i) => {
          const problem = fileProblem(file, maxMb, types, kinds, pictures, audio);
          return (
            <li key={`${file.name}-${i}`} className={problem ? "chip bad" : "chip"}>
              <span dir="auto">{file.name}</span>{" "}
              <span className="muted">{sizeText(file.size)}</span>
              {problem ? <span className="error"> {problem}</span> : null}
              <button
                type="button"
                className="quiet"
                aria-label={`Remove ${file.name}`}
                onClick={() => {
                  setSkipped([]);
                  onFiles(files.filter((_, k) => k !== i));
                }}
              >
                ×
              </button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
