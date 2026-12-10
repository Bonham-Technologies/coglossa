import { Link } from "react-router";
import { useFoundInSet } from "../api/review";
import { useSetDocuments } from "../api/sets";
import type { FoundFile, RunDetail } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import { newestIn } from "../set/languages";
import type { PassageFilter } from "./filters";
import { Marked } from "./Marked";
import { useRunLanguages } from "./languages";

const passages = (n: number) => `${n.toLocaleString("en-US")} passage${n === 1 ? "" : "s"}`;

/** The address of a file of the set with the same search and filters, at a passage or not. */
function fileAddress(projectId: string, file: FoundFile, params: URLSearchParams, spanId?: string) {
  const next = new URLSearchParams(params);
  next.delete("passage");
  if (spanId) next.set("passage", spanId);
  return `/t/${projectId}/${file.run_id}?${next.toString()}`;
}

/** CGL-151: in a set of several files, the search across the other files in this language, by
 * file with how many passages each holds; each passage found opens in its file. */
export function FoundInSet({
  detail,
  filter,
  flaggedOnly,
  params,
}: {
  detail: RunDetail;
  filter: PassageFilter;
  flaggedOnly: boolean;
  params: URLSearchParams;
}) {
  const {
    id: runId,
    project_id: projectId,
    target_lang: lang,
    document_id: documentId,
  } = detail.run;
  const documents = useSetDocuments(projectId);
  const docs = documents.data ?? [];
  // An earlier version of a file is searched on its own (the server's find_in_set): the other
  // files are not looked at, so nothing is said about them.
  const own = docs.find((d) => d.id === documentId);
  const latest = own !== undefined && newestIn(own, lang)?.id === runId;
  const several = latest && docs.filter((d) => newestIn(d, lang)).length > 1;
  const found = useFoundInSet(runId, filter, flaggedOnly, several);
  const languages = useRunLanguages();
  if (!several || !filter.q) return null;
  const others = found.data?.files.filter((f) => f.run_id !== runId) ?? [];
  return (
    <section className="found-in-set" aria-label="Found in other files">
      <h2>In the other files</h2>
      {found.isError ? <ErrorMessage error={found.error} /> : null}
      {found.data && others.length === 0 ? (
        <p className="muted">Not found in the other files.</p>
      ) : null}
      {others.map((file) => (
        <div key={file.run_id} className="found-file">
          <h3>
            <span dir="auto">{file.filename}</span>: {passages(file.count)}
          </h3>
          <ul>
            {file.passages.map((p) => (
              <li key={p.span_id}>
                <Link to={fileAddress(projectId, file, params, p.span_id)}>
                  <span className="found-number">Passage {p.number}</span>{" "}
                  <span dir="auto" lang={languages.source}>
                    <Marked text={p.source} query={filter.q ?? ""} />
                  </span>{" "}
                  <span dir="auto" lang={languages.target}>
                    <Marked text={p.text} query={filter.q ?? ""} />
                  </span>
                </Link>
              </li>
            ))}
          </ul>
          {file.count > file.passages.length ? (
            <Link to={fileAddress(projectId, file, params)}>
              Show all {file.count.toLocaleString("en-US")} in{" "}
              <span dir="auto">{file.filename}</span>
            </Link>
          ) : null}
        </div>
      ))}
    </section>
  );
}
