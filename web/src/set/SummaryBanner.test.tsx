import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { RunDetail } from "../api/types";
import {
  documentRun,
  documentSummary,
  pairing,
  pairingCounts,
  progress,
  runDetail,
  runSummary,
} from "../test/fixtures";
import { renderAt } from "../test/render";
import { server } from "../test/server";
import { SummaryBanner } from "./SummaryBanner";

// the banner asks for the set's files; a test that cares serves its own
beforeEach(() => {
  server.use(http.get("*/api/projects/p-1/documents", () => HttpResponse.json([documentSummary])));
});

function detail(
  state: RunDetail["run"]["state"],
  patch: Partial<RunDetail> = {},
  retryable = false,
): RunDetail {
  return {
    ...runDetail,
    ...patch,
    run: { ...runDetail.run, state, error: state === "failed" ? "translator: timeout" : null },
    progress: { ...runDetail.progress, ...patch.progress, state, retryable },
    stats: {
      spans: 6,
      open_flags: 2,
      flags_by_code: {},
      edited_spans: 0,
      approved_spans: 0,
      ...patch.stats,
    },
  };
}

it("offers the next passage to check", async () => {
  const onNext = vi.fn();
  const { user } = renderAt(<SummaryBanner detail={detail("complete")} onNext={onNext} />);
  expect(screen.getByRole("region", { name: "Summary" })).toHaveTextContent(
    "Looks good. 2 are worth a quick look before you download.",
  );
  await user.click(screen.getByRole("button", { name: "Next to check →" }));
  expect(onNext).toHaveBeenCalled();
});

it("lists run notices in plain words, without repeating the practice note", () => {
  renderAt(
    <SummaryBanner
      detail={detail("complete", {
        language_tier: "C",
        notices: [
          { code: "low_reliability_language", explanation: "tier C", evidence: {}, status: "open" },
          {
            code: "unscored",
            explanation: "The scorer was offline.",
            evidence: {},
            status: "open",
          },
        ],
      })}
    />,
  );
  const banner = screen.getByRole("region", { name: "Summary" });
  expect(banner).toHaveTextContent("Check carefully: Coglossa has less practice with English.");
  expect(banner).toHaveTextContent("Couldn't be checked. The scorer was offline.");
  expect(banner).not.toHaveTextContent("tier C");
});

it("says what was left out of a finished file without offering to translate it again", () => {
  const leftOut = "Some parts of this file couldn't be read, so they aren't translated: 1 chart.";
  renderAt(
    <SummaryBanner
      detail={detail("complete", {
        stats: { spans: 6, open_flags: 0, flags_by_code: {}, edited_spans: 0, approved_spans: 0 },
        notices: [{ code: "unread_content", explanation: leftOut, evidence: {}, status: "open" }],
      })}
    />,
  );
  const banner = screen.getByRole("region", { name: "Summary" });
  expect(banner).toHaveTextContent("Looks good. 6 passages translated, nothing left to check.");
  expect(banner).toHaveTextContent(`Not everything was translated. ${leftOut}`);
  expect(screen.queryByRole("button", { name: "Translate again" })).toBeNull();
});

describe("a file partly in another language (CGL-164)", () => {
  const mixed = "Most of this file is in French, but part of it seems to be in another language.";

  it("says so in plain words", () => {
    renderAt(
      <SummaryBanner
        detail={detail("complete", { profile: { ...runDetail.profile!, mixed_language: true } })}
      />,
    );
    expect(screen.getByRole("region", { name: "Summary" })).toHaveTextContent(mixed);
  });

  it("says nothing of it when the file is in one language", () => {
    renderAt(<SummaryBanner detail={detail("complete")} />);
    expect(screen.getByRole("region", { name: "Summary" })).not.toHaveTextContent(
      "another language",
    );
  });
});

it("tries unfinished checking again", async () => {
  let retried = false;
  server.use(
    http.post("*/api/runs/r-1/retry", () => {
      retried = true;
      return HttpResponse.json({ message: "retrying", progress }, { status: 202 });
    }),
  );
  const { user } = renderAt(
    <SummaryBanner
      detail={detail(
        "complete_with_errors",
        {
          stats: {
            spans: 6,
            open_flags: 1,
            flags_by_code: { engine_error: 1 },
            edited_spans: 0,
            approved_spans: 0,
          },
          progress: { ...runDetail.progress, chunks_with_errors: 1 },
        },
        true,
      )}
    />,
  );
  expect(screen.getByRole("region", { name: "Summary" })).toHaveTextContent(
    "Ready. Some checking didn't finish on 1 passage; they're marked.",
  );
  await user.click(screen.getByRole("button", { name: "Try those again" }));
  await vi.waitFor(() => expect(retried).toBe(true));
});

describe("retrying when passages have been edited", () => {
  const edited = {
    spans: 6,
    open_flags: 1,
    flags_by_code: { engine_error: 1 },
    edited_spans: 2,
    approved_spans: 2,
  };
  const failedSections = { ...runDetail.progress, chunks_with_errors: 1 };
  let posts = 0;
  beforeEach(() => {
    posts = 0;
    server.use(
      http.post("*/api/runs/r-1/retry", () => {
        posts += 1;
        return HttpResponse.json({ message: "retrying", progress }, { status: 202 });
      }),
    );
  });

  it("asks first, and only retries once confirmed", async () => {
    const { user } = renderAt(
      <SummaryBanner
        detail={detail("complete_with_errors", { stats: edited, progress: failedSections }, true)}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Try those again" }));
    const dialog = await screen.findByRole("dialog", { name: "Try those again?" });
    expect(dialog).toHaveTextContent(
      "Any edits you made to the passages being redone will be replaced with new translations. This can't be undone.",
    );
    expect(posts).toBe(0);
    await user.click(within(dialog).getByRole("button", { name: "Replace and try again" }));
    await vi.waitFor(() => expect(posts).toBe(1));
  });

  it("sends nothing when cancelled", async () => {
    const { user } = renderAt(
      <SummaryBanner
        detail={detail("complete_with_errors", { stats: edited, progress: failedSections }, true)}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Try those again" }));
    const dialog = await screen.findByRole("dialog", { name: "Try those again?" });
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(posts).toBe(0);
  });

  it("sends nothing when Escape closes the question", async () => {
    const { user } = renderAt(
      <SummaryBanner
        detail={detail("complete_with_errors", { stats: edited, progress: failedSections }, true)}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Try those again" }));
    const dialog = await screen.findByRole("dialog", { name: "Try those again?" });
    // jsdom has no modal dialogs: Escape on a real one fires this cancel event
    fireEvent(dialog, new Event("cancel", { cancelable: true }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(posts).toBe(0);
  });

  it("retries at once when nothing was edited", async () => {
    const { user } = renderAt(
      <SummaryBanner
        detail={detail(
          "complete_with_errors",
          { stats: { ...edited, edited_spans: 0, approved_spans: 0 }, progress: failedSections },
          true,
        )}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Try those again" }));
    await vi.waitFor(() => expect(posts).toBe(1));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("rechecks at once when only the guide check is redone, as no passage is replaced", async () => {
    const { user } = renderAt(
      <SummaryBanner
        detail={detail(
          "complete_with_errors",
          {
            stats: { ...edited, flags_by_code: {} },
            problems: [
              {
                stage: "sweep",
                text: "Some names and terms couldn't be brought in line with the translation guide.",
              },
            ],
          },
          true,
        )}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Recheck" }));
    await vi.waitFor(() => expect(posts).toBe(1));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("retries a failed run at once, as it replaces no passage", async () => {
    const { user } = renderAt(
      <SummaryBanner
        detail={detail("failed", { stats: edited, progress: failedSections }, true)}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await vi.waitFor(() => expect(posts).toBe(1));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});

it("says when some passages weren't fully checked, and offers to try them again", () => {
  const text = "Some passages weren't fully checked, so mistakes in them may not be marked.";
  const problems = [{ stage: "score", text }];
  const stats = { spans: 6, open_flags: 0, flags_by_code: {}, edited_spans: 0, approved_spans: 0 };
  // a check that failed on a passage is an error of its section, so the section counts as failed
  const failed = { ...runDetail.progress, chunks_with_errors: 1 };
  renderAt(
    <SummaryBanner
      detail={detail("complete_with_errors", { problems, stats, progress: failed }, true)}
    />,
  );
  const banner = screen.getByRole("region", { name: "Summary" });
  expect(banner).toHaveTextContent(`Ready. ${text}`);
  expect(banner).not.toHaveTextContent("Looks good");
  expect(screen.getByRole("button", { name: "Try those again" })).toBeInTheDocument();
});

describe("the guide check", () => {
  // the engine's GUIDE_CHANGED_AGAIN (engine/coglossa/problems.py)
  const text =
    "The translation guide changed again while this file was being checked, so its latest change " +
    "isn't applied yet. Recheck the file to apply it.";
  const stats = { spans: 6, open_flags: 0, flags_by_code: {}, edited_spans: 0, approved_spans: 0 };

  it("offers Recheck, not Try those again, when only the sweep needs rerunning", async () => {
    let retried = false;
    server.use(
      http.post("*/api/runs/r-1/retry", () => {
        retried = true;
        return HttpResponse.json({ message: "retrying", progress }, { status: 202 });
      }),
    );
    const problems = [{ stage: "sweep", text }];
    const { user } = renderAt(
      <SummaryBanner detail={detail("complete_with_errors", { problems, stats }, true)} />,
    );
    expect(screen.getByRole("region", { name: "Summary" })).toHaveTextContent(text);
    expect(screen.queryByRole("button", { name: "Try those again" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Recheck" }));
    await vi.waitFor(() => expect(retried).toBe(true));
  });

  it("offers Recheck when a guide problem a retry can't fix comes with it", () => {
    const guide =
      "Part of the translation guide for this file couldn't be built, so some names and terms " +
      "may vary.";
    const problems = [
      { stage: "guide", text: guide },
      { stage: "sweep", text },
    ];
    renderAt(<SummaryBanner detail={detail("complete_with_errors", { problems, stats }, true)} />);
    expect(screen.getByRole("button", { name: "Recheck" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try those again" })).not.toBeInTheDocument();
  });

  it("keeps Try those again when passages failed too", () => {
    const problems = [{ stage: "sweep", text }];
    const failed = { ...runDetail.progress, chunks_with_errors: 1 };
    renderAt(
      <SummaryBanner
        detail={detail("complete_with_errors", { problems, stats, progress: failed }, true)}
      />,
    );
    expect(screen.getByRole("button", { name: "Try those again" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Recheck" })).not.toBeInTheDocument();
  });
});

it("says when the translation guide couldn't be built, and offers to translate again", async () => {
  const text =
    "The translation guide for this file couldn't be built, so names and terms may vary.";
  const problems = [{ stage: "guide", text }];
  const stats = { spans: 6, open_flags: 0, flags_by_code: {}, edited_spans: 0, approved_spans: 0 };
  const { unmount } = renderAt(
    <SummaryBanner detail={detail("complete_with_errors", { problems, stats })} />,
  );
  const banner = screen.getByRole("region", { name: "Summary" });
  expect(banner).toHaveTextContent(text);
  expect(banner).not.toHaveTextContent("Looks good");
  expect(await screen.findByRole("button", { name: "Translate again" })).toBeInTheDocument();
  unmount();
  // passages still worth a look keep the way to them
  const onNext = vi.fn();
  renderAt(<SummaryBanner detail={detail("complete_with_errors", { problems })} onNext={onNext} />);
  expect(screen.getByRole("region", { name: "Summary" })).toHaveTextContent(
    `Ready. ${text} 2 are worth a quick look before you download.`,
  );
  expect(screen.getByRole("button", { name: "Next to check →" })).toBeInTheDocument();
});

it("explains a failure and keeps the raw error under Details", () => {
  renderAt(<SummaryBanner detail={detail("failed", {}, true)} />);
  const banner = screen.getByRole("region", { name: "Summary" });
  expect(banner).toHaveTextContent("This translation couldn't finish.");
  expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  expect(screen.getByText("Details").closest("details")).toHaveTextContent("translator: timeout");
});

it("says why a file couldn't be read and offers a different file, not a retry (CGL-170)", async () => {
  const reason = "notes.srt is not valid UTF-8 (byte 0); re-save it as UTF-8 and try again";
  const failed = detail("failed", {
    problems: [
      { stage: "ingest", text: "This file couldn't be read, so none of it was translated." },
    ],
  });
  const onAddFiles = vi.fn();
  const { user } = renderAt(
    <SummaryBanner
      detail={{ ...failed, run: { ...failed.run, error: reason } }}
      onAddFiles={onAddFiles}
    />,
  );
  const banner = screen.getByRole("region", { name: "Summary" });
  expect(banner).toHaveTextContent("This file couldn't be read, so none of it was translated.");
  expect(banner).not.toHaveTextContent("Something went wrong");
  // the reason is in the banner itself, not behind Details
  expect(screen.getByText(reason)).toBeVisible();
  expect(screen.getByText(reason).closest("details")).toBeNull();
  expect(screen.queryByText("Details")).toBeNull();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Translate again" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "Add a different file" }));
  expect(onAddFiles).toHaveBeenCalled();
});

it("translates a stopped file again and opens the new version", async () => {
  server.use(
    http.post("*/api/documents/d-1/runs", () =>
      HttpResponse.json({ ...runSummary, id: "r-2", state: "created" }, { status: 202 }),
    ),
  );
  server.use(http.get("*/api/projects/p-1/documents", () => HttpResponse.json([documentSummary])));
  const { user, router } = renderAt(<SummaryBanner detail={detail("cancelled")} />);
  expect(screen.getByRole("region", { name: "Summary" })).toHaveTextContent(
    "Stopped before it finished.",
  );
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Translate again" })).not.toHaveAttribute(
      "aria-disabled",
    ),
  );
  await user.click(screen.getByRole("button", { name: "Translate again" }));
  await vi.waitFor(() => expect(router.state.location.pathname).toBe("/t/p-1/r-2"));
});

it("does not offer Translate again while another file of the set is running", async () => {
  const running = { ...documentRun, id: "r-2", state: "translating" as const, finished_at: null };
  server.use(
    http.get("*/api/projects/p-1/documents", () =>
      HttpResponse.json([documentSummary, { ...documentSummary, id: "d-2", runs: [running] }]),
    ),
  );
  renderAt(<SummaryBanner detail={detail("cancelled")} />);
  const button = screen.getByRole("button", { name: "Translate again" });
  await waitFor(() => expect(button).toHaveAttribute("aria-disabled", "true"));
  expect(button).toHaveAccessibleDescription("Available when this translation finishes");
  expect(screen.getByText("Available when this translation finishes")).toBeVisible();
});

it("keeps Translate again off while the set's files are not known yet", async () => {
  server.use(
    http.get("*/api/projects/p-1/documents", () =>
      HttpResponse.json({ detail: "files are unavailable" }, { status: 500 }),
    ),
  );
  renderAt(<SummaryBanner detail={detail("cancelled")} />);
  const button = screen.getByRole("button", { name: "Translate again" });
  expect(button).toHaveAttribute("aria-disabled", "true");
  await waitFor(() => expect(button).toHaveAttribute("aria-disabled", "true"));
  // the files failed to list, so "when this translation finishes" would be wrong
  expect(await screen.findByText("Available once the files are listed")).toBeVisible();
  expect(button).toHaveAccessibleDescription("Available once the files are listed");
});

it("names the notice of a translation made elsewhere and offers to check it again (CGL-145)", async () => {
  server.use(http.get("*/api/projects/p-1/documents", () => HttpResponse.json([documentSummary])));
  const notice = {
    code: "translated_elsewhere" as const,
    explanation: "This translation was made outside Coglossa.",
    evidence: {},
    status: "open" as const,
  };
  const checked = detail("cancelled", { notices: [notice] });
  renderAt(
    <SummaryBanner detail={{ ...checked, run: { ...checked.run, translated_elsewhere: true } }} />,
  );
  expect(screen.getByRole("region", { name: "Summary" })).toHaveTextContent(
    "Translated outside Coglossa. This translation was made outside Coglossa.",
  );
  expect(await screen.findByRole("button", { name: "Check again" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Translate again" })).toBeNull();
});

describe("a file's new version (CGL-244)", () => {
  const versions = {
    from_version: 1,
    carried: 12,
    translated: 3,
    sent_back_for_guide: 0,
    removed_total: 2,
    removed: [
      { number: 4, source: "Il pleut." },
      { number: 9, source: "Il vente." },
    ],
  };

  it("says what was kept, translated and removed, and lists what was removed", async () => {
    const { user } = renderAt(
      <SummaryBanner detail={detail("complete", { versions, report_available: true })} />,
    );
    const summary = screen.getByRole("region", { name: "Summary" });
    expect(summary).toHaveTextContent(
      "Compared with version 1: 12 kept, 3 translated, 2 removed or changed.",
    );
    expect(summary).not.toHaveTextContent("translation guide");
    await user.click(within(summary).getByText("Removed or changed since version 1"));
    const list = within(summary).getByRole("list", { name: "Removed or changed since version 1" });
    expect(
      within(list)
        .getAllByRole("listitem")
        .map((li) => li.textContent),
    ).toEqual(["Passage 4: Il pleut.", "Passage 9: Il vente."]);
    expect(within(list).getByText("Il pleut.")).toHaveAttribute("lang", "fr");
    expect(summary).not.toHaveTextContent("more.");
  });

  it("says when the guide sent checked passages back, and how many removed ones aren't listed", () => {
    renderAt(
      <SummaryBanner
        detail={detail("complete", {
          versions: { ...versions, sent_back_for_guide: 1, removed_total: 900 },
          report_available: true,
        })}
      />,
    );
    const summary = screen.getByRole("region", { name: "Summary" });
    expect(summary).toHaveTextContent(
      "1 passage a person had checked was translated again, because it no longer follows the translation guide.",
    );
    expect(summary).toHaveTextContent("And 898 more.");
  });

  it("says nothing about versions for a file that has one", () => {
    renderAt(<SummaryBanner detail={detail("complete", { report_available: true })} />);
    expect(screen.getByRole("region", { name: "Summary" })).not.toHaveTextContent("Compared");
  });
});

describe("a check of an original and its translation, two files (CGL-285)", () => {
  it("lists the passages of each file that the other lacks", async () => {
    server.use(http.get("*/api/runs/r-1/pairing", () => HttpResponse.json(pairing)));
    const { user } = renderAt(
      <SummaryBanner
        detail={detail("complete", { pairing: pairingCounts, report_available: true })}
      />,
    );
    const summary = screen.getByRole("region", { name: "Summary" });
    await user.click(await within(summary).findByText("No translation found (1)"));
    const missing = within(summary).getByRole("list", { name: "No translation found" });
    expect(missing).toHaveTextContent("Paragraph 3: Il pleut.");
    expect(within(missing).getByText("Il pleut.")).toHaveAttribute("lang", "fr");
    await user.click(within(summary).getByText("Not in the original (201)"));
    const added = within(summary).getByRole("list", { name: "Not in the original" });
    expect(within(added).getByText("Translated by A. Person.")).toHaveAttribute("lang", "en");
    expect(summary).toHaveTextContent("And 200 more.");
  });

  it("shows only the list that has something in it", async () => {
    const some = { ...pairing, no_translation_found: 0, missing: [], not_in_the_original: 1 };
    server.use(http.get("*/api/runs/r-1/pairing", () => HttpResponse.json(some)));
    renderAt(
      <SummaryBanner
        detail={detail("complete", {
          pairing: { ...pairingCounts, no_translation_found: 0, not_in_the_original: 1 },
          report_available: true,
        })}
      />,
    );
    expect(await screen.findByText("Not in the original (1)")).toBeInTheDocument();
    expect(screen.queryByText(/No translation found/)).not.toBeInTheDocument();
    expect(screen.queryByText(/more\./)).not.toBeInTheDocument();
  });

  it("asks for no list when every passage has its counterpart", async () => {
    const asked = vi.fn();
    server.use(
      http.get("*/api/runs/r-1/pairing", () => {
        asked();
        return HttpResponse.json(pairing);
      }),
    );
    renderAt(
      <SummaryBanner
        detail={detail("complete", {
          pairing: { ...pairingCounts, no_translation_found: 0, not_in_the_original: 0 },
          report_available: true,
        })}
      />,
    );
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(asked).not.toHaveBeenCalled();
  });

  it("says when the lists can't be loaded", async () => {
    server.use(
      http.get("*/api/runs/r-1/pairing", () =>
        HttpResponse.json({ code: "not_found", detail: "no such run" }, { status: 404 }),
      ),
    );
    renderAt(
      <SummaryBanner
        detail={detail("complete", { pairing: pairingCounts, report_available: true })}
      />,
    );
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });
});
