import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";
import { type PassageFilter } from "../review/filters";
import { client, formData, isBeingTranslated, isGone, passageChangedTo, unwrap } from "./client";
import { guideChanged, guideSaved } from "./guide";
import { isDocumentsKey, projectKeys } from "./projects";
import { runKeys } from "./runs";
import type {
  Entity,
  GlossaryEntry,
  ReviewSpan,
  SetFound,
  SpanDetail,
  SpanPage,
  UsedEverywhere,
  XliffImport,
} from "./types";

/** How often a passage being translated again from a corrected original is asked for (CGL-286). */
export const CORRECTION_POLL_MS = 2_000;

export function useSpanDetail(runId: string, spanId: string) {
  return useQuery({
    queryKey: runKeys.span(runId, spanId),
    queryFn: () =>
      unwrap(
        client.GET("/api/runs/{run_id}/spans/{span_id}", {
          params: { path: { run_id: runId, span_id: spanId } },
        }),
      ),
    // until it is translated, or gone: retrying a part of the file makes its passages anew
    refetchInterval: (query) =>
      query.state.data?.correction?.state === "translating" && !isGone(query.state.error)
        ? CORRECTION_POLL_MS
        : false,
  });
}

/** After a review action: the answer is the passage's new detail; the page of passages and the
 * run's statistics change with it. */
function useSpanChanged(runId: string) {
  const queryClient = useQueryClient();
  const refresh = useRefreshPassages(runId);
  return (detail: SpanDetail) => {
    queryClient.setQueryData(runKeys.span(runId, detail.id), detail);
    refresh();
  };
}

/** Everything that shows a run's passages or counts them, fetched again after one changed: by a
 * review action, or because it was translated again from a corrected original (CGL-286). */
export function useRefreshPassages(runId: string) {
  const queryClient = useQueryClient();
  return () => {
    // The server filters before it pages, so a page's offset moves with every flag resolved:
    // the pages are fetched again (ReviewPage pins the selected passage meanwhile).
    void queryClient.invalidateQueries({ queryKey: runKeys.pages(runId) });
    void queryClient.invalidateQueries({ queryKey: runKeys.one(runId), exact: true });
    // the sidebar's "N to check" counts move with every flag resolved
    void queryClient.invalidateQueries({ queryKey: projectKeys.all, exact: true });
    // and so do the language tabs', read from the set's list of files (CGL-73)
    void queryClient.invalidateQueries({ predicate: ({ queryKey }) => isDocumentsKey(queryKey) });
  };
}

/** A change refused because someone else changed the passage, or corrected its original
 * (CGL-286): fetch the passage again, so the panel shows their text (CGL-36). */
function useSpanStale(runId: string) {
  const queryClient = useQueryClient();
  return (error: unknown, { spanId }: { spanId: string }) => {
    if (passageChangedTo(error) !== null || isBeingTranslated(error)) {
      void queryClient.invalidateQueries({ queryKey: runKeys.span(runId, spanId) });
      void queryClient.invalidateQueries({ queryKey: runKeys.pages(runId) });
    }
  };
}

const spanPath = (runId: string, spanId: string) => ({
  params: { path: { run_id: runId, span_id: spanId } },
});

/** `base` is the passage text the change started from: the server refuses the change if someone
 * else has changed the passage since. */
export function useEditSpan(runId: string) {
  const onSuccess = useSpanChanged(runId);
  const onError = useSpanStale(runId);
  return useMutation({
    mutationFn: ({
      spanId,
      text,
      reason,
      base,
    }: {
      spanId: string;
      text: string;
      reason: string | null;
      base: string;
    }) =>
      unwrap(
        client.POST("/api/runs/{run_id}/spans/{span_id}/edit", {
          ...spanPath(runId, spanId),
          body: { text, reason, base },
        }),
      ),
    onSuccess,
    onError,
  });
}

/** CGL-286: `text` is what the picture or the recording really says, `base` the original the
 * correction started from. The answer says the passage is being translated again. */
export function useCorrectOriginal(runId: string) {
  const onSuccess = useSpanChanged(runId);
  const onError = useSpanStale(runId);
  return useMutation({
    mutationFn: ({ spanId, text, base }: { spanId: string; text: string; base?: string }) =>
      unwrap(
        client.POST("/api/runs/{run_id}/spans/{span_id}/correct-original", {
          ...spanPath(runId, spanId),
          body: { text, base },
        }),
      ),
    onSuccess,
    onError,
  });
}

export function useChooseCandidate(runId: string) {
  const onSuccess = useSpanChanged(runId);
  const onError = useSpanStale(runId);
  return useMutation({
    mutationFn: ({
      spanId,
      translator,
      base,
    }: {
      spanId: string;
      translator: string;
      base: string;
    }) =>
      unwrap(
        client.POST("/api/runs/{run_id}/spans/{span_id}/use-candidate", {
          ...spanPath(runId, spanId),
          body: { translator, base },
        }),
      ),
    onSuccess,
    onError,
  });
}

/** CGL-113 "Use this version everywhere": passages of other files in the set may change too, so
 * every loaded passage is fetched again, not only this run's. */
export function useUseEverywhere(runId: string) {
  const queryClient = useQueryClient();
  const onSuccess = useSpanChanged(runId);
  const onError = useSpanStale(runId);
  return useMutation({
    mutationFn: ({ spanId, base }: { spanId: string; base: string }) =>
      unwrap(
        client.POST("/api/runs/{run_id}/spans/{span_id}/use-everywhere", {
          ...spanPath(runId, spanId),
          body: { base },
        }),
      ),
    onSuccess: (result: UsedEverywhere) => {
      onSuccess(result.span);
      void queryClient.invalidateQueries({
        predicate: ({ queryKey }) =>
          queryKey[0] === "runs" && queryKey[1] !== runId && queryKey[2] === "spans",
      });
    },
    onError,
  });
}

export function useAcceptSpan(runId: string) {
  const onSuccess = useSpanChanged(runId);
  return useMutation({
    mutationFn: (spanId: string) =>
      unwrap(client.POST("/api/runs/{run_id}/spans/{span_id}/accept", spanPath(runId, spanId))),
    onSuccess,
  });
}

export type FlagChange = {
  flagId: number;
  status: "accepted" | "dismissed" | "open";
  reason: string | null;
};

export function useFlagStatus(runId: string) {
  const onSuccess = useSpanChanged(runId);
  return useMutation({
    mutationFn: ({ flagId, status, reason }: FlagChange) =>
      unwrap(
        client.POST("/api/runs/{run_id}/flags/{flag_id}", {
          params: { path: { run_id: runId, flag_id: flagId } },
          body: { status, reason },
        }),
      ),
    onSuccess,
  });
}

/** CGL-109 "This form is fine": the flag is dismissed and the form joins the guide entry in a new
 * version of the set guide, so the guide panel and its version list refresh. */
export function useAcceptForm(runId: string, projectId: string) {
  const queryClient = useQueryClient();
  const onSuccess = useSpanChanged(runId);
  return useMutation({
    mutationFn: ({ flagId, term, form }: { flagId: number; term: string; form: string }) =>
      unwrap(
        client.POST("/api/runs/{run_id}/flags/{flag_id}/accept-form", {
          params: { path: { run_id: runId, flag_id: flagId } },
          body: { term, form },
        }),
      ),
    onSuccess: (detail: SpanDetail) => {
      onSuccess(detail);
      guideChanged(queryClient, projectId);
    },
  });
}

export type GuideAddition = { glossary: GlossaryEntry } | { entity: Entity };

/** The entry joins the set guide of the run's language (CGL-24). */
export function useAddToGuide(runId: string, projectId: string, targetLang: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ spanId, addition }: { spanId: string; addition: GuideAddition }) =>
      unwrap(
        client.POST("/api/runs/{run_id}/spans/{span_id}/guide", {
          ...spanPath(runId, spanId),
          body: addition,
        }),
      ),
    onSuccess: (view) => guideSaved(queryClient, projectId, targetLang, view),
  });
}

export const DOC_PAGE = 100;
export const FLAG_PAGE = 500; // the API's largest page

/** Spec §5.3: the document in pages that load as the reader nears the end. */
export function useDocumentPages(runId: string, flaggedOnly: boolean, filter: PassageFilter) {
  return useInfiniteQuery({
    queryKey: [...runKeys.pages(runId), "document", { flaggedOnly, ...filter }],
    queryFn: ({ pageParam }) =>
      unwrap(
        client.GET("/api/runs/{run_id}/spans", {
          params: {
            path: { run_id: runId },
            query: {
              ...filter,
              ...(flaggedOnly ? { flagged: true } : {}),
              offset: pageParam,
              limit: DOC_PAGE,
            },
          },
        }),
      ),
    initialPageParam: 0,
    getNextPageParam: (last: SpanPage) => {
      const next = last.offset + last.spans.length;
      return last.spans.length > 0 && next < last.total ? next : undefined;
    },
  });
}

/** CGL-151: a search across the set's files in the run's language, with the document's filters.
 * Under the run's pages, so a review action fetches it again. */
export function useFoundInSet(
  runId: string,
  filter: PassageFilter,
  flaggedOnly: boolean,
  enabled: boolean,
) {
  const q = filter.q ?? "";
  return useQuery({
    queryKey: [...runKeys.pages(runId), "found", { flaggedOnly, ...filter }],
    queryFn: (): Promise<SetFound> =>
      unwrap(
        client.GET("/api/runs/{run_id}/found", {
          params: {
            path: { run_id: runId },
            query: { ...filter, ...(flaggedOnly ? { flagged: true } : {}) },
          },
        }),
      ),
    enabled: enabled && q !== "",
  });
}

/** A walk (many n / p presses) reuses the flagged pages it has read; a review action
 * invalidates them with the other pages (useSpanChanged). */
const FLAGGED_FRESH_MS = 30_000;

export function fetchFlaggedPage(
  queryClient: QueryClient,
  runId: string,
  offset: number,
  filter: PassageFilter = {},
): Promise<SpanPage> {
  return queryClient.fetchQuery({
    queryKey: [...runKeys.pages(runId), "flagged", { offset, ...filter }],
    staleTime: FLAGGED_FRESH_MS,
    queryFn: () =>
      unwrap(
        client.GET("/api/runs/{run_id}/spans", {
          params: {
            path: { run_id: runId },
            query: { ...filter, flagged: true, offset, limit: FLAG_PAGE },
          },
        }),
      ),
  });
}

/** The next (forward) or previous passage with an open flag after passage number `from`; null
 * when there is none. Reads the flagged list in pages of 500. */
export async function findFlagged(
  queryClient: QueryClient,
  runId: string,
  from: number,
  forward: boolean,
  filter: PassageFilter = {},
): Promise<ReviewSpan | null> {
  let previous: ReviewSpan | null = null;
  for (let offset = 0; ; offset += FLAG_PAGE) {
    const page = await fetchFlaggedPage(queryClient, runId, offset, filter);
    for (const span of page.spans) {
      if (forward && span.number > from) return span;
      if (!forward) {
        if (span.number >= from) return previous;
        previous = span;
      }
    }
    if (page.spans.length === 0 || offset + page.spans.length >= page.total) {
      return forward ? null : previous;
    }
  }
}

/** CGL-90: take back an XLIFF file edited in a translation tool. Passages it changed get new
 * text, so every view of the run's passages is fetched again. */
export function useImportXliff(runId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (file: File): Promise<XliffImport> =>
      unwrap(
        client.POST("/api/runs/{run_id}/imports/xliff", {
          params: { path: { run_id: runId } },
          // The generated type calls the file a string (binary form field); FormData carries it.
          body: { file: file as unknown as string },
          bodySerializer: formData,
        }),
      ),
    onSuccess: (result) => {
      if (result.changed === 0) return;
      void queryClient.invalidateQueries({ queryKey: runKeys.spans(runId) });
      void queryClient.invalidateQueries({ queryKey: runKeys.one(runId), exact: true });
      void queryClient.invalidateQueries({ queryKey: projectKeys.all, exact: true });
      void queryClient.invalidateQueries({ predicate: ({ queryKey }) => isDocumentsKey(queryKey) });
    },
  });
}
