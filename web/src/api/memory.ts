import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { client, formData, unwrap } from "./client";
import { projectKeys } from "./projects";

export const memoryKeys = {
  pairs: (projectId: string) => [...projectKeys.one(projectId), "memory"] as const,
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
