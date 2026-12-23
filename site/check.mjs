// Checks coglossa.tech before it ships. Run from site/: `pnpm install` once, then `node check.mjs`
// (`--launch` also fails on the owner placeholders, for the launch itself).
//
// Static: every internal link, fragment and asset resolves; each page has its metadata; the
// Open Graph image is 1200 × 630; the home page has one JSON-LD block that parses and names the
// Organization and the SoftwareApplication with their fields (CGL-85), including its version, download
// link, GitHub sameAs and one price-0 USD offer (CGL-188); vercel.json sends the
// security headers and a CSP that allows no inline or eval'd script, and X-Robots-Tag: noindex
// only on the licence, data and caption files (CGL-186); the sample export is noindex and out of
// the sitemap; the sitemap's lastmod dates are generated from docs.lock.json, never typed;
// robots.txt and sitemap.xml agree with the canonical URL and robots.txt does not shut crawlers
// out; the site is under its size budget; GitHub links go only to the repository and its latest
// release, and the page names the release version the packages carry (CGL-167).
// The icons (CGL-229): made from brand/coglossa-mark.svg by tools/make-icons.mjs, they match the
// source's and their own recorded hashes, are the right sizes, opaque and show the mark; the
// manifest lists them; every page links them the same way and the header lockup shows the mark.
// The docs (CGL-190): built from docs/user/ by tools/build-docs.mjs and committed, they match
// their sources; each has its own title, description, slash-ended canonical URL served as it is,
// and a place in the sitemap and the nav and footer; and they publish nothing internal.
// The formats the docs pages name (CGL-250), by extension or by the words in release-formats.json,
// are all read by the release the site links.
// The footer (CGL-189) links bonham.tech, unvarnish.tech, corelata.tech and escapesuite.tech by exact
// href, and no other site.
// In Chromium: public/ is served the way Vercel serves it (clean URLs and vercel.json's headers),
// and each page runs axe-core at 1280 px and 360 px, in the light and the dark theme, with no
// violations, no horizontal scrolling at 360 px, no failed request and no CSP violation.
import { createReadStream } from "node:fs";
import { readFile, readdir, stat } from "node:fs/promises";
import { createHash } from "node:crypto";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { existsSync } from "node:fs";
import { extname, join, relative, sep } from "node:path";
import { fileURLToPath } from "node:url";
import {
  ICON_LINKS,
  ICO_SIZES,
  LOCK as ICON_LOCK,
  MANIFEST as ICON_MANIFEST,
  OUTPUTS as ICON_OUTPUTS,
  PNGS as ICON_PNGS,
  SAMPLES as ICON_SAMPLES,
  SOURCE as ICON_SOURCE,
  decodePng,
  faviconSvg,
  glyphColour,
  groundColour,
  maskable,
  readIco,
} from "./tools/icons.mjs";

const SITE = fileURLToPath(new URL(".", import.meta.url));
const PUBLIC = join(SITE, "public");
const ORIGIN = "https://coglossa.tech";
const REPO_URL = "https://github.com/Bonham-Technologies/coglossa";
// The footer links the other Bonham Technologies sites, and only those (CGL-189).
const SIBLINGS = ["https://bonham.tech/", "https://unvarnish.tech/", "https://corelata.tech/", "https://escapesuite.tech/"];
const RELEASE_URL = `${REPO_URL}/releases/latest`;
const BUDGET_BYTES = 3 * 1024 * 1024;
const LAUNCH = process.argv.includes("--launch");
// The docs pages (CGL-190): built from the user docs in docs/user/ by tools/build-docs.mjs.
const DOC_PAGES = [
  "docs/index.html",
  "docs/install/index.html",
  "docs/offline-install/index.html",
  "docs/model-servers/index.html",
  "docs/quickstart/index.html",
  "docs/formats-and-languages/index.html",
  "docs/faq/index.html",
];
// The site's own pages; sample/export.html is the app's, with the site's head tags added
// (tools/sanitise-report.mjs).
const PAGES = ["index.html", "404.html", ...DOC_PAGES];
// The pages with the site's navigation, and their own canonical URL and Open Graph tags.
const NAV_PAGES = ["index.html", ...DOC_PAGES];
const failures = [];
const pageMeta = []; // each page's title and description, for the uniqueness check
const notes = [];
const fail = (msg) => failures.push(msg);
const hexRgb = (hex) => [1, 3, 5].map((i) => parseInt((hex ?? "#000000").slice(i, i + 2), 16));

const config = JSON.parse(await readFile(join(SITE, "vercel.json"), "utf-8"));
// The version the packages carry (CGL-167): the release workflow tags it, and the page follows it.
const PACKAGE_VERSION = (await readFile(join(SITE, "..", "engine", "pyproject.toml"), "utf-8")).match(
  /^version = "([^"]+)"$/m,
)?.[1];

// The formats each release reads (CGL-250), written by tools/release_formats.py.
const RELEASE_FORMATS = JSON.parse(await readFile(join(SITE, "release-formats.json"), "utf-8"));

// ---------------------------------------------------------------- files and HTML

async function walk(dir) {
  const out = [];
  for (const entry of await readdir(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...(await walk(path)));
    else out.push(path);
  }
  return out;
}

const files = await walk(PUBLIC);
const rel = (p) => relative(PUBLIC, p).split(sep).join("/");
const fileSet = new Set(files.map(rel));

function tags(html, name) {
  const re = new RegExp(`<${name}\\b([^>]*)>`, "gi");
  return [...html.matchAll(re)].map((m) => attributes(m[1]));
}

function attributes(text) {
  const attrs = {};
  for (const m of text.matchAll(/([a-zA-Z:-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g)) {
    attrs[m[1].toLowerCase()] = m[2] ?? m[3] ?? m[4] ?? "";
  }
  return attrs;
}

// A JSON-LD block is data the browser never runs, so the CSP needs no script-src for it; it is
// the one <script> the site may have.
const jsonLd = (text) => [...text.matchAll(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/gi)];

/** The file Vercel serves for a path, with cleanUrls and trailingSlash unset (neither form
 * redirects): /a → a.html or a/index.html, /a/ → a/index.html or a.html, / → index.html. */
function served(pathname) {
  const p = decodeURIComponent(pathname).replace(/^\/+/, "");
  if (p === "") return fileSet.has("index.html") ? "index.html" : null;
  if (p.endsWith("/")) {
    const dir = p.slice(0, -1);
    if (fileSet.has(`${dir}/index.html`)) return `${dir}/index.html`;
    if (fileSet.has(`${dir}.html`)) return `${dir}.html`;
    return null;
  }
  if (fileSet.has(p)) return p;
  if (fileSet.has(`${p}.html`)) return `${p}.html`;
  if (fileSet.has(`${p}/index.html`)) return `${p}/index.html`;
  return null;
}

const htmlCache = new Map();
async function html(file) {
  if (!htmlCache.has(file)) htmlCache.set(file, await readFile(join(PUBLIC, file), "utf-8"));
  return htmlCache.get(file);
}

async function ids(file) {
  return new Set([...(await html(file)).matchAll(/\sid="([^"]+)"/g)].map((m) => m[1]));
}

/** Check one reference made by `from`. */
async function reference(from, ref, what) {
  if (!ref || ref.startsWith("mailto:")) return;
  if (/^https?:\/\//.test(ref)) {
    const url = new URL(ref);
    // The only GitHub pages the site may link are the public repository and its latest release
    // (CGL-78, CGL-167).
    if (/github\.com$/i.test(url.hostname) && ![REPO_URL, RELEASE_URL].includes(url.href.replace(/\/$/, "")))
      fail(`${from}: links to ${ref}, a GitHub page other than the repository or its latest release`);
    if (url.origin === ORIGIN) return reference(from, url.pathname + url.hash, what);
    notes.push(`${from}: external ${what} ${ref}`);
    return;
  }
  if (/^[a-z]+:/i.test(ref)) return fail(`${from}: unexpected ${what} ${ref}`);
  const base = new URL(`/${from}`, "https://x.invalid");
  const url = new URL(ref, base);
  const target = url.pathname === base.pathname && ref.startsWith("#") ? from : served(url.pathname);
  if (!target) return fail(`${from}: ${what} ${ref} does not resolve`);
  if (url.hash && target.endsWith(".html")) {
    const id = decodeURIComponent(url.hash.slice(1));
    if (!(await ids(target)).has(id)) fail(`${from}: ${ref} points at a missing #${id}`);
  }
}

async function checkPage(file) {
  const text = await html(file);
  const head = text.split(/<\/head>/i)[0];
  if (!/<html\b[^>]*\blang="[a-z]{2}/i.test(text)) fail(`${file}: <html> has no lang`);
  const title = head.match(/<title>([^<]*)<\/title>/i)?.[1]?.trim();
  if (!title) fail(`${file}: no <title>`);
  const metas = tags(head, "meta");
  const meta = (k, v) => metas.find((m) => m[k] === v)?.content;
  if (!meta("name", "description")) fail(`${file}: no meta description`);
  if (!metas.some((m) => m.name === "viewport")) fail(`${file}: no viewport meta`);
  let scriptless = text;
  for (const [block, data] of jsonLd(text)) {
    // A '<' lets the HTML parser end the block early (`</script >`, `<!--`), so markup after
    // it would hide inside what is stripped here; JSON writes it as <.
    if (data.includes("<")) fail(`${file}: a JSON-LD block contains a '<'`);
    scriptless = scriptless.replace(block, "");
  }
  if (/<script\b/i.test(scriptless))
    fail(`${file}: has a <script>: the site ships no JavaScript (JSON-LD data blocks only)`);
  if (/<style\b/i.test(text) || /\sstyle="/i.test(text))
    fail(`${file}: inline style: the CSP allows only styles.css`);
  if (/\son[a-z]+="/i.test(text)) fail(`${file}: an inline event handler`);
  pageMeta.push({ file, title, description: meta("name", "description")?.trim() });

  if (NAV_PAGES.includes(file)) {
    // The docs are a click away from every page with the site's navigation (CGL-190).
    const nav = text.match(/<header class="site-header">[\s\S]*?<\/header>/)?.[0] ?? "";
    if (!tags(nav, "a").some((a) => a.href === "/docs/")) fail(`${file}: the site nav does not link /docs/`);
    const footer = text.match(/<footer class="site-footer">[\s\S]*?<\/footer>/)?.[0] ?? "";
    if (!tags(footer, "a").some((a) => a.href === "/docs/")) fail(`${file}: the site footer does not link /docs/`);
    // The footer links the sibling sites by exact href, and no other external site (CGL-189).
    const footerHrefs = tags(footer, "a").map((a) => a.href ?? "");
    for (const want of SIBLINGS) if (!footerHrefs.includes(want)) fail(`${file}: the site footer does not link ${want}`);
    for (const href of footerHrefs)
      if (/^https?:\/\//i.test(href) && !href.startsWith("https://coglossa.tech/") && !SIBLINGS.includes(href))
        fail(`${file}: the site footer links ${href}, which is not one of the Bonham Technologies sites`);
    // A link to a docs page uses its canonical form, with the trailing slash, so a link never
    // leads to the other form of the same page.
    for (const a of tags(text, "a")) {
      const m = (a.href ?? "").match(/^(?:https:\/\/coglossa\.tech)?(\/docs(?:\/[^#?]*)?)(?:[#?].*)?$/);
      if (m && !m[1].endsWith("/")) fail(`${file}: links ${a.href}; docs links end with a slash`);
    }
  }

  if (DOC_PAGES.includes(file)) {
    const path = `/${file.replace(/index\.html$/, "")}`;
    const canonical = tags(head, "link").find((l) => l.rel === "canonical")?.href;
    // Canonical URLs end with a slash (CGL-190); the slash form is served as it is, with no
    // redirect, because vercel.json leaves trailingSlash unset.
    if (canonical !== `${ORIGIN}${path}`) fail(`${file}: canonical is ${canonical}, not ${ORIGIN}${path}`);
    if (served(path) !== file) fail(`${file}: its canonical path ${path} serves ${served(path)}`);
    if (meta("property", "og:url") !== canonical) fail(`${file}: og:url is not the canonical URL`);
    for (const p of ["og:title", "og:description", "og:type", "og:image"]) {
      if (!meta("property", p)) fail(`${file}: no ${p}`);
    }
    const description = meta("name", "description")?.trim() ?? "";
    if (description.length < 140 || description.length > 160)
      fail(`${file}: meta description is ${description.length} characters, not 140-160`);
    if (jsonLd(text).length) fail(`${file}: has a JSON-LD block; only the home page has one`);
    if (!/<h1\b/.test(text)) fail(`${file}: no <h1>`);
    // Only the user docs are published: nothing from the internal notes may leak in.
    for (const marker of [/\bCGL-\d+/, /superpowers/i, /followups/i, /atlassian\.net/i, /bonham-ops/i, /autopilot/i]) {
      if (marker.test(text)) fail(`${file}: contains ${marker}, which belongs to the internal notes`);
    }
    // Every <pre> and table that scrolls is a region with a label of its own (axe landmark-unique).
    const labels = [...text.matchAll(/role="region" aria-label="([^"]*)"/g)].map((m) => m[1]);
    for (const l of new Set(labels.filter((l, i) => labels.indexOf(l) !== i)))
      fail(`${file}: two regions are labelled "${l}"`);
  }

  if (file === "index.html") {
    // Search terms (CGL-187): the title names what Coglossa is for and fits in a result; the
    // description is long enough to say it and short enough not to be cut.
    if (title && !(title.length < 60)) fail(`index.html: title is ${title.length} characters, not under 60`);
    if (title && !(/offline|air-gapped/i.test(title) && /AI translation|document translation/i.test(title)))
      fail('index.html: title does not say "offline" or "air-gapped" and "AI translation" or "document translation"');
    const description = meta("name", "description")?.trim() ?? "";
    if (description.length < 150 || description.length > 160)
      fail(`index.html: meta description is ${description.length} characters, not 150-160`);
    const canonical = tags(head, "link").find((l) => l.rel === "canonical")?.href;
    if (canonical !== `${ORIGIN}/`) fail(`index.html: canonical is ${canonical}, not ${ORIGIN}/`);
    for (const p of ["og:title", "og:description", "og:url", "og:image", "og:type"]) {
      if (!meta("property", p)) fail(`index.html: no ${p}`);
    }
    if (meta("property", "og:url") !== `${ORIGIN}/`) fail("index.html: og:url is not the canonical URL");
    const og = meta("property", "og:image") ?? "";
    if (!og.startsWith(`${ORIGIN}/`)) fail(`index.html: og:image ${og} is not absolute on ${ORIGIN}`);
    const ogFile = served(new URL(og, ORIGIN).pathname);
    if (!ogFile) fail(`index.html: og:image ${og} does not resolve`);
    else {
      const png = await readFile(join(PUBLIC, ogFile));
      const [w, h] = [png.readUInt32BE(16), png.readUInt32BE(20)];
      if (w !== 1200 || h !== 630) fail(`${ogFile} is ${w} × ${h}, not 1200 × 630`);
      if (meta("property", "og:image:width") !== "1200" || meta("property", "og:image:height") !== "630")
        fail("index.html: og:image:width/height are not 1200/630");
    }
    if (!meta("name", "twitter:card")) fail("index.html: no twitter:card");
    if (!tags(head, "link").some((l) => l.rel === "icon")) fail("index.html: no favicon");
    checkJsonLd(jsonLd(text).map((m) => m[1]));
  }

  for (const a of tags(text, "a")) await reference(file, a.href, "link");
  for (const l of tags(text, "link")) if (l.rel !== "canonical") await reference(file, l.href, "link");
  for (const t of ["img", "source", "track", "video"]) {
    for (const e of tags(text, t)) {
      await reference(file, e.src, t);
      await reference(file, e.poster, "poster");
      for (const part of (e.srcset ?? "").split(",").filter(Boolean))
        await reference(file, part.trim().split(/\s+/)[0], "srcset");
    }
  }
  for (const img of tags(text, "img")) {
    if (!("alt" in img)) fail(`${file}: <img src="${img.src}"> has no alt`);
    if (!img.width || !img.height) fail(`${file}: <img src="${img.src}"> has no width/height`);
  }
  for (const m of text.matchAll(/data-owner-check="([^"]+)"/g)) {
    const msg = `${file}: owner placeholder "${m[1]}" is still on the page`;
    if (LAUNCH) fail(msg);
    else notes.push(`OWNER CHECK ${msg}`);
  }
}

/** The home page's structured data (CGL-85): one block, a @graph with the Organization and the
 * SoftwareApplication it publishes. Every claim in it must match the README. */
function checkJsonLd(blocks) {
  if (blocks.length !== 1) return fail(`index.html: ${blocks.length} JSON-LD blocks, not 1`);
  let ld;
  try {
    ld = JSON.parse(blocks[0]);
  } catch (e) {
    return fail(`index.html: the JSON-LD does not parse: ${e.message}`);
  }
  if (ld["@context"] !== "https://schema.org") fail("index.html: JSON-LD @context is not https://schema.org");
  const graph = Array.isArray(ld["@graph"]) ? ld["@graph"] : [];
  if (!graph.length) return fail("index.html: the JSON-LD has no @graph");
  const node = (type) => {
    const found = graph.filter((n) => n["@type"] === type);
    if (found.length !== 1) fail(`index.html: JSON-LD has ${found.length} ${type} nodes, not 1`);
    return found[0] ?? {};
  };
  const text = (v) => typeof v === "string" && v.trim() !== "";
  const org = node("Organization");
  if (!text(org["@id"])) fail("index.html: the JSON-LD Organization has no @id");
  if (org.name !== "Bonham Technologies") fail(`index.html: JSON-LD Organization name is ${org.name}`);
  if (org.url !== "https://bonham.tech/") fail(`index.html: JSON-LD Organization url is ${org.url}`);
  const logo = typeof org.logo === "string" ? org.logo : (org.logo?.url ?? "");
  if (!logo.startsWith(`${ORIGIN}/`)) fail(`index.html: JSON-LD logo ${logo} is not absolute on ${ORIGIN}`);
  else if (!served(new URL(logo).pathname)) fail(`index.html: JSON-LD logo ${logo} does not resolve`);

  const app = node("SoftwareApplication");
  if (app.name !== "Coglossa") fail(`index.html: JSON-LD SoftwareApplication name is ${app.name}`);
  if (app.url !== `${ORIGIN}/`) fail(`index.html: JSON-LD SoftwareApplication url is not ${ORIGIN}/`);
  for (const k of ["description", "applicationCategory", "operatingSystem"]) {
    if (!text(app[k])) fail(`index.html: JSON-LD SoftwareApplication has no ${k}`);
  }
  const license = typeof app.license === "string" ? app.license : "";
  if (!/apache\.org\/licenses\/LICENSE-2\.0/.test(license))
    fail(`index.html: JSON-LD license ${license} is not the Apache License 2.0 (README.md, LICENSE)`);
  if (!text(org["@id"]) || app.publisher?.["@id"] !== org["@id"])
    fail("index.html: JSON-LD publisher is not the Organization's @id");
  // The version, the download and the repository (CGL-188): the version follows the packages.
  if (app.softwareVersion !== PACKAGE_VERSION)
    fail(`index.html: JSON-LD softwareVersion ${app.softwareVersion} is not v${PACKAGE_VERSION} (engine/pyproject.toml)`);
  if (app.downloadUrl !== RELEASE_URL) fail(`index.html: JSON-LD downloadUrl is not ${RELEASE_URL}`);
  if (![app.sameAs ?? []].flat().some((url) => url === REPO_URL)) fail(`index.html: JSON-LD sameAs does not include ${REPO_URL}`);
  // One offer, price 0 in USD (CGL-188): a price-0 offer is a claim the owner makes by merging it
  // (README.md, Owner checks); any offer must be price 0 with a currency.
  const offers = [app.offers ?? []].flat();
  if (offers.length !== 1 || offers[0]["@type"] !== "Offer" || String(offers[0].price) !== "0" || offers[0].priceCurrency !== "USD")
    fail("index.html: JSON-LD needs exactly one Offer with price 0 and priceCurrency USD");
  for (const offer of offers) {
    if (String(offer.price) !== "0" || !text(offer.priceCurrency))
      fail("index.html: a JSON-LD offer is not price 0 with a priceCurrency");
  }
}

for (const page of [...PAGES, "sample/export.html"]) {
  if (!fileSet.has(page)) fail(`public/${page} is missing`);
  else if (PAGES.includes(page)) await checkPage(page);
}
// Titles and descriptions say what each page is, so no two pages share one.
for (const key of ["title", "description"]) {
  const seen = new Map();
  for (const m of pageMeta) {
    if (!m[key]) continue;
    if (seen.has(m[key])) fail(`${m.file} and ${seen.get(m[key])} have the same ${key}`);
    seen.set(m[key], m.file);
  }
}
for (const css of files.filter((f) => f.endsWith(".css"))) {
  const text = await readFile(css, "utf-8");
  for (const m of text.matchAll(/url\(\s*["']?([^"')]+)["']?\s*\)/g)) {
    if (!m[1].startsWith("data:")) await reference(rel(css), m[1], "url()");
  }
}

// ---------------------------------------------------------------- the docs (CGL-190)

// coglossa.tech/docs/ is built from the user docs in docs/user/ (which every release bundle
// ships too) by tools/build-docs.mjs, and the result is committed: it must match its sources.
{
  let gen = null;
  try {
    gen = await import("./tools/build-docs.mjs");
  } catch (e) {
    fail(`tools/build-docs.mjs does not load: ${e.message}`);
  }
  if (gen) {
    // The generator itself: escapes everything, refuses what it doesn't support, and links only
    // to the published pages.
    const page = (md) => gen.render(`# Test\n\n${md}\n`, "test.md").body;
    const refuses = (md, why) => {
      try {
        page(md);
        fail(`tools/build-docs.mjs: accepts ${why}`);
      } catch {
        // refused, as it should be
      }
    };
    if (/<script/i.test(page("A <script>alert(1)</script> & b")) || !page("Say <b>x</b>").includes("&lt;b&gt;"))
      fail("tools/build-docs.mjs: does not escape HTML in the text");
    refuses("> a quote", "a blockquote");
    refuses("[x](../m1-followups.md)", "a link to a file that is not published");
    refuses("[x](javascript:alert(1))", "a javascript: link");
    refuses("[x](http://example.com/)", "a plain http: link");
    if (!page("[x](install.md#a-b)").includes('href="/docs/install/#a-b"'))
      fail("tools/build-docs.mjs: does not turn install.md#a-b into /docs/install/#a-b");
    if (/<a\b/.test(page("[the operator guide](../operator-guide.md#3-install)")))
      fail("tools/build-docs.mjs: links the operator guide, which the site does not publish");
    for (const [text, id] of [
      ["3. Install", "3-install"],
      ["App text files (JSON and RESX)", "app-text-files-json-and-resx"],
      ["What runs where — and why", "what-runs-where--and-why"],
      ["`coglossa doctor` says no", "coglossa-doctor-says-no"],
    ]) {
      if (gen.slugify(text) !== id) fail(`tools/build-docs.mjs: "${text}" gets the id ${gen.slugify(text)}, not ${id} as on GitHub`);
    }
    if (!/id="a"[\s\S]*id="a-1"/.test(page("## A\n\nx\n\n## A\n\ny")))
      fail("tools/build-docs.mjs: a repeated heading does not get -1, as on GitHub");

    let built = new Map();
    try {
      built = await gen.build();
    } catch (e) {
      fail(`tools/build-docs.mjs: ${e.message}`);
    }
    for (const file of DOC_PAGES) if (!built.has(file)) fail(`tools/build-docs.mjs does not build ${file}`);
    for (const [file, text] of built) {
      if (!fileSet.has(file)) fail(`public/${file} is missing: run node tools/build-docs.mjs`);
      else if ((await html(file)) !== text) fail(`public/${file} is out of date with docs/user/: run node tools/build-docs.mjs`);
    }
    for (const file of fileSet)
      if (file.startsWith("docs/") && !built.has(file)) fail(`public/${file} is not built from docs/user/: remove it`);
    for (const d of gen.DOCS)
      if (!/^([a-z-]+|README)\.md$/.test(d.source)) fail(`tools/build-docs.mjs: source ${d.source} is not a file in docs/user/`);
  }

  // The docs home links every page.
  const home = tags(await html("docs/index.html").catch(() => ""), "a").map((a) => a.href);
  for (const file of DOC_PAGES.slice(1)) {
    const path = `/${file.replace(/index\.html$/, "")}`;
    if (!home.includes(path)) fail(`docs/index.html does not link ${path}`);
  }

  const user = (name) => readFile(join(SITE, "..", "docs", "user", name), "utf-8").catch(() => "");
  const fenced = (md, lang = "[a-z]*") =>
    [...md.matchAll(new RegExp("^ *```(" + lang + ")\\n([\\s\\S]*?)^ *```$", "gm"))].map((m) => m[2]);

  // The install pages give the commands of the operator guide, the README or the home page,
  // word for word, so the short pages and the full guide cannot drift apart.
  const guideAndReadme = (await readFile(join(SITE, "..", "docs", "operator-guide.md"), "utf-8")) +
    (await readFile(join(SITE, "..", "README.md"), "utf-8")) + (await html("index.html"));
  for (const name of ["install.md", "offline-install.md"]) {
    for (const block of fenced(await user(name), "sh|bash|")) {
      for (let line of block.split("\n")) {
        line = line.replace(/\s{2,}#.*$/, "").trim();
        if (line && !line.startsWith("#") && !guideAndReadme.includes(line))
          fail(`docs/user/${name}: the command "${line}" is not in the operator guide, the README or the home page`);
      }
    }
  }

  // The offline install page gives both ways to get a release's source (CGL-233): a git
  // checkout of the tag, and the release's source archive, which make bundle builds from too.
  const offlineBlocks = fenced(await user("offline-install.md"), "sh|bash|").join("\n");
  for (const way of ["git clone --branch v<version>", "tar -xzf coglossa-<version>-source.tar.gz"]) {
    if (!offlineBlocks.includes(way))
      fail(`docs/user/offline-install.md: no command block gives "${way}" (both ways to get the source)`);
  }

  // The settings shown on the model servers page exist in the example config.
  const example = await readFile(join(SITE, "..", "deploy", "config", "coglossa.example.yaml"), "utf-8");
  for (const block of fenced(await user("model-servers.md"), "yaml")) {
    for (const [, key] of block.matchAll(/^\s*([a-z_]+):/gm)) {
      if (!new RegExp(`\\b${key}:`).test(example))
        fail(`docs/user/model-servers.md: the setting ${key} is not in deploy/config/coglossa.example.yaml`);
    }
  }

  // The languages page lists the tiers exactly as the shipped tiers file has them.
  const tiers = await readFile(join(SITE, "..", "engine", "coglossa", "scoring", "tiers.yaml"), "utf-8");
  const formats = await user("formats-and-languages.md");
  for (const tier of ["A", "B"]) {
    const want = (tiers.match(new RegExp(`^\\s+${tier}: \\[([^\\]]*)\\]`, "m"))?.[1] ?? "")
      .split(",").map((c) => c.trim().replace(/"/g, "")).filter(Boolean).sort();
    const row = formats.match(new RegExp(`^\\| ${tier} \\|.*$`, "m"))?.[0] ?? "";
    const got = [...row.matchAll(/`([a-z]{2,3})`/g)].map((m) => m[1]).sort();
    if (want.join() !== got.join())
      fail(`docs/user/formats-and-languages.md: tier ${tier} lists ${got.join(" ") || "nothing"}, not ${want.join(" ")} (tiers.yaml)`);
  }

  // The quickstart names the web app's buttons and labels as the app writes them.
  const appText = [];
  for (const f of await walk(join(SITE, "..", "web", "src")).catch(() => []))
    if (/\.tsx?$/.test(f) && !/\.test\./.test(f)) appText.push(await readFile(f, "utf-8"));
  const app = appText.join("\n");
  for (const [, label] of (await user("quickstart.md")).matchAll(/\*\*([^*]+)\*\*/g)) {
    if (!app.includes(label) && !app.includes(label.replace(/'/g, "&apos;")))
      fail(`docs/user/quickstart.md: "${label}" is not a label in web/src`);
  }
}

// ---------------------------------------------------------------- the release (CGL-167)

// A visitor gets and checks the current release from the home page without emailing anyone: it
// links the latest GitHub release and names its version. The release workflow tags the version
// in engine/pyproject.toml, so a version bump that the page doesn't follow fails here.
{
  const page = await html("index.html");
  const version = PACKAGE_VERSION;
  if (!tags(page, "a").some((a) => a.href === RELEASE_URL))
    fail(`index.html: does not link the latest release, ${RELEASE_URL}`);
  const shown = page.match(/id="release-version">v([^<]+)</)?.[1];
  if (shown !== version)
    fail(`index.html: names release v${shown ?? "?"}, not v${version} (engine/pyproject.toml)`);
  for (const m of page.matchAll(/coglossa-(\d+\.\d+\.\d+[^-\s]*)-source/g))
    if (m[1] !== version) fail(`index.html: names the file of release ${m[1]}, not ${version}`);
}

// ---------------------------------------------------------------- the docs and the release (CGL-250)

// The docs are built from main and the site offers a release, so the docs can name a format the
// release does not read. This finds the names in release-formats.json, nothing else: a format
// with no entry there, one described in other words, and features that are not formats are not seen.

/** What a page says, a line for each block: its description, then its text without markup. */
function pageText(source) {
  const description = tags(source, "meta").find((m) => m.name === "description")?.content ?? "";
  const body = source
    .replace(/\s+/g, " ")
    .replace(/<\/?(?:a|b|code|em|strong|span)\b[^>]*>/gi, "")
    .replace(/<[^>]*>/g, "\n");
  return `${description}\n${body}`
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&amp;/g, "&");
}

/** The formats `text` (pageText's) names that release `version` does not read, each with the names
 * it goes by there. An extension counts only on its own (`.json`, `.xlf/.xliff`), not as part of a
 * file name, a pattern or a path; a word only whole and in its own case. Throws when the version
 * has no list. */
function unreleasedFormats(text, version, data = RELEASE_FORMATS) {
  const read = data.releases[version];
  if (!read) throw new Error(`release-formats.json has no list for release ${version}: run tools/release_formats.py`);
  const bare = new Set();
  for (const token of text.split(/[\s,;—–]+/)) {
    const parts = token.replace(/^[("'“‘[]+|(?:['’]s)?[)"'”’\].:!?]*$/g, "").split("/");
    if (parts.every((p) => /^\.[a-z0-9]+$/i.test(p))) for (const p of parts) bare.add(p.toLowerCase());
  }
  const whole = (word) =>
    new RegExp(`(?<![\\p{L}\\p{N}_.])${word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?![\\p{L}\\p{N}_]|\\.[\\p{L}\\p{N}])`, "u");
  return data.formats
    .map(({ name, extensions, words }) => {
      const unread = extensions.filter((e) => !read.includes(e));
      const names = unread.length ? [...unread.filter((e) => bare.has(e)), ...words.filter((w) => whole(w).test(text))] : [];
      return { name, names };
    })
    .filter((f) => f.names.length);
}

/** One message for each docs page, given as [file, html], that names a format the release does not
 * read. */
function docsAheadOfRelease(pages, version, data = RELEASE_FORMATS) {
  return pages.flatMap(([file, page]) => {
    const found = unreleasedFormats(pageText(page), version, data);
    if (!found.length) return [];
    const names = found.map((f) => `${f.name} (${f.names.map((n) => `"${n}"`).join(", ")})`).join("; ");
    return [`${file}: names formats the linked release, v${version}, does not read: ${names}`];
  });
}

{
  // The function itself, on a table of its own, so these hold whatever the releases read.
  const table = {
    formats: [
      { name: "Word", extensions: [".docx"], words: ["Word"] },
      { name: "JSON", extensions: [".json"], words: ["JSON", "app's text files"] },
      { name: "XLIFF", extensions: [".xlf", ".xliff"], words: ["XLIFF"] },
      { name: "WAV", extensions: [".wav"], words: ["WAV", "recordings of speech"] },
    ],
    releases: { "1.0.0": [".docx"], "1.1.0": [".docx", ".json", ".xlf", ".xliff", ".wav"] },
  };
  const named = (page, version = "1.0.0") =>
    unreleasedFormats(pageText(page), version, table).map((f) => f.name).join(" ");
  for (const [page, want, why] of [
    ["<p>Translation tools' XLIFF files.</p>", "XLIFF", "an unread format named by word"],
    ["<td><code>.xlf</code>, <code>.xliff</code></td>", "XLIFF", "an unread format named by extension"],
    ["<p>Files (.json/.wav), too.</p>", "JSON WAV", "extensions joined by a slash"],
    ["<p>an app's text\nfiles and <strong>recordings</strong> of\nspeech</p>", "JSON WAV", "a phrase over a line break"],
    ["<p>Save it as WAV/MP3.</p>", "WAV", "a word beside a slash"],
    ['<meta name="description" content="Word, XLIFF and more" />', "XLIFF", "the page's description"],
    ["<p>Word files (<code>.docx</code>).</p>", "", "a format the release reads"],
    ["<p><code>en.json</code>, <code>&lt;name&gt;.xlf</code>, <code>*.json</code>, <code>config/.json</code></p>", "", "a file name, a pattern or a path"],
    ["<p><code>exports/json</code>, <code>exports/xliff</code>, WAVE, SDLXLIFF, json</p>", "", "part of a word, or another case"],
    ["<td>recordings</td><td>of speech</td>", "", "a phrase split over two cells"],
  ]) {
    if (named(page) !== want) fail(`check.mjs: unreleasedFormats finds "${named(page)}", not "${want}", for ${why}`);
    if (named(page, "1.1.0") !== "") fail(`check.mjs: unreleasedFormats finds "${named(page, "1.1.0")}" for a release that reads every format`);
  }
  try {
    named("<p>Word</p>", "2.0.0");
    fail("check.mjs: unreleasedFormats accepts a version with no list");
  } catch {
    // refused, as it should be
  }
  const ahead = docsAheadOfRelease([["a.html", "<p>Word</p>"], ["b.html", "<p>XLIFF</p>"]], "1.0.0", table);
  if (ahead.join() !== 'b.html: names formats the linked release, v1.0.0, does not read: XLIFF ("XLIFF")')
    fail(`check.mjs: docsAheadOfRelease reports "${ahead.join()}" for one page ahead of the release`);

  // The live docs pages and the release the site links: the home page names the packages' version
  // (above).
  try {
    const pages = [];
    for (const file of DOC_PAGES.filter((f) => fileSet.has(f))) pages.push([file, await html(file)]);
    for (const msg of docsAheadOfRelease(pages, PACKAGE_VERSION)) fail(msg);
  } catch (e) {
    fail(e.message);
  }
}

// ---------------------------------------------------------------- the sample matches the report

// The sample passage on the home page is copied from public/sample/report.json: it must still
// say what the report says after the demo is captured again.
{
  const report = JSON.parse(await readFile(join(PUBLIC, "sample/report.json"), "utf-8"));
  const page = (await html("index.html")).replace(/\s+/g, " ");
  const span = report.spans.find((s) => s.flags.length > 0);
  if (!span) fail("sample/report.json: no flagged passage for the sample");
  else {
    const source = report.segments.find((s) => s.id === span.start)?.text;
    const revision = report.revisions.find((r) => r.span_id === span.id);
    const expected = [
      source,
      span.text,
      span.back_translation,
      `meaning ${span.score.meaning} / 100`,
      `style ${span.score.style} / 100`,
      `tier ${span.score.reliability}`,
      ...span.flags.map((f) => f.explanation),
      ...span.judge_errors.map((e) => e.explanation),
      ...report.candidates.filter((c) => c.start === span.start).map((c) => c.text),
      revision?.before,
    ];
    for (const text of expected) {
      if (!page.includes(String(text))) fail(`index.html: the sample no longer matches the report: "${text}"`);
    }
  }
}

// ---------------------------------------------------------------- the mark and the icons (CGL-229)

// Every icon is made from one drawing, brand/coglossa-mark.svg, by tools/make-icons.mjs, which
// records the source's hash and each file's hash in brand/icons.lock.json. A changed source, a
// hand-edited icon or a missing one fails here: run `node tools/make-icons.mjs` again. The pixel
// check below also fails a lock regenerated over icons that do not show the mark.
{
  const source = await readFile(ICON_SOURCE, "utf-8").catch(() => null);
  const lock = JSON.parse(await readFile(ICON_LOCK, "utf-8").catch(() => "null"));
  const sha = (buf) => createHash("sha256").update(buf).digest("hex");
  if (!source) fail("brand/coglossa-mark.svg is missing: it is the source of every icon");
  else if (!lock) fail("brand/icons.lock.json is missing: run node tools/make-icons.mjs");
  else {
    if (lock.source !== sha(source))
      fail("brand/coglossa-mark.svg changed since the icons were made: run node tools/make-icons.mjs");
    if (JSON.stringify(Object.keys(lock.files ?? {}).sort()) !== JSON.stringify([...ICON_OUTPUTS].sort()))
      fail(`brand/icons.lock.json does not list exactly ${ICON_OUTPUTS.join(", ")}`);
    for (const f of ICON_OUTPUTS) {
      const buf = await readFile(join(PUBLIC, f)).catch(() => null);
      if (!buf) fail(`${f} is missing: run node tools/make-icons.mjs`);
      else if (lock.files?.[f] !== sha(buf)) fail(`${f} is not what tools/make-icons.mjs made: run it again`);
    }
  }
  if (source) {
    const favicon = await readFile(join(PUBLIC, "favicon.svg"), "utf-8").catch(() => null);
    if (favicon !== null && favicon !== faviconSvg(source)) fail("favicon.svg is not the mark from brand/coglossa-mark.svg");
    const ground = hexRgb(groundColour(source));
    const glyph = hexRgb(glyphColour(source));
    const { map } = maskable(source);
    // Each image is square, opaque, and shows the mark: the ground and the glyph where the
    // drawing puts them.
    const look = (name, png, size, isMaskable = false) => {
      let img;
      try {
        img = decodePng(png);
      } catch (e) {
        return fail(`${name}: ${e.message}`);
      }
      if (img.width !== size || img.height !== size) return fail(`${name} is ${img.width} × ${img.height}, not ${size} × ${size}`);
      for (let y = 0; y < size; y++)
        for (let x = 0; x < size; x++)
          if (img.pixel(x, y)[3] !== 255) return fail(`${name} is not opaque at ${x},${y}`);
      for (const s of ICON_SAMPLES) {
        if (s.from && size < s.from) continue;
        const [px, py] = isMaskable && !s.corner ? map(s.at) : s.at;
        const [x, y] = [Math.floor((px * size) / 512), Math.floor((py * size) / 512)];
        const want = s.is === "ground" ? ground : glyph;
        const got = img.pixel(x, y);
        if (want.some((v, i) => Math.abs(v - got[i]) > 12))
          fail(`${name}: pixel ${x},${y} is rgb(${got.slice(0, 3)}), not the mark's ${s.is} rgb(${want})`);
      }
    };
    const ico = await readFile(join(PUBLIC, "favicon.ico")).catch(() => null);
    if (ico) {
      let images = [];
      try {
        images = readIco(ico);
      } catch (e) {
        fail(`favicon.ico: ${e.message}`);
      }
      const sizes = images.map((i) => i.width);
      if (sizes.join() !== ICO_SIZES.join()) fail(`favicon.ico holds ${sizes.join(", ") || "nothing"} px, not ${ICO_SIZES.join(", ")}`);
      for (const i of images) look(`favicon.ico (${i.width} px)`, i.png, i.width);
    }
    for (const p of ICON_PNGS) {
      const buf = await readFile(join(PUBLIC, p.file)).catch(() => null);
      if (buf) look(p.file, buf, p.size, p.maskable);
    }
  }

  // The manifest names the site, takes its colours from the mark and the Daylight ground, and
  // lists icons that exist at the sizes it gives.
  const manifest = JSON.parse(await readFile(join(PUBLIC, ICON_MANIFEST), "utf-8").catch(() => "null"));
  if (!manifest) fail(`${ICON_MANIFEST} is missing or does not parse`);
  else {
    if (manifest.name !== "Coglossa" || manifest.short_name !== "Coglossa")
      fail(`${ICON_MANIFEST}: name and short_name are not "Coglossa"`);
    if (source && manifest.theme_color !== groundColour(source))
      fail(`${ICON_MANIFEST}: theme_color is not the mark's ${groundColour(source)}`);
    const daylight = (await readFile(join(PUBLIC, "styles.css"), "utf-8")).match(/--bg-ground:\s*(#[0-9a-f]{6})/i)?.[1];
    if (manifest.background_color !== daylight)
      fail(`${ICON_MANIFEST}: background_color is not the Daylight ground ${daylight}`);
    const icons = manifest.icons ?? [];
    if (!icons.some((i) => i.purpose === "maskable")) fail(`${ICON_MANIFEST}: no maskable icon`);
    for (const i of icons) {
      const file = served(i.src ?? "");
      if (!file) {
        fail(`${ICON_MANIFEST}: icon ${i.src} is missing`);
        continue;
      }
      let img;
      try {
        img = decodePng(await readFile(join(PUBLIC, file)));
      } catch (e) {
        fail(`${ICON_MANIFEST}: icon ${i.src}: ${e.message}`);
        continue;
      }
      if (i.sizes !== `${img.width}x${img.height}`)
        fail(`${ICON_MANIFEST}: icon ${i.src} says ${i.sizes} but is ${img.width}x${img.height}`);
      if (i.type !== "image/png") fail(`${ICON_MANIFEST}: icon ${i.src} has type ${i.type}, not image/png`);
    }
  }

  // Every page links the same icons, and nothing else as an icon.
  for (const f of [...fileSet].filter((f) => f.endsWith(".html"))) {
    const head = (await html(f)).split(/<\/head>/i)[0];
    const links = tags(head, "link")
      .filter((l) => /(^|\s)(icon|apple-touch-icon|manifest)(\s|$)/i.test(l.rel ?? ""))
      .map((l) => JSON.stringify(l));
    if (links.join() !== ICON_LINKS.map((l) => JSON.stringify(l)).join())
      fail(`${f}: its icon links are not the site's own (tools/icons.mjs ICON_LINKS)`);
  }

  // The header lockup shows the mark in place of the accent square, hidden from screen readers so
  // the link's name stays "COGLOSSA by Bonham Technologies".
  for (const f of PAGES) {
    const logo = (await html(f)).match(/<a class="logo"[^>]*>([\s\S]*?)<\/a>/)?.[1] ?? "";
    const img = tags(logo, "img");
    const ok =
      img.length === 1 &&
      img[0].class === "logo-mark" &&
      img[0].src === "/favicon.svg" &&
      img[0].alt === "" &&
      img[0]["aria-hidden"] === "true" &&
      logo.trimStart().startsWith("<img");
    if (!ok) fail(`${f}: the lockup does not start with <img class="logo-mark" src="/favicon.svg" alt="" aria-hidden="true">`);
  }
  if (/\.logo::before/.test(await readFile(join(PUBLIC, "styles.css"), "utf-8")))
    fail("styles.css still draws the accent square (.logo::before): the mark replaces it");
}

// ---------------------------------------------------------------- robots, sitemap, size

const robots = await readFile(join(PUBLIC, "robots.txt"), "utf-8").catch(() => "");
if (!robots.includes(`Sitemap: ${ORIGIN}/sitemap.xml`)) fail("robots.txt does not name the sitemap");
// The private preview shuts crawlers out (deploy/hosted/vercel, CGL-85); the public site must not.
if (/^\s*Disallow:\s*\/\s*$/im.test(robots)) fail("robots.txt disallows the whole site");
const sitemap = await readFile(join(PUBLIC, "sitemap.xml"), "utf-8").catch(() => "");
if (!sitemap.includes(`<loc>${ORIGIN}/</loc>`)) fail("sitemap.xml does not list the canonical URL");
// Every docs page is in the sitemap, by its canonical URL with the trailing slash (CGL-190).
const locs = [...sitemap.matchAll(/<loc>([^<]*)<\/loc>/g)].map((m) => m[1]);
for (const file of DOC_PAGES) {
  const loc = `${ORIGIN}/${file.replace(/index\.html$/, "")}`;
  if (!locs.includes(loc)) fail(`sitemap.xml does not list ${loc}`);
}
for (const loc of locs)
  if (loc.startsWith(`${ORIGIN}/docs`) && !DOC_PAGES.includes(`${loc.slice(ORIGIN.length + 1)}index.html`))
    fail(`sitemap.xml lists ${loc}, which is not a docs page's canonical URL`);
// No hand-typed dates (CGL-186, CGL-228): a docs page's <lastmod> comes from docs.lock.json, which
// tools/build-docs.mjs writes and moves only when the page's source or description changes. The
// home page is written by hand and has no source to hash, so it has no <lastmod>.
{
  const gen = await import("./tools/build-docs.mjs").catch(() => null);
  const lockText = await readFile(join(SITE, "docs.lock.json"), "utf-8").catch(() => null);
  let lock = null;
  try {
    lock = lockText === null ? null : JSON.parse(lockText);
  } catch (e) {
    fail(`docs.lock.json does not parse: ${e.message}`);
  }
  if (!gen?.sitemap || !gen?.contentHash) fail("tools/build-docs.mjs does not export sitemap() and contentHash()");
  else if (lock === null) fail("site/docs.lock.json is missing: run node tools/build-docs.mjs");
  else {
    const today = new Date().toISOString().slice(0, 10);
    const docFile = (d) => `docs/${d.slug ? `${d.slug}/` : ""}index.html`;
    for (const d of gen.DOCS) {
      const file = docFile(d);
      const entry = lock.pages?.[file];
      if (!entry) {
        fail(`docs.lock.json has no entry for ${file}: run node tools/build-docs.mjs`);
        continue;
      }
      const markdown = await readFile(join(gen.SOURCE, d.source), "utf-8").catch(() => "");
      if (entry.sha256 !== gen.contentHash(d, markdown))
        fail(`docs/user/${d.source} or its description changed since ${file}'s lastmod was set: run node tools/build-docs.mjs`);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(entry.lastmod ?? "") || Number.isNaN(Date.parse(entry.lastmod)))
        fail(`docs.lock.json: ${file} has lastmod ${entry.lastmod}, not a YYYY-MM-DD date`);
      else if (entry.lastmod > today) fail(`docs.lock.json: ${file} has lastmod ${entry.lastmod}, which is in the future`);
    }
    for (const file of Object.keys(lock.pages ?? {}))
      if (!gen.DOCS.some((d) => docFile(d) === file)) fail(`docs.lock.json has an entry for ${file}, which is not a docs page`);
    if (sitemap !== gen.sitemap(lock)) fail("sitemap.xml does not match tools/build-docs.mjs and docs.lock.json: run node tools/build-docs.mjs");
    // Generator self-tests.
    const fake = { pages: Object.fromEntries(gen.DOCS.map((d, i) => [docFile(d), { sha256: "x", lastmod: `2026-01-0${i + 1}` }])) };
    const made = gen.sitemap(fake);
    const dates = [...made.matchAll(/<lastmod>([^<]*)<\/lastmod>/g)].map((m) => m[1]);
    if (dates.join() !== Object.values(fake.pages).map((e) => e.lastmod).join())
      fail("tools/build-docs.mjs: sitemap() does not give each docs page its own lastmod, in menu order");
    if (!made.includes(`<loc>${ORIGIN}/</loc>\n  </url>`)) fail("tools/build-docs.mjs: sitemap() gives the home page a lastmod");
    const a = { slug: "a", source: "a.md", description: "d" };
    if (gen.contentHash(a, "x") === gen.contentHash(a, "y") || gen.contentHash(a, "x") === gen.contentHash({ ...a, description: "e" }, "x"))
      fail("tools/build-docs.mjs: contentHash() ignores the source or the description");
    if (gen.contentHash(a, "x") !== gen.contentHash({ ...a, menu: "other" }, "x"))
      fail("tools/build-docs.mjs: contentHash() changes with something other than the source and description");
  }
}
// lastmod belongs on docs pages only.
for (const m of sitemap.matchAll(/<url>\s*<loc>([^<]*)<\/loc>\s*<lastmod>/g))
  if (!m[1].startsWith(`${ORIGIN}/docs/`)) fail(`sitemap.xml gives ${m[1]} a <lastmod>: only docs pages have one`);
// Every listed URL is a page of the site that search engines may index.
for (const [, loc] of sitemap.matchAll(/<loc>([^<]*)<\/loc>/g)) {
  if (!loc.startsWith(`${ORIGIN}/`)) {
    fail(`sitemap.xml lists ${loc}, not a page on ${ORIGIN}`);
    continue;
  }
  const file = served(new URL(loc).pathname);
  if (!file?.endsWith(".html")) fail(`sitemap.xml lists ${loc}, which is not a page of the site`);
  else if (/<meta name="robots" content="[^"]*noindex/i.test(await html(file)))
    fail(`sitemap.xml lists ${loc}, which is marked noindex`);
}

let total = 0;
for (const f of files) total += (await stat(f)).size;
if (total > BUDGET_BYTES) fail(`public/ is ${(total / 1048576).toFixed(2)} MB, over the 3 MB budget`);

// ---------------------------------------------------------------- vercel.json

/** The headers Vercel sends for a path: every matching rule, later rules winning. */
function headersFor(pathname) {
  const out = {};
  for (const rule of config.headers ?? []) {
    if (new RegExp(`^${rule.source}$`).test(pathname)) {
      for (const h of rule.headers) out[h.key.toLowerCase()] = h.value;
    }
  }
  return out;
}

function directives(csp) {
  return Object.fromEntries(
    csp
      .split(";")
      .map((d) => d.trim().split(/\s+/))
      .filter((d) => d[0])
      .map(([k, ...v]) => [k.toLowerCase(), v]),
  );
}

if (config.cleanUrls !== true) fail("vercel.json: cleanUrls is not on");
// Unset, Vercel serves a page with and without the trailing slash and redirects neither: the docs'
// canonical URLs end with a slash and are served as they are, and /sample/export keeps its URL.
// false would redirect /docs/install/ to /docs/install, away from its canonical URL (CGL-190).
if ("trailingSlash" in config) fail("vercel.json: trailingSlash must stay unset (site/README.md, URLs)");
if (config.outputDirectory !== "public") fail("vercel.json: outputDirectory is not public");
if (!/git diff --quiet HEAD\^ HEAD -- \./.test(config.ignoreCommand ?? ""))
  fail("vercel.json: ignoreCommand does not skip deploys without a change under site/");

const exportHtml = await html("sample/export.html");
if ((exportHtml.match(/<link rel="canonical"[^>]*>/g) ?? []).join() !== '<link rel="canonical" href="https://coglossa.tech/sample/export">')
  fail("sample/export.html: needs exactly one canonical tag for https://coglossa.tech/sample/export");
// The sample export is a demo of the app's output, not a page to rank (CGL-186).
if ((exportHtml.split(/<\/head>/i)[0].match(/<meta name="robots"[^>]*>/g) ?? []).join() !== '<meta name="robots" content="noindex">')
  fail('sample/export.html: needs exactly one <meta name="robots" content="noindex"> in its head');
const styleHashes = [...exportHtml.matchAll(/<style>([\s\S]*?)<\/style>/g)].map(
  (m) => `'sha256-${createHash("sha256").update(m[1], "utf-8").digest("base64")}'`,
);
// Header rules match the exact path, so both forms of a page are checked.
for (const path of ["/", "/404", "/styles.css", "/sample/export", "/sample/export/", "/sample/report.json",
  "/docs/", "/docs/install/", "/docs/install"]) {
  const h = headersFor(path);
  const csp = h["content-security-policy"];
  if (!csp) {
    fail(`vercel.json: no Content-Security-Policy for ${path}`);
    continue;
  }
  const d = directives(csp);
  const scripts = d["script-src"] ?? d["default-src"] ?? [];
  for (const bad of ["'unsafe-inline'", "'unsafe-eval'", "*", "data:", "http:", "https:"]) {
    if (scripts.includes(bad)) fail(`vercel.json: scripts allow ${bad} on ${path}`);
  }
  if (!["'none'", "'self'"].includes(d["default-src"]?.join(" ")))
    fail(`vercel.json: default-src is not 'none' or 'self' on ${path}`);
  if (d["frame-ancestors"]?.join(" ") !== "'none'") fail(`vercel.json: frame-ancestors is not 'none' on ${path}`);
  if ((d["style-src"] ?? []).includes("'unsafe-inline'")) fail(`vercel.json: style-src allows 'unsafe-inline' on ${path}`);
  if (path.startsWith("/sample/export")) {
    for (const hash of styleHashes)
      if (!(d["style-src"] ?? []).includes(hash))
        fail(`vercel.json: the export's <style> needs ${hash} in style-src (the export changed?)`);
  }
  if (!/max-age=\d{8,}/.test(h["strict-transport-security"] ?? "")) fail(`vercel.json: no HSTS of a year or more on ${path}`);
  if (h["x-content-type-options"] !== "nosniff") fail(`vercel.json: no nosniff on ${path}`);
  if (!h["referrer-policy"]) fail(`vercel.json: no Referrer-Policy on ${path}`);
  if (!h["permissions-policy"]) fail(`vercel.json: no Permissions-Policy on ${path}`);
  if (h["cross-origin-opener-policy"] !== "same-origin") fail(`vercel.json: no COOP same-origin on ${path}`);
  if (path !== "/sample/report.json" && h["x-robots-tag"])
    fail(`vercel.json: X-Robots-Tag on ${path}: a page of the site must stay indexable`);
}

// The two CSPs are pinned (CGL-229): a change to either is a deliberate edit here too. Both let the
// page load the icons and the manifest from the site itself (img-src and manifest-src 'self'), which
// a headless browser may never request, so the browser checks below would not catch their absence.
const SITE_CSP =
  "default-src 'none'; style-src 'self'; font-src 'self'; img-src 'self'; media-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; upgrade-insecure-requests";
const EXPORT_CSP = `default-src 'none'; style-src ${styleHashes.join(" ")}; img-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`;
for (const [path, want] of [["/", SITE_CSP], ["/docs/install/", SITE_CSP], ["/404", SITE_CSP], ["/sample/export", EXPORT_CSP]]) {
  if (headersFor(path)["content-security-policy"] !== want)
    fail(`vercel.json: the CSP for ${path} is not the one check.mjs pins:\n    ${want}`);
}

// X-Robots-Tag (CGL-186): the font licences (stock text found on thousands of sites), the sample's
// data and the captions are linked from the page but are not pages to rank. Exactly those files
// get noindex; every other file the site serves gets none.
const NOINDEX = /^(fonts\/[^/]+\.txt|sample\/[^/]+\.json|.+\.vtt)$/;
for (const f of fileSet) {
  const path = `/${f}`.replace(/\.html$/, "").replace(/\/index$/, "/");
  const h = headersFor(path);
  if (NOINDEX.test(f)) {
    if (h["x-robots-tag"] !== "noindex") fail(`vercel.json: ${path} needs X-Robots-Tag: noindex`);
  } else if (h["x-robots-tag"]) fail(`vercel.json: X-Robots-Tag on ${path}, which is not a licence, data or caption file`);
  if (f.startsWith("fonts/") && !/immutable/.test(h["cache-control"] ?? ""))
    fail(`vercel.json: ${path} lost its immutable Cache-Control`);
}

// ---------------------------------------------------------------- in a browser

const TYPES = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json",
  ".txt": "text/plain; charset=utf-8",
  ".xml": "application/xml",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".ico": "image/x-icon",
  ".webp": "image/webp",
  ".webm": "video/webm",
  ".webmanifest": "application/manifest+json",
  ".vtt": "text/vtt; charset=utf-8",
  ".woff2": "font/woff2",
};

const server = createServer((req, res) => {
  const { pathname } = new URL(req.url, "http://localhost");
  if (pathname.endsWith(".html") && pathname !== "/404.html") {
    // cleanUrls: Vercel redirects /a.html to /a.
    res.writeHead(308, { location: pathname.replace(/(index)?\.html$/, "") });
    return res.end();
  }
  const file = served(pathname);
  const headers = headersFor(pathname);
  if (!file) {
    res.writeHead(404, { ...headers, "content-type": TYPES[".html"] });
    return createReadStream(join(PUBLIC, "404.html")).pipe(res);
  }
  res.writeHead(200, { ...headers, "content-type": TYPES[extname(file)] ?? "application/octet-stream" });
  createReadStream(join(PUBLIC, file)).pipe(res);
});
await new Promise((ok) => server.listen(0, "127.0.0.1", ok));
const base = `http://127.0.0.1:${server.address().port}`;

const require = createRequire(import.meta.url);
const { chromium } = await import("playwright-core");
const axeSource = await readFile(require.resolve("axe-core/axe.min.js"), "utf-8");
const axeVersion = JSON.parse(await readFile(require.resolve("axe-core/package.json"), "utf-8")).version;
const executablePath =
  process.env.CHROMIUM ?? (existsSync("/opt/pw-browsers/chromium") ? "/opt/pw-browsers/chromium" : undefined);
const browser = await chromium.launch({ executablePath });
const browserVersion = browser.version();
const results = [];
try {
  // Both forms of a page answer, as on Vercel with trailingSlash unset.
  for (const path of ["/docs/install", "/docs/install/", "/sample/export", "/sample/export/"]) {
    const r = await fetch(base + path, { redirect: "manual" });
    if (r.status !== 200) fail(`${path} answers ${r.status}, not 200`);
  }
  const docPaths = DOC_PAGES.map((f) => `/${f.replace(/index\.html$/, "")}`);
  for (const path of ["/", "/404", "/no-such-page", "/sample/export", ...docPaths]) {
    for (const width of [1280, 360]) {
      for (const scheme of ["light", "dark"]) {
        const context = await browser.newContext({ viewport: { width, height: 900 }, colorScheme: scheme });
        const page = await context.newPage();
        const problems = [];
        page.on("console", (m) => {
          const expected = path === "/no-such-page" && m.text().includes("404");
          if (m.type() === "error" && !expected) problems.push(`console: ${m.text()}`);
        });
        page.on("response", (r) => {
          if (r.status() >= 400 && !(path === "/no-such-page" && r.url().endsWith(path)))
            problems.push(`${r.status()} ${r.url()}`);
        });
        page.on("requestfailed", (r) => problems.push(`failed ${r.url()}`));
        await page.goto(base + path, { waitUntil: "load" });
        // Load every lazy image, so a broken one shows up.
        await page.evaluate(() => document.querySelectorAll("img").forEach((i) => (i.loading = "eager")));
        await page.waitForLoadState("networkidle");
        await page.evaluate(() => document.fonts.ready);
        const broken = await page.evaluate(() =>
          [...document.images].filter((i) => !i.complete || i.naturalWidth === 0).map((i) => i.src),
        );
        problems.push(...broken.map((src) => `image did not load: ${src}`));
        const overflow = await page.evaluate(
          () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
        );
        if (overflow > 0) problems.push(`scrolls sideways by ${overflow} px`);
        let violations = [];
        const axeRan = path !== "/sample/export"; // the app's own export, not the site's page
        if (axeRan) {
          // page.evaluate is not subject to the page's CSP, so axe runs under the real headers.
          await page.evaluate(axeSource);
          const axe = await page.evaluate(() => window.axe.run(document, { resultTypes: ["violations"] }));
          violations = axe.violations.map(
            (v) => `${v.id} (${v.impact}): ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`,
          );
        }
        problems.push(...violations.map((v) => `axe ${v}`));
        results.push({ path, width, scheme, overflow, violations: axeRan ? violations.length : null });
        for (const p of problems) fail(`${path} at ${width} px, ${scheme}: ${p}`);
        await context.close();
      }
    }
  }
} finally {
  await browser.close();
  server.close();
}

// ---------------------------------------------------------------- report

console.log(`coglossa.tech check (${LAUNCH ? "launch" : "pre-launch"})`);
console.log(`  public/: ${files.length} files, ${(total / 1048576).toFixed(2)} MB (budget 3 MB)`);
console.log(`  axe-core ${axeVersion} in Chromium ${browserVersion}:`);
for (const r of results) {
  console.log(
    `    ${r.path.padEnd(28)} ${String(r.width).padStart(4)} px ${r.scheme.padEnd(5)}  ` +
      `${r.violations === null ? "axe not run (app export)" : `axe violations ${r.violations}`}  ` +
      `sideways scroll ${Math.max(0, r.overflow)} px`,
  );
}
for (const n of notes) console.log(`  note: ${n}`);
if (failures.length) {
  console.log(`\n${failures.length} problem(s):`);
  for (const f of failures) console.log(`  ✗ ${f}`);
  process.exit(1);
}
console.log("\nAll checks passed.");
