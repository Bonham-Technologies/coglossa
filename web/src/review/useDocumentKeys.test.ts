import { fireEvent, renderHook } from "@testing-library/react";
import { resetShortcutsForTests, setLetterShortcuts } from "../lib/shortcuts";
import { useDocumentKeys } from "./useDocumentKeys";

function setup() {
  const actions = { next: vi.fn(), previous: vi.fn(), toggle: vi.fn(), close: vi.fn() };
  renderHook(() => useDocumentKeys(actions));
  return actions;
}

function press(key: string): boolean {
  // fireEvent returns false when a listener called preventDefault
  return fireEvent.keyDown(document.body, { key });
}

beforeEach(() => {
  localStorage.clear();
  resetShortcutsForTests();
});

it("walks with n and p, opens with Enter and closes with Esc", () => {
  const actions = setup();
  expect(press("n")).toBe(false);
  expect(press("p")).toBe(false);
  press("Enter");
  press("Escape");
  expect(actions.next).toHaveBeenCalledTimes(1);
  expect(actions.previous).toHaveBeenCalledTimes(1);
  expect(actions.toggle).toHaveBeenCalledTimes(1);
  expect(actions.close).toHaveBeenCalledTimes(1);
});

it("ignores n and p when the letter shortcuts are off, but Enter and Esc still work", () => {
  setLetterShortcuts(false);
  const actions = setup();
  expect(press("n")).toBe(true); // left alone, not swallowed
  expect(press("p")).toBe(true);
  press("?");
  expect(actions.next).not.toHaveBeenCalled();
  expect(actions.previous).not.toHaveBeenCalled();
  press("Enter");
  press("Escape");
  expect(actions.toggle).toHaveBeenCalledTimes(1);
  expect(actions.close).toHaveBeenCalledTimes(1);
});

it("follows the setting while the page is open", () => {
  const actions = setup();
  setLetterShortcuts(false);
  press("n");
  expect(actions.next).not.toHaveBeenCalled();
  setLetterShortcuts(true);
  press("n");
  expect(actions.next).toHaveBeenCalledTimes(1);
});

it("leaves keys with Ctrl, Alt or Cmd to the browser", () => {
  const actions = setup();
  fireEvent.keyDown(document.body, { key: "n", ctrlKey: true });
  fireEvent.keyDown(document.body, { key: "p", metaKey: true });
  fireEvent.keyDown(document.body, { key: "Enter", altKey: true });
  expect(actions.next).not.toHaveBeenCalled();
  expect(actions.previous).not.toHaveBeenCalled();
  expect(actions.toggle).not.toHaveBeenCalled();
});
