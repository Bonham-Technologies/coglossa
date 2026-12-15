// Renders the site's share image with Chromium: public/og-image.png (1200 × 630, from
// tools/og.html). The icons are made from the mark by tools/make-icons.mjs.
//
//   node tools/make-images.mjs           (CHROMIUM=/path/to/chrome to pick the browser)
import { fileURLToPath, pathToFileURL } from "node:url";
import { chromium } from "playwright-core";

const here = (p) => fileURLToPath(new URL(p, import.meta.url));
const browser = await chromium.launch({
  executablePath: process.env.CHROMIUM ?? "/opt/pw-browsers/chromium",
});

try {
  const og = await browser.newPage({ viewport: { width: 1200, height: 630 } });
  await og.goto(pathToFileURL(here("og.html")).href);
  await og.evaluate(() => document.fonts.ready);
  await og.screenshot({ path: here("../public/og-image.png") });

  console.log("wrote og-image.png in public/");
} finally {
  await browser.close();
}
