import { render, screen } from "@testing-library/react";
import { Revisions } from "./Revisions";
import { RunLanguages } from "./languages";

it("lists what changed, with the reason and what it replaced", () => {
  render(
    <RunLanguages.Provider value={{ source: "fr", target: "en" }}>
      <Revisions
        revisions={[
          {
            source: "user",
            created_at: "2026-10-01T09:00:00Z",
            reason: "clearer",
            before: "It sleeps.",
            after: "It is asleep.",
          },
          {
            source: "engine",
            created_at: "2026-10-01T08:00:00Z",
            reason: "",
            before: null,
            after: "It sleeps.",
          },
        ]}
      />
    </RunLanguages.Provider>,
  );
  const history = screen.getByRole("list", { name: "History" });
  expect(history).toHaveTextContent("Changed by a reviewer");
  expect(history).toHaveTextContent("Translated");
  expect(history).not.toHaveTextContent("engine");
  expect(history).toHaveTextContent("clearer");
  expect(history.querySelectorAll("del")).toHaveLength(1);
  expect(history.querySelectorAll("ins")).toHaveLength(2);
});

it("shows a correction kept after a check with its plain reason", () => {
  const reason =
    "The checker found a problem: 'Dort' here means 'is asleep'. The corrected text checked out better, so it replaced the earlier one, which is still offered as another version.";
  render(
    <RunLanguages.Provider value={{ source: "fr", target: "en" }}>
      <Revisions
        revisions={[
          {
            source: "engine",
            created_at: "2026-10-01T08:00:00Z",
            reason: "",
            before: null,
            after: "The cat sleeps.",
          },
          {
            source: "refine",
            created_at: "2026-10-01T08:00:01Z",
            reason,
            before: "The cat sleeps.",
            after: "The cat is asleep.",
          },
        ]}
      />
    </RunLanguages.Provider>,
  );
  const history = screen.getByRole("list", { name: "History" });
  expect(history).toHaveTextContent("Corrected after a check");
  expect(history).not.toHaveTextContent("refine");
  expect(history).toHaveTextContent(reason);
  expect(history.querySelector("del")).toHaveTextContent("The cat sleeps.");
  expect(history.querySelectorAll("ins")[1]).toHaveTextContent("The cat is asleep.");
});
