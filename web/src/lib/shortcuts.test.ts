import { act, renderHook } from "@testing-library/react";
import {
  letterShortcutsOn,
  resetShortcutsForTests,
  setLetterShortcuts,
  SHORTCUTS_KEY,
  useLetterShortcuts,
} from "./shortcuts";

beforeEach(() => {
  localStorage.clear();
  resetShortcutsForTests();
});

it("is on until someone turns it off", () => {
  expect(letterShortcutsOn()).toBe(true);
});

it("remembers the choice", () => {
  setLetterShortcuts(false);
  expect(localStorage.getItem(SHORTCUTS_KEY)).toBe("off");
  expect(letterShortcutsOn()).toBe(false);
  setLetterShortcuts(true);
  expect(localStorage.getItem(SHORTCUTS_KEY)).toBe("on");
  expect(letterShortcutsOn()).toBe(true);
  localStorage.setItem(SHORTCUTS_KEY, "maybe");
  expect(letterShortcutsOn()).toBe(true); // an unknown value is ignored
});

it("falls back to memory when storage throws", () => {
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new Error("blocked");
  });
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new Error("blocked");
  });
  expect(letterShortcutsOn()).toBe(true);
  setLetterShortcuts(false);
  expect(letterShortcutsOn()).toBe(false);
});

it("updates every reader when the choice changes", () => {
  const { result, unmount } = renderHook(() => useLetterShortcuts());
  expect(result.current.on).toBe(true);
  act(() => result.current.setOn(false));
  expect(result.current.on).toBe(false);
  act(() => setLetterShortcuts(true));
  expect(result.current.on).toBe(true);
  unmount();
});
