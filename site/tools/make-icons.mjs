// Makes every icon of the site from Coglossa's mark, brand/coglossa-mark.svg (CGL-229), with
// Chromium: public/favicon.svg (the mark), favicon.ico (16, 32 and 48 px), apple-touch-icon.png
// (180 px), icon-192.png, icon-512.png, icon-maskable-512.png (the glyph inside the central 80%)
// and site.webmanifest, then records the source's hash and each file's in brand/icons.lock.json,
// which check.mjs holds them to. Run it after changing the mark; never edit the icons by hand.
//
//   node tools/make-icons.mjs           (CHROMIUM=/path/to/chrome to pick the browser)
import { createHash } from "node:crypto";
import { readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";
import {
  ICO_SIZES,
  LOCK,
  MANIFEST,
  OUTPUTS,
  PNGS,
  SOURCE,
  faviconSvg,
  groundColour,
  maskableSvg,
  writeIco,
} from "./icons.mjs";

const pub = (p) => fileURLToPath(new URL(`../public/${p}`, import.meta.url));
const source = await readFile(SOURCE, "utf-8");
const svg = faviconSvg(source);
const masked = maskableSvg(source);
// The page ground in the Daylight theme: the first --bg-ground in styles.css.
const daylight = (await readFile(pub("styles.css"), "utf-8")).match(/--bg-ground:\s*(#[0-9a-f]{6})/i)[1];

const browser = await chromium.launch({
  executablePath: process.env.CHROMIUM ?? "/opt/pw-browsers/chromium",
});
/** The drawing at size × size px, opaque, as a PNG. */
async function render(drawing, size) {
  const page = await browser.newPage({ viewport: { width: size, height: size } });
  await page.setContent(
    `<style>html,body{margin:0}svg{display:block;width:${size}px;height:${size}px}</style>${drawing}`,
  );
  const png = await page.screenshot();
  await page.close();
  return png;
}

try {
  await writeFile(pub("favicon.svg"), svg);
  const ico = [];
  for (const size of ICO_SIZES) ico.push({ size, png: await render(svg, size) });
  await writeFile(pub("favicon.ico"), writeIco(ico));
  for (const p of PNGS) await writeFile(pub(p.file), await render(p.maskable ? masked : svg, p.size));
  const manifest = {
    name: "Coglossa",
    short_name: "Coglossa",
    icons: PNGS.filter((p) => p.file.startsWith("icon-")).map((p) => ({
      src: `/${p.file}`,
      sizes: `${p.size}x${p.size}`,
      type: "image/png",
      ...(p.maskable ? { purpose: "maskable" } : {}),
    })),
    theme_color: groundColour(source),
    background_color: daylight,
  };
  await writeFile(pub(MANIFEST), JSON.stringify(manifest, null, 2) + "\n");

  const sha = (buf) => createHash("sha256").update(buf).digest("hex");
  const files = {};
  for (const f of OUTPUTS) files[f] = sha(await readFile(pub(f)));
  await writeFile(LOCK, JSON.stringify({ source: sha(source), files }, null, 2) + "\n");
  console.log(`wrote ${OUTPUTS.join(", ")} in public/ and brand/icons.lock.json`);
} finally {
  await browser.close();
}
