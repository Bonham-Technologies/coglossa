import type { RunDetail } from "../api/types";
import { plural } from "../lib/flags";

type Compared = NonNullable<RunDetail["versions"]>;

/** CGL-244: what a file's new version kept from the earlier one, and what is gone from it. */
export function VersionSummary({
  versions,
  source,
}: {
  versions: Compared;
  source: string | null;
}) {
  const { carried, translated, removed, removed_total: gone, sent_back_for_guide: back } = versions;
  const more = gone - removed.length;
  return (
    <div className="spaced">
      <p>
        Compared with version {versions.from_version}: {carried} kept, {translated} translated,{" "}
        {gone} removed or changed.
      </p>
      {back > 0 ? (
        <p className="muted">
          {plural(back, "passage")} a person had checked {back === 1 ? "was" : "were"} translated
          again, because {back === 1 ? "it no longer follows" : "they no longer follow"} the
          translation guide.
        </p>
      ) : null}
      {removed.length > 0 ? (
        <details>
          <summary>Removed or changed since version {versions.from_version}</summary>
          <ul aria-label={`Removed or changed since version ${versions.from_version}`}>
            {removed.map((p) => (
              <li key={p.number}>
                Passage {p.number}:{" "}
                <span dir="auto" lang={source ?? undefined}>
                  {p.source}
                </span>
              </li>
            ))}
          </ul>
          {more > 0 ? <p className="muted">And {more} more.</p> : null}
        </details>
      ) : null}
    </div>
  );
}
