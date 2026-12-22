import { useState } from "react";
import { useNavigate } from "react-router";
import { useAddVersion } from "../api/sets";
import { useMe } from "../api/system";
import type { DocumentSummary } from "../api/types";
import { Dialog } from "../components/Dialog";
import { ErrorMessage } from "../components/ErrorMessage";
import { ACCEPTED, DropArea, FILE_KINDS, fileProblem } from "../translate/DropArea";
import { readsAudio, readsPictures, uploadLimit } from "../translate/NewTranslationPage";
import { sameLanguage } from "./languages";

/** `lang`: the language shown, whose run opens once the new version is uploaded. */
type Props = {
  projectId: string;
  doc: DocumentSummary;
  lang: string;
  open: boolean;
  onClose: () => void;
};

function NewVersionForm({ projectId, doc, lang, onClose }: Omit<Props, "open">) {
  const me = useMe();
  const navigate = useNavigate();
  const add = useAddVersion(projectId);
  const [file, setFile] = useState<File | null>(null);
  const maxMb = uploadLimit(me.data);
  const pictures = readsPictures(me.data);
  const audio = readsAudio(me.data);
  const usable =
    file !== null && fileProblem(file, maxMb, ACCEPTED, FILE_KINDS, pictures, audio) === null;
  return (
    <div>
      <h2>Add a new version</h2>
      <p>
        The new version of <strong dir="auto">{doc.filename}</strong> is translated into every
        language this file is in.
      </p>
      <p className="muted">
        Passages a person checked are kept when their original hasn&apos;t changed and they still
        follow the translation guide. Everything else is translated. This version stays as it is.
      </p>
      <DropArea
        files={file ? [file] : []}
        onFiles={(files) => {
          add.reset();
          setFile(files.at(-1) ?? null); // one file: a second choice replaces the first
        }}
        maxMb={maxMb}
        chooseLabel="Choose the new version"
        pictures={pictures}
        audio={audio}
      />
      {add.isPending ? <p role="status">Uploading…</p> : null}
      {add.isError ? <ErrorMessage error={add.error} /> : null}
      <div className="row end">
        <button type="button" onClick={onClose}>
          Cancel
        </button>
        <button
          type="button"
          className="primary"
          disabled={!usable || add.isPending}
          onClick={() => {
            if (file === null) return;
            add.mutate(
              { documentId: doc.id, file },
              {
                onSuccess: (runs) => {
                  const run = runs.find((r) => sameLanguage(r.target_lang, lang)) ?? runs[0];
                  onClose();
                  if (run) void navigate(`/t/${projectId}/${run.id}`);
                },
              },
            );
          }}
        >
          Add and translate
        </button>
      </div>
    </div>
  );
}

/** CGL-244: upload the next version of a file of the set. */
export function NewVersionDialog({ open, onClose, ...rest }: Props) {
  return (
    <Dialog open={open} label="Add a new version" onClose={onClose}>
      <NewVersionForm {...rest} onClose={onClose} />
    </Dialog>
  );
}
