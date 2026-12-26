import { fireEvent, screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { recentLanguages, resetRecentForTests } from "../lib/languages";
import { me, project, tiers } from "../test/fixtures";
import { renderAt } from "../test/render";
import { server } from "../test/server";
import { enqueueUploads } from "../upload/queue";
import { NewTranslationPage, readsAudio, readsPictures, uploadLimit } from "./NewTranslationPage";

vi.mock("../upload/queue", () => ({ enqueueUploads: vi.fn() }));

let created: unknown[] = [];

beforeEach(() => {
  created = [];
  localStorage.clear();
  resetRecentForTests();
  vi.mocked(enqueueUploads).mockClear();
  server.use(
    http.get("*/api/system/tiers", () => HttpResponse.json(tiers)),
    http.get("*/api/me", () => HttpResponse.json({ ...me, max_upload_mb: 4 })),
    http.post("*/api/projects", async ({ request }) => {
      const body = (await request.json()) as { name: string };
      created.push(body);
      return HttpResponse.json({ ...project, id: "p-9", name: body.name }, { status: 201 });
    }),
  );
});

it("starts a translation from chosen files and opens it", async () => {
  const { user, router } = renderAt(<NewTranslationPage />);
  expect(screen.getByRole("heading", { name: "New translation" })).toBeInTheDocument();
  const translate = screen.getByRole("button", { name: "Translate" });
  expect(translate).toBeDisabled();
  await user.upload(screen.getByLabelText("Choose files"), [
    new File(["Il pleut."], "Welcome letter.docx"),
  ]);
  await screen.findAllByRole("option", { name: "English" });
  await user.selectOptions(screen.getByLabelText("To"), "en");
  await user.click(translate);
  await vi.waitFor(() => expect(router.state.location.pathname).toBe("/t/p-9"));
  expect(created).toEqual([
    { name: "Welcome letter", target_lang: "en", source_lang: null, pipeline_profile: null },
  ]);
  expect(enqueueUploads).toHaveBeenCalledWith(
    "p-9",
    [expect.objectContaining({ name: "Welcome letter.docx" })],
    { target_lang: "en", source_lang: null, pipeline_profile: null },
    expect.anything(),
  );
  expect(recentLanguages()).toEqual(["en"]);
});

it("translates pasted text with a chosen source and length", async () => {
  const { user, router } = renderAt(<NewTranslationPage />);
  await user.click(screen.getByRole("tab", { name: "Paste text" }));
  await user.type(screen.getByLabelText("Text to translate"), "Bienvenue au centre communautaire");
  await screen.findAllByRole("option", { name: "English" });
  await user.selectOptions(screen.getByLabelText("From"), "fr");
  await user.selectOptions(screen.getByLabelText("To"), "en");
  await user.click(screen.getByText("More options"));
  await user.selectOptions(screen.getByLabelText("Length"), "Long document");
  await user.click(screen.getByRole("button", { name: "Translate" }));
  await vi.waitFor(() => expect(router.state.location.pathname).toBe("/t/p-9"));
  expect(created).toEqual([
    {
      name: "Bienvenue au centre communautaire",
      target_lang: "en",
      source_lang: "fr",
      pipeline_profile: "long-form",
    },
  ]);
  const [, files] = vi.mocked(enqueueUploads).mock.calls[0]!;
  expect(files[0]!.name).toBe("Bienvenue au centre communautaire.txt");
});

it("warns about a less-practised language and leaves unusable files out", async () => {
  const { user } = renderAt(<NewTranslationPage />);
  await user.upload(screen.getByLabelText("Choose files"), [
    new File(["x"], "a.txt"),
    new File([new Uint8Array(5 * 1024 * 1024)], "big.pdf"),
  ]);
  await screen.findAllByRole("option", { name: "Amharic" });
  await user.selectOptions(screen.getByLabelText("To"), "am");
  expect(
    screen.getByText("Coglossa has less practice with Amharic, so check carefully."),
  ).toBeInTheDocument();
  expect(screen.getByText("Files marked in red will be left out.")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Translate" }));
  await vi.waitFor(() => expect(enqueueUploads).toHaveBeenCalled());
  const [, files] = vi.mocked(enqueueUploads).mock.calls[0]!;
  expect(files.map((f) => f.name)).toEqual(["a.txt"]);
});

it("shows why the set could not be created", async () => {
  server.use(
    http.post("*/api/projects", () =>
      HttpResponse.json({ detail: "The server is busy." }, { status: 503 }),
    ),
  );
  const { user } = renderAt(<NewTranslationPage />);
  await user.upload(screen.getByLabelText("Choose files"), [new File(["x"], "a.txt")]);
  await screen.findAllByRole("option", { name: "English" });
  await user.selectOptions(screen.getByLabelText("To"), "en");
  await user.click(screen.getByRole("button", { name: "Translate" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The server is busy.");
  expect(enqueueUploads).not.toHaveBeenCalled();
});

it("translates a picture of text when the server reads pictures (CGL-160)", async () => {
  server.use(http.get("*/api/me", () => HttpResponse.json({ ...me, reads_pictures: true })));
  const { user } = renderAt(<NewTranslationPage />);
  await screen.findByText(/or pictures of text \(PNG, JPEG, TIFF\)/);
  await user.upload(screen.getByLabelText("Choose files"), [new File(["x"], "scan.png")]);
  await screen.findAllByRole("option", { name: "English" });
  await user.selectOptions(screen.getByLabelText("To"), "en");
  await user.click(screen.getByRole("button", { name: "Translate" }));
  await vi.waitFor(() =>
    expect(enqueueUploads).toHaveBeenCalledWith(
      "p-9",
      [expect.objectContaining({ name: "scan.png" })],
      expect.anything(),
      expect.anything(),
    ),
  );
  expect(readsPictures({ ...me, reads_pictures: true })).toBe(true);
  expect(readsPictures(me)).toBe(false);
  expect(readsPictures(undefined)).toBe(false);
});

it("reads the upload limit from who is signed in", () => {
  expect(uploadLimit({ ...me, max_upload_mb: 4 })).toBe(4);
  expect(uploadLimit(undefined)).toBeNull();
});

it("says why pasted text over the limit cannot be translated", async () => {
  server.use(http.get("*/api/me", () => HttpResponse.json({ ...me, max_upload_mb: 1 })));
  const { user } = renderAt(<NewTranslationPage />);
  await user.click(screen.getByRole("tab", { name: "Paste text" }));
  await screen.findAllByRole("option", { name: "English" });
  await user.selectOptions(screen.getByLabelText("To"), "en");
  const box = screen.getByLabelText("Text to translate");
  await vi.waitFor(() => {
    fireEvent.change(box, { target: { value: "a".repeat(1024 * 1024 + 1) } });
    expect(screen.getByRole("button", { name: "Translate" })).toBeDisabled();
    const note = within(screen.getByRole("tabpanel")).getByRole("status");
    expect(note).toHaveTextContent(
      "This text is too long (the limit is 1 MB). Split it into shorter parts and translate each one.",
    );
    expect(box).toHaveAttribute("aria-describedby", note.id);
  });
  // Both problems at once: each keeps its own message.
  await user.selectOptions(screen.getByLabelText("From"), "en");
  expect(screen.getByText(/From and To are the same language/)).toBeInTheDocument();
  expect(within(screen.getByRole("tabpanel")).getByRole("status")).toHaveTextContent(
    "This text is too long",
  );
  await user.selectOptions(screen.getByLabelText("From"), "Detect automatically");
  fireEvent.change(box, { target: { value: "short" } });
  expect(within(screen.getByRole("tabpanel")).getByRole("status")).toBeEmptyDOMElement();
  expect(box).not.toHaveAttribute("aria-describedby");
  expect(screen.getByRole("button", { name: "Translate" })).toBeEnabled();
});

it("makes Files, Paste text and Check a translation a proper tab set, moved by the arrow keys", async () => {
  const { user } = renderAt(<NewTranslationPage />);
  const files = screen.getByRole("tab", { name: "Files" });
  const paste = screen.getByRole("tab", { name: "Paste text" });
  const check = screen.getByRole("tab", { name: "Check a translation" });
  expect(files).toHaveAttribute("aria-selected", "true");
  expect(files).toHaveAttribute("tabindex", "0");
  expect(paste).toHaveAttribute("tabindex", "-1");
  const panel = screen.getByRole("tabpanel", { name: "Files" });
  expect(files).toHaveAttribute("aria-controls", panel.id);
  expect(panel).toHaveAttribute("aria-labelledby", files.id);
  expect(screen.getByLabelText("Text to translate")).not.toBeVisible();
  files.focus();
  await user.keyboard("{ArrowRight}");
  expect(paste).toHaveFocus();
  expect(paste).toHaveAttribute("aria-selected", "true");
  expect(paste).toHaveAttribute("tabindex", "0");
  expect(files).toHaveAttribute("tabindex", "-1");
  expect(screen.getByRole("tabpanel", { name: "Paste text" })).toContainElement(
    screen.getByLabelText("Text to translate"),
  );
  await user.keyboard("{ArrowRight}");
  expect(check).toHaveFocus();
  await user.keyboard("{ArrowRight}"); // wraps
  expect(files).toHaveFocus();
  await user.keyboard("{ArrowLeft}"); // wraps back
  expect(check).toHaveFocus();
  await user.keyboard("{Home}");
  expect(files).toHaveFocus();
  expect(files).toHaveAttribute("aria-selected", "true");
  await user.keyboard("{End}");
  expect(check).toHaveFocus();
  expect(check).toHaveAttribute("aria-selected", "true");
});

async function startOne(user: ReturnType<typeof renderAt>["user"]) {
  await user.upload(screen.getByLabelText("Choose files"), [new File(["Il pleut."], "a.txt")]);
  await screen.findAllByRole("option", { name: "English" });
  await user.selectOptions(screen.getByLabelText("To"), "en");
}

it("asks which team when the person has two, remembers it, and sends it", async () => {
  server.use(
    http.get("*/api/me", () =>
      HttpResponse.json({ ...me, admin: false, teams: ["desk-a", "desk-b"] }),
    ),
  );
  const { user, router } = renderAt(<NewTranslationPage />);
  const team = await screen.findByLabelText("Team");
  expect(screen.getByRole("option", { name: "Only me" })).toBeInTheDocument();
  await user.selectOptions(team, "desk-b");
  await startOne(user);
  await user.click(screen.getByRole("button", { name: "Translate" }));
  await vi.waitFor(() => expect(router.state.location.pathname).toBe("/t/p-9"));
  expect(created).toEqual([expect.objectContaining({ team: "desk-b" })]);
  expect(localStorage.getItem("coglossa.team")).toBe("desk-b");
});

it("sends no team for Only me", async () => {
  server.use(
    http.get("*/api/me", () =>
      HttpResponse.json({ ...me, admin: false, teams: ["desk-a", "desk-b"] }),
    ),
  );
  const { user, router } = renderAt(<NewTranslationPage />);
  await user.selectOptions(await screen.findByLabelText("Team"), "Only me");
  await startOne(user);
  await user.click(screen.getByRole("button", { name: "Translate" }));
  await vi.waitFor(() => expect(router.state.location.pathname).toBe("/t/p-9"));
  expect(created[0]).not.toHaveProperty("team");
});

it("uses the one team without asking", async () => {
  server.use(
    http.get("*/api/me", () => HttpResponse.json({ ...me, admin: false, teams: ["desk-a"] })),
  );
  const { user, router } = renderAt(<NewTranslationPage />);
  await startOne(user);
  expect(screen.queryByLabelText("Team")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Translate" }));
  await vi.waitFor(() => expect(router.state.location.pathname).toBe("/t/p-9"));
  expect(created).toEqual([expect.objectContaining({ team: "desk-a" })]);
});

it("waits for who is signed in before it can translate", async () => {
  // CGL-31: until /api/me answers, a one-team person's set would be made personal.
  let answer: () => void = () => {};
  const signedIn = new Promise<void>((resolve) => (answer = resolve));
  server.use(
    http.get("*/api/me", async () => {
      await signedIn;
      return HttpResponse.json({ ...me, admin: false, teams: ["desk-a"] });
    }),
  );
  const { user, router } = renderAt(<NewTranslationPage />);
  await startOne(user);
  const translate = screen.getByRole("button", { name: "Translate" });
  expect(translate).toBeDisabled();
  answer();
  await vi.waitFor(() => expect(translate).toBeEnabled());
  await user.click(translate);
  await vi.waitFor(() => expect(router.state.location.pathname).toBe("/t/p-9"));
  expect(created).toEqual([expect.objectContaining({ team: "desk-a" })]);
});

it("says so when it cannot tell who is signed in", async () => {
  server.use(
    http.get("*/api/me", () => HttpResponse.json({ detail: "it broke" }, { status: 500 })),
  );
  const { user } = renderAt(<NewTranslationPage />);
  await startOne(user);
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Translate" })).toBeDisabled();
});

it("won't translate a language into itself, but allows regional variants", async () => {
  const { user } = renderAt(<NewTranslationPage />);
  await user.upload(screen.getByLabelText("Choose files"), [new File(["Hello."], "Note.docx")]);
  await screen.findAllByRole("option", { name: "English" });
  const translate = screen.getByRole("button", { name: "Translate" });
  const note = screen.getAllByRole("status").find((el) => el.className.includes("error"))!;
  await user.selectOptions(screen.getByLabelText("From"), "en");
  await user.selectOptions(screen.getByLabelText("To"), "en");
  expect(translate).toBeDisabled();
  expect(note).toHaveTextContent(
    "From and To are the same language. Choose a different language to translate into.",
  );
  await user.selectOptions(screen.getByLabelText("To"), "fr");
  expect(translate).toBeEnabled();
  expect(note).toBeEmptyDOMElement();
});

it("treats en-US and en-GB as different, and Detect automatically as never the same", async () => {
  const { user } = renderAt(<NewTranslationPage />);
  await user.upload(screen.getByLabelText("Choose files"), [new File(["Hello."], "Note.docx")]);
  await screen.findAllByRole("option", { name: "English" });
  const translate = screen.getByRole("button", { name: "Translate" });
  await user.selectOptions(screen.getByLabelText("To"), "en");
  expect(translate).toBeEnabled();
  await user.selectOptions(screen.getByLabelText("From"), "en");
  expect(translate).toBeDisabled();
  await user.selectOptions(screen.getByLabelText("From"), "Other language…");
  await user.type(screen.getByLabelText("From: language code"), "en-US");
  await user.selectOptions(screen.getByLabelText("To"), "Other language…");
  await user.type(screen.getByLabelText("To: language code"), "en-GB");
  expect(translate).toBeEnabled();
  expect(screen.queryByText(/From and To are the same language/)).not.toBeInTheDocument();
  await user.clear(screen.getByLabelText("To: language code"));
  await user.type(screen.getByLabelText("To: language code"), "EN_us");
  expect(translate).toBeDisabled();
});

it("checks a translation made elsewhere in the two languages chosen", async () => {
  const { user, router } = renderAt(<NewTranslationPage />);
  await user.click(screen.getByRole("tab", { name: "Check a translation" }));
  expect(screen.getByText(/Already have a translation\?/)).toBeInTheDocument();
  expect(screen.queryByText("More options")).not.toBeInTheDocument();
  const check = screen.getByRole("button", { name: "Check" });
  await user.upload(screen.getByLabelText("Choose translations to check"), [
    new File(["Il pleut.,It rains."], "contractor.csv"),
  ]);
  await screen.findAllByRole("option", { name: "English" });
  // the original's language is never detected: the button waits for it
  const from = screen.getByLabelText("From");
  expect(within(from).queryByRole("option", { name: "Detect automatically" })).toBeNull();
  await user.selectOptions(screen.getByLabelText("To"), "en");
  expect(check).toBeDisabled();
  await user.selectOptions(from, "fr");
  await user.click(check);
  await vi.waitFor(() => expect(router.state.location.pathname).toBe("/t/p-9"));
  expect(created).toEqual([
    { name: "contractor", target_lang: "en", source_lang: "fr", pipeline_profile: null },
  ]);
  expect(enqueueUploads).toHaveBeenCalledWith(
    "p-9",
    [expect.objectContaining({ name: "contractor.csv" })],
    { target_lang: "en", source_lang: "fr", pipeline_profile: null, check: true },
    expect.anything(),
  );
});

it("translates a recording when the server has a speech model (CGL-198)", async () => {
  server.use(http.get("*/api/me", () => HttpResponse.json({ ...me, reads_audio: true })));
  const { user } = renderAt(<NewTranslationPage />);
  await screen.findByText(/or recordings of speech \(WAV, MP3, M4A\)/);
  await user.upload(screen.getByLabelText("Choose files"), [new File(["x"], "talk.mp3")]);
  await screen.findAllByRole("option", { name: "English" });
  await user.selectOptions(screen.getByLabelText("To"), "en");
  await user.click(screen.getByRole("button", { name: "Translate" }));
  await vi.waitFor(() =>
    expect(enqueueUploads).toHaveBeenCalledWith(
      "p-9",
      [expect.objectContaining({ name: "talk.mp3" })],
      expect.anything(),
      expect.anything(),
    ),
  );
  expect(readsAudio({ ...me, reads_audio: true })).toBe(true);
  expect(readsAudio(me)).toBe(false);
  expect(readsAudio(undefined)).toBe(false);
});

it("checks a translation against its original as two files (CGL-285)", async () => {
  const { user, router } = renderAt(<NewTranslationPage />);
  await user.click(screen.getByRole("tab", { name: "Check a translation" }));
  expect(screen.getByRole("radio", { name: "One file of pairs" })).toBeChecked();
  await user.click(screen.getByRole("radio", { name: "The original and its translation" }));
  expect(screen.queryByLabelText("Choose translations to check")).not.toBeInTheDocument();
  await screen.findAllByRole("option", { name: "English" });
  await user.selectOptions(screen.getByLabelText("From"), "fr");
  await user.selectOptions(screen.getByLabelText("To"), "en");
  const check = screen.getByRole("button", { name: "Check" });
  await user.upload(
    screen.getByLabelText("Choose the original"),
    new File([new Uint8Array(1.5 * 1024 * 1024)], "conte.docx"),
  );
  expect(check).toBeDisabled(); // both files are needed
  const second = screen.getByLabelText("Choose the translation");
  await user.upload(second, new File([new Uint8Array(3 * 1024 * 1024)], "big.docx"));
  expect(
    await screen.findByText("Together the two files are 4.5 MB, and the limit is 4 MB."),
  ).toBeInTheDocument();
  expect(check).toBeDisabled();
  await user.upload(second, new File(["y"], "tale.docx"));
  expect(screen.queryByText(/Together the two files/)).not.toBeInTheDocument();
  await user.click(check);
  await vi.waitFor(() => expect(router.state.location.pathname).toBe("/t/p-9"));
  expect(created).toEqual([
    { name: "conte", target_lang: "en", source_lang: "fr", pipeline_profile: null },
  ]);
  expect(enqueueUploads).toHaveBeenCalledTimes(1);
  expect(enqueueUploads).toHaveBeenCalledWith(
    "p-9",
    [expect.objectContaining({ name: "conte.docx" })],
    {
      target_lang: "en",
      source_lang: "fr",
      pipeline_profile: null,
      check: true,
      translation: expect.objectContaining({ name: "tale.docx" }),
    },
    expect.anything(),
  );
});

it("keeps the files of pairs apart from the two files (CGL-285)", async () => {
  const { user } = renderAt(<NewTranslationPage />);
  await user.click(screen.getByRole("tab", { name: "Check a translation" }));
  await user.upload(screen.getByLabelText("Choose translations to check"), [
    new File(["a,b"], "pairs.csv"),
  ]);
  await screen.findAllByRole("option", { name: "English" });
  await user.selectOptions(screen.getByLabelText("From"), "fr");
  await user.selectOptions(screen.getByLabelText("To"), "en");
  expect(screen.getByRole("button", { name: "Check" })).toBeEnabled();
  await user.click(screen.getByRole("radio", { name: "The original and its translation" }));
  expect(screen.getByRole("button", { name: "Check" })).toBeDisabled();
  await user.click(screen.getByRole("radio", { name: "One file of pairs" }));
  expect(screen.getByRole("list", { name: "Chosen files" })).toHaveTextContent("pairs.csv");
  expect(screen.getByRole("button", { name: "Check" })).toBeEnabled();
});

it("sends the instructions for the translators with the files (CGL-284)", async () => {
  const { user } = renderAt(<NewTranslationPage />);
  await screen.findAllByRole("option", { name: "English" });
  await user.upload(screen.getByLabelText("Choose files"), [new File(["x"], "a.txt")]);
  await user.click(screen.getByText("More options"));
  const box = screen.getByLabelText("Instructions for the translators");
  expect(box).toHaveAccessibleDescription(/0 of 2,000 characters/);
  expect(box).not.toHaveAccessibleDescription(/English/);
  await user.selectOptions(screen.getByLabelText("To"), "en");
  expect(box).toHaveAccessibleDescription(/Used for new translations into English in this set\./);
  const translate = screen.getByRole("button", { name: "Translate" });
  fireEvent.change(box, { target: { value: "x".repeat(2001) } });
  expect(screen.getByText(/instructions for the translators are too long/)).toBeInTheDocument();
  expect(translate).toBeDisabled();
  // closing More options leaves the reason in sight
  await user.click(screen.getByText("More options"));
  expect(
    screen.getByText(/instructions for the translators are too long/).closest("details"),
  ).toBeNull();
  await user.click(screen.getByText("More options"));
  // counted as the server counts: an emoji is one character, blank edges none
  fireEvent.change(box, { target: { value: ` ${"🐈".repeat(2000)}\n` } });
  expect(
    screen.queryByText(/instructions for the translators are too long/),
  ).not.toBeInTheDocument();
  expect(translate).toBeEnabled();
  fireEvent.change(box, { target: { value: ' Say "you".\n{{ x }} ' } });
  expect(box).toHaveAccessibleDescription(/18 of 2,000 characters/);
  await user.click(translate);
  await vi.waitFor(() =>
    expect(enqueueUploads).toHaveBeenCalledWith(
      "p-9",
      expect.anything(),
      expect.objectContaining({ instructions: 'Say "you".\n{{ x }}' }),
      expect.anything(),
    ),
  );
});
