import { usePairing } from "../api/runs";
import type { Pairing, PairingCounts, RunDetail } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";

function Unmatched({
  title,
  passages,
  total,
  lang,
}: {
  title: string;
  passages: Pairing["missing"];
  total: number;
  lang: string | null;
}) {
  if (total === 0) return null;
  const more = total - passages.length;
  return (
    <details>
      <summary>
        {title} ({total.toLocaleString()})
      </summary>
      <ul aria-label={title}>
        {passages.map((p) => (
          <li key={p.number}>
            Paragraph {p.number}:{" "}
            <span dir="auto" lang={lang ?? undefined}>
              {p.text}
            </span>
          </li>
        ))}
      </ul>
      {more > 0 ? <p className="muted">And {more.toLocaleString()} more.</p> : null}
    </details>
  );
}

function Lists({ runId, run }: { runId: string; run: RunDetail["run"] }) {
  const pairing = usePairing(runId);
  if (pairing.isError) return <ErrorMessage error={pairing.error} />;
  if (!pairing.data) return null;
  const { missing, added, no_translation_found, not_in_the_original } = pairing.data;
  return (
    <div className="spaced">
      <Unmatched
        title="No translation found"
        passages={missing}
        total={no_translation_found}
        lang={run.source_lang}
      />
      <Unmatched
        title="Not in the original"
        passages={added}
        total={not_in_the_original}
        lang={run.target_lang}
      />
    </div>
  );
}

/** CGL-285: the passages of an original and its translation, two files, with no counterpart in
 * the other. The notice above them says how many there are. */
export function PairingSummary({
  runId,
  run,
  pairing,
}: {
  runId: string;
  run: RunDetail["run"];
  pairing: PairingCounts;
}) {
  if (pairing.no_translation_found === 0 && pairing.not_in_the_original === 0) return null;
  return <Lists runId={runId} run={run} />;
}
