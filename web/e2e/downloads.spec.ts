import { expect, test, type Page } from "@playwright/test";
import { readFile } from "node:fs/promises";
import { expectNoA11yViolations } from "./a11y";

// CGL-178: the download flows shipped since the first journeys: the XLIFF round trip, subtitle
// files, the own-format downloads, and axe on the Download menu and the dialogs.

const STORY = [
  "Le chat dort près de la fenêtre. Il pleut sur la ville.",
  "Marie ouvre la porte. Le chat se réveille.",
].join("\n\n");

async function pickCode(page: Page, label: "From" | "To", code: string) {
  await page.getByLabel(label, { exact: true }).selectOption({ label: "Other language…" });
  await page.getByLabel(`${label}: language code`).fill(code);
}

/** Drop a file on the start page, translate it fr to en and wait for the finished set. */
async function translateFile(page: Page, name: string, mimeType: string, text: string) {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "New translation" })).toBeVisible();
  await page.getByLabel("Choose files").setInputFiles({
    name,
    mimeType,
    buffer: Buffer.from(text, "utf-8"),
  });
  await pickCode(page, "From", "fr");
  await pickCode(page, "To", "en");
  await page.getByRole("button", { name: "Translate" }).click();
  await expect(page).toHaveURL(/\/t\/[0-9a-f-]+$/);
  await expect(page.getByRole("region", { name: "Summary" })).toContainText("Looks good.", {
    timeout: 60_000,
  });
  await expect(page.getByRole("button", { name: "Download" })).toBeVisible({ timeout: 60_000 });
}

/** Choose a Download menu item that starts a download, and return the file's name and text. */
async function download(page: Page, item: string | RegExp) {
  await page.getByRole("button", { name: "Download" }).click();
  const [file] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("menuitem", { name: item }).click(),
  ]);
  return { name: file.suggestedFilename(), text: await readFile((await file.path())!, "utf-8") };
}

test("download XLIFF, edit a target, bring it back and see the passage edited", async ({
  page,
}) => {
  test.setTimeout(180_000);
  await translateFile(page, `xliff-${Date.now()}.txt`, "text/plain", STORY);

  // Axe on the open Download menu.
  await page.getByRole("button", { name: "Download" }).click();
  await expect(page.getByRole("menuitem", { name: "Web page" })).toBeVisible();
  await expectNoA11yViolations(page, "the open Download menu");
  await page.keyboard.press("Escape");

  const xliff = await download(page, /^File for a translation tool/);
  expect(xliff.name).toMatch(/\.xlf$/);
  expect(xliff.text).toContain("[en] Le chat dort");

  // What a translation tool does: change one target and keep everything else.
  const edited = xliff.text.replace("[en] Le chat dort", "The cat sleeps");
  expect(edited).not.toBe(xliff.text);

  await expect(page.getByText("edited", { exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "Download" }).click();
  await page.getByRole("menuitem", { name: "Bring back edits from a translation tool…" }).click();
  const dialog = page.getByRole("dialog", { name: "Bring back edits from a translation tool" });
  await expectNoA11yViolations(page, "the XLIFF import dialog");
  await dialog.getByLabel("Choose an XLIFF file").setInputFiles({
    name: xliff.name,
    mimeType: "application/xml",
    buffer: Buffer.from(edited, "utf-8"),
  });
  await expect(dialog.getByRole("status")).toContainText("Saved your changes to 1 passage.");
  await expectNoA11yViolations(page, "the XLIFF import dialog with a result");
  await dialog.getByRole("button", { name: "Close" }).click();

  const row = page.getByRole("row").filter({ hasText: "The cat sleeps" });
  await expect(row).toBeVisible();
  await expect(row.getByText("edited", { exact: true })).toBeVisible();
});

test("translate an SRT file and download subtitles with the same cue times", async ({ page }) => {
  test.setTimeout(180_000);
  const srt = [
    "1",
    "00:00:01,000 --> 00:00:03,500",
    "Le chat dort près de la fenêtre.",
    "",
    "2",
    "00:00:04,250 --> 00:00:06,750",
    "Marie ouvre la porte.",
    "",
  ].join("\n");
  await translateFile(page, `sous-titres-${Date.now()}.srt`, "application/x-subrip", srt);

  const file = await download(page, "Subtitle file");
  expect(file.name).toMatch(/\.srt$/);
  const times = (text: string) => text.match(/^\d\d:\d\d:\d\d,\d{3} --> .*$/gm);
  expect(times(file.text)).toEqual(times(srt));
  expect(file.text).toContain("[en] Le chat dort");
  expect(file.text).toContain("[en] Marie ouvre");
});

test("app text files download in their own format", async ({ page }) => {
  test.setTimeout(180_000);
  await translateFile(
    page,
    `texte-${Date.now()}.json`,
    "application/json",
    JSON.stringify({ greeting: "Le chat dort près de la fenêtre.", bye: "Marie ouvre la porte." }),
  );
  const json = await download(page, "App text file (JSON)");
  expect(json.name).toMatch(/\.json$/);
  expect(JSON.parse(json.text)).toEqual({
    greeting: expect.stringContaining("[en] Le chat dort"),
    bye: expect.stringContaining("[en] Marie ouvre"),
  });

  const resx = `<?xml version="1.0" encoding="utf-8"?>
<root>
  <resheader name="resmimetype"><value>text/microsoft-resx</value></resheader>
  <resheader name="version"><value>2.0</value></resheader>
  <data name="greeting" xml:space="preserve"><value>Le chat dort près de la fenêtre.</value></data>
</root>
`;
  await translateFile(page, `texte-${Date.now()}.resx`, "application/xml", resx);
  const out = await download(page, "App text file (RESX)");
  expect(out.name).toMatch(/\.resx$/);
  expect(out.text).toContain("[en] Le chat dort");
});

test("axe on Help and Settings", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "New translation" })).toBeVisible();
  await page.getByRole("button", { name: "Help", exact: true }).click();
  await expect(page.getByRole("dialog", { name: "Help" })).toBeVisible();
  await expectNoA11yViolations(page, "Help");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog", { name: "Help" })).toHaveCount(0);

  await page.goto("/settings");
  await expect(page.getByRole("heading", { name: "Settings" })).toBeVisible();
  await expectNoA11yViolations(page, "Settings");
});
