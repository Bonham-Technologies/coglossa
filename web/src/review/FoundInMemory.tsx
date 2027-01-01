import { useState } from "react";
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

const AT_FIRST = 5; // the passages below stay in sight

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
  const [allOf, setAllOf] = useState<string | null>(null); // the search whose pairs are all shown
  if (!query || found.data?.units === 0) return null;
  if (found.isPending) return null;
  const count = found.data?.count ?? 0;
  const pairs = found.data?.pairs ?? [];
  const shown = allOf === query ? pairs : pairs.slice(0, AT_FIRST);
  return (
    <section className="found-in-set" aria-label="Found in past translations">
      <h2>In past translations</h2>
      {found.isError ? <ErrorMessage error={found.error} /> : null}
      {found.data ? (
        <p className="muted">
          {count === 0
            ? "Not found in the past translations."
            : `Found in ${count.toLocaleString("en-US")} past translation${count === 1 ? "" : "s"}.`}
          {count > shown.length ? ` Showing the newest ${shown.length}.` : null}
        </p>
      ) : null}
      <PastPairs pairs={shown} languages={languages} query={query} />
      {shown.length < pairs.length ? (
        <button type="button" className="link" onClick={() => setAllOf(query)}>
          Show {pairs.length - shown.length} more
        </button>
      ) : null}
    </section>
  );
}
