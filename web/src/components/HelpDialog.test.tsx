import { render, screen, within } from "@testing-library/react";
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
