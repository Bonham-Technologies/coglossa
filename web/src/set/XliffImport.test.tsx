import { screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { RunDetail, XliffImport } from "../api/types";
import { runDetail } from "../test/fixtures";
import { nodeFormData } from "../test/node-web";
import { renderAt } from "../test/render";
import { server } from "../test/server";
import { DownloadMenu } from "./SetHeader";
import { xliffSummary } from "./XliffImport";

const complete: RunDetail = {
  ...runDetail,
  run: { ...runDetail.run, id: "r-1", state: "complete", finished_at: "2026-10-01T09:05:00Z" },
  progress: { ...runDetail.progress, run_id: "r-1", state: "complete" },
  report_available: true,
};

const xlf = () => new File(["<xliff/>"], "story.en.xlf", { type: "application/xliff+xml" });

let uploaded: File[];

beforeEach(async () => {
  uploaded = [];
  vi.stubGlobal("FormData", await nodeFormData());
  server.use(http.get("*/api/runs/r-1", () => HttpResponse.json(complete)));
});
afterEach(() => vi.unstubAllGlobals());

function answer(response: () => Response) {
  server.use(
    http.post("*/api/runs/r-1/imports/xliff", async ({ request }) => {
      uploaded.push((await request.formData()).get("file") as File);
      return response();
    }),
  );
}

async function openDialog() {
  const view = renderAt(<DownloadMenu runId="r-1" />);
  await view.user.click(await screen.findByRole("button", { name: "Download" }));
  await view.user.click(
    screen.getByRole("menuitem", { name: "Bring back edits from a translation tool…" }),
  );
  return { ...view, dialog: screen.getByRole("dialog", { name: /Bring back edits/ }) };
}

it("uploads an edited file and says what was saved and what was not", async () => {
  const result: XliffImport = {
    changed: 2,
    unchanged: 5,
    refused: [
      {
        span_id: "s-4",
        number: 4,
        code: "passage_changed",
        text: "Chapter I",
        current_text: "Chapter 1",
      },
    ],
  };
  answer(() => HttpResponse.json(result));
  const { user, dialog } = await openDialog();
  await user.upload(within(dialog).getByLabelText("Choose an XLIFF file"), xlf());
  expect(await within(dialog).findByText(/Saved your changes to 2 passages/)).toHaveTextContent(
    "Saved your changes to 2 passages. 5 passages stayed as they were.",
  );
  expect(uploaded.map((f) => f.name)).toEqual(["story.en.xlf"]);
  expect(within(dialog).getByText(/someone changed this passage here/)).toBeInTheDocument();
  expect(within(dialog).getByRole("list")).toHaveTextContent(
    "Passage 4: yours “Chapter I”, now “Chapter 1”",
  );
  expect(dialog).not.toHaveTextContent("passage_changed");
  expect(within(dialog).queryByRole("button", { name: "Close" })).toBeNull();
  expect(within(dialog).getByRole("button", { name: "Choose another file…" })).toBeEnabled();
  await user.click(within(dialog).getByRole("button", { name: "Done" }));
  expect(screen.queryByText(/Saved your changes/)).not.toBeInTheDocument();
});

it("shows why a file was refused in plain words", async () => {
  answer(() =>
    HttpResponse.json(
      { detail: "This file was downloaded from a different translation." },
      { status: 422 },
    ),
  );
  const { user, dialog } = await openDialog();
  await user.upload(within(dialog).getByLabelText("Choose an XLIFF file"), xlf());
  expect(await within(dialog).findByRole("alert")).toHaveTextContent(
    "This file can't be used: This file was downloaded from a different translation.",
  );
  expect(within(dialog).getByRole("button", { name: "Choose another file…" })).toBeEnabled();
});

it("summarises a file with no changes", () => {
  expect(xliffSummary({ changed: 0, unchanged: 3, refused: [] })).toBe(
    "Nothing to save: the file has no changes.",
  );
  expect(xliffSummary({ changed: 1, unchanged: 0, refused: [] })).toBe(
    "Saved your changes to 1 passage.",
  );
  const refused = {
    span_id: "s-1",
    number: 1,
    code: "passage_changed" as const,
    text: "Chapter I",
    current_text: "Chapter 1",
  };
  expect(xliffSummary({ changed: 0, unchanged: 2, refused: [refused] })).toBe(
    "None of your changes were saved.",
  );
});

it("says a passage left as written was not saved, apart from one someone changed here", async () => {
  const result: XliffImport = {
    changed: 0,
    unchanged: 1,
    refused: [
      {
        span_id: "s-2",
        number: 2,
        code: "kept_as_written",
        text: "print('salut') EDIT",
        current_text: "print('salut')",
      },
    ],
  };
  answer(() => HttpResponse.json(result));
  const { user, dialog } = await openDialog();
  await user.upload(within(dialog).getByLabelText("Choose an XLIFF file"), xlf());
  expect(await within(dialog).findByText(/this passage is left as written/)).toBeInTheDocument();
  expect(within(dialog).queryByText(/someone changed/)).not.toBeInTheDocument();
  expect(within(dialog).getByRole("list")).toHaveTextContent(
    "Passage 2: yours “print('salut') EDIT”, still “print('salut')”",
  );
});

it("says a passage being translated again was not saved (CGL-286)", async () => {
  const result: XliffImport = {
    changed: 0,
    unchanged: 1,
    refused: [
      {
        span_id: "s-2",
        number: 2,
        code: "being_translated",
        text: "The cat sleeps on.",
        current_text: "The cat sleeps.",
      },
    ],
  };
  answer(() => HttpResponse.json(result));
  const { user, dialog } = await openDialog();
  await user.upload(within(dialog).getByLabelText("Choose an XLIFF file"), xlf());
  expect(
    await within(dialog).findByText(/this passage is being translated again from a corrected/),
  ).toBeInTheDocument();
  expect(within(dialog).queryByText(/someone changed|left as written/)).not.toBeInTheDocument();
  expect(within(dialog).getByRole("list")).toHaveTextContent(
    "Passage 2: yours “The cat sleeps on.”",
  );
});
