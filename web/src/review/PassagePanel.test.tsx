import { QueryObserver } from "@tanstack/react-query";
import { screen, waitFor, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { projectKeys } from "../api/projects";
import type { SpanDetail } from "../api/types";
import {
  documentRun,
  documentSummary,
  guideView,
  progress,
  runSummary,
  spanDetail,
} from "../test/fixtures";
import { renderAt } from "../test/render";
import { server } from "../test/server";
import { RunLanguages } from "./languages";
import {
  CHANGED,
  CHANGED_STILL_OPEN,
  CHECKED,
  FORMATTING_WILL_GO,
  PassagePanel,
  PAST_MATCHES,
  SPLIT_DIFFERENTLY,
} from "./PassagePanel";

const resolved: SpanDetail = {
  ...spanDetail,
  flags: spanDetail.flags.map((f) => ({ ...f, status: "accepted" as const })),
};

function renderPanel(prefill = "") {
  const onNext = vi.fn();
  const onClose = vi.fn();
  const view = renderAt(
    <RunLanguages.Provider value={{ source: "fr", target: "en" }}>
      <PassagePanel
        runId="r-1"
        projectId="p-1"
        spanId="s-2"
        prefill={prefill}
        onNext={onNext}
        onClose={onClose}
      />
    </RunLanguages.Provider>,
  );
  return { ...view, onNext, onClose };
}

const accepted: string[] = [];

beforeEach(() => {
  accepted.length = 0;
  server.use(
    http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(spanDetail)),
    http.post("*/api/runs/r-1/spans/s-2/accept", () => {
      accepted.push("s-2");
      return HttpResponse.json(resolved);
    }),
  );
});

it("explains each open flag in plain words", async () => {
  renderPanel();
  const panel = await screen.findByRole("complementary", { name: "Passage 2" });
  expect(
    within(panel).getByRole("heading", { name: "Passage 2 · worth a look" }),
  ).toBeInTheDocument();
  const why = within(panel).getByRole("region", { name: "Why it's flagged" });
  expect(why).toHaveTextContent("The meaning may have shifted");
  expect(why).toHaveTextContent("Meaning score 55.0 is below the 72 threshold.");
  expect(why).toHaveTextContent("The translators disagreed");
  expect(why).not.toHaveTextContent("low_meaning");
});

it("words a below-threshold flag in plain terms, with the judge's note", async () => {
  const flagged: SpanDetail = {
    ...spanDetail,
    flags: [
      {
        id: 21,
        code: "low_meaning",
        status: "open",
        explanation: "Meaning score 61.9 is below the 86 threshold. Wrong tense.",
        evidence: {
          meaning: 61.9,
          threshold: 86,
          judge_errors: [
            { category: "accuracy", severity: "minor", excerpt: "", explanation: "Minor slip." },
            {
              category: "accuracy",
              severity: "critical",
              excerpt: "",
              explanation: "Wrong tense.",
            },
          ],
        },
        dismiss_reason: null,
      },
    ],
  };
  server.use(http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(flagged)));
  renderPanel();
  const why = await screen.findByRole("region", { name: "Why it's flagged" });
  const sentence = within(why).getByText(
    "The checker rated the meaning 62 out of 100; passages under 86 get a second look.",
  );
  expect(sentence.tagName).toBe("P");
  const note = within(why).getByText("Wrong tense.");
  expect(note.tagName).toBe("P");
  expect(sentence.compareDocumentPosition(note) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(why).not.toHaveTextContent("Minor slip.");
  expect(why).not.toHaveTextContent(/threshold/i);
  expect(why).not.toHaveTextContent("61.9");
});

it("explains a number that doesn't match the original in plain words", async () => {
  const explanation =
    "The numbers don't match the original: the original has 1,200; the translation has 1 300. " +
    "Check the numbers, dates and amounts in this passage.";
  const flagged: SpanDetail = {
    ...spanDetail,
    flags: [
      {
        id: 22,
        code: "number_mismatch",
        status: "open",
        explanation,
        evidence: { source: ["1,200"], target: ["1 300"] },
        dismiss_reason: null,
      },
    ],
  };
  server.use(http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(flagged)));
  renderPanel();
  const why = await screen.findByRole("region", { name: "Why it's flagged" });
  expect(why).toHaveTextContent("A number doesn't match the original");
  expect(why).toHaveTextContent(explanation);
  expect(why).not.toHaveTextContent("number_mismatch");
});

it("says in plain words when a passage may not have been translated", async () => {
  const explanation =
    "This passage may not have been translated: the translation is mostly in Latin script, " +
    "but Amharic is written in Ethiopic script. Check that it is in the right language.";
  const flagged: SpanDetail = {
    ...spanDetail,
    flags: [
      {
        id: 23,
        code: "untranslated",
        status: "open",
        explanation,
        evidence: {
          rule: "script",
          source: "Il pleut.",
          translation: "it rains all day long",
          script: "Latn",
          expected: ["Ethi"],
        },
        dismiss_reason: null,
      },
    ],
  };
  server.use(http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(flagged)));
  renderPanel();
  const why = await screen.findByRole("region", { name: "Why it's flagged" });
  expect(why).toHaveTextContent("This passage may not have been translated");
  expect(why).toHaveTextContent(explanation);
  expect(why).not.toHaveTextContent("untranslated");
  expect(why).not.toHaveTextContent("Latn");
});

it("explains a changed web address in plain words", async () => {
  const explanation =
    "A web address was changed: the original has https://example.com/a; the translation has " +
    "https://example.com/b. Web addresses, email addresses, placeholders and code must be " +
    "copied exactly as they are.";
  const flagged: SpanDetail = {
    ...spanDetail,
    flags: [
      {
        id: 24,
        code: "literal_mismatch",
        status: "open",
        explanation,
        evidence: {
          changed: [
            { kind: "link", source: "https://example.com/a", translation: "https://example.com/b" },
          ],
          missing: [],
        },
        dismiss_reason: null,
      },
    ],
  };
  server.use(http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(flagged)));
  renderPanel();
  const why = await screen.findByRole("region", { name: "Why it's flagged" });
  expect(why).toHaveTextContent("A link, email or placeholder was changed");
  expect(why).toHaveTextContent(explanation);
  expect(why).not.toHaveTextContent("literal_mismatch");
});

it("names a term the guide says to avoid in plain words", async () => {
  // CGL-147
  const explanation =
    "This passage uses a term the guide says to avoid: “kitty” for “chat”, where the guide " +
    "asks for “cat”.";
  const flagged: SpanDetail = {
    ...spanDetail,
    flags: [
      {
        id: 25,
        code: "avoided_term",
        status: "open",
        explanation,
        evidence: {
          source: "Le chat dort.",
          translation: "The kitty sleeps.",
          terms: [{ term: "chat", rendering: "cat", avoid: ["kitty"] }],
        },
        dismiss_reason: null,
      },
    ],
  };
  server.use(http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(flagged)));
  renderPanel();
  const why = await screen.findByRole("region", { name: "Why it's flagged" });
  expect(why).toHaveTextContent("This passage uses a term the guide says to avoid");
  expect(why).toHaveTextContent(explanation);
  expect(why).not.toHaveTextContent("avoided_term");
});

it("says why a passage marked not to translate was left as written", async () => {
  const kept: SpanDetail = { ...spanDetail, flags: [], kept: "no_translate" };
  server.use(http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(kept)));
  renderPanel();
  expect(
    await screen.findByText(
      "The original marks this text not to be translated, so it was left as written.",
    ),
  ).toHaveAttribute("role", "note");
  expect(screen.queryByText("Nothing to check here.")).not.toBeInTheDocument();
  expect(document.body).not.toHaveTextContent("no_translate");
});

it("says in plain words that a passage describes a picture", async () => {
  // CGL-197
  const picture: SpanDetail = { ...spanDetail, picture_description: true };
  server.use(http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(picture)));
  renderPanel();
  expect(
    await screen.findByText(
      "This describes a picture. Screen readers read it aloud in place of the picture, so it is translated too.",
    ),
  ).toHaveAttribute("role", "note");
  expect(document.body).not.toHaveTextContent("alt_text");
  expect(document.body).not.toHaveTextContent("picture_description");
});

it("says in plain words that a passage is a chart's or a diagram's text", async () => {
  // CGL-201
  const chart: SpanDetail = { ...spanDetail, chart_text: true };
  server.use(http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(chart)));
  renderPanel();
  expect(await screen.findByText(/This is text in a chart/)).toHaveAttribute("role", "note");
  expect(screen.queryByText(/This is text in a diagram/)).not.toBeInTheDocument();
  expect(document.body).not.toHaveTextContent("chart_text");
});

it("says in plain words that a passage is a diagram's text", async () => {
  // CGL-201
  const diagram: SpanDetail = { ...spanDetail, diagram_text: true };
  server.use(http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(diagram)));
  renderPanel();
  expect(await screen.findByText(/This is text in a diagram \(SmartArt\)/)).toHaveAttribute(
    "role",
    "note",
  );
  expect(document.body).not.toHaveTextContent("diagram_text");
});

it("says in plain words that a passage is a comment", async () => {
  // CGL-202
  const comment: SpanDetail = { ...spanDetail, comment: true };
  server.use(http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(comment)));
  renderPanel();
  expect(
    await screen.findByText(
      "This is a comment someone left on the file, not part of its text. It is translated too.",
    ),
  ).toHaveAttribute("role", "note");
  expect(document.body).not.toHaveTextContent("describes a picture");
});

it("says in plain words when the original matches a translation approved before", async () => {
  // CGL-92
  const before: SpanDetail = { ...spanDetail, approved_before: "The cat sleeps." };
  server.use(http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(before)));
  renderPanel();
  expect(
    await screen.findByText(/This original was translated before, and that translation was/),
  ).toHaveAttribute("role", "note");
  expect(screen.getByRole("note")).toHaveTextContent(
    "This original was translated before, and that translation was approved: “The cat sleeps.”",
  );
  expect(document.body).not.toHaveTextContent("approved_before");
});

describe("a passage with a translation approved before (CGL-207)", () => {
  const past = "The cat is asleep by the window.";
  const different: SpanDetail = { ...spanDetail, approved_before: past };

  it("uses the approved translation as an edit, and marks the passage checked", async () => {
    let sent: unknown;
    server.use(
      http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(different)),
      http.post("*/api/runs/r-1/spans/s-2/edit", async ({ request }) => {
        sent = await request.json();
        return HttpResponse.json({ ...different, text: past });
      }),
      http.post("*/api/runs/r-1/spans/s-2/accept", () => {
        accepted.push("s-2");
        return HttpResponse.json({ ...different, text: past, flags: resolved.flags });
      }),
    );
    const { user } = renderPanel();
    expect(await screen.findByRole("note")).toHaveTextContent(
      `that translation was approved: “${past}”`,
    );
    await user.click(screen.getByRole("button", { name: "Use this translation" }));
    // the same announcement as any other edit
    expect(await screen.findByRole("status")).toHaveTextContent(CHANGED);
    expect(sent).toEqual({ text: past, reason: null, base: spanDetail.text });
    expect(accepted).toEqual(["s-2"]);
    // the passage now reads the approved translation, so the button goes and focus moves on
    expect(screen.getByRole("note")).toHaveTextContent(PAST_MATCHES);
    expect(screen.queryByRole("button", { name: "Use this translation" })).toBeNull();
    expect(screen.getByRole("button", { name: "Next to check →" })).toHaveFocus();
  });

  it("says so, and saves nothing, when someone else changed the passage first", async () => {
    server.use(
      http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(different)),
      http.post("*/api/runs/r-1/spans/s-2/edit", () => changed("Their cat naps.")),
    );
    const { user } = renderPanel();
    await user.click(await screen.findByRole("button", { name: "Use this translation" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Someone else changed this passage");
    expect(alert).toHaveTextContent("Their cat naps.");
    expect(alert).not.toHaveTextContent("passage_changed");
    expect(accepted).toEqual([]);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("says before using it that the passage's formatting will go, as Edit does", async () => {
    server.use(
      http.get("*/api/runs/r-1/spans/s-2", () =>
        HttpResponse.json({ ...different, formatted_text: spanDetail.text, candidates: [] }),
      ),
    );
    renderPanel();
    const use = await screen.findByRole("button", { name: "Use this translation" });
    expect(use).toHaveAccessibleDescription(FORMATTING_WILL_GO);
    expect(screen.getByText(FORMATTING_WILL_GO)).toHaveAttribute("role", "note");
  });

  it("says nothing about formatting a passage has already lost", async () => {
    server.use(
      http.get("*/api/runs/r-1/spans/s-2", () =>
        HttpResponse.json({ ...different, formatted_text: `${spanDetail.text} Before.` }),
      ),
    );
    renderPanel();
    const use = await screen.findByRole("button", { name: "Use this translation" });
    expect(use).not.toHaveAccessibleDescription();
    expect(screen.queryByText(FORMATTING_WILL_GO)).not.toBeInTheDocument();
  });

  it("says the passage already matches, with no button, when the texts are the same", async () => {
    const same: SpanDetail = { ...spanDetail, approved_before: spanDetail.text };
    server.use(http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(same)));
    renderPanel();
    const note = await screen.findByRole("note");
    expect(note).toHaveTextContent(PAST_MATCHES);
    expect(note).not.toHaveTextContent("“");
    expect(screen.queryByRole("button", { name: "Use this translation" })).toBeNull();
  });
});

it("uses a better version and marks the passage checked", async () => {
  let chosen: unknown;
  server.use(
    http.post("*/api/runs/r-1/spans/s-2/use-candidate", async ({ request }) => {
      chosen = await request.json();
      return HttpResponse.json({ ...spanDetail, text: "The cat is asleep. It rains." });
    }),
  );
  const { user } = renderPanel();
  const versions = await screen.findByRole("region", { name: "Better versions" });
  expect(within(versions).getByText("The cat is asleep. It rains.")).toHaveAttribute("lang", "en");
  await user.click(within(versions).getByRole("button", { name: "Use version 1" }));
  expect(await screen.findByRole("status")).toHaveTextContent(CHANGED);
  expect(chosen).toEqual({ translator: "contextual", base: spanDetail.text });
  expect(accepted).toEqual(["s-2"]);
});

it("says before using a version that the passage's formatting will go (CGL-231)", async () => {
  server.use(
    http.get("*/api/runs/r-1/spans/s-2", () =>
      HttpResponse.json({ ...spanDetail, formatted_text: spanDetail.text }),
    ),
  );
  renderPanel();
  const versions = await screen.findByRole("region", { name: "Better versions" });
  const use = within(versions).getByRole("button", { name: "Use version 1" });
  expect(use).toHaveAccessibleDescription(FORMATTING_WILL_GO);
  expect(within(versions).getAllByText(FORMATTING_WILL_GO)).toHaveLength(1);
  expect(within(versions).getByText(FORMATTING_WILL_GO)).toHaveAttribute("role", "note");
});

it("says nothing about formatting when a passage has already lost it (CGL-231)", async () => {
  server.use(
    http.get("*/api/runs/r-1/spans/s-2", () =>
      HttpResponse.json({ ...spanDetail, formatted_text: `${spanDetail.text} Before.` }),
    ),
  );
  renderPanel();
  const versions = await screen.findByRole("region", { name: "Better versions" });
  const use = within(versions).getByRole("button", { name: "Use version 1" });
  expect(use).not.toHaveAccessibleDescription();
  expect(screen.queryByText(FORMATTING_WILL_GO)).not.toBeInTheDocument();
});

it("offers each version as the server would write it, and only those it accepts", async () => {
  // CGL-44: pieces arrive out of order and padded; some do not line up with the passage
  const piece = (translator: string, start: string, end: string, text: string) => ({
    translator,
    model: "m",
    chunk_id: "c-1",
    start,
    end,
    text,
    notes: "",
  });
  const detail: SpanDetail = {
    ...spanDetail,
    text: "The cat sleeps, it rains.",
    candidates: [
      piece("late", "s3", "s3", "  It rains.\n"),
      piece("short", "s2", "s2", "The cat naps."),
      piece("late", "s2", "s2", "\tThe cat sleeps. "),
      piece("blank", "s2", "s3", " \u0001 "),
    ],
  };
  let chosen: unknown;
  server.use(
    http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(detail)),
    http.post("*/api/runs/r-1/spans/s-2/use-candidate", async ({ request }) => {
      chosen = await request.json();
      return HttpResponse.json({ ...resolved, text: "The cat sleeps. It rains." });
    }),
  );
  const { user } = renderPanel();
  const versions = await screen.findByRole("region", { name: "Better versions" });
  const items = within(versions).getAllByRole("listitem");
  expect(items.map((li) => li.querySelector("p")?.textContent)).toEqual([
    "The cat sleeps. It rains.",
    "The cat naps.",
  ]);
  expect(within(versions).getByRole("button", { name: "Use version 1" })).toBeEnabled();
  const split = within(versions).getByRole("button", { name: "Use version 2" });
  expect(split).toBeDisabled();
  expect(split).toHaveAccessibleDescription(SPLIT_DIFFERENTLY);
  await user.click(within(versions).getByRole("button", { name: "Use version 1" }));
  expect(await screen.findByRole("status")).toHaveTextContent(CHANGED);
  expect(chosen).toEqual({ translator: "late", base: detail.text });
});

it("offers a text once when two versions read the same, usable if either is", async () => {
  const piece = (translator: string, start: string, end: string, text: string) => ({
    translator,
    model: "m",
    chunk_id: "c-1",
    start,
    end,
    text,
    notes: "",
  });
  const detail: SpanDetail = {
    ...spanDetail,
    text: "The cat is asleep. It rains.",
    candidates: [
      piece("split", "s2", "s2", "The cat sleeps. It rains."),
      // the version before a correction (CGL-159), the same as a translator's
      piece("reviewer", "s2", "s3", "The cat sleeps. It rains."),
      piece("other", "s2", "s3", "The cat naps. It rains."),
      piece("again", "s2", "s3", "The cat naps. It rains."),
    ],
  };
  let chosen: unknown;
  server.use(
    http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(detail)),
    http.post("*/api/runs/r-1/spans/s-2/use-candidate", async ({ request }) => {
      chosen = await request.json();
      return HttpResponse.json({ ...resolved, text: "The cat sleeps. It rains." });
    }),
  );
  const { user } = renderPanel();
  const versions = await screen.findByRole("region", { name: "Better versions" });
  const items = within(versions).getAllByRole("listitem");
  expect(items.map((li) => li.querySelector("p")?.textContent)).toEqual([
    "The cat sleeps. It rains.",
    "The cat naps. It rains.",
  ]);
  await user.click(within(versions).getByRole("button", { name: "Use version 1" }));
  expect(await screen.findByRole("status")).toHaveTextContent(CHANGED);
  expect(chosen).toEqual({ translator: "reviewer", base: detail.text });
});

it("offers no versions when the only other one has no words once cleaned", async () => {
  const blank = { ...spanDetail.candidates[2]!, translator: "blank", text: " \u0001 \u000b" };
  server.use(
    http.get("*/api/runs/r-1/spans/s-2", () =>
      HttpResponse.json({
        ...spanDetail,
        candidates: [...spanDetail.candidates.slice(0, 2), blank],
      }),
    ),
  );
  renderPanel();
  await screen.findByRole("complementary", { name: "Passage 2" });
  expect(screen.queryByRole("region", { name: "Better versions" })).not.toBeInTheDocument();
});

it("offers no other translator's version for a translation made elsewhere (CGL-145)", async () => {
  server.use(
    http.get("*/api/runs/r-1/spans/s-2", () =>
      HttpResponse.json({ ...spanDetail, chosen_from: "elsewhere", candidates: [] }),
    ),
  );
  renderPanel();
  await screen.findByRole("complementary", { name: "Passage 2" });
  expect(screen.queryByRole("region", { name: "Better versions" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^Use version/ })).toBeNull();
  expect(screen.getByRole("button", { name: "Edit" })).toBeInTheDocument();
});

it("saves an edit, and says so when marking it checked fails", async () => {
  let sent: unknown;
  server.use(
    http.post("*/api/runs/r-1/spans/s-2/edit", async ({ request }) => {
      sent = await request.json();
      return HttpResponse.json({ ...spanDetail, text: "The cat is asleep." });
    }),
    http.post("*/api/runs/r-1/spans/s-2/accept", () =>
      HttpResponse.json({ detail: "busy" }, { status: 503 }),
    ),
  );
  const { user } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  const box = screen.getByLabelText("Your translation");
  expect(box).toHaveAttribute("lang", "en");
  await user.clear(box);
  await user.type(box, "The cat is asleep.");
  await user.click(screen.getByRole("button", { name: "Save edit" }));
  expect(await screen.findByRole("status")).toHaveTextContent(CHANGED_STILL_OPEN);
  expect(sent).toEqual({ text: "The cat is asleep.", reason: null, base: spanDetail.text });
});

const changed = (current: string) =>
  HttpResponse.json(
    { detail: "someone else changed this passage", code: "passage_changed", current_text: current },
    { status: 409 },
  );

it("shows another reviewer's save and lets the reviewer keep their own edit", async () => {
  // CGL-36: the first save started from text someone else has changed since
  const sent: unknown[] = [];
  server.use(
    http.post("*/api/runs/r-1/spans/s-2/edit", async ({ request }) => {
      const body = (await request.json()) as { text: string; base: string };
      sent.push(body);
      return body.base === "Their cat naps."
        ? HttpResponse.json({ ...spanDetail, text: body.text })
        : changed("Their cat naps.");
    }),
  );
  const { user } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  const box = screen.getByLabelText("Your translation");
  await user.clear(box);
  await user.type(box, "My cat sleeps.");
  await user.click(screen.getByRole("button", { name: "Save edit" }));
  const clash = await screen.findByRole("region", { name: "Someone else changed this passage" });
  expect(clash).toHaveTextContent("Their cat naps.");
  expect(clash).not.toHaveTextContent("passage_changed");
  expect(screen.getByLabelText("Your translation")).toHaveValue("My cat sleeps.");
  expect(screen.getByRole("button", { name: "Save edit" })).toBeDisabled();
  expect(accepted).toEqual([]);
  await user.click(within(clash).getByRole("button", { name: "Keep my version" }));
  expect(await screen.findByRole("status")).toHaveTextContent(CHANGED);
  expect(sent).toEqual([
    { text: "My cat sleeps.", reason: null, base: spanDetail.text },
    { text: "My cat sleeps.", reason: null, base: "Their cat naps." },
  ]);
  expect(screen.queryByLabelText("Your translation")).not.toBeInTheDocument();
});

it("takes the other reviewer's version instead of saving over it", async () => {
  let edits = 0;
  let fetches = 0;
  server.use(
    http.get("*/api/runs/r-1/spans/s-2", () => {
      fetches += 1;
      return HttpResponse.json(
        fetches === 1 ? spanDetail : { ...spanDetail, text: "Their cat naps." },
      );
    }),
    http.post("*/api/runs/r-1/spans/s-2/edit", () => {
      edits += 1;
      return changed("Their cat naps.");
    }),
  );
  const { user } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.type(screen.getByLabelText("Your translation"), " Mine.");
  await user.click(screen.getByRole("button", { name: "Save edit" }));
  const clash = await screen.findByRole("region", { name: "Someone else changed this passage" });
  await user.click(within(clash).getByRole("button", { name: "Use their version" }));
  expect(screen.queryByLabelText("Your translation")).not.toBeInTheDocument();
  expect(edits).toBe(1);
  await waitFor(() => expect(fetches).toBeGreaterThan(1));
  await user.click(screen.getByRole("button", { name: "Edit" }));
  expect(screen.getByLabelText("Your translation")).toHaveValue("Their cat naps.");
});

it("says so when another reviewer changed the passage before a version was picked", async () => {
  server.use(http.post("*/api/runs/r-1/spans/s-2/use-candidate", () => changed("Their cat naps.")));
  const { user } = renderPanel();
  const versions = await screen.findByRole("region", { name: "Better versions" });
  await user.click(within(versions).getByRole("button", { name: "Use version 1" }));
  const alert = await within(versions).findByRole("alert");
  expect(alert).toHaveTextContent("Someone else changed this passage");
  expect(alert).toHaveTextContent("Their cat naps.");
  expect(accepted).toEqual([]);
});

it("says in plain words when an edit is too long to save (CGL-69)", async () => {
  const tooLong = "This passage is too long: keep it to 20,000 characters or fewer.";
  server.use(
    http.post("*/api/runs/r-1/spans/s-2/edit", () =>
      HttpResponse.json(
        { detail: [{ type: "too_long", loc: ["body", "text"], msg: tooLong }] },
        { status: 422 },
      ),
    ),
  );
  const { user } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.type(screen.getByLabelText("Your translation"), " Mine.");
  await user.click(screen.getByRole("button", { name: "Save edit" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(new RegExp(`^${tooLong}$`));
  expect(screen.getByLabelText("Your translation")).toBeInTheDocument();
  expect(accepted).toEqual([]);
});

it("saves an edit and marks the passage checked", async () => {
  server.use(
    http.post("*/api/runs/r-1/spans/s-2/edit", () =>
      HttpResponse.json({ ...spanDetail, text: "The cat is asleep." }),
    ),
  );
  const { user } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.type(screen.getByLabelText("Your translation"), " Mine.");
  await user.click(screen.getByRole("button", { name: "Save edit" }));
  expect(await screen.findByRole("status")).toHaveTextContent(CHANGED);
  expect(screen.getByRole("status")).not.toHaveTextContent("still marked");
  expect(accepted).toEqual(["s-2"]);
});

it("says before saving that a change drops the passage's formatting (CGL-169)", async () => {
  server.use(
    http.get("*/api/runs/r-1/spans/s-2", () =>
      HttpResponse.json({ ...spanDetail, formatted_text: spanDetail.text, candidates: [] }),
    ),
  );
  const { user } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  expect(screen.queryByText(FORMATTING_WILL_GO)).not.toBeInTheDocument();
  const box = screen.getByLabelText("Your translation");
  await user.type(box, " Mine.");
  const notice = screen.getByText(FORMATTING_WILL_GO);
  expect(notice).toHaveAttribute("role", "note");
  expect(FORMATTING_WILL_GO).not.toMatch(/mark|span|flag|format_/i);
  // back to the exact text the formatting was made for: nothing is lost
  await user.clear(box);
  await user.type(box, spanDetail.text);
  expect(screen.queryByText(FORMATTING_WILL_GO)).not.toBeInTheDocument();
});

it("says nothing about formatting a passage has already lost", async () => {
  server.use(
    http.get("*/api/runs/r-1/spans/s-2", () =>
      HttpResponse.json({ ...spanDetail, formatted_text: `${spanDetail.text} Before.` }),
    ),
  );
  const { user } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.type(screen.getByLabelText("Your translation"), " Mine.");
  expect(screen.queryByText(FORMATTING_WILL_GO)).not.toBeInTheDocument();
});

it("says nothing about formatting when the passage has none", async () => {
  const { user } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.type(screen.getByLabelText("Your translation"), " Mine.");
  expect(screen.queryByText(FORMATTING_WILL_GO)).not.toBeInTheDocument();
});

it("does not mark a passage checked again when the change already resolved its flags", async () => {
  server.use(
    http.post("*/api/runs/r-1/spans/s-2/edit", () =>
      HttpResponse.json({ ...resolved, text: "The cat is asleep." }),
    ),
  );
  const { user } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.type(screen.getByLabelText("Your translation"), " Mine.");
  await user.click(screen.getByRole("button", { name: "Save edit" }));
  expect(await screen.findByRole("status")).toHaveTextContent(CHANGED);
  expect(accepted).toEqual([]);
});

it("fetches the sidebar's list of sets again after a review action", async () => {
  let lists = 0;
  server.use(
    http.get("*/api/projects", () => {
      lists += 1;
      return HttpResponse.json([]);
    }),
  );
  const { user, queryClient } = renderPanel();
  // the sidebar is what watches the list; an observer stands in for it
  const watcher = new QueryObserver(queryClient, {
    queryKey: projectKeys.all,
    queryFn: async () => (await fetch("/api/projects")).json(),
  });
  const stop = watcher.subscribe(() => undefined);
  await waitFor(() => expect(lists).toBe(1));
  await user.click(await screen.findByRole("button", { name: "It's fine" }));
  await waitFor(() => expect(lists).toBe(2));
  expect(await screen.findByRole("status")).toHaveTextContent(CHECKED);
  stop();
});

it("fetches the set's files again after a review action, so each language's count to check moves", async () => {
  // CGL-73: the language tabs read "N to check" from the documents list
  let lists = 0;
  server.use(
    http.get("*/api/projects/p-1/documents", () => {
      lists += 1;
      const toCheck = lists === 1 ? 1 : 0;
      return HttpResponse.json([
        { ...documentSummary, runs: [{ ...documentRun, to_check: toCheck }] },
      ]);
    }),
  );
  const { user, queryClient } = renderPanel();
  // the set page is what watches the list; an observer stands in for it
  const watcher = new QueryObserver(queryClient, {
    queryKey: projectKeys.documents("p-1"),
    queryFn: async () => (await fetch("/api/projects/p-1/documents")).json(),
  });
  const stop = watcher.subscribe(() => undefined);
  await waitFor(() => expect(lists).toBe(1));
  await user.click(await screen.findByRole("button", { name: "It's fine" }));
  await waitFor(() => expect(lists).toBe(2));
  expect(queryClient.getQueryData(projectKeys.documents("p-1"))).toEqual([
    { ...documentSummary, runs: [{ ...documentRun, to_check: 0 }] },
  ]);
  stop();
});

it("keeps a half-typed edit when the passage is fetched again with new text", async () => {
  const { user, queryClient } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  const box = screen.getByLabelText("Your translation");
  await user.type(box, " Mine.");
  const typed = (box as HTMLTextAreaElement).value;
  server.use(
    http.get("*/api/runs/r-1/spans/s-2", () =>
      HttpResponse.json({ ...spanDetail, text: "Changed elsewhere." }),
    ),
  );
  await queryClient.invalidateQueries();
  // the refetched text is on screen once every other version is offered
  await screen.findByRole("button", { name: "Use version 2" });
  expect(screen.getByLabelText("Your translation")).toHaveValue(typed);
});

it("focuses the text box on Edit, and the Edit button again after Cancel or Save", async () => {
  server.use(http.post("*/api/runs/r-1/spans/s-2/edit", () => HttpResponse.json(resolved)));
  const { user } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  expect(screen.getByLabelText("Your translation")).toHaveFocus();
  await user.click(screen.getByRole("button", { name: "Cancel edit" }));
  expect(screen.getByRole("button", { name: "Edit" })).toHaveFocus();
  await user.click(screen.getByRole("button", { name: "Edit" }));
  await user.type(screen.getByLabelText("Your translation"), " Mine.");
  await user.click(screen.getByRole("button", { name: "Save edit" }));
  await vi.waitFor(() => expect(screen.getByRole("button", { name: "Edit" })).toHaveFocus());
});

it("gives the edit and the dismiss-reason buttons different names", async () => {
  const { user } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.click(screen.getByText("More details"));
  await user.click(
    screen.getByRole("button", { name: "Not a problem: The meaning may have shifted" }),
  );
  for (const name of ["Save edit", "Cancel edit", "Save reason", "Cancel reason"]) {
    expect(screen.getAllByRole("button", { name })).toHaveLength(1);
  }
  expect(screen.getByRole("button", { name: "Save edit" })).toHaveTextContent("Save");
});

it("turns Use, Save and It's fine off while the follow-up check is in flight", async () => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => (release = resolve));
  server.use(
    http.post("*/api/runs/r-1/spans/s-2/use-candidate", () =>
      HttpResponse.json({ ...spanDetail, text: "The cat is asleep. It rains." }),
    ),
    http.post("*/api/runs/r-1/spans/s-2/accept", async () => {
      await gate;
      return HttpResponse.json(resolved);
    }),
  );
  const { user } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.type(screen.getByLabelText("Your translation"), " Mine.");
  expect(screen.getByRole("button", { name: "Save edit" })).toBeEnabled();
  await user.click(screen.getByRole("button", { name: "Use version 1" }));
  await vi.waitFor(() => expect(screen.getByRole("button", { name: "It's fine" })).toBeDisabled());
  expect(screen.getByRole("button", { name: "Use version 1" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Save edit" })).toBeDisabled();
  release();
  expect(await screen.findByRole("status")).toHaveTextContent(CHANGED);
});

it("turns Cancel off while a save and its follow-up check are in flight", async () => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => (release = resolve));
  server.use(
    http.post("*/api/runs/r-1/spans/s-2/edit", () =>
      HttpResponse.json({ ...spanDetail, text: "The cat is asleep." }),
    ),
    http.post("*/api/runs/r-1/spans/s-2/accept", async () => {
      await gate;
      return HttpResponse.json({ ...resolved, text: "The cat is asleep." });
    }),
  );
  const { user } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.type(screen.getByLabelText("Your translation"), " Mine.");
  await user.click(screen.getByRole("button", { name: "Save edit" }));
  await vi.waitFor(() =>
    expect(screen.getByRole("button", { name: "Cancel edit" })).toBeDisabled(),
  );
  release();
  expect(await screen.findByRole("status")).toHaveTextContent(CHANGED);
});

it("shows the server's new text, not the old draft, when editing again after a save", async () => {
  server.use(
    http.post("*/api/runs/r-1/spans/s-2/edit", () =>
      HttpResponse.json({ ...resolved, text: "Saved by the server." }),
    ),
  );
  const { user } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.type(screen.getByLabelText("Your translation"), " Mine.");
  await user.click(screen.getByRole("button", { name: "Save edit" }));
  await vi.waitFor(() => expect(screen.getByRole("button", { name: "Edit" })).toHaveFocus());
  await user.click(screen.getByRole("button", { name: "Edit" }));
  expect(screen.getByLabelText("Your translation")).toHaveValue("Saved by the server.");
});

it("It's fine marks the passage checked and moves on", async () => {
  const { user, onNext } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "It's fine" }));
  await vi.waitFor(() => expect(onNext).toHaveBeenCalled());
  expect(accepted).toEqual(["s-2"]);
  expect(screen.getByRole("status")).toHaveTextContent(CHECKED);
});

it("Always translate saves a fixed name to the guide and rechecks the set", async () => {
  let added: unknown;
  const swept: string[] = [];
  server.use(
    http.post("*/api/runs/r-1/spans/s-2/guide", async ({ request }) => {
      added = await request.json();
      return HttpResponse.json(guideView);
    }),
    http.get("*/api/projects/p-1/documents", () => HttpResponse.json([documentSummary])),
    http.post("*/api/runs/:runId/sweep", ({ params }) => {
      swept.push(params["runId"] as string);
      return HttpResponse.json({ message: "ok", progress }, { status: 202 });
    }),
  );
  const { user } = renderPanel("Marie");
  const box = await screen.findByRole("region", { name: "Always translate" });
  expect(within(box).getByLabelText("Always translate")).toHaveValue("Marie");
  expect(within(box).getByLabelText("Always translate")).toHaveAttribute("lang", "fr");
  await user.type(within(box).getByLabelText("as"), "Mary");
  await user.click(within(box).getByLabelText("This is a name (person, place, organisation…)"));
  await user.click(within(box).getByRole("button", { name: "Apply to all" }));
  expect(await within(box).findByRole("status")).toHaveTextContent(
    "Added to the translation guide. Rechecking 1 file…",
  );
  expect(added).toMatchObject({
    entity: { name: "Marie", rendering: "Mary", kind: "person", locked: true },
  });
  expect(swept).toEqual([runSummary.id]);
  expect(within(box).getByLabelText("Always translate")).toHaveValue("");
});

it.each([
  ["Place", "place"],
  ["Organisation", "organization"],
  ["Other", "other"],
])("Always translate sends a name as kind %s", async (label, kind) => {
  let added: unknown;
  server.use(
    http.post("*/api/runs/r-1/spans/s-2/guide", async ({ request }) => {
      added = await request.json();
      return HttpResponse.json(guideView);
    }),
    http.get("*/api/projects/p-1/documents", () => HttpResponse.json([documentSummary])),
    http.post("*/api/runs/:runId/sweep", () =>
      HttpResponse.json({ message: "ok", progress }, { status: 202 }),
    ),
  );
  const { user } = renderPanel();
  const box = await screen.findByRole("region", { name: "Always translate" });
  const kindBox = within(box).getByLabelText("Kind of name");
  expect(kindBox).toBeDisabled();
  expect(kindBox).toHaveValue("person");
  await user.type(within(box).getByLabelText("Always translate"), "Lyon");
  await user.type(within(box).getByLabelText("as"), "Lyons");
  await user.click(within(box).getByLabelText("This is a name (person, place, organisation…)"));
  await user.selectOptions(kindBox, label);
  await user.click(within(box).getByRole("button", { name: "Apply to all" }));
  await within(box).findByRole("status");
  expect(added).toMatchObject({ entity: { name: "Lyon", kind, locked: true } });
  expect(kindBox).toHaveValue("person");
});

it("Always translate says when nothing could be rechecked", async () => {
  server.use(
    http.post("*/api/runs/r-1/spans/s-2/guide", () => HttpResponse.json(guideView)),
    http.get("*/api/projects/p-1/documents", () =>
      HttpResponse.json([{ ...documentSummary, runs: [{ ...documentRun, state: "translating" }] }]),
    ),
  );
  const { user } = renderPanel();
  const box = await screen.findByRole("region", { name: "Always translate" });
  await user.type(within(box).getByLabelText("Always translate"), "chat");
  await user.type(within(box).getByLabelText("as"), "cat");
  await user.click(within(box).getByRole("button", { name: "Apply to all" }));
  expect(await within(box).findByRole("status")).toHaveTextContent(
    "Added to the translation guide. New translations in this set will follow it.",
  );
});

function twoFiles(failing: string[]) {
  const doc = (id: string, runId: string) => ({
    ...documentSummary,
    id,
    runs: [{ ...documentRun, id: runId, state: "complete" as const }],
  });
  server.use(
    http.get("*/api/projects/p-1/documents", () =>
      HttpResponse.json([doc("d-a", "r-1"), doc("d-b", "r-2")]),
    ),
    http.post("*/api/runs/:runId/sweep", ({ params }) =>
      failing.includes(params["runId"] as string)
        ? HttpResponse.json({}, { status: 500 })
        : HttpResponse.json({ message: "ok", progress }, { status: 202 }),
    ),
  );
}

async function applyAlways(user: ReturnType<typeof renderPanel>["user"]) {
  const box = await screen.findByRole("region", { name: "Always translate" });
  await user.type(within(box).getByLabelText("Always translate"), "chat");
  await user.type(within(box).getByLabelText("as"), "cat");
  await user.click(within(box).getByRole("button", { name: "Apply to all" }));
  return box;
}

it("Always translate says which files could not be rechecked", async () => {
  server.use(http.post("*/api/runs/r-1/spans/s-2/guide", () => HttpResponse.json(guideView)));
  twoFiles(["r-1"]);
  const { user } = renderPanel();
  const box = await applyAlways(user);
  expect(await within(box).findByRole("status")).toHaveTextContent(
    "Added to the translation guide. Rechecking 1 file… The recheck couldn't start for 1 file.",
  );
});

it("Always translate says so when no recheck could start", async () => {
  server.use(http.post("*/api/runs/r-1/spans/s-2/guide", () => HttpResponse.json(guideView)));
  twoFiles(["r-1", "r-2"]);
  const { user } = renderPanel();
  const box = await applyAlways(user);
  expect(await within(box).findByRole("status")).toHaveTextContent(
    "Added to the translation guide, but the recheck couldn't start.",
  );
});

it("keeps scores and flag history under More details", async () => {
  let change: unknown;
  server.use(
    http.post("*/api/runs/r-1/flags/:flagId", async ({ request }) => {
      change = await request.json();
      return HttpResponse.json(spanDetail);
    }),
  );
  const { user } = renderPanel();
  const more = (await screen.findByText("More details")).closest("details")!;
  expect(more).toHaveTextContent("Meaning match 55 / 100 · Style match 70 / 100");
  const flags = within(more).getByRole("list", { name: "Flags" });
  expect(flags).toHaveTextContent("The meaning may have shifted: to check");
  await user.click(within(more).getByText("More details"));
  await user.click(
    within(flags).getByRole("button", { name: "Not a problem: The meaning may have shifted" }),
  );
  await user.type(within(more).getByLabelText("Why isn't it a problem?"), "the tense is right");
  await user.click(within(more).getByRole("button", { name: "Save reason" }));
  await vi.waitFor(() =>
    expect(change).toEqual({ status: "dismissed", reason: "the tense is right" }),
  );
});

const termFlag = {
  id: 30,
  code: "terminology_violation" as const,
  status: "open" as const,
  explanation: "Locked guide entries were not followed: 'chat' should be rendered as 'cat'.",
  evidence: {
    violations: [{ term: "chat", expected: "cat", kind: "glossary", locked: true }],
  },
  dismiss_reason: null,
};

it("This form is fine adds the form to the guide, then updates the translations (CGL-109)", async () => {
  const flagged: SpanDetail = { ...spanDetail, text: "The cats sleep.", flags: [termFlag] };
  const fine: SpanDetail = {
    ...flagged,
    flags: [{ ...termFlag, status: "dismissed", dismiss_reason: "This form is fine: “cats”" }],
  };
  let body: unknown;
  const swept: string[] = [];
  twoFiles([]);
  server.use(
    http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(flagged)),
    http.post("*/api/runs/r-1/flags/30/accept-form", async ({ request }) => {
      body = await request.json();
      return HttpResponse.json(fine);
    }),
    http.post("*/api/runs/:runId/sweep", ({ params }) => {
      swept.push(params["runId"] as string);
      return HttpResponse.json({ message: "ok", progress }, { status: 202 });
    }),
  );
  const { user } = renderPanel();
  const more = (await screen.findByText("More details")).closest("details")!;
  await user.click(within(more).getByText("More details"));
  await user.click(
    within(more).getByRole("button", {
      name: "Not a problem: Doesn't follow your translation guide",
    }),
  );
  const field = within(more).getByLabelText("The form this passage uses instead of “cat”");
  const fineButton = within(more).getByRole("button", { name: "This form is fine" });
  expect(fineButton).toBeDisabled();
  await user.type(field, " cats ");
  await user.click(fineButton);
  await vi.waitFor(() => expect(body).toEqual({ term: "chat", form: "cats" }));
  const flags = within(more).getByRole("list", { name: "Flags" });
  expect(
    await within(flags).findByText(/Doesn't follow your translation guide: not a problem/),
  ).toHaveTextContent("This form is fine: “cats”");
  expect(within(more).queryByLabelText(/The form this passage uses/)).not.toBeInTheDocument();
  expect(within(more).getByText("Saved. Update the translations to match?")).toBeInTheDocument();
  await user.click(within(more).getByRole("button", { name: "Update the translations" }));
  expect(await within(more).findByRole("status")).toHaveTextContent("Rechecking 2 files…");
  expect(swept.sort()).toEqual(["r-1", "r-2"]);
});

it("offers This form is fine only on a terminology flag that names its terms", async () => {
  const other = { ...termFlag, id: 31, evidence: {} };
  server.use(
    http.get("*/api/runs/r-1/spans/s-2", () =>
      HttpResponse.json({ ...spanDetail, flags: [other, ...spanDetail.flags] }),
    ),
  );
  const { user } = renderPanel();
  const more = (await screen.findByText("More details")).closest("details")!;
  await user.click(within(more).getByText("More details"));
  for (const name of [
    "Not a problem: Doesn't follow your translation guide",
    "Not a problem: The meaning may have shifted",
  ]) {
    await user.click(within(more).getByRole("button", { name }));
    expect(within(more).getByLabelText("Why isn't it a problem?")).toBeInTheDocument();
    expect(
      within(more).queryByRole("button", { name: "This form is fine" }),
    ).not.toBeInTheDocument();
  }
});

it("This form is fine asks which word when a flag names several, and shows a refusal", async () => {
  const two = {
    ...termFlag,
    evidence: {
      violations: [
        { term: "chat", expected: "cat", kind: "glossary", locked: true },
        { term: "Marie", expected: "Mary", kind: "entity", locked: true },
      ],
    },
  };
  let body: unknown;
  server.use(
    http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json({ ...spanDetail, flags: [two] })),
    http.post("*/api/runs/r-1/flags/30/accept-form", async ({ request }) => {
      body = await request.json();
      return HttpResponse.json({ detail: "the passage does not use “Maria”" }, { status: 422 });
    }),
  );
  const { user } = renderPanel();
  const more = (await screen.findByText("More details")).closest("details")!;
  await user.click(within(more).getByText("More details"));
  await user.click(
    within(more).getByRole("button", {
      name: "Not a problem: Doesn't follow your translation guide",
    }),
  );
  await user.selectOptions(within(more).getByLabelText("Which word"), "1");
  await user.type(
    within(more).getByLabelText("The form this passage uses instead of “Mary”"),
    "Maria",
  );
  await user.click(within(more).getByRole("button", { name: "This form is fine" }));
  expect(await within(more).findByText(/does not use “Maria”/)).toBeInTheDocument();
  expect(body).toEqual({ term: "Marie", form: "Maria" });
});

it("drops a refused version's error once another action succeeds (CGL-45)", async () => {
  server.use(
    http.post("*/api/runs/r-1/spans/s-2/use-candidate", () =>
      HttpResponse.json({ detail: "busy" }, { status: 503 }),
    ),
  );
  const { user } = renderPanel();
  const versions = await screen.findByRole("region", { name: "Better versions" });
  await user.click(within(versions).getByRole("button", { name: "Use version 1" }));
  expect(await within(versions).findByRole("alert")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "It's fine" }));
  expect(await screen.findByRole("status")).toHaveTextContent(CHECKED);
  await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
});

it("drops a passage-changed message once the reviewer saves an edit (CGL-45, CGL-36)", async () => {
  server.use(
    http.post("*/api/runs/r-1/spans/s-2/use-candidate", () => changed("Their cat naps.")),
    http.post("*/api/runs/r-1/spans/s-2/edit", () =>
      HttpResponse.json({ ...spanDetail, text: "My cat sleeps." }),
    ),
  );
  const { user } = renderPanel();
  const versions = await screen.findByRole("region", { name: "Better versions" });
  await user.click(within(versions).getByRole("button", { name: "Use version 1" }));
  expect(await within(versions).findByRole("alert")).toHaveTextContent("Their cat naps.");
  await user.click(screen.getByRole("button", { name: "Edit" }));
  const box = screen.getByLabelText("Your translation");
  await user.clear(box);
  await user.type(box, "My cat sleeps.");
  await user.click(screen.getByRole("button", { name: "Save edit" }));
  expect(await screen.findByRole("status")).toHaveTextContent(CHANGED);
  // the passage no longer reads "Their cat naps.", so the message would be wrong
  await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
});

it("keeps an unsaved edit's clash when another action succeeds (CGL-45, CGL-36)", async () => {
  server.use(http.post("*/api/runs/r-1/spans/s-2/edit", () => changed("Their cat naps.")));
  const { user } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.type(screen.getByLabelText("Your translation"), " Mine.");
  await user.click(screen.getByRole("button", { name: "Save edit" }));
  const clash = await screen.findByRole("region", { name: "Someone else changed this passage" });
  await user.click(screen.getByRole("button", { name: "It's fine" }));
  expect(await screen.findByRole("status")).toHaveTextContent(CHECKED);
  expect(clash).toBeInTheDocument();
  expect(clash).toHaveTextContent("Their cat naps.");
  expect(screen.getByLabelText("Your translation")).toHaveValue(`${spanDetail.text} Mine.`);
});

it("closes", async () => {
  const { user, onClose } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Close the passage" }));
  expect(onClose).toHaveBeenCalled();
});

describe("a passage translated differently elsewhere (CGL-113)", () => {
  const repeated: SpanDetail = {
    ...spanDetail,
    flags: [
      {
        id: 31,
        code: "inconsistent_repeat",
        status: "open",
        explanation:
          "The same original is translated differently elsewhere: “The cat is asleep. It rains.” " +
          "(passage 9 of notes.docx).",
        evidence: {
          source: "Le chat dort. Il pleut.",
          others: [
            {
              text: "The cat is asleep. It rains.",
              count: 1,
              places: [{ number: 9, span_id: "s-9", run_id: "r-2", file: "notes.docx" }],
            },
          ],
        },
        dismiss_reason: null,
      },
    ],
  };
  const used: SpanDetail = { ...repeated, flags: [] };

  it("names the flag in plain words, with the other version and where it is", async () => {
    server.use(http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(repeated)));
    renderPanel();
    const why = await screen.findByRole("region", { name: "Why it's flagged" });
    expect(why).toHaveTextContent("Translated differently elsewhere");
    expect(why).toHaveTextContent("“The cat is asleep. It rains.” (passage 9 of notes.docx)");
    expect(why).not.toHaveTextContent("inconsistent_repeat");
    expect(within(why).getByRole("button", { name: "Use this version everywhere" })).toBeEnabled();
  });

  it("uses this version everywhere, says how many passages changed and clears the flag", async () => {
    const sent: unknown[] = [];
    server.use(
      http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(repeated)),
      http.post("*/api/runs/r-1/spans/s-2/use-everywhere", async ({ request }) => {
        sent.push(await request.json());
        server.use(http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(used)));
        return HttpResponse.json({ span: used, changed: 3, files: 2 });
      }),
    );
    const { user, queryClient } = renderPanel();
    const other = ["runs", "r-2", "spans", "s-9"];
    queryClient.setQueryData(other, { ...spanDetail, id: "s-9" });
    await user.click(await screen.findByRole("button", { name: "Use this version everywhere" }));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Used this version in 3 other passages in 2 files.",
    );
    expect(sent).toEqual([{ base: spanDetail.text }]);
    expect(screen.queryByRole("region", { name: "Why it's flagged" })).not.toBeInTheDocument();
    expect(screen.getByText("Nothing to check here.")).toBeInTheDocument();
    // the button went with the flag: keyboard focus moves on rather than being lost
    expect(screen.getByRole("button", { name: "Next to check →" })).toHaveFocus();
    // the other file's passage is fetched again when next shown
    expect(queryClient.getQueryState(other)?.isInvalidated).toBe(true);
    expect(accepted).toEqual([]); // the passage's other flags are left to the reviewer
  });

  it("says so when every passage already reads this way, and shows a refusal", async () => {
    let answer = HttpResponse.json({ span: repeated, changed: 0, files: 0 });
    server.use(
      http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(repeated)),
      http.post("*/api/runs/r-1/spans/s-2/use-everywhere", () => answer),
    );
    const { user } = renderPanel();
    const button = await screen.findByRole("button", { name: "Use this version everywhere" });
    await user.click(button);
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Every passage with the same original already reads this way.",
    );
    answer = HttpResponse.json(
      { detail: "run r-1 is running its consistency sweep; try again when it finishes" },
      { status: 409 },
    );
    await user.click(button);
    expect(await screen.findByRole("alert")).toHaveTextContent("try again when it finishes");
  });

  it("offers the button only on this flag", async () => {
    renderPanel();
    await screen.findByRole("region", { name: "Why it's flagged" });
    expect(
      screen.queryByRole("button", { name: "Use this version everywhere" }),
    ).not.toBeInTheDocument();
  });
});

describe("a passage carried over from an earlier version (CGL-244)", () => {
  const origin: NonNullable<SpanDetail["carried_from"]> = {
    from_version: 1,
    origin_version: 1,
    checked_version: 1,
    checked_by: null,
    checked_at: "2026-10-01T10:00:00Z",
    scored_before_edit: false,
    from_run_id: "r-0",
    from_span_id: "s-0",
  };
  const note = async (patch: Partial<typeof origin>) => {
    server.use(
      http.get("*/api/runs/r-1/spans/s-2", () =>
        HttpResponse.json({ ...resolved, carried_from: { ...origin, ...patch } }),
      ),
    );
    renderPanel();
    return (await screen.findByText(/Carried over from version/)).textContent;
  };

  it("says where it comes from and that its scores are from there too", async () => {
    expect(await note({})).toBe(
      "Carried over from version 1, where a person checked it. Its scores are from version 1.",
    );
  });

  it("credits the latest check and the scores to their own versions", async () => {
    expect(
      await note({ from_version: 3, checked_version: 2, checked_by: "Ben", origin_version: 1 }),
    ).toBe(
      "Carried over from version 3. Ben last checked it in version 2. Its scores are from version 1.",
    );
  });

  it("says when the scores are for the text before a person changed it", async () => {
    expect(await note({ checked_by: "Ana", scored_before_edit: true })).toBe(
      "Carried over from version 1, where Ana checked it. " +
        "Its scores are from version 1, before its text was changed.",
    );
  });
});
