import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { client, formData, unwrap } from "./client";
import { projectKeys } from "./projects";

export const memoryKeys = {
  pairs: (projectId: string) => [...projectKeys.one(projectId), "memory"] as const,
  remove: (projectId: string) => [...projectKeys.one(projectId), "memory", "remove"] as const,
};

/** CGL-92: the language pairs of a set's past translations, with how many each holds. */
export function useMemoryPairs(projectId: string, enabled = true) {
  return useQuery({
    queryKey: memoryKeys.pairs(projectId),
    enabled,
    queryFn: () =>
      unwrap(
        client.GET("/api/projects/{project_id}/memory", {
          params: { path: { project_id: projectId } },
        }),
      ),
  });
}

/** The languages past translations are looked up for: those of a file, as far as they are known. */
export type MemoryLanguages = { source: string | undefined; target: string };

const LOOKED_UP_MS = 5 * 60_000; // they change only by an import or a removal, which ask again

const languagesQuery = ({ source, target }: MemoryLanguages) => ({
  target_lang: target,
  ...(source ? { source_lang: source } : {}),
});

/** CGL-287: the set's past translations with these words, or without any only how many it has for
 * the languages (`units`). */
export function useFoundInMemory(
  projectId: string,
  languages: MemoryLanguages,
  words: string,
  enabled = true,
) {
  const q = words.trim();
  return useQuery({
    queryKey: [...memoryKeys.pairs(projectId), "found", languages, q],
    queryFn: () =>
      unwrap(
        client.GET("/api/projects/{project_id}/memory/found", {
          params: {
            path: { project_id: projectId },
            query: { ...languagesQuery(languages), ...(q ? { q } : {}) },
          },
        }),
      ),
    enabled,
    staleTime: LOOKED_UP_MS,
  });
}

/** CGL-287: how the set's past translations translate a term; null: not asked for yet. */
export function useTermInMemory(
  projectId: string,
  languages: MemoryLanguages,
  term: string | null,
) {
  return useQuery({
    queryKey: [...memoryKeys.pairs(projectId), "term", languages, term],
    queryFn: () =>
      unwrap(
        client.GET("/api/projects/{project_id}/memory/term", {
          params: {
            path: { project_id: projectId },
            query: { ...languagesQuery(languages), q: term ?? "" },
          },
        }),
      ),
    enabled: term !== null,
    staleTime: LOOKED_UP_MS,
  });
}

export type MemoryImport = {
  file: File;
  source_lang: string | null; // null: the set's
  target_lang: string | null;
};

/** CGL-92: add a TMX file's past approved translations to the set. */
export function useImportMemory(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ file, ...languages }: MemoryImport) =>
      unwrap(
        client.POST("/api/projects/{project_id}/memory", {
          params: { path: { project_id: projectId } },
          // The generated type calls the file a string (binary form field); FormData carries it.
          body: { ...languages, file: file as unknown as string },
          bodySerializer: formData,
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: memoryKeys.pairs(projectId) });
    },
  });
}

export type MemoryPairName = { source_lang: string; target_lang: string };

/** CGL-208: remove every past translation of one language pair from the set. */
export function useRemoveMemory(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationKey: memoryKeys.remove(projectId),
    mutationFn: ({ source_lang, target_lang }: MemoryPairName) =>
      unwrap(
        client.DELETE("/api/projects/{project_id}/memory", {
          params: { path: { project_id: projectId }, query: { source_lang, target_lang } },
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: memoryKeys.pairs(projectId) });
      // A passage's "approved before" comes from the memory: passages already open ask again.
      void queryClient.invalidateQueries({
        predicate: ({ queryKey: key }) =>
          key.length === 4 && key[0] === "runs" && key[2] === "spans" && key[3] !== "page",
      });
    },
  });
}
