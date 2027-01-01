import { screen, waitFor, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { runKeys } from "../api/runs";
import type { MemoryTerm } from "../api/types";
import { guideView, runDetail } from "../test/fixtures";
import { renderAt } from "../test/render";
import { server } from "../test/server";
import { GuidePanel } from "./GuidePanel";

const pairs = [
  { id: "u-1", source: "Un chat noir.", target: "A black cat." },
  { id: "u-2", source: "Le chat dort.", target: "The cat sleeps." },
];
const often: MemoryTerm = {
  units: 50,
  count: 14,
  at_least: false,
  rendering: { text: "cat", count: 12, of: 14, exact: false },
  pairs,
};

/** Past translations that answer `term` (null: a failure), and the questions asked. */
function serve(term: MemoryTerm | null, units = 50): URL[] {
  const asked: URL[] = [];
  server.use(
    http.get("*/api/projects/p-1/guide", () => HttpResponse.json(guideView)),
    http.get("*/api/projects/p-1/memory/found", ({ request }) => {
      asked.push(new URL(request.url));
      return HttpResponse.json({ units, count: 0, pairs: [] });
    }),
    http.get("*/api/projects/p-1/memory/term", ({ request }) => {
      asked.push(new URL(request.url));
      return term ? HttpResponse.json(term) : HttpResponse.json({ message: "no" }, { status: 500 });
    }),
  );
  return asked;
}

async function openTerm(runId?: string) {
  const view = renderAt(
    <GuidePanel
      projectId="p-1"
      targetLang="en"
      mode={{ kind: "project" }}
      runId={runId}
      onClose={() => undefined}
    />,
  );
  if (runId) view.queryClient.setQueryData(runKeys.one(runId), runDetail);
  await view.user.click(await screen.findByRole("tab", { name: "Terms" }));
  await view.user.click(screen.getByRole("button", { name: /^Edit chat\b/ }));
  return { ...view, form: screen.getByRole("group", { name: "Term 1" }) };
}

it("shows a term's past translations when asked, and changes nothing", async () => {
  const asked = serve(often);
  const { user, form } = await openTerm("r-1");
  const button = await within(form).findByRole("button", { name: "Past translations" });
  expect(asked.map((u) => u.pathname)).toEqual(["/api/projects/p-1/memory/found"]);
  await user.click(button);
  expect(await within(form).findByText(/Most often translated as/)).toHaveTextContent(
    "“chat”: Found in 14 past translations. Most often translated as “cat”: 12 of 14.",
  );
  const term = asked.at(-1)!.searchParams;
  expect([term.get("q"), term.get("source_lang"), term.get("target_lang")]).toEqual([
    "chat",
    "fr",
    "en",
  ]);
  const rows = within(form).getAllByRole("listitem");
  expect(rows).toHaveLength(2);
  expect(rows[0]).toHaveTextContent("Un chat noir. → A black cat.");
  expect(within(form).getByLabelText("Always use this translation")).not.toBeChecked();
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled(); // nothing was changed
});

it.each<[string, MemoryTerm, string]>([
  [
    "only the newest were looked at",
    {
      ...often,
      count: 2400,
      at_least: true,
      rendering: { text: "cat", count: 700, of: 1000, exact: false },
    },
    "Found in at least 2,400 past translations. Most often translated as “cat”: 700 of the newest 1,000.",
  ],
  [
    "the term stands alone in some",
    { ...often, rendering: { text: "cat", count: 3, of: 4, exact: true } },
    "Found in 14 past translations. Most often translated as “cat”: 3 of 4 where it stands alone.",
  ],
  [
    "no translation stands out",
    { ...often, count: 1, rendering: null },
    "Found in 1 past translation. No one translation stands out.",
  ],
  [
    "none has the term",
    { units: 50, count: 0, at_least: false, rendering: null, pairs: [] },
    "Not found in the past translations.",
  ],
  [
    "none of the newest has the term",
    { units: 50, count: 0, at_least: true, rendering: null, pairs: [] },
    "Not found in the newest past translations looked through.",
  ],
])("says when %s", async (_, term, words) => {
  const asked = serve(term);
  const { user, form } = await openTerm();
  await user.click(await within(form).findByRole("button", { name: "Past translations" }));
  await waitFor(() =>
    expect(within(form).getByRole("status").textContent).toBe(`“chat”: ${words}`),
  );
  expect(asked.at(-1)!.searchParams.has("source_lang")).toBe(false); // no file is open
});

it("offers nothing when the set has no past translations for the languages", async () => {
  const asked = serve(often, 0);
  const { form } = await openTerm();
  await waitFor(() => expect(asked).toHaveLength(1));
  expect(within(form).queryByRole("button", { name: "Past translations" })).toBeNull();
});

it("asks again after a failure when the button is pressed again", async () => {
  serve(null);
  const { user, form } = await openTerm();
  const button = await within(form).findByRole("button", { name: "Past translations" });
  await user.click(button);
  await within(form).findByRole("alert");
  serve(often);
  await user.click(button);
  expect(await within(form).findByText(/Most often translated as/)).toBeVisible();
  expect(within(form).queryByRole("alert")).toBeNull();
});

it("needs a term, and says when the question failed", async () => {
  serve(null);
  const { user, form } = await openTerm();
  const button = await within(form).findByRole("button", { name: "Past translations" });
  await user.click(button);
  expect(await within(form).findByRole("alert")).toBeVisible();
  await user.clear(within(form).getByLabelText("Term"));
  expect(button).toBeDisabled();
});
