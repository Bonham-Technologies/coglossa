import { useState } from "react";
import { useFoundInMemory, useTermInMemory, type MemoryLanguages } from "../api/memory";
import type { MemoryTerm } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import { PastPairs } from "../review/FoundInMemory";

export type PastTranslations = { projectId: string; languages: MemoryLanguages };

const n = (value: number) => value.toLocaleString("en-US");

function howOften({ count, at_least }: MemoryTerm): string {
  if (count === 0) {
    return at_least
      ? "Not found in the newest past translations looked through."
      : "Not found in the past translations.";
  }
  return `Found in ${at_least ? "at least " : ""}${n(count)} past translation${
    count === 1 ? "" : "s"
  }.`;
}

function MostOften({ term }: { term: MemoryTerm }) {
  const { rendering, count } = term;
  if (count === 0) return null;
  if (!rendering) return <> No one translation stands out.</>;
  const newest = !rendering.exact && count > rendering.of ? "the newest " : "";
  return (
    <>
      {" "}
      Most often translated as “<span dir="auto">{rendering.text}</span>”: {n(rendering.count)} of{" "}
      {newest}
      {n(rendering.of)}
      {rendering.exact ? " where it stands alone" : ""}.
    </>
  );
}

/** CGL-287: how the set's past translations translate this term, when asked. It only shows them:
 * the translation is never filled in, nor set to always be used. Nothing when the set has none for
 * these languages. */
export function PastTerm({ projectId, languages, term }: PastTranslations & { term: string }) {
  const held = useFoundInMemory(projectId, languages, "");
  const [asked, setAsked] = useState<string | null>(null);
  const found = useTermInMemory(projectId, languages, asked);
  const words = term.trim();
  const ask = () => {
    if (words === asked && found.isError) void found.refetch();
    else setAsked(words);
  };
  if (!held.data?.units) return null;
  return (
    <div className="past-term">
      <button type="button" disabled={words === ""} onClick={ask}>
        Past translations
      </button>
      {/* There before it is asked for, so the answer is announced when it comes. */}
      <p role="status">
        {asked !== null && found.isPending ? "Looking…" : null}
        {asked !== null && found.data ? (
          <>
            “<span dir="auto">{asked}</span>”: {howOften(found.data)}
            <MostOften term={found.data} />
          </>
        ) : null}
      </p>
      {found.isError ? <ErrorMessage error={found.error} /> : null}
      {asked !== null && found.data ? (
        <PastPairs pairs={found.data.pairs ?? []} languages={languages} query={asked} />
      ) : null}
    </div>
  );
}
