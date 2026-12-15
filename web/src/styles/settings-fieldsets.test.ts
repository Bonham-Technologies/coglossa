import { readFileSync } from "node:fs";

// CGL-210: the Settings page's fieldsets were browser-default grooved boxes. They use the same
// card tokens as the other surfaces, and only on Settings so other fieldsets keep their look.
const css = readFileSync("src/styles/base.css", "utf8");

function rule(selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const m = new RegExp(`(?:^|\\n)${escaped}\\s*\\{([^}]*)\\}`).exec(css);
  expect(m, `no rule for ${selector}`).not.toBeNull();
  return m![1] ?? "";
}

it("draws Settings fieldsets as token-based cards", () => {
  const body = rule(".settings fieldset");
  expect(body).toMatch(/border:\s*var\(--border-width\) solid var\(--border\)/);
  expect(body).toMatch(/border-radius:\s*var\(--radius-2\)/);
  expect(body).toMatch(/padding:\s*var\(--space-3\) var\(--space-4\)/);
  expect(body).toMatch(/margin:\s*0 0 var\(--space-4\)/);
  expect(body).toMatch(/background:\s*var\(--surface-2\)/);
});

it("spaces and wraps the radio options", () => {
  const body = rule(".settings fieldset label");
  expect(body).toMatch(/display:\s*inline-block/);
  expect(body).toMatch(/margin:\s*0 0 var\(--space-1\)/);
  expect(body).toMatch(/margin-inline-end:\s*var\(--space-4\)/);
});

it("separates the Status heading from the box above", () => {
  expect(rule(".settings h2")).toMatch(/margin-top:\s*var\(--space-5\)/);
});

it("styles the legend with tokens", () => {
  expect(rule(".settings legend")).toMatch(/padding:\s*0 var\(--space-2\)/);
});
