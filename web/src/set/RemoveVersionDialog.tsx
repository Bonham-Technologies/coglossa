import { useNavigate } from "react-router";
import { useRemoveVersion, useSetDocuments } from "../api/sets";
import type { DocumentSummary } from "../api/types";
import { Dialog } from "../components/Dialog";
import { ErrorMessage } from "../components/ErrorMessage";
import { newestIn } from "./languages";

/** `lang`: the language shown, which the earlier version opens in. */
type Props = {
  projectId: string;
  doc: DocumentSummary;
  lang: string;
  open: boolean;
  onClose: () => void;
};

function RemoveVersionForm({ projectId, doc, lang, onClose }: Omit<Props, "open">) {
  const navigate = useNavigate();
  const earlier = useSetDocuments(projectId).data?.find((d) => d.id === doc.replaces);
  const remove = useRemoveVersion(projectId, () => {
    onClose();
    const run = earlier && newestIn(earlier, lang);
    const query = new URLSearchParams(earlier ? { file: earlier.id, lang } : { lang });
    return navigate(run ? `/t/${projectId}/${run.id}` : `/t/${projectId}?${query.toString()}`);
  });
  const before = doc.version - 1;
  return (
    <div>
      <h2>
        Remove version {doc.version} of “<span dir="auto">{doc.filename}</span>”?
      </h2>
      <p>
        This deletes that version: its file, its translation in every language and every review
        decision made in it. Version {before} becomes the newest again and keeps its checked
        passages. It can&apos;t be undone.
      </p>
      {remove.isError ? <ErrorMessage error={remove.error} /> : null}
      <div className="row end">
        <button type="button" onClick={onClose}>
          Cancel
        </button>
        <button
          type="button"
          className="danger"
          disabled={remove.isPending}
          onClick={() => remove.mutate(doc)}
        >
          Remove
        </button>
      </div>
    </div>
  );
}

/** CGL-293: remove the newest version of a file, such as a wrong one added by mistake. */
export function RemoveVersionDialog({ open, onClose, ...rest }: Props) {
  return (
    <Dialog open={open} label="Remove this version" onClose={onClose}>
      <RemoveVersionForm {...rest} onClose={onClose} />
    </Dialog>
  );
}
