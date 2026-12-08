import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { fetchGlossary, type GlossaryKind } from "../api/guide";
import { messageOf } from "../components/ErrorMessage";
import { saveFile } from "../lib/download";

const KINDS: { kind: GlossaryKind; label: string }[] = [
  { kind: "csv", label: "Download as a spreadsheet (CSV)" },
  { kind: "tbx", label: "Download as a termbase (TBX)" },
];

/** CGL-150: take the guide's terms and names to a spreadsheet or another translation tool. The
 * file is fetched first, so that when there is nothing to put in it the reason is shown here. */
export function GlossaryDownload({
  projectId,
  targetLang,
  blocked,
}: {
  projectId: string;
  targetLang: string;
  blocked: boolean; // unsaved edits: the file would hold the saved guide, not what is on screen
}) {
  const [onlyLocked, setOnlyLocked] = useState(false);
  const download = useMutation({
    mutationFn: (kind: GlossaryKind) => fetchGlossary(projectId, targetLang, kind, onlyLocked),
    onSuccess: ({ blob, filename }) => saveFile(blob, filename),
  });
  return (
    <section aria-label="Download terms" className="term-import">
      <label>
        <input
          type="checkbox"
          checked={onlyLocked}
          disabled={blocked}
          onChange={(e) => setOnlyLocked(e.target.checked)}
        />{" "}
        Only the terms and names whose translation is always used
      </label>
      <div className="row">
        {KINDS.map(({ kind, label }) => (
          <button
            key={kind}
            type="button"
            disabled={blocked || download.isPending}
            onClick={() => download.mutate(kind)}
          >
            {label}
          </button>
        ))}
      </div>
      <p className="muted">
        {blocked
          ? "Save your changes before downloading terms."
          : "This guide's terms and names, to use in a spreadsheet or another translation tool."}
      </p>
      {download.isError ? (
        <p role="alert" className="error">
          {messageOf(download.error)}
        </p>
      ) : null}
    </section>
  );
}
