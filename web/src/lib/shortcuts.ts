import { useSyncExternalStore } from "react";

/** CGL-173 (WCAG 2.1.4): the single-letter shortcuts, n, p and ?, can be turned off, so speech
 * input or a stray key press does not move the page. Enter, Esc and keys held with Ctrl, Alt or
 * Cmd are not single-letter shortcuts and always work. On until someone turns them off;
 * remembered like the theme (theme.ts). */
export const SHORTCUTS_KEY = "coglossa.shortcuts";

// When the browser refuses storage (a private window, a policy), the choice lasts the session.
let memory: boolean | null = null;
const listeners = new Set<() => void>();

/** Read at the moment a key is pressed, so a change in Settings applies at once. */
export function letterShortcutsOn(): boolean {
  if (memory !== null) return memory;
  try {
    return localStorage.getItem(SHORTCUTS_KEY) !== "off";
  } catch {
    return true;
  }
}

export function setLetterShortcuts(on: boolean): void {
  try {
    localStorage.setItem(SHORTCUTS_KEY, on ? "on" : "off");
    memory = null;
  } catch {
    memory = on;
  }
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useLetterShortcuts(): { on: boolean; setOn: (on: boolean) => void } {
  const on = useSyncExternalStore(subscribe, letterShortcutsOn);
  return { on, setOn: setLetterShortcuts };
}

export function resetShortcutsForTests(): void {
  memory = null;
}
