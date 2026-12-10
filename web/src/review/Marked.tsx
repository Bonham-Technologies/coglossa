import { Fragment, useMemo } from "react";
import { marked } from "./search";

/** `text` with every match of the search `query` marked (CGL-151). */
export function Marked({ text, query }: { text: string; query: string }) {
  const pieces = useMemo(() => (query ? marked(text, query) : null), [text, query]);
  if (pieces === null) return text;
  return pieces.map((p, i) =>
    p.mark ? <mark key={i}>{p.text}</mark> : <Fragment key={i}>{p.text}</Fragment>,
  );
}
