import { act, screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { Sidebar } from "../components/Sidebar";
import { project, runDetail } from "../test/fixtures";
import { renderAt } from "../test/render";
import { server } from "../test/server";
import { runKeys, useRun } from "./runs";
import type { RunDetail } from "./types";

function Run() {
  useRun("r-1");
  return null;
}

// CGL-181: the sidebar must not keep saying "translating…" for a set whose run has just ended,
// until the set list's next poll.
it("refreshes the set list as soon as a run turns terminal", async () => {
  let finished = false;
  server.use(
    http.get("*/api/runs/r-1", () => HttpResponse.json(runDetail)),
    http.get("*/api/projects", () =>
      HttpResponse.json([
        {
          ...project,
          id: "p-1",
          name: "Welcome letter",
          files_translating: finished ? 0 : 1,
          open_flags: 0,
          last_activity_at: new Date().toISOString(),
        },
      ]),
    ),
  );
  const { queryClient } = renderAt(
    <>
      <Run />
      <Sidebar open={false} onNavigate={() => {}} />
    </>,
  );
  const link = await screen.findByRole("link", { name: /Welcome letter/ });
  expect(link).toHaveTextContent("translating…");
  await waitFor(() => expect(queryClient.getQueryData(runKeys.one("r-1"))).toBeDefined());

  finished = true;
  act(() => {
    queryClient.setQueryData<RunDetail>(runKeys.one("r-1"), (old) =>
      old
        ? {
            ...old,
            run: { ...old.run, state: "complete", finished_at: "2026-10-01T09:05:00Z" },
          }
        : old,
    );
  });
  await waitFor(() =>
    expect(screen.getByRole("link", { name: /Welcome letter/ })).toHaveTextContent("ready"),
  );
  expect(screen.getByRole("link", { name: /Welcome letter/ })).not.toHaveTextContent(
    "translating…",
  );
});
