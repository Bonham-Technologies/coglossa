import { screen, waitFor, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { MemoryFound, RunDetail } from "../api/types";
import { documentSummary, reviewSpans, runDetail, spanDetail } from "../test/fixtures";
import { renderAt } from "../test/render";
import { server } from "../test/server";
import { DocumentView } from "./DocumentView";

const complete: RunDetail = {
  ...runDetail,
  run: { ...runDetail.run, state: "complete", finished_at: "2026-10-01T09:05:00Z" },
  progress: { ...runDetail.progress, state: "complete" },
  report_available: true,
  stats: { spans: 3, open_flags: 2, flags_by_code: {}, edited_spans: 0, approved_spans: 0 },
};

const pair = { id: "u-1", source: "Le chat noir.", target: "The black cat." };

/** One file in the set, and past translations that answer `found` (null: a failure). */
function serve(found: MemoryFound | null): URL[] {
  const asked: URL[] = [];
  server.use(
    http.get("*/api/projects/p-1/documents", () => HttpResponse.json([documentSummary])),
    http.get("*/api/runs/r-1/spans", () =>
      HttpResponse.json({ spans: reviewSpans, total: reviewSpans.length, offset: 0, limit: 100 }),
    ),
    http.get("*/api/runs/r-1/spans/:spanId", () => HttpResponse.json(spanDetail)),
    http.get("*/api/runs/r-1/found", () => HttpResponse.json({ files: [] })),
    http.get("*/api/projects/p-1/memory/found", ({ request }) => {
      asked.push(new URL(request.url));
      return found
        ? HttpResponse.json(found)
        : HttpResponse.json({ message: "no" }, { status: 500 });
    }),
  );
  return asked;
}

const open = (search: string) =>
  renderAt(<DocumentView detail={complete} />, { path: `/t/p-1/r-1${search}` });

const region = () => screen.findByRole("region", { name: "Found in past translations" });

it("lists past translations with the words, marked, apart from the passages", async () => {
  const asked = serve({ units: 900, count: 1234, pairs: [pair] });
  open("?q=chat");
  const section = await region();
  expect(asked[0]!.searchParams.get("q")).toBe("chat");
  expect(asked[0]!.searchParams.get("target_lang")).toBe("en");
  expect(within(section).getByRole("heading", { name: "In past translations" })).toBeVisible();
  expect(section).toHaveTextContent("Found in 1,234 past translations. Showing the newest 1.");
  const row = within(section).getByRole("listitem");
  expect(row).toHaveTextContent("Le chat noir. → The black cat.");
  expect([...row.querySelectorAll("mark")].map((m) => m.textContent)).toEqual(["chat"]);
  expect(row.querySelector("[lang='en']")).toHaveTextContent("The black cat.");
});

it("shows the newest five first, and the rest when asked", async () => {
  const pairs = Array.from({ length: 20 }, (_, i) => ({ ...pair, id: `u-${i}` }));
  serve({ units: 900, count: 64, pairs });
  const { user } = open("?q=chat");
  const section = await region();
  expect(within(section).getAllByRole("listitem")).toHaveLength(5);
  expect(section).toHaveTextContent("Showing the newest 5.");
  await user.click(within(section).getByRole("button", { name: "Show 15 more" }));
  expect(within(section).getAllByRole("listitem")).toHaveLength(20);
  expect(section).toHaveTextContent("Found in 64 past translations. Showing the newest 20.");
  expect(within(section).queryByRole("button")).toBeNull();
});

it("says when all of them are shown, and when none has the words", async () => {
  serve({ units: 9, count: 1, pairs: [pair] });
  const first = open("?q=chat");
  expect((await region()).querySelector("p")!.textContent).toBe("Found in 1 past translation.");
  first.unmount();
  serve({ units: 9, count: 0, pairs: [] });
  open("?q=zebra");
  const section = await region();
  expect(section).toHaveTextContent("Not found in the past translations.");
  expect(within(section).queryByRole("list")).toBeNull();
});

it("shows nothing when the set has no past translations for the languages", async () => {
  const asked = serve({ units: 0, count: 0, pairs: [] });
  open("?q=chat");
  await waitFor(() => expect(asked).toHaveLength(1));
  await screen.findAllByRole("status");
  expect(screen.queryByRole("region", { name: "Found in past translations" })).toBeNull();
});

it("asks for nothing without a search", async () => {
  const asked = serve({ units: 9, count: 1, pairs: [pair] });
  open("");
  await screen.findAllByRole("status");
  expect(asked).toHaveLength(0);
  expect(screen.queryByRole("region", { name: "Found in past translations" })).toBeNull();
});

it("says when the search failed", async () => {
  serve(null);
  open("?q=chat");
  expect(within(await region()).getByRole("alert")).toBeVisible();
});
