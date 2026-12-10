import { pieces, type Piece } from "./highlight";

/** The longest search the server takes (CGL-151). */
export const MAX_SEARCH = 200;

// The accents a search ignores, as the server's search drops them (engine store/review.py
// _MARKS): Latin, Greek and Cyrillic diacritics, never the vowel signs of other scripts.
const MARK_RANGES = [
  [0x0300, 0x036f],
  [0x1ab0, 0x1aff],
  [0x1dc0, 0x1dff],
  [0x20d0, 0x20ff],
  [0xfe20, 0xfe2f],
];
const hex = (n: number) => `\\u{${n.toString(16)}}`;
const MARKS = new RegExp(
  `[${MARK_RANGES.map(([a, b]) => `${hex(a!)}-${hex(b!)}`).join("")}]`,
  "gu",
);

function foldOne(char: string): string {
  return char.normalize("NFKD").replace(MARKS, "").toLowerCase().replaceAll("ς", "σ");
}

/** Case, accents and compatibility forms (ﬁ: fi) set aside, as the server compares. */
export function fold(text: string): string {
  return Array.from(text, foldOne).join("");
}

/** Whether `query` has anything to find once spaces and accents are set aside. */
export function isSearch(query: string): boolean {
  return fold(query).trim() !== "";
}

/** The search in the page's address. */
export function searchFrom(params: URLSearchParams): string {
  return (params.get("q") ?? "").slice(0, MAX_SEARCH);
}

/** `text` in pieces, every match of `query` marked in the text's own letters. The original's
 * sentences come joined as the server joins them, so a match across two of them is marked too. */
export function marked(text: string, query: string): Piece[] {
  const needle = fold(query).trim();
  const flags = new Array<boolean>(text.length).fill(false);
  if (needle) {
    // the folded text, and for each of its units the original letter it came from
    let folded = "";
    const from: { start: number; end: number }[] = [];
    let at = 0;
    for (const char of text) {
      const start = at;
      at += char.length;
      const one = foldOne(char);
      for (let i = 0; i < one.length; i++) from.push({ start, end: at });
      folded += one;
    }
    for (let i = folded.indexOf(needle); i !== -1; i = folded.indexOf(needle, i + 1)) {
      flags.fill(true, from[i]!.start, from[i + needle.length - 1]!.end);
    }
  }
  return pieces(text, flags);
}
