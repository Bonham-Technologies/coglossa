import { fireEvent, screen, within } from "@testing-library/react";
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
  expect(await within(dialog).findByRole("listitem")).toHaveTextContent(
    "15 past translations from French into English",
  );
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

describe("removing a language pair (CGL-208)", () => {
  let removed: { source_lang: string | null; target_lang: string | null }[];

  beforeEach(() => {
    removed = [];
    pairs = [
      { source_lang: "fr", target_lang: "de", units: 1 },
      { source_lang: "fr", target_lang: "en", units: 15 },
    ];
  });

  function answerRemove(response: () => Response | Promise<Response>) {
    server.use(
      http.delete("*/api/projects/p-1/memory", async ({ request }) => {
        const url = new URL(request.url);
        removed.push({
          source_lang: url.searchParams.get("source_lang"),
          target_lang: url.searchParams.get("target_lang"),
        });
        const reply = await response();
        if (reply.ok) pairs = pairs.filter((p) => p.target_lang !== "en");
        return reply;
      }),
    );
  }

  const removedEnglish = () =>
    HttpResponse.json({ source_lang: "fr", target_lang: "en", removed: 15 });

  async function openWithPairs() {
    const onClose = vi.fn();
    const view = renderAt(
      <MemoryImportDialog project={project} lang="en" open onClose={onClose} />,
    );
    const dialog = screen.getByRole("dialog", { name: "Add past translations" });
    const button = await within(dialog).findByRole("button", {
      name: "Remove past translations from French into English",
    });
    return { ...view, dialog, button, onClose };
  }

  it("lists each pair with its count and a Remove button named for the pair", async () => {
    const { dialog } = await openWithPairs();
    const items = within(dialog).getAllByRole("listitem");
    expect(items.map((li) => li.textContent)).toEqual([
      "1 past translation from French into GermanRemove",
      "15 past translations from French into EnglishRemove",
    ]);
    expect(
      within(dialog).getByRole("button", {
        name: "Remove past translations from French into German",
      }),
    ).toBeVisible();
  });

  it("asks first, naming the pair and the count; Cancel changes nothing", async () => {
    answerRemove(removedEnglish);
    const { user, dialog, button } = await openWithPairs();
    await user.click(button);
    const question = within(dialog).getByRole("alertdialog", { name: "Remove past translations" });
    expect(question).toHaveAccessibleDescription(
      "Remove 15 past translations from French into English? Later translations in this set " +
        "won't use them. This can't be undone.",
    );
    const cancel = within(question).getByRole("button", { name: "Cancel" });
    expect(cancel).toHaveFocus();
    await user.click(cancel);
    expect(within(dialog).queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(button).toHaveFocus();
    expect(removed).toEqual([]);
    expect(within(dialog).getAllByRole("listitem")).toHaveLength(2);
  });

  // jsdom has no Escape on a <dialog>: the browser's "cancel" event stands in for it
  const escape = (dialog: HTMLElement) =>
    fireEvent(dialog, new Event("cancel", { cancelable: true }));

  it("Escape closes only the question and removes nothing", async () => {
    answerRemove(removedEnglish);
    const { user, dialog, button, onClose } = await openWithPairs();
    await user.click(button);
    escape(dialog);
    expect(within(dialog).queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(button).toHaveFocus();
    expect(onClose).not.toHaveBeenCalled();
    expect(removed).toEqual([]);
    escape(dialog);
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("removes the pair, says so, moves focus to that line and lists what is left", async () => {
    answerRemove(removedEnglish);
    const { user, dialog, button } = await openWithPairs();
    await user.click(button);
    const question = within(dialog).getByRole("alertdialog");
    await user.click(within(question).getByRole("button", { name: "Remove" }));
    const done = await within(dialog).findByText(
      "Removed 15 past translations from French into English.",
    );
    expect(done).toHaveFocus();
    expect(removed).toEqual([{ source_lang: "fr", target_lang: "en" }]);
    expect(within(dialog).queryByRole("alertdialog")).not.toBeInTheDocument();
    await vi.waitFor(() => expect(within(dialog).getAllByRole("listitem")).toHaveLength(1));
    expect(within(dialog).getByRole("listitem")).toHaveTextContent(
      "1 past translation from French into German",
    );
  });

  it("keeps the question open while the removal is under way", async () => {
    let release = () => {};
    answerRemove(
      () =>
        new Promise<Response>((resolve) => {
          release = () => resolve(removedEnglish());
        }),
    );
    const { user, dialog, button, onClose } = await openWithPairs();
    await user.click(button);
    const question = within(dialog).getByRole("alertdialog");
    const confirm = within(question).getByRole("button", { name: "Remove" });
    await user.click(confirm);
    await vi.waitFor(() => expect(removed).toHaveLength(1));
    await user.click(confirm);
    await user.click(within(question).getByRole("button", { name: "Cancel" }));
    escape(dialog);
    expect(within(dialog).getByRole("alertdialog")).toBe(question);
    expect(onClose).not.toHaveBeenCalled();
    expect(removed).toHaveLength(1);
    release();
    expect(
      await within(dialog).findByText("Removed 15 past translations from French into English."),
    ).toHaveFocus();
  });

  it("closes the question and shows why when the removal fails, keeping the pair", async () => {
    answerRemove(() => HttpResponse.json({ detail: "boom" }, { status: 500 }));
    const { user, dialog, button } = await openWithPairs();
    await user.click(button);
    await user.click(
      within(within(dialog).getByRole("alertdialog")).getByRole("button", { name: "Remove" }),
    );
    expect(await within(dialog).findByRole("alert")).toBeVisible();
    expect(within(dialog).queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(within(dialog).getAllByRole("listitem")).toHaveLength(2);
  });

  it("clears an earlier import's summary once a pair is removed", async () => {
    answer(() => HttpResponse.json(result));
    answerRemove(removedEnglish);
    const { user, dialog } = await openWithPairs();
    await within(dialog).findAllByRole("option", { name: "French" });
    await user.upload(within(dialog).getByLabelText("Choose a TMX file"), tmx());
    expect(await within(dialog).findByText(/Added 12 past translations/)).toBeVisible();
    const button = await within(dialog).findByRole("button", {
      name: "Remove past translations from French into English",
    });
    await user.click(button);
    await user.click(
      within(within(dialog).getByRole("alertdialog")).getByRole("button", { name: "Remove" }),
    );
    await within(dialog).findByText("Removed 15 past translations from French into English.");
    expect(within(dialog).queryByText(/Added 12 past translations/)).not.toBeInTheDocument();
  });
});
