import { render, screen, within } from "@testing-library/react";
import type { FlagCode } from "../api/types";
import { FLAG_MEANINGS, FLAG_TITLES } from "../lib/flags";
import { RUN_STATES, runStateStatus, setStatus, STATUS_HELP } from "../lib/status";
import { project } from "../test/fixtures";
import { resetShortcutsForTests, setLetterShortcuts } from "../lib/shortcuts";
import { HelpDialog } from "./HelpDialog";

it("shows the 'to check' status as a labelled example, not as live data", () => {
  render(<HelpDialog open onClose={() => {}} />);
  const help = screen.getByRole("dialog", { name: "Help" });
  const example = within(help).getByRole("group", { name: "Example" });
  expect(example).toHaveTextContent("⚠ 3 to check");
  expect(help).not.toHaveTextContent("2 to check");
});

it("lists the letter shortcuts and says where to turn them off", () => {
  localStorage.clear();
  resetShortcutsForTests();
  render(<HelpDialog open onClose={() => {}} />);
  const help = screen.getByRole("dialog", { name: "Help" });
  const keys = within(help)
    .getAllByRole("term")
    .map((term) => term.textContent);
  expect(keys).toEqual(["n", "p", "Enter", "Esc", "?"]);
  expect(help).toHaveTextContent("You can turn off the letter shortcuts (n, p and ?) in Settings.");
});

it("says when the letter shortcuts are off, and how to turn them back on", () => {
  localStorage.clear();
  resetShortcutsForTests();
  setLetterShortcuts(false);
  render(<HelpDialog open onClose={() => {}} />);
  const help = screen.getByRole("dialog", { name: "Help" });
  const keys = within(help)
    .getAllByRole("term")
    .map((term) => term.textContent);
  expect(keys).toEqual(["Enter", "Esc"]);
  expect(help).toHaveTextContent(
    "The letter shortcuts (n, p and ?) are turned off. To turn them back on, go to Settings.",
  );
});

describe("what the statuses and flags mean (CGL-183)", () => {
  it("explains every flag in one plain sentence, under its panel title", () => {
    render(<HelpDialog open onClose={() => {}} />);
    const help = screen.getByRole("dialog", { name: "Help" });
    const codes = Object.keys(FLAG_TITLES) as FlagCode[];
    expect(Object.keys(FLAG_MEANINGS).sort()).toEqual([...codes].sort());
    for (const code of codes) {
      expect(FLAG_MEANINGS[code]).toMatch(/^[A-Z].*[.]$/);
      const item = within(help).getByText(FLAG_TITLES[code]).closest("li");
      expect(item).toHaveTextContent(FLAG_MEANINGS[code]);
    }
  });

  it("lists every status the app can show", () => {
    render(<HelpDialog open onClose={() => {}} />);
    const help = screen.getByRole("dialog", { name: "Help" });
    const listed = STATUS_HELP.map((s) => s.status.text);
    for (const state of RUN_STATES) {
      for (const finished_at of [null, "2026-10-01T09:05:00Z"]) {
        expect(listed).toContain(runStateStatus({ state, finished_at }).text);
      }
    }
    expect(listed).toContain(setStatus({ ...project, files_ready: 0, open_flags: 0 }).text);
    for (const { status, meaning } of STATUS_HELP) {
      expect(help).toHaveTextContent(`${status.text.replace(/…$/, "")}: ${meaning}`);
      expect(help).toHaveTextContent(meaning);
    }
    for (const word of ["stopped", "waiting for you", "rechecking", "not started"]) {
      expect(help).toHaveTextContent(word);
    }
  });
});
