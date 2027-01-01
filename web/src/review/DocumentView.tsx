import { useEffect, useEffectEvent, useId, useMemo, useRef, useState, type RefObject } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import { findFlagged, useDocumentPages } from "../api/review";
import type { ReviewSpan, RunDetail } from "../api/types";
import { ErrorMessage, messageOf } from "../components/ErrorMessage";
import { useTranslationShown } from "../components/SkipLink";
import { Loading } from "../components/Loading";
import { languageName } from "../lib/languages";
import { SummaryBanner } from "../set/SummaryBanner";
import { SCORE_KEYS, scoreFilterFrom, type PassageFilter } from "./filters";
import { FollowCorrection } from "./CorrectOriginal";
import { FoundInMemory } from "./FoundInMemory";
import { FoundInSet } from "./FoundInSet";
import { RunLanguages, runLanguages, type RunLanguagesValue } from "./languages";
import { Marked } from "./Marked";
import { PassagePanel } from "./PassagePanel";
import { isSearch, MAX_SEARCH, searchFrom } from "./search";
import { useDocumentKeys } from "./useDocumentKeys";

type RowProps = {
  span: ReviewSpan;
  query: string;
  languages: RunLanguagesValue;
  selected: boolean;
  /** The table's one Tab stop (CGL-177): the current passage, or the first when none is. */
  tabStop: boolean;
  onOpen: () => void;
  /** Move focus to another passage for an arrow key, Home or End; false when the key is not one. */
  onMove: (key: string) => boolean;
  onFocus: () => void;
  onPointerDown: () => void;
};

function PassageRow({
  span,
  query,
  languages,
  selected,
  tabStop,
  onOpen,
  onMove,
  onFocus,
  onPointerDown,
}: RowProps) {
  const flagged = span.flags.some((f) => f.status === "open");
  const classes = [flagged ? "flagged" : "", selected ? "selected" : "", span.kept ? "kept" : ""]
    .filter(Boolean)
    .join(" ");
  return (
    <tr
      id={`passage-${span.id}`}
      className={classes || undefined}
      aria-current={selected ? "true" : undefined}
      tabIndex={tabStop ? 0 : -1}
      onClick={onOpen}
      onKeyDown={(e) => {
        if (e.target !== e.currentTarget) return;
        if (e.key === "Enter") {
          // Enter on the row itself opens it; it must not reach the window's open/close toggle
          e.preventDefault();
          e.stopPropagation();
          onOpen();
        } else if (!e.altKey && !e.ctrlKey && !e.metaKey && onMove(e.key)) {
          e.preventDefault(); // the arrow keys move between passages, not the page
        }
      }}
      onFocus={onFocus}
      onPointerDown={onPointerDown}
    >
      <td className="source" dir="auto" lang={languages.source}>
        {flagged ? (
          <>
            <span aria-hidden="true">⚠ </span>
            <span className="visually-hidden">Worth a look: </span>
          </>
        ) : null}
        <Marked text={span.source} query={query} />
      </td>
      <td className="target">
        <span dir="auto" lang={languages.target}>
          <Marked text={span.text} query={query} />
        </span>
        {span.picture_description ? <span className="tag">picture description</span> : null}
        {span.chart_text ? <span className="tag">chart text</span> : null}
        {span.diagram_text ? <span className="tag">diagram text</span> : null}
        {span.comment ? <span className="tag">comment</span> : null}
        {span.kept ? (
          <span className="tag">
            {span.kept === "translated" ? "already translated" : "left as written"}
          </span>
        ) : null}
        {span.original_corrected ? <span className="tag">original corrected</span> : null}
        {span.edited ? <span className="tag">edited</span> : null}
      </td>
    </tr>
  );
}

/** Wait after the last key before searching, so a word typed is one search, not one a letter. */
export const SEARCH_WAIT_MS = 300;

const passages = (n: number) => `${n.toLocaleString("en-US")} passage${n === 1 ? "" : "s"}`;

/** CGL-151: the search box. What is typed reaches the address (`q`) once typing pauses; the
 * address changing elsewhere (a link, Clear the search) changes the box. Escape clears it. */
function SearchBox({
  value,
  onSearch,
  inputRef,
}: {
  value: string;
  onSearch: (q: string) => void;
  inputRef: RefObject<HTMLInputElement | null>;
}) {
  const id = useId();
  const [draft, setDraft] = useState(value);
  // The address's search when last seen, and a search sent that the address does not hold yet:
  // the address catches up a render or more later, and must not undo what is typed meanwhile.
  const [seen, setSeen] = useState(value);
  const [pending, setPending] = useState<string | null>(null);
  if (value !== seen) {
    setSeen(value);
    setPending(null);
    if (value !== pending) setDraft(value); // changed elsewhere: a link, Clear the search, Back
  }
  const send = useEffectEvent((q: string) => {
    setPending(q);
    onSearch(q);
  });
  useEffect(() => {
    if (draft === value || draft === pending) return;
    const timer = setTimeout(() => send(draft), SEARCH_WAIT_MS);
    return () => clearTimeout(timer);
  }, [draft, value, pending]);
  return (
    <div className="row doc-search">
      <label htmlFor={id}>Find</label>
      <input
        ref={inputRef}
        id={id}
        type="search"
        dir="auto"
        maxLength={MAX_SEARCH}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key !== "Escape" || draft === "") return;
          e.preventDefault(); // the browser's own clearing would come after ours
          setDraft("");
          setPending("");
          onSearch("");
        }}
      />
    </div>
  );
}

/** Spec §5.3: the original and the translation side by side, the passage panel beside them. */
export function DocumentView({ detail }: { detail: RunDetail }) {
  const runId = detail.run.id;
  const [params, setParams] = useSearchParams();
  const scores = useMemo(() => scoreFilterFrom(params), [params]);
  const byScore = Object.keys(scores).length > 0;
  const search = searchFrom(params);
  const query = isSearch(search) ? search.trim() : "";
  const filter: PassageFilter = useMemo(
    () => (query ? { ...scores, q: query } : scores),
    [scores, query],
  );
  const searchRef = useRef<HTMLInputElement>(null);
  const [show, setShow] = useState<"all" | "check">("all");
  const pages = useDocumentPages(runId, show === "check", filter);
  const spans = useMemo(() => pages.data?.pages.flatMap((p) => p.spans) ?? [], [pages.data]);
  const total = pages.data?.pages[0]?.total ?? 0;
  const [selected, setSelected] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [prefill, setPrefill] = useState<{ spanId: string; text: string } | null>(null);
  const [lastNumber, setLastNumber] = useState<number | null>(null);
  const [note, setNote] = useState<string | null>(null);
  // CGL-286: passages being translated again, followed until done though their panel is closed
  const [again, setAgain] = useState<string[]>([]);
  const showId = useId();
  // The search's answer for screen readers, kept while the next search loads: a search that
  // finds what the last one found is not read out again.
  const answer = !query
    ? ""
    : pages.data
      ? total === 0
        ? "No passages match the search."
        : `${passages(total)} found.`
      : null;
  const [said, setSaid] = useState("");
  if (answer !== null && answer !== said) setSaid(answer);
  const languages = runLanguages(detail);
  const selectedSpan = spans.find((s) => s.id === selected);
  if (selectedSpan && selectedSpan.number !== lastNumber) setLastNumber(selectedSpan.number);
  const queryClient = useQueryClient();
  // Only the latest n / p press may move the document: an earlier, slower walk gives up.
  const walks = useRef(0);
  // The passage the walk in flight is heading for: a quicker press continues from there.
  const heading = useRef<Promise<ReviewSpan | null> | null>(null);
  const sentinel = useRef<HTMLDivElement>(null);
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = pages;

  // A passage the reader pressed is where they are: it must not move. A tap focuses the row on
  // the way down, and scrolling then would move the page under the finger, so the tap would miss
  // the row (on a phone, nearly always). Only passages the app moves to (Next, n, p) scroll.
  const pressed = useRef(false);
  useEffect(() => {
    if (pressed.current) {
      pressed.current = false;
      return;
    }
    if (selected !== null) {
      document.getElementById(`passage-${selected}`)?.scrollIntoView({ block: "center" });
    }
  }, [selected]);

  useEffect(() => {
    const element = sentinel.current;
    if (!element || !hasNextPage || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting) && !isFetchingNextPage) void fetchNextPage();
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);

  async function reveal(target: { id: string }, current: () => boolean) {
    let data = pages.data;
    let more = pages.hasNextPage;
    const loaded = () => data?.pages.some((p) => p.spans.some((s) => s.id === target.id)) ?? false;
    while (!loaded() && more) {
      const result = await fetchNextPage({ throwOnError: true });
      data = result.data;
      more = result.hasNextPage;
      if (!current()) return;
    }
    if (!current()) return;
    setSelected(target.id);
    setOpen(true);
  }

  async function goToFlag(forward: boolean) {
    const walk = ++walks.current;
    const current = () => walk === walks.current;
    setNote(null);
    const start = selectedSpan?.number ?? lastNumber ?? (forward ? 0 : Number.MAX_SAFE_INTEGER);
    const ahead = heading.current;
    const find = (async () => {
      const base = ahead ? await ahead.catch(() => null) : null;
      return findFlagged(queryClient, runId, base?.number ?? start, forward, filter);
    })();
    heading.current = find;
    try {
      const target = await find;
      if (!current()) return;
      if (target) await reveal(target, current);
      else setNote(forward ? "No later passage to check." : "No earlier passage to check.");
    } catch (error) {
      if (current()) setNote(messageOf(error));
    } finally {
      if (heading.current === find) heading.current = null;
    }
  }

  function setSearch(q: string) {
    setParams(
      (previous) => {
        const next = new URLSearchParams(previous);
        if (q === "") next.delete("q");
        else next.set("q", q);
        return next;
      },
      { replace: true },
    );
  }

  function clearSearch() {
    setSearch("");
    searchRef.current?.focus();
  }

  // CGL-151: a passage found in another file opens there (?passage=); the address then forgets
  // it, so going back or reloading does not open it again.
  const wanted = params.get("passage");
  const loaded = pages.data !== undefined;
  const openWanted = useEffectEvent(async (spanId: string, current: () => boolean) => {
    await reveal({ id: spanId }, current);
    if (!current()) return;
    setParams(
      (previous) => {
        const next = new URLSearchParams(previous);
        next.delete("passage");
        return next;
      },
      { replace: true },
    );
  });
  useEffect(() => {
    if (wanted === null || !loaded) return;
    let live = true;
    // after this render: opening it sets the selection
    void Promise.resolve()
      .then(() => openWanted(wanted, () => live))
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [wanted, loaded]);

  // Closing the panel hands focus back to its row, so the keyboard keeps its place, unless
  // focus was somewhere else on the page (a refocus there would scroll the document).
  function closePanel() {
    const active = document.activeElement;
    const inPanel = active === document.body || active?.closest(".passage-panel") != null;
    if (open && inPanel && selected !== null) {
      document.getElementById(`passage-${selected}`)?.focus();
    }
    setOpen(false);
  }

  useDocumentKeys({
    next: () => void goToFlag(true),
    previous: () => void goToFlag(false),
    toggle: () => {
      if (selected !== null) setOpen(!open);
    },
    close: closePanel,
  });

  function onMouseUp() {
    const selection = document.getSelection();
    const text = selection?.toString().trim() ?? "";
    const cell = selection?.anchorNode?.parentElement?.closest("td.source");
    const spanId = cell?.closest("tr")?.id.replace(/^passage-/, "");
    if (text && text.length <= 200 && spanId) setPrefill({ spanId, text });
  }

  const panelOpen = open && selectedSpan !== undefined;
  // CGL-177: the passages are one Tab stop. The current passage holds it, the first when none is
  // loaded; the arrow keys, Home and End move focus (and with it the selection) between rows.
  const tabStop = selectedSpan?.id ?? spans[0]?.id;
  useTranslationShown(spans.length > 0);
  function moveFrom(index: number, key: string): boolean {
    const to =
      key === "ArrowDown"
        ? index + 1
        : key === "ArrowUp"
          ? index - 1
          : key === "Home"
            ? 0
            : key === "End"
              ? spans.length - 1
              : null;
    if (to === null) return false;
    const target = spans[Math.max(0, Math.min(to, spans.length - 1))];
    if (target) document.getElementById(`passage-${target.id}`)?.focus();
    return true;
  }
  return (
    <RunLanguages.Provider value={languages}>
      {again.map((id) => (
        <FollowCorrection
          key={id}
          runId={runId}
          spanId={id}
          onDone={() => setAgain((ids) => ids.filter((other) => other !== id))}
        />
      ))}
      <SummaryBanner detail={detail} onNext={() => void goToFlag(true)} />
      <div className="row between doc-tools">
        <div className="row">
          <SearchBox value={search} onSearch={setSearch} inputRef={searchRef} />
          <label htmlFor={showId}>Show</label>
          <select
            id={showId}
            value={show}
            onChange={(e) => {
              setShow(e.target.value as "all" | "check");
              setOpen(false);
            }}
          >
            <option value="all">Everything</option>
            <option value="check">To check</option>
          </select>
        </div>
        {byScore ? (
          <p className="notice">
            Showing passages by score.{" "}
            <button
              type="button"
              className="link"
              onClick={() =>
                setParams((previous) => {
                  const next = new URLSearchParams(previous);
                  for (const key of SCORE_KEYS) next.delete(key);
                  return next;
                })
              }
            >
              Show everything
            </button>
          </p>
        ) : null}
        <p role="status" className="muted search-status">
          {said}
        </p>
        <p role="status" className="muted">
          {note}
        </p>
      </div>
      <FoundInSet detail={detail} filter={filter} flaggedOnly={show === "check"} params={params} />
      <FoundInMemory
        projectId={detail.run.project_id}
        languages={languages}
        query={filter.q ?? ""}
      />
      <div className={panelOpen ? "review with-panel" : "review"}>
        <div className="document-wrap">
          {pages.isPending ? <Loading /> : null}
          {pages.isError ? <ErrorMessage error={pages.error} /> : null}
          {pages.data && spans.length === 0 && query ? (
            <div className="no-match">
              <p className="muted">
                No passages contain “<span dir="auto">{query}</span>”.
              </p>
              <button type="button" className="link" onClick={clearSearch}>
                Clear the search
              </button>
            </div>
          ) : null}
          {pages.data && spans.length === 0 && !query ? (
            <p className="muted">
              {show === "check" ? "Nothing left to check." : "No passages to show."}
            </p>
          ) : null}
          {spans.length > 0 ? (
            <table className="document" aria-label="Document" onMouseUp={onMouseUp}>
              <thead>
                <tr>
                  <th scope="col">Original</th>
                  <th scope="col">{languageName(languages.target)}</th>
                </tr>
              </thead>
              <tbody>
                {spans.map((span, index) => (
                  <PassageRow
                    key={span.id}
                    span={span}
                    query={query}
                    languages={languages}
                    selected={span.id === selected}
                    tabStop={span.id === tabStop}
                    onMove={(key) => moveFrom(index, key)}
                    onOpen={() => {
                      setSelected(span.id);
                      setOpen(true);
                    }}
                    onFocus={() => setSelected(span.id)}
                    onPointerDown={() => {
                      pressed.current = span.id !== selected; // a re-press changes nothing
                    }}
                  />
                ))}
              </tbody>
            </table>
          ) : null}
          {hasNextPage ? (
            <div ref={sentinel} className="load-more">
              <button
                type="button"
                disabled={isFetchingNextPage}
                onClick={() => void fetchNextPage()}
              >
                Load more passages
              </button>
            </div>
          ) : null}
          {spans.length > 0 ? (
            <p className="muted">
              {spans.length} of {total} passages shown
            </p>
          ) : null}
        </div>
        {panelOpen ? (
          <PassagePanel
            key={selectedSpan.id}
            runId={runId}
            projectId={detail.run.project_id}
            spanId={selectedSpan.id}
            prefill={prefill?.spanId === selectedSpan.id ? prefill.text : ""}
            onNext={() => void goToFlag(true)}
            onClose={closePanel}
            onTranslating={(id) => setAgain((ids) => (ids.includes(id) ? ids : [...ids, id]))}
          />
        ) : null}
      </div>
    </RunLanguages.Provider>
  );
}
