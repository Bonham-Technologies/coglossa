import { render, screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { createMemoryRouter, RouterProvider, type NonIndexRouteObject } from "react-router";
import { makeQueryClient, Providers } from "../Providers";
import { setEventSourceFactory } from "../api/events";
import type { RunDetail } from "../api/types";
import { resetShortcutsForTests, setLetterShortcuts } from "../lib/shortcuts";
import { RouteError } from "../pages/RouteError";
import { routes } from "../routes";
import {
  configView,
  documentSummary,
  guideView,
  project,
  reviewSpans,
  runDetail,
  spanDetail,
  tiers,
} from "../test/fixtures";
import { renderApp } from "../test/render";
import { server } from "../test/server";
import { ErrorMessage } from "./ErrorMessage";
import { Loading } from "./Loading";

it("shows the header with the signed-in user, Settings and Help", async () => {
  server.use(http.get("*/api/me", () => HttpResponse.json({ user: "ana" })));
  renderApp("/nowhere");
  const header = screen.getByRole("banner");
  expect(await within(header).findByText("ana")).toBeInTheDocument();
  expect(within(header).getByRole("link", { name: "Coglossa" })).toHaveAttribute("href", "/");
  expect(within(header).getByRole("link", { name: "Settings" })).toHaveAttribute(
    "href",
    "/settings",
  );
  expect(screen.getByRole("navigation", { name: "Your translations" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Page not found" })).toBeInTheDocument();
});

it("starts on New translation", async () => {
  server.use(
    http.get("*/api/system/tiers", () => HttpResponse.json(tiers)),
    http.get("*/api/system/config", () => HttpResponse.json(configView)),
  );
  renderApp("/");
  expect(await screen.findByRole("heading", { name: "New translation" })).toBeInTheDocument();
});

it("switches the theme from the header", async () => {
  localStorage.clear();
  vi.stubGlobal("matchMedia", () => ({
    matches: false,
    addEventListener() {},
    removeEventListener() {},
  }));
  const { user } = renderApp("/nowhere");
  await user.click(screen.getByRole("button", { name: "Switch to the dark theme" }));
  expect(document.documentElement.dataset.theme).toBe("dark");
  await user.click(screen.getByRole("button", { name: "Switch to the light theme" }));
  expect(document.documentElement.dataset.theme).toBe("light");
});

it("opens help from the header and with the ? key", async () => {
  const { user } = renderApp("/nowhere");
  await user.click(screen.getByRole("button", { name: "Help" }));
  const help = screen.getByRole("dialog", { name: "Help" });
  expect(help).toHaveTextContent("Keyboard shortcuts");
  expect(help).toHaveTextContent("Something may be missing");
  await user.click(within(help).getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("dialog", { name: "Help" })).not.toBeInTheDocument();
  await user.keyboard("?");
  expect(screen.getByRole("dialog", { name: "Help" })).toBeInTheDocument();
});

it("leaves the ? key alone when the letter shortcuts are off", async () => {
  localStorage.clear();
  resetShortcutsForTests();
  setLetterShortcuts(false);
  const { user } = renderApp("/nowhere");
  await user.keyboard("?");
  expect(screen.queryByRole("dialog", { name: "Help" })).not.toBeInTheDocument();
  // the Help button still opens it, and says how to turn the letters back on
  await user.click(screen.getByRole("button", { name: "Help" }));
  expect(screen.getByRole("dialog", { name: "Help" })).toHaveTextContent(
    "The letter shortcuts (n, p and ?) are turned off.",
  );
  localStorage.clear();
  resetShortcutsForTests();
});

it("styles Settings in the header like the other quiet items", () => {
  renderApp("/nowhere");
  const settings = within(screen.getByRole("banner")).getByRole("link", { name: "Settings" });
  expect(settings).toHaveClass("quiet");
  expect(settings).not.toHaveAttribute("aria-current");
});

it("marks Settings as the current page in the header", async () => {
  server.use(http.get("*/api/system/config", () => HttpResponse.json(configView)));
  renderApp("/settings");
  const settings = within(screen.getByRole("banner")).getByRole("link", { name: "Settings" });
  expect(settings).toHaveClass("quiet");
  expect(settings).toHaveAttribute("aria-current", "page");
});

it("folds the sidebar behind a button on narrow screens", async () => {
  const { user } = renderApp("/nowhere");
  const toggle = screen.getByRole("button", { name: "Your translations" });
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  await user.click(toggle);
  expect(toggle).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("navigation", { name: "Your translations" })).toHaveClass("open");
});

it("shows nobody when sign-in is off", async () => {
  renderApp("/nowhere");
  expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
  expect(screen.queryByText(/Signed in as/)).not.toBeInTheDocument();
});

it("explains a missing sign-in header", async () => {
  server.use(
    http.get("*/api/me", () =>
      HttpResponse.json(
        { detail: "missing X-Remote-User header; sign in through your organisation's proxy" },
        { status: 401 },
      ),
    ),
  );
  renderApp("/nowhere");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "You're signed out. Reload the page to sign in again.",
  );
});

it("keeps the top bar when a page fails to render", async () => {
  vi.spyOn(console, "error").mockImplementation(() => {}); // React reports the thrown error
  function Thrower(): never {
    throw new Error("kaput");
  }
  // the app's own routes, with one more page that throws
  const root = routes[0] as NonIndexRouteObject;
  const frame = root.children![0] as NonIndexRouteObject;
  const pages = [...frame.children!, { path: "boom", element: <Thrower /> }];
  const router = createMemoryRouter([{ ...root, children: [{ ...frame, children: pages }] }], {
    initialEntries: ["/boom"],
  });
  render(
    <Providers client={makeQueryClient({ retry: false })}>
      <RouterProvider router={router} />
    </Providers>,
  );
  expect(await screen.findByRole("heading", { name: "Something went wrong" })).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("kaput");
  expect(screen.getByRole("banner")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Coglossa" })).toBeInTheDocument();
});

it("shows the error page alone when the layout itself fails", async () => {
  vi.spyOn(console, "error").mockImplementation(() => {});
  function Thrower(): never {
    throw new Error("no frame");
  }
  const router = createMemoryRouter(
    [{ path: "/", element: <Thrower />, errorElement: <RouteError /> }],
    { initialEntries: ["/"] },
  );
  render(
    <Providers client={makeQueryClient({ retry: false })}>
      <RouterProvider router={router} />
    </Providers>,
  );
  expect(await screen.findByRole("heading", { name: "Something went wrong" })).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("no frame");
  expect(screen.queryByRole("banner")).not.toBeInTheDocument();
});

it("shows a loading status", () => {
  render(<Loading />);
  expect(screen.getByRole("status")).toHaveTextContent("Loading…");
});

it("gives a generic message for something that is not an Error", () => {
  render(<ErrorMessage error="s" />);
  expect(screen.getByRole("alert")).toHaveTextContent("Something went wrong.");
});

it("offers Sign out when the proxy has a sign-out page", async () => {
  server.use(http.get("*/api/me", () => HttpResponse.json({ user: "ana", logout_url: "/logout" })));
  renderApp("/nowhere");
  const button = await screen.findByRole("button", { name: "Sign out" });
  const form = button.closest("form");
  expect(form).toHaveAttribute("action", "/logout");
  expect(form).toHaveAttribute("method", "post");
});

it("has no Sign out without a sign-out page", async () => {
  server.use(http.get("*/api/me", () => HttpResponse.json({ user: "ana", logout_url: null })));
  renderApp("/nowhere");
  expect(await screen.findByText("ana")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Sign out" })).not.toBeInTheDocument();
});

// CGL-177: a keyboard user can pass the top bar and the sidebar in one key press.
it("skips to the main content from the first Tab stop", async () => {
  const { user } = renderApp("/nowhere");
  await screen.findByRole("heading", { name: "Page not found" });
  await user.tab();
  const skip = screen.getByRole("link", { name: "Skip to the main content" });
  expect(skip).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(screen.getByRole("main")).toHaveFocus();
  await user.tab(); // on into the page, not back to the top bar
  expect(screen.getByRole("main")).toContainElement(document.activeElement as HTMLElement);
  expect(screen.getByRole("main")).not.toHaveAttribute("tabindex"); // focusable for the jump only
});

function serveCompleteRun() {
  const complete: RunDetail = {
    ...runDetail,
    run: { ...runDetail.run, state: "complete", finished_at: "2026-10-01T09:05:00Z" },
    progress: { ...runDetail.progress, state: "complete" },
    report_available: true,
  };
  server.use(
    http.get("*/api/projects/p-1", () => HttpResponse.json(project)),
    http.get("*/api/projects/p-1/documents", () => HttpResponse.json([documentSummary])),
    http.get("*/api/projects/p-1/guide", () => HttpResponse.json(guideView)),
    http.get("*/api/runs/r-1", () => HttpResponse.json(complete)),
    http.get("*/api/runs/r-1/spans", () =>
      HttpResponse.json({ spans: reviewSpans, total: reviewSpans.length, offset: 0, limit: 100 }),
    ),
    http.get("*/api/runs/r-1/spans/:spanId", ({ params }) =>
      HttpResponse.json({ ...spanDetail, ...reviewSpans.find((s) => s.id === params["spanId"]) }),
    ),
  );
}

it("skips to the translation's current passage when a document is shown", async () => {
  setEventSourceFactory(null);
  serveCompleteRun();
  const { user } = renderApp("/t/p-1/r-1");
  const table = await screen.findByRole("table", { name: "Document" });
  await user.tab();
  expect(screen.getByRole("link", { name: "Skip to the translation" })).toHaveFocus();
  await user.keyboard("{Enter}");
  const [first] = within(table).getAllByRole("row").slice(1);
  expect(first).toHaveFocus();
  setEventSourceFactory(undefined);
});

// The main area takes focus from the skip link only: a click on text in the page must leave it
// unfocused, or Escape in the passage panel no longer hands focus back to the row.
it("a click on the passage panel's text still lets Escape return focus to the row", async () => {
  setEventSourceFactory(null);
  serveCompleteRun();
  const { user } = renderApp("/t/p-1/r-1");
  await screen.findByRole("table", { name: "Document" });
  await user.click(screen.getByText("The cat sleeps. It rains."));
  const panel = await screen.findByRole("complementary", { name: "Passage 2" });
  await user.click(within(panel).getByRole("heading", { name: /Passage 2/ }));
  expect(screen.getByRole("main")).not.toHaveFocus();
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
  expect(screen.getByText("The cat sleeps. It rains.").closest("tr")).toHaveFocus();
  setEventSourceFactory(undefined);
});
