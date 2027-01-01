import { useFoundInMemory, type MemoryLanguages } from "../api/memory";
import type { MemoryUnit } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import { Marked } from "./Marked";

/** Past translations, original and translation, with the words looked for marked. */
export function PastPairs({
  pairs,
  languages,
  query,
}: {
  pairs: MemoryUnit[];
  languages: MemoryLanguages;
  query: string;
}) {
  if (pairs.length === 0) return null;
  return (
    <ul className="past-pairs">
      {pairs.map((pair) => (
        <li key={pair.id}>
          <span dir="auto" lang={languages.source}>
            <Marked text={pair.source} query={query} />
          </span>
          <span aria-hidden="true"> → </span>
          <span dir="auto" lang={languages.target}>
            <Marked text={pair.target} query={query} />
          </span>
        </li>
      ))}
    </ul>
  );
}

/** CGL-287: the search in the set's past translations, apart from its own passages. Nothing when
 * the set has none for the file's languages. */
export function FoundInMemory({
  projectId,
  languages,
  query,
}: {
  projectId: string;
  languages: MemoryLanguages;
  query: string;
}) {
  const found = useFoundInMemory(projectId, languages, query, query !== "");
  if (!query || found.data?.units === 0) return null;
  if (found.isPending) return null;
  const count = found.data?.count ?? 0;
  const pairs = found.data?.pairs ?? [];
  return (
    <section className="found-in-set" aria-label="Found in past translations">
      <h2>In past translations</h2>
      {found.isError ? <ErrorMessage error={found.error} /> : null}
      {found.data ? (
        <p className="muted">
          {count === 0
            ? "Not found in the past translations."
            : `Found in ${count.toLocaleString("en-US")} past translation${count === 1 ? "" : "s"}.`}
          {count > pairs.length ? ` Showing the newest ${pairs.length}.` : null}
        </p>
      ) : null}
      <PastPairs pairs={pairs} languages={languages} query={query} />
    </section>
  );
}
