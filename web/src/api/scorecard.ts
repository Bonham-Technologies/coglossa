import { useQuery } from "@tanstack/react-query";
import { client, unwrap } from "./client";
import type { components } from "./schema";

type S = components["schemas"];
export type SetScorecard = S["SetScorecard"];
export type LanguageScorecard = S["LanguageScorecard"];
export type RunScorecard = S["RunScorecard"];

/** CGL-149: the checking model's errors per language of a set and per file (administrators
 * only). Loaded when the panel opens, and again each time it opens. */
export function useSetScorecard(projectId: string) {
  return useQuery({
    queryKey: ["projects", projectId, "scorecard"],
    queryFn: () =>
      unwrap(
        client.GET("/api/projects/{project_id}/scorecard", {
          params: { path: { project_id: projectId } },
        }),
      ),
  });
}

/** The CSV download of a set's scorecard, one language when `lang` is given. */
export function setScorecardCsvUrl(projectId: string, lang?: string): string {
  const base = `/api/projects/${encodeURIComponent(projectId)}/scorecard.csv`;
  return lang ? `${base}?${new URLSearchParams({ target_lang: lang }).toString()}` : base;
}

/** The CSV download of one run's scorecard. */
export function runScorecardCsvUrl(runId: string): string {
  return `/api/runs/${encodeURIComponent(runId)}/scorecard.csv`;
}
