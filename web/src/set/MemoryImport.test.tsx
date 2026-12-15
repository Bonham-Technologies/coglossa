import { screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { MemoryImportResult, MemoryPair } from "../api/types";
import { project, tiers } from "../test/fixtures";
import { nodeFormData } from "../test/node-web";
import { renderAt } from "../test/render";
import { server } from "../test/server";
import { heldText, MemoryImportDialog, memorySummary } from "./MemoryImport";

const tmx = () => new File(["<tmx/>"], "past.tmx", { type: "application/xml" });

const result: MemoryImportResult = {
  source_lang: "fr",
  target_lang: "en",
  added: 12,
  already_there: 3,
  other_languages: 2,
  left_out: 1,
  units: 15,
};

let sent: { file: string; source_lang: string | null; target_lang: string | null }[];
let pairs: MemoryPair[];

beforeEach(async () => {
  sent = [];
  pairs = [];
  vi.stubGlobal("FormData", await nodeFormData());
  server.use(
    http.get("*/api/projects/p-1/memory", () => HttpResponse.json(pairs)),
    http.get("*/api/system/tiers", () => HttpResponse.json(tiers)),
  );
});
afterEach(() => vi.unstubAllGlobals());

function answer(response: () => Response) {
  server.use(
    http.post("*/api/projects/p-1/memory", async ({ request }) => {
      const form = await request.formData();
      sent.push({
        file: (form.get("file") as File).name,
        source_lang: form.get("source_lang") as string | null,
        target_lang: form.get("target_lang") as string | null,
      });
      pairs = [{ source_lang: "fr", target_lang: "en", units: 15 }];
      return response();
    }),
  );
}

function openDialog(lang = "en", info = project) {
  const view = renderAt(<MemoryImportDialog project={info} lang={lang} open onClose={() => {}} />);
  return { ...view, dialog: screen.getByRole("dialog", { name: "Add past translations" }) };
}

it("imports a TMX file for the set's languages and says what it added in plain words", async () => {
  answer(() => HttpResponse.json(result));
  const { user, dialog } = openDialog();
  expect(await within(dialog).findByText("This set has no past translations yet.")).toBeVisible();
  await within(dialog).findAllByRole("option", { name: "French" });
  expect(within(dialog).getByRole("combobox", { name: "Language of the originals" })).toHaveValue(
    "fr",
  );
  expect(
    within(dialog).getByRole("combobox", { name: "Language they were translated into" }),
  ).toHaveValue("en");
  await user.upload(within(dialog).getByLabelText("Choose a TMX file"), tmx());
  expect(await within(dialog).findByText(/Added 12 past translations/)).toHaveTextContent(
    "Added 12 past translations from French into English. 3 translations the set already had. " +
      "2 translations in other languages skipped. 1 translation left out: one side was empty or " +
      "very long.",
  );
  expect(sent).toEqual([{ file: "past.tmx", source_lang: "fr", target_lang: "en" }]);
  expect(
    await within(dialog).findByText("This set has 15 past translations from French into English."),
  ).toBeVisible();
  expect(dialog).not.toHaveTextContent("already_there");
});

it("shows why a file was refused in plain words", async () => {
  answer(() =>
    HttpResponse.json(
      { detail: "past.tmx has no translations from French into English" },
      { status: 422 },
    ),
  );
  const { user, dialog } = openDialog();
  await user.upload(within(dialog).getByLabelText("Choose a TMX file"), tmx());
  expect(await within(dialog).findByRole("alert")).toHaveTextContent(
    "This file can't be used: past.tmx has no translations from French into English",
  );
  expect(within(dialog).getByRole("button", { name: "Choose another file…" })).toBeEnabled();
});

it("needs both languages before a file can be chosen", async () => {
  const { user, dialog } = openDialog("", { ...project, source_lang: null, target_lang: null });
  await within(dialog).findAllByRole("option", { name: "French" });
  const choose = within(dialog).getByRole("button", { name: "Choose file…" });
  expect(choose).toBeDisabled();
  await user.selectOptions(
    within(dialog).getByRole("combobox", { name: "Language they were translated into" }),
    "ar",
  );
  expect(choose).toBeDisabled();
  await user.selectOptions(
    within(dialog).getByRole("combobox", { name: "Language of the originals" }),
    "fr",
  );
  expect(choose).toBeEnabled();
});

it("takes the languages typed and says when the server could not answer", async () => {
  answer(() => HttpResponse.json({ detail: "boom" }, { status: 500 }));
  const { user, dialog } = openDialog();
  await within(dialog).findAllByRole("option", { name: "French" });
  await user.selectOptions(
    within(dialog).getByRole("combobox", { name: "Language of the originals" }),
    "Other language…",
  );
  await user.type(
    within(dialog).getByLabelText("Language of the originals: language code"),
    "fr-CA",
  );
  await user.click(within(dialog).getByRole("button", { name: "Choose file…" }));
  await user.upload(within(dialog).getByLabelText("Choose a TMX file"), tmx());
  expect(await within(dialog).findByRole("alert")).not.toHaveTextContent("can't be used");
  expect(sent).toEqual([{ file: "past.tmx", source_lang: "fr-CA", target_lang: "en" }]);
});

it("words what a set holds and an import that added nothing", () => {
  expect(
    heldText([
      { source_lang: "fr", target_lang: "en", units: 1 },
      { source_lang: "fr", target_lang: "de", units: 2 },
    ]),
  ).toBe(
    "This set has 1 past translation from French into English, 2 past translations from French " +
      "into German.",
  );
  expect(
    memorySummary({ ...result, added: 0, already_there: 1, other_languages: 0, left_out: 0 }),
  ).toBe("Nothing new to add. 1 translation the set already had.");
});
