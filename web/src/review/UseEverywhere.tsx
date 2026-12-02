import { useUseEverywhere } from "../api/review";
import type { SpanDetail, UsedEverywhere } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import { plural } from "../lib/flags";

export const ALREADY_THE_SAME = "Every passage with the same original already reads this way.";

/** What the panel says once the version is used everywhere. */
export function usedEverywhereText({ changed, files }: UsedEverywhere): string {
  if (changed === 0) return ALREADY_THE_SAME;
  const where = files > 1 ? ` in ${plural(files, "file")}` : "";
  return `Used this version in ${plural(changed, "other passage")}${where}.`;
}

/**
 * CGL-113: the same original is translated another way elsewhere in the file or the set. The
 * reviewer can make this passage's translation the one used everywhere; each other passage is
 * changed as an edit of its own, and the flags clear.
 */
export function UseEverywhere({
  runId,
  detail,
  busy,
  onUsed,
}: {
  runId: string;
  detail: SpanDetail;
  busy: boolean;
  onUsed: (text: string) => void;
}) {
  const use = useUseEverywhere(runId);
  return (
    <div className="row">
      <button
        type="button"
        disabled={busy || use.isPending}
        onClick={() =>
          use.mutate(
            { spanId: detail.id, base: detail.text },
            { onSuccess: (result) => onUsed(usedEverywhereText(result)) },
          )
        }
      >
        Use this version everywhere
      </button>
      {use.isError ? <ErrorMessage error={use.error} /> : null}
    </div>
  );
}
