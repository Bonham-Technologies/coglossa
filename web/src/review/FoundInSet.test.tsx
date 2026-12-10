import { screen, waitFor, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { DocumentSummary, RunDetail, SetFound } from "../api/types";
import { documentRun, documentSummary, reviewSpans, runDetail, spanDetail } from "../test/fixtures";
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

const second: DocumentSummary = {
  ...documentSummary,
  id: "d-2",
  filename: "suite.txt",
  runs: [{ ...documentRun, id: "r-2", document_id: "d-2", filename: "suite.txt" }],
};

const found: SetFound = {
  files: [
    {
      run_id: "r-1",
      document_id: "d-1",
      filename: "histoire.txt",
      count: 1,
      passages: [{ span_id: "s-2", number: 2, source: "Le chat dort.", text: "The cat sleeps." }],
    },
    {
      run_id: "r-2",
      document_id: "d-2",
      filename: "suite.txt",
      count: 23,
      passages: [
        { span_id: "x-4", number: 4, source: "Un chat noir.", text: "A black cat." },
        { span_id: "x-9", number: 9, source: "Les chats.", text: "The cats." },
      ],
    },
  ],
};

function serve(docs: DocumentSummary[]): URL[] {
  const asked: URL[] = [];
  server.use(
    http.get("*/api/projects/p-1/documents", () => HttpResponse.json(docs)),
    http.get("*/api/runs/r-1/spans", ({ request }) => {
      const q = new URL(request.url).searchParams.get("q");
      const spans = q ? reviewSpans.filter((s) => s.source.includes(q)) : reviewSpans;
      return HttpResponse.json({ spans, total: spans.length, offset: 0, limit: 100 });
    }),
    http.get("*/api/runs/r-1/spans/:spanId", () => HttpResponse.json(spanDetail)),
    http.get("*/api/runs/r-1/found", ({ request }) => {
      asked.push(new URL(request.url));
      return HttpResponse.json(found);
    }),
  );
  return asked;
}

it("lists the other files of the set with what they hold, linked to each passage", async () => {
  const asked = serve([documentSummary, second]);
  renderAt(<DocumentView detail={complete} />, { path: "/t/p-1/r-1?q=chat&min_meaning=10" });
  const region = await screen.findByRole("region", { name: "Found in other files" });
  expect(asked[0]!.searchParams.get("q")).toBe("chat");
  expect(asked[0]!.searchParams.get("min_meaning")).toBe("10");
  // this file is the document itself: only the others are listed
  expect(within(region).queryByText("histoire.txt")).toBeNull();
  expect(within(region).getByRole("heading", { name: "suite.txt: 23 passages" })).toBeVisible();
  const link = within(region).getByRole("link", { name: /Passage 4/ });
  expect(link).toHaveAttribute("href", "/t/p-1/r-2?q=chat&min_meaning=10&passage=x-4");
  expect([...link.querySelectorAll("mark")].map((m) => m.textContent)).toEqual(["chat"]);
  expect(within(region).getByRole("link", { name: "Show all 23 in suite.txt" })).toHaveAttribute(
    "href",
    "/t/p-1/r-2?q=chat&min_meaning=10",
  );
});

it("says when no other file holds the search", async () => {
  serve([documentSummary, second]);
  server.use(
    http.get("*/api/runs/r-1/found", () => HttpResponse.json({ files: [found.files[0]!] })),
  );
  renderAt(<DocumentView detail={complete} />, { path: "/t/p-1/r-1?q=chat" });
  const region = await screen.findByRole("region", { name: "Found in other files" });
  expect(await within(region).findByText("Not found in the other files.")).toBeInTheDocument();
});

it("is not shown, nor asked for, in a set of one file", async () => {
  const asked = serve([documentSummary]);
  renderAt(<DocumentView detail={complete} />, { path: "/t/p-1/r-1?q=chat" });
  await screen.findByRole("table", { name: "Document" });
  await waitFor(() => expect(screen.queryByText("1 passage found.")).toBeInTheDocument());
  expect(screen.queryByRole("region", { name: "Found in other files" })).toBeNull();
  expect(asked).toEqual([]);
});

it("is not shown, nor asked for, on an earlier version of a file", async () => {
  const newer = { ...documentRun, id: "r-9", created_at: "2026-10-02T09:00:00Z" };
  const asked = serve([{ ...documentSummary, runs: [newer, documentRun] }, second]);
  renderAt(<DocumentView detail={complete} />, { path: "/t/p-1/r-1?q=chat" });
  await screen.findByRole("table", { name: "Document" });
  await waitFor(() => expect(screen.queryByText("1 passage found.")).toBeInTheDocument());
  expect(screen.queryByRole("region", { name: "Found in other files" })).toBeNull();
  expect(asked).toEqual([]);
});

it("is not shown without a search", async () => {
  const asked = serve([documentSummary, second]);
  renderAt(<DocumentView detail={complete} />, { path: "/t/p-1/r-1" });
  await screen.findByRole("table", { name: "Document" });
  expect(screen.queryByRole("region", { name: "Found in other files" })).toBeNull();
  expect(asked).toEqual([]);
});
