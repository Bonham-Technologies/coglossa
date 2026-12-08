import { screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { guideView } from "../test/fixtures";
import { renderAt } from "../test/render";
import { server } from "../test/server";
import { saveFile } from "../lib/download";
import { GuidePanel } from "./GuidePanel";

vi.mock("../lib/download", async (original) => ({
  ...(await original<typeof import("../lib/download")>()),
  saveFile: vi.fn(),
}));

let asked: URL[];

beforeEach(() => {
  asked = [];
  vi.mocked(saveFile).mockClear();
  server.use(
    http.get("*/api/projects/p-1/guide", () => HttpResponse.json(guideView)),
    http.get("*/api/projects/p-1/guide/download/:kind", ({ request, params }) => {
      asked.push(new URL(request.url));
      return new HttpResponse("chat,cat\n", {
        headers: {
          "Content-Type": "text/csv; charset=utf-8",
          "Content-Disposition": `attachment; filename*=UTF-8''Caf%C3%A9.en.glossary.${String(params.kind)}`,
        },
      });
    }),
  );
});

async function openTerms() {
  const view = renderAt(
    <GuidePanel projectId="p-1" targetLang="en" mode={{ kind: "project" }} onClose={vi.fn()} />,
  );
  await screen.findByRole("list", { name: "Names" });
  await view.user.click(screen.getByRole("tab", { name: "Terms" }));
  return { ...view, area: screen.getByRole("region", { name: "Download terms" }) };
}

it("downloads the guide's terms and names as a spreadsheet or a termbase", async () => {
  const { user, area } = await openTerms();
  expect(area).toHaveTextContent(
    "This guide's terms and names, to use in a spreadsheet or another translation tool.",
  );
  await user.click(within(area).getByRole("button", { name: "Download as a spreadsheet (CSV)" }));
  await vi.waitFor(() => expect(saveFile).toHaveBeenCalledTimes(1));
  const [blob, name] = vi.mocked(saveFile).mock.calls[0]!;
  expect(name).toBe("Café.en.glossary.csv");
  expect(await blob.text()).toBe("chat,cat\n");

  await user.click(
    within(area).getByLabelText("Only the terms and names whose translation is always used"),
  );
  await user.click(within(area).getByRole("button", { name: "Download as a termbase (TBX)" }));
  await vi.waitFor(() => expect(saveFile).toHaveBeenCalledTimes(2));
  expect(vi.mocked(saveFile).mock.calls[1]![1]).toBe("Café.en.glossary.tbx");
  expect(asked.map((url) => [url.pathname, url.search])).toEqual([
    ["/api/projects/p-1/guide/download/csv", "?target_lang=en"],
    ["/api/projects/p-1/guide/download/tbx", "?target_lang=en&only_locked=true"],
  ]);
});

it("says why there is nothing to download instead of saving an empty file", async () => {
  server.use(
    http.get("*/api/projects/p-1/guide/download/:kind", () =>
      HttpResponse.json(
        { detail: "None of this guide's terms or names are set to always use their translation." },
        { status: 404 },
      ),
    ),
  );
  const { user, area } = await openTerms();
  await user.click(within(area).getByRole("button", { name: "Download as a termbase (TBX)" }));
  expect(await within(area).findByRole("alert")).toHaveTextContent(
    "None of this guide's terms or names are set to always use their translation.",
  );
  expect(saveFile).not.toHaveBeenCalled();
});

it("waits for unsaved edits to be saved before downloading", async () => {
  const { user, area } = await openTerms();
  await user.click(screen.getByRole("button", { name: "Remove chat" }));
  for (const button of within(area).getAllByRole("button")) expect(button).toBeDisabled();
  expect(area).toHaveTextContent("Save your changes before downloading terms.");
  expect(asked).toEqual([]);
});
