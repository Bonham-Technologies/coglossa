import { act, screen, waitFor, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { useState } from "react";
import { CORRECTION_POLL_MS } from "../api/review";
import type { SpanDetail } from "../api/types";
import { spanDetail } from "../test/fixtures";
import { renderAt } from "../test/render";
import { server } from "../test/server";
import {
  FollowCorrection,
  FOLLOWS_YOUR_CHECK,
  NOT_TRANSLATED_AGAIN,
  TRANSLATED_AGAIN,
  TRANSLATING_AGAIN,
  TRANSLATING_SLOW_MS,
  TRANSLATING_SLOWLY,
} from "./CorrectOriginal";
import { RunLanguages } from "./languages";
import { CHECKED, PassagePanel } from "./PassagePanel";

const CORRECTED = "Le chien dort. Il pleut.";
const misread: SpanDetail = { ...spanDetail, can_correct_original: true };
const translating: SpanDetail = {
  ...misread,
  correction: { state: "translating", text: CORRECTED },
};
const failed: SpanDetail = { ...misread, correction: { state: "failed", text: CORRECTED } };
const done: SpanDetail = {
  ...misread,
  source: CORRECTED,
  original_corrected: true,
  original_as_read: spanDetail.source,
  text: "The dog sleeps. It rains.",
  flags: [],
};

/** What the server answers for the passage now; a test changes it as the work goes on. */
let now: SpanDetail;
let sent: unknown[];
let correct: () => Response;

beforeEach(() => {
  now = misread;
  sent = [];
  correct = () => {
    now = translating;
    return HttpResponse.json(now);
  };
  server.use(
    http.get("*/api/runs/r-1/spans/s-2", () => HttpResponse.json(now)),
    http.post("*/api/runs/r-1/spans/s-2/correct-original", async ({ request }) => {
      sent.push(await request.json());
      return correct();
    }),
  );
});

function renderPanel() {
  const onTranslating = vi.fn();
  const view = renderAt(
    <RunLanguages.Provider value={{ source: "fr", target: "en" }}>
      <PassagePanel
        runId="r-1"
        projectId="p-1"
        spanId="s-2"
        prefill=""
        onNext={vi.fn()}
        onClose={vi.fn()}
        onTranslating={onTranslating}
      />
    </RunLanguages.Provider>,
  );
  return { ...view, onTranslating };
}

const open = () => screen.findByRole("button", { name: "Correct the original" });
const box = () => screen.getByLabelText("What the original really says");
const save = () => screen.getByRole("button", { name: "Save and translate again" });

it("offers no correction for a passage no model read", async () => {
  now = spanDetail;
  renderPanel();
  await screen.findByRole("complementary", { name: "Passage 2" });
  expect(screen.queryByRole("button", { name: "Correct the original" })).not.toBeInTheDocument();
});

it("sends what the original really says and shows the new translation when it is there", async () => {
  const { user, onTranslating } = renderPanel();
  await user.click(await open());
  expect(box()).toHaveFocus();
  expect(box()).toHaveValue(spanDetail.source);
  expect(box()).toHaveAttribute("lang", "fr");
  expect(save()).toBeDisabled(); // nothing corrected yet
  await user.clear(box());
  expect(save()).toBeDisabled();
  await user.type(box(), CORRECTED);
  await user.click(save());

  const note = await screen.findByText(TRANSLATING_AGAIN);
  expect(note).toHaveFocus();
  expect(sent).toEqual([{ text: CORRECTED, base: spanDetail.source }]);
  expect(onTranslating).toHaveBeenCalledWith("s-2");
  // the passage can't be changed meanwhile
  for (const name of ["Edit", "It's fine", "Use version 1", "Correct the original"]) {
    expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
  }

  now = done;
  expect(
    await screen.findByText(TRANSLATED_AGAIN, undefined, { timeout: CORRECTION_POLL_MS + 1500 }),
  ).toBeInTheDocument();
  expect(screen.queryByText(TRANSLATING_AGAIN)).not.toBeInTheDocument();
  expect(screen.getByText(/A person corrected this original/)).toHaveTextContent(
    `It was read as: “${spanDetail.source}”`,
  );
  expect(screen.getByRole("button", { name: "Edit" })).toBeInTheDocument();
  // the focus was on the note that is gone
  expect(screen.getByRole("button", { name: "Next to check →" })).toHaveFocus();
});

it("leaves the focus where the person moved it meanwhile", async () => {
  const { user } = renderPanel();
  await user.click(await open());
  await user.type(box(), "!");
  await user.click(save());
  await screen.findByText(TRANSLATING_AGAIN);
  const close = screen.getByRole("button", { name: "Close the passage" });
  close.focus();
  now = done;
  await screen.findByText(TRANSLATED_AGAIN, undefined, { timeout: CORRECTION_POLL_MS + 1500 });
  expect(close).toHaveFocus();
});

it("tells of a failure where the focus was", async () => {
  const { user } = renderPanel();
  await user.click(await open());
  await user.type(box(), "!");
  await user.click(save());
  await screen.findByText(TRANSLATING_AGAIN);
  now = failed;
  const told = await screen.findByText(NOT_TRANSLATED_AGAIN, undefined, {
    timeout: CORRECTION_POLL_MS + 1500,
  });
  expect(told.parentElement).toHaveFocus();
});

it("offers to ask again when it takes long, as the work may have been lost", async () => {
  now = translating;
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    const { user } = renderPanel();
    await screen.findByText(TRANSLATING_AGAIN);
    const again = () => screen.queryByRole("button", { name: "Ask again" });
    await act(() => vi.advanceTimersByTimeAsync(TRANSLATING_SLOW_MS - 5_000));
    expect(again()).not.toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(screen.getByRole("status")).toHaveTextContent(TRANSLATING_SLOWLY);
    correct = () => HttpResponse.json({ detail: "The queue is down." }, { status: 503 });
    await user.click(again()!);
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(again()).toBeInTheDocument(); // it was not asked for
    correct = () => HttpResponse.json(now);
    await user.click(again()!);
    await waitFor(() => expect(sent).toEqual([{ text: CORRECTED }, { text: CORRECTED }]));
    expect(screen.getByText(TRANSLATING_AGAIN)).toHaveFocus();
    expect(again()).not.toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  } finally {
    vi.useRealTimers();
  }
});

it("keeps what the person was typing when someone else corrects the original", async () => {
  const saved: unknown[] = [];
  server.use(
    http.post("*/api/runs/r-1/spans/s-2/edit", async ({ request }) => {
      const body = (await request.json()) as { base: string };
      saved.push(body);
      if (now === translating)
        return HttpResponse.json(
          { detail: "being translated", code: "being_translated" },
          { status: 409 },
        );
      if (body.base !== now.text)
        return HttpResponse.json(
          { detail: "changed", code: "passage_changed", current_text: now.text },
          { status: 409 },
        );
      now = { ...now, text: "My own words." };
      return HttpResponse.json(now);
    }),
  );
  const { user } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  const mine = screen.getByLabelText("Your translation");
  await user.clear(mine);
  await user.type(mine, "My own words.");
  now = translating;
  const saveEdit = screen.getByRole("button", { name: "Save edit" });
  await user.click(saveEdit);
  await screen.findByText(TRANSLATING_AGAIN);
  expect(mine).toHaveValue("My own words.");
  expect(saveEdit).toBeDisabled();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  now = done;
  await screen.findByText(TRANSLATED_AGAIN, undefined, { timeout: CORRECTION_POLL_MS + 1500 });
  await user.click(saveEdit);
  await user.click(await screen.findByRole("button", { name: "Keep my version" }));
  await waitFor(() => expect(now.text).toBe("My own words."));
  expect(saved).toHaveLength(3);
});

it("cancels without sending anything and gives the focus back", async () => {
  const { user } = renderPanel();
  await user.click(await open());
  await user.type(box(), " Encore.");
  await user.click(screen.getByRole("button", { name: "Cancel the correction" }));
  expect(await open()).toHaveFocus();
  expect(sent).toEqual([]);
  await user.click(await open());
  expect(box()).toHaveValue(spanDetail.source);
});

it("sends the same correction again after a failure, or a changed one", async () => {
  now = failed;
  const { user } = renderPanel();
  expect(await screen.findByText(NOT_TRANSLATED_AGAIN)).toBeInTheDocument();
  expect(screen.getByText(/The corrected original:/)).toHaveTextContent(CORRECTED);
  expect(screen.getByText(FOLLOWS_YOUR_CHECK)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Edit" })).toBeInTheDocument();
  await user.click(await open());
  expect(box()).toHaveValue(CORRECTED);
  await user.click(screen.getByRole("button", { name: "Cancel the correction" }));
  await user.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText(TRANSLATING_AGAIN)).toBeInTheDocument();
  expect(sent).toEqual([{ text: CORRECTED, base: spanDetail.source }]);
});

it("says when it failed while the panel was open, and not that it was translated again", async () => {
  now = translating;
  renderPanel();
  await screen.findByText(TRANSLATING_AGAIN);
  now = failed;
  expect(
    await screen.findByText(NOT_TRANSLATED_AGAIN, undefined, {
      timeout: CORRECTION_POLL_MS + 1500,
    }),
  ).toBeInTheDocument();
  expect(screen.queryByText(TRANSLATED_AGAIN)).not.toBeInTheDocument();
});

it("keeps the correction when someone else corrected the original first", async () => {
  const theirs = "Le chien ronfle. Il pleut.";
  correct = () => {
    now = { ...misread, source: theirs, original_corrected: true };
    return HttpResponse.json(
      { detail: "someone else changed it", code: "passage_changed", current_text: theirs },
      { status: 409 },
    );
  };
  const { user } = renderPanel();
  await user.click(await open());
  await user.clear(box());
  await user.type(box(), CORRECTED);
  await user.click(save());
  expect(await screen.findByRole("alert")).toHaveTextContent(
    `Someone else corrected this original just now, so yours was not saved. It now reads: “${theirs}”`,
  );
  expect(box()).toHaveValue(CORRECTED);
  correct = () => {
    now = translating;
    return HttpResponse.json(now);
  };
  await user.click(save());
  await screen.findByText(TRANSLATING_AGAIN);
  expect(sent).toEqual([
    { text: CORRECTED, base: spanDetail.source },
    { text: CORRECTED, base: theirs },
  ]);
});

it("shows any other refusal in the server's words", async () => {
  correct = () => HttpResponse.json({ detail: "the run is not complete" }, { status: 409 });
  const { user } = renderPanel();
  await user.click(await open());
  await user.type(box(), " Encore.");
  await user.click(save());
  expect(await screen.findByRole("alert")).toHaveTextContent("the run is not complete");
});

it("shows the passage as it is now when a change meets a correction by someone else", async () => {
  server.use(
    http.post("*/api/runs/r-1/spans/s-2/edit", () => {
      now = translating;
      return HttpResponse.json(
        { detail: "this passage is being translated again", code: "being_translated" },
        { status: 409 },
      );
    }),
  );
  const { user } = renderPanel();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.type(screen.getByLabelText("Your translation"), " Softly.");
  await user.click(screen.getByRole("button", { name: "Save edit" }));
  expect(await screen.findByText(TRANSLATING_AGAIN)).toBeInTheDocument();
  expect(screen.queryByText(CHECKED)).not.toBeInTheDocument();
});

it.each([
  ["its translation is there", () => HttpResponse.json(done)],
  ["it is gone", () => HttpResponse.json({ detail: "no such passage" }, { status: 404 })],
])("follows a passage until %s, though its panel is closed", async (_, end) => {
  now = translating;
  let asked = 0;
  function Follow() {
    const [following, setFollowing] = useState(true);
    return following ? (
      <FollowCorrection runId="r-1" spanId="s-2" onDone={() => setFollowing(false)} />
    ) : (
      <p>done</p>
    );
  }
  const { container } = renderAt(<Follow />);
  await waitFor(() => expect(container).toBeEmptyDOMElement());
  server.use(
    http.get("*/api/runs/r-1/spans/s-2", () => {
      asked += 1;
      return end();
    }),
  );
  expect(
    await within(container).findByText("done", undefined, { timeout: CORRECTION_POLL_MS + 1500 }),
  ).toBeInTheDocument();
  expect(asked).toBe(1);
});
