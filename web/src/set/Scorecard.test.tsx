import { screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { LanguageScorecard, RunScorecard, SetScorecard } from "../api/scorecard";
import { renderAt } from "../test/render";
import { server } from "../test/server";
import { ReviewSummary } from "./ReviewSummary";

const categories = [
  "accuracy/mistranslation",
  "accuracy/omission",
  "accuracy/addition",
  "terminology",
  "fluency",
  "style/register",
  "locale",
  "accuracy/not_a_translation",
] as const;

const none: Omit<RunScorecard, "run_id" | "filename" | "target_lang"> = {
  passages: 0,
  judged: 0,
  not_checked: 0,
  carried: 0,
  judged_words: 0,
  errors: categories.map((category) => ({ category, minor: 0, major: 0, critical: 0 })),
  minor: 0,
  major: 0,
  critical: 0,
  dismissed: 0,
  penalty_total: null,
  penalty_per_1000_words: null,
};

const story: RunScorecard = {
  ...none,
  run_id: "r-1",
  filename: "story.docx",
  target_lang: "es",
  passages: 30,
  judged: 28,
  not_checked: 2,
  judged_words: 400,
  errors: none.errors.map((e) =>
    e.category === "terminology"
      ? { ...e, major: 1 }
      : e.category === "accuracy/omission"
        ? { ...e, critical: 1, minor: 1 }
        : e,
  ),
  minor: 1,
  major: 1,
  critical: 1,
  dismissed: 3,
  penalty_total: 31,
  penalty_per_1000_words: 77.5,
};

const unchecked: RunScorecard = {
  ...none,
  run_id: "r-2",
  filename: "notes.txt",
  target_lang: "es",
  passages: 10,
  not_checked: 10,
};

const spanish: LanguageScorecard = {
  ...story,
  target_lang: "es",
  passages: 40,
  not_checked: 12,
  files: [story, unchecked],
};

const scorecard: SetScorecard = {
  project_id: "p-1",
  languages: [
    spanish,
    {
      ...none,
      target_lang: "de",
      passages: 5,
      not_checked: 5,
      files: [{ ...unchecked, run_id: "r-9", target_lang: "de", passages: 5, not_checked: 5 }],
    },
  ],
};

let requests = 0;

beforeEach(() => {
  requests = 0;
  server.use(
    http.get("*/api/projects/p-1/review-summary", () =>
      HttpResponse.json({ project_id: "p-1", languages: [] }),
    ),
    http.get("*/api/projects/p-1/scorecard", () => {
      requests += 1;
      return HttpResponse.json(scorecard);
    }),
  );
});

async function openDetails(lang: string, runId?: string) {
  const view = renderAt(<ReviewSummary projectId="p-1" lang={lang} runId={runId} />);
  expect(requests).toBe(0); // folded away: nothing loaded yet
  await view.user.click(screen.getByText("Technical details"));
  expect(await screen.findByRole("heading", { name: "Quality scorecard" })).toBeInTheDocument();
  return view;
}

it("says how many passages were carried over and not checked again (CGL-244)", async () => {
  server.use(
    http.get("*/api/projects/p-1/scorecard", () =>
      HttpResponse.json({ ...scorecard, languages: [{ ...spanish, carried: 1 }] }),
    ),
  );
  const { user } = renderAt(<ReviewSummary projectId="p-1" lang="es" runId="r-1" />);
  await user.click(screen.getByText("Technical details"));
  expect(
    await screen.findByText(
      "1 passage carried over from an earlier version of a file and not checked again; " +
        "it is left out of every figure here.",
    ),
  ).toBeVisible();
});

it("counts the checking model's errors by type and severity, with the penalty", async () => {
  await openDetails("es", "r-1");
  expect(
    await screen.findByText(/found by the checking model, not by a human evaluation/),
  ).toBeInTheDocument();
  expect(
    screen.getByText(/Penalty: 77\.5 per 1,000 checked words of the original \(31 in all\)/),
  ).toHaveTextContent("A minor error counts 1, a major one 5 and a critical one 25.");
  expect(screen.getByText(/12 of 40 passages not checked by the checking model/)).toBeVisible();
  expect(
    screen.getByText("3 errors left out because a reviewer marked them “not a problem”."),
  ).toBeVisible();
  const errors = screen.getByRole("table", { name: "Errors by type" });
  // the types in plain words, never the codes
  expect(errors).not.toHaveTextContent("terminology");
  const term = within(errors).getByRole("row", { name: /Wrong term/ });
  expect(
    within(term)
      .getAllByRole("cell")
      .map((c) => c.textContent),
  ).toEqual(["0", "1", "0"]);
  const omitted = within(errors).getByRole("row", { name: /Something left out/ });
  expect(
    within(omitted)
      .getAllByRole("cell")
      .map((c) => c.textContent),
  ).toEqual(["1", "0", "1"]);
  const files = screen.getByRole("table", { name: "Scorecard by file" });
  const first = within(files).getByRole("row", { name: /story\.docx/ });
  expect(first).toHaveTextContent("77.5 per 1,000 checked words");
  // a file nobody checked has no penalty figure, never 0
  const second = within(files).getByRole("row", { name: /notes\.txt/ });
  expect(
    within(second)
      .getAllByRole("cell")
      .map((c) => c.textContent),
  ).toEqual(["0", "None: not checked", "10"]);
  expect(
    screen.getByRole("link", { name: "Download the scorecard as a spreadsheet (CSV)" }),
  ).toHaveAttribute("href", "/api/projects/p-1/scorecard.csv?target_lang=es");
  expect(screen.getByRole("link", { name: "Download this file's scorecard only" })).toHaveAttribute(
    "href",
    "/api/runs/r-1/scorecard.csv",
  );
});

it("shows no penalty at all when the checking model checked nothing", async () => {
  await openDetails("DE", undefined);
  expect(
    await screen.findByText("The checking model didn't check any passage, so there is no penalty."),
  ).toBeInTheDocument();
  expect(screen.queryByText(/Penalty:/)).not.toBeInTheDocument();
  expect(screen.queryByRole("table", { name: "Errors by type" })).not.toBeInTheDocument();
  expect(screen.queryByText(/left out because a reviewer/)).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: /this file's scorecard/ })).not.toBeInTheDocument();
});

it("shows a penalty total alone when the checked passages have no words", async () => {
  const wordless = { ...story, judged_words: 0, penalty_per_1000_words: null, not_checked: 0 };
  server.use(
    http.get("*/api/projects/p-1/scorecard", () =>
      HttpResponse.json({
        project_id: "p-1",
        languages: [{ ...wordless, files: [wordless], dismissed: 1 }],
      }),
    ),
  );
  await openDetails("es", "r-1");
  expect(await screen.findByText(/^Penalty: 31\./)).toBeInTheDocument();
  expect(
    screen.getByText("1 error left out because a reviewer marked it “not a problem”."),
  ).toBeVisible();
  expect(screen.queryByText(/not checked by the checking model/)).not.toBeInTheDocument();
});

it("says when a language has nothing to score yet", async () => {
  await openDetails("fr");
  expect(await screen.findByText("No passages to score yet.")).toBeInTheDocument();
});

it("shows why the scorecard could not be loaded", async () => {
  server.use(
    http.get("*/api/projects/p-1/scorecard", () =>
      HttpResponse.json(
        { detail: "only an administrator can see or change this" },
        { status: 403 },
      ),
    ),
  );
  await openDetails("es", "r-1");
  expect(await screen.findByRole("alert")).toBeInTheDocument();
});
