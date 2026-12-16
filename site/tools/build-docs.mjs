// Builds coglossa.tech/docs/ from the user docs in docs/user/ (CGL-190). The same Markdown files
// ship in every release bundle (deploy/bundle.sh), so air-gapped readers have the pages too.
//
//   node tools/build-docs.mjs      write public/docs/, public/sitemap.xml and docs.lock.json
//                                  (commit the result; check.mjs compares)
//
// The sitemap's <lastmod> dates (CGL-228) are not typed: docs.lock.json holds, for each docs page,
// a hash of its Markdown source and description and the date that hash was first seen. The tool
// keeps a page's date while its hash is unchanged and sets today's (UTC) when it changes.
// Git history is not used, because CI checks out a shallow clone.
//
// It renders a small, strict subset of Markdown and stops with an error on anything else, so a
// page can never come out half-rendered:
// - headings #, ## and ### (one # first, no level skipped), with GitHub's ids;
// - paragraphs; lists (-, * or 1.) one level deep, whose items may hold paragraphs and code;
// - fenced code (```), tables (a header row, a --- row, then rows);
// - inline `code`, **bold** and [links](…).
// Every character of text is escaped: there is no raw HTML, so no source can add a script,
// a style or a handler. Links go to https: or mailto:, to another page (install.md#part), or to
// the operator guide (../operator-guide.md#part), which works in the repository and the bundle
// but is not published, so on the site it is plain text. Any other link stops the build: it
// would point at something the site doesn't publish.
import { createHash } from "node:crypto";
import { readFile, readdir, rm, mkdir, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { iconLinks } from "./icons.mjs";

const SITE = fileURLToPath(new URL("..", import.meta.url));
const PUBLIC = join(SITE, "public");
export const SOURCE = join(SITE, "..", "docs", "user");
export const LOCK = join(SITE, "docs.lock.json");
const ORIGIN = "https://coglossa.tech";

/** The pages, in the order the docs menu lists them. The description is the page's search
 * snippet: 140-160 characters (check.mjs). */
export const DOCS = [
  {
    slug: "",
    source: "README.md",
    menu: "Overview",
    description:
      "How to install and run Coglossa, the offline AI document translator: install, air-gapped install, your model servers, a first document, formats and FAQ.",
  },
  {
    slug: "install",
    source: "install.md",
    menu: "Install",
    description:
      "Install Coglossa on a Linux host with Docker: what the host needs, unpacking and checking the bundle, the settings file, starting it and the health check.",
  },
  {
    slug: "offline-install",
    source: "offline-install.md",
    menu: "Offline install",
    description:
      "Install Coglossa on an air-gapped network: download and check a release, build the offline bundle on a connected computer, carry it in and install it.",
  },
  {
    slug: "model-servers",
    source: "model-servers.md",
    menu: "Your model servers",
    description:
      "Connect Coglossa to your own OpenAI-compatible model servers, such as vLLM, Ollama or llama.cpp: servers, models, the job each model does, and API keys.",
  },
  {
    slug: "quickstart",
    source: "quickstart.md",
    menu: "Your first document",
    description:
      "Translate your first document with Coglossa: start a translation in the web app, check the passages it flags, fix names and terms, and download the result.",
  },
  {
    slug: "formats-and-languages",
    source: "formats-and-languages.md",
    menu: "Formats and languages",
    description:
      "The files Coglossa translates, from Word, PDF and Excel to subtitles, XLIFF and app strings, what each download keeps, and how far scores go for each language.",
  },
  {
    slug: "faq",
    source: "faq.md",
    menu: "Questions",
    description:
      "Answers about Coglossa: does it need the internet, which models and hardware it needs, where your documents go, how far to trust the scores, and how to get it.",
  },
];

const escapeHtml = (s) =>
  s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

/** The id GitHub gives a heading: lower case, punctuation dropped, each space a hyphen. */
export function slugify(text) {
  return plain(text)
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\s_-]/gu, "")
    .replace(/ /g, "-");
}

/** A heading's text without its Markdown. */
function plain(text) {
  return text
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/`/g, "")
    .replace(/\*\*/g, "");
}

function linkTarget(url, where) {
  if (/^https:\/\/[^\s]+$/.test(url) || /^mailto:[^\s]+$/.test(url)) return url;
  if (/^#[\p{L}\p{N}_-]+$/u.test(url)) return url;
  const page = url.match(/^([a-z-]+\.md)(#[\p{L}\p{N}_-]+)?$/u);
  if (page) {
    const doc = DOCS.find((d) => d.source === page[1]);
    if (!doc) throw new Error(`${where}: links ${url}, which is not one of the published pages`);
    return `/docs/${doc.slug ? `${doc.slug}/` : ""}${page[2] ?? ""}`;
  }
  if (/^\.\.\/operator-guide\.md(#[\p{L}\p{N}_-]+)?$/u.test(url)) return null; // text on the site
  throw new Error(`${where}: links ${url}; only https:, mailto:, another page or the operator guide`);
}

/** Inline Markdown: `code`, **bold** and [links](…); everything else is escaped text. */
function inline(text, where) {
  let out = "";
  let i = 0;
  while (i < text.length) {
    const rest = text.slice(i);
    if (rest[0] === "`") {
      const end = text.indexOf("`", i + 1);
      if (end < 0) throw new Error(`${where}: a \` is not closed`);
      out += `<code>${escapeHtml(text.slice(i + 1, end))}</code>`;
      i = end + 1;
    } else if (rest.startsWith("**")) {
      const end = text.indexOf("**", i + 2);
      if (end < 0) throw new Error(`${where}: a ** is not closed`);
      out += `<strong>${inline(text.slice(i + 2, end), where)}</strong>`;
      i = end + 2;
    } else if (rest[0] === "[" && /^\[([^\]]+)\]\(([^)\s]*)\)/.test(rest)) {
      const [whole, label, url] = rest.match(/^\[([^\]]+)\]\(([^)\s]*)\)/);
      const target = linkTarget(url, where);
      out += target === null ? inline(label, where) : `<a href="${escapeHtml(target)}">${inline(label, where)}</a>`;
      i += whole.length;
    } else {
      out += escapeHtml(rest[0]);
      i += 1;
    }
  }
  return out;
}

const FENCE = /^( *)```([a-z]*)\s*$/;
const HEADING = /^(#{1,6}) (.+)$/;
const ITEM = /^([-*]|\d+\.) (.*)$/;
const TABLE_RULE = /^\|(\s*:?-{3,}:?\s*\|)+\s*$/;

function cells(line) {
  return line
    .trim()
    .replace(/^\||\|$/g, "")
    .split(/(?<!\\)\|/)
    .map((c) => c.trim().replace(/\\\|/g, "|"));
}

/**
 * Render a list of lines as blocks. `state` carries the page's headings (for ids and labels);
 * `nested` is true inside a list item, where headings and lists are refused.
 */
function blocks(lines, state, nested) {
  const out = [];
  let i = 0;
  const where = () => `${state.source}:${state.offset + i + 1}`;
  while (i < lines.length) {
    const line = lines[i];
    if (line.trim() === "") {
      i += 1;
      continue;
    }
    const fence = line.match(FENCE);
    const heading = line.match(HEADING);
    if (fence) {
      const indent = fence[1].length;
      const body = [];
      i += 1;
      while (i < lines.length && !/^ *```\s*$/.test(lines[i])) {
        body.push(lines[i].slice(Math.min(indent, lines[i].search(/\S|$/))));
        i += 1;
      }
      if (i >= lines.length) throw new Error(`${where()}: a code block is not closed`);
      i += 1;
      const label = state.label("example");
      out.push(
        `<pre tabindex="0" role="region" aria-label="${escapeHtml(label)}"><code>${escapeHtml(body.join("\n"))}</code></pre>`,
      );
    } else if (heading) {
      if (nested) throw new Error(`${where()}: a heading inside a list item`);
      const level = heading[1].length;
      if (level > 3) throw new Error(`${where()}: headings go to ### at most`);
      if (level === 1 && state.headings.length) throw new Error(`${where()}: a second # heading`);
      if (level > 1 && !state.headings.length) throw new Error(`${where()}: the page must start with a # heading`);
      if (level > state.level + 1) throw new Error(`${where()}: a ${heading[1]} heading skips a level`);
      state.level = level;
      const text = heading[2].trim();
      let id = slugify(text);
      const seen = state.ids.get(id) ?? 0;
      state.ids.set(id, seen + 1);
      if (seen) id = `${id}-${seen}`;
      state.headings.push({ level, text: plain(text), id });
      state.counts = new Map();
      out.push(level === 1 ? `<h1>${inline(text, where())}</h1>` : `<h${level} id="${id}">${inline(text, where())}</h${level}>`);
      i += 1;
    } else if (line.startsWith("|")) {
      if (!TABLE_RULE.test(lines[i + 1] ?? "")) throw new Error(`${where()}: a table needs a | --- | row under its header`);
      const head = cells(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].startsWith("|")) {
        const row = cells(lines[i]);
        if (row.length !== head.length) throw new Error(`${where()}: a table row has ${row.length} cells, not ${head.length}`);
        rows.push(row);
        i += 1;
      }
      const label = state.label("table");
      out.push(
        `<div class="table-wrap" tabindex="0" role="region" aria-label="${escapeHtml(label)}"><table>`,
        `<thead><tr>${head.map((c) => `<th scope="col">${inline(c, where())}</th>`).join("")}</tr></thead>`,
        "<tbody>",
        ...rows.map((r) => `<tr>${r.map((c) => `<td>${inline(c, where())}</td>`).join("")}</tr>`),
        "</tbody>",
        "</table></div>",
      );
    } else if (ITEM.test(line)) {
      if (nested) throw new Error(`${where()}: a list inside a list item; lists go one level deep`);
      const ordered = /^\d/.test(line);
      const items = [];
      while (i < lines.length) {
        const m = lines[i].match(ITEM);
        if (!m || /^\d/.test(m[1]) !== ordered) break;
        const indent = m[1].length + 1;
        const start = i;
        const body = [m[2]];
        i += 1;
        // The item goes on while lines are indented to its text, blank lines included.
        while (i < lines.length) {
          const next = lines[i];
          if (next.trim() === "") {
            const after = lines.slice(i).find((l) => l.trim() !== "");
            if (after === undefined || !after.startsWith(" ".repeat(indent))) break;
            body.push("");
          } else if (next.startsWith(" ".repeat(indent))) body.push(next.slice(indent));
          else if (/^\s/.test(next)) throw new Error(`${state.source}:${state.offset + i + 1}: indented ${next.search(/\S/)} spaces, not ${indent}`);
          else if (!ITEM.test(next) && !FENCE.test(next) && !HEADING.test(next) && !next.startsWith("|")) body.push(next);
          else break;
          i += 1;
        }
        const inner = blocks(body, { ...state, offset: state.offset + start, label: state.label }, true);
        const tight = inner.length === 1 && inner[0].startsWith("<p>");
        items.push(`<li>${tight ? inner[0].slice(3, -4) : inner.join("\n")}</li>`);
        while (i < lines.length && lines[i].trim() === "" && ITEM.test(lines.slice(i).find((l) => l.trim()) ?? "")) i += 1;
      }
      const tag = ordered ? "ol" : "ul";
      out.push(`<${tag}>`, ...items, `</${tag}>`);
    } else if (/^>/.test(line)) {
      throw new Error(`${where()}: blockquotes are not supported`);
    } else if (/^( {4}|\t)/.test(line) && !nested) {
      throw new Error(`${where()}: an indented code block; use a fence`);
    } else if (/^(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
      throw new Error(`${where()}: horizontal rules are not supported`);
    } else if (/^\s*</.test(line) && /^\s*<\/?[a-z]/i.test(line)) {
      throw new Error(`${where()}: raw HTML is not supported`);
    } else {
      const para = [];
      while (
        i < lines.length &&
        lines[i].trim() !== "" &&
        !FENCE.test(lines[i]) &&
        !HEADING.test(lines[i]) &&
        !ITEM.test(lines[i]) &&
        !lines[i].startsWith("|")
      ) {
        para.push(lines[i].trim());
        i += 1;
      }
      out.push(`<p>${inline(para.join(" "), where())}</p>`);
    }
  }
  return out;
}

/** Render one Markdown file: its title (the # heading) and its HTML body. */
export function render(markdown, source) {
  const state = {
    source,
    offset: 0,
    level: 0,
    headings: [],
    ids: new Map(),
    counts: new Map(),
    label(kind) {
      // A label of its own for each scrollable region: the heading it is under, and its number.
      const h = state.headings.at(-1)?.text ?? "Page";
      const n = (state.counts.get(kind) ?? 0) + 1;
      state.counts.set(kind, n);
      return `${h}, ${kind} ${n}`;
    },
  };
  // The label closure reads state.headings and state.counts, which nested calls share.
  const body = blocks(markdown.replace(/\r\n/g, "\n").split("\n"), state, false).join("\n");
  if (!state.headings.length || state.headings[0].level !== 1) throw new Error(`${source}: no # heading`);
  return { title: state.headings[0].text, body };
}

function page(doc, { title, body }) {
  const url = `${ORIGIN}/docs/${doc.slug ? `${doc.slug}/` : ""}`;
  const fullTitle = doc.slug ? `${title} · Coglossa docs` : title;
  const menu = DOCS.map((d) => {
    const href = `/docs/${d.slug ? `${d.slug}/` : ""}`;
    const current = d === doc ? ' aria-current="page"' : "";
    return `            <li><a href="${href}"${current}>${escapeHtml(d.menu)}</a></li>`;
  }).join("\n");
  return `<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>${escapeHtml(fullTitle)}</title>
    <meta name="description" content="${escapeHtml(doc.description)}" />
    <link rel="canonical" href="${url}" />
    <meta name="theme-color" content="#f3f0e8" media="(prefers-color-scheme: light)" />
    <meta name="theme-color" content="#0f1113" media="(prefers-color-scheme: dark)" />
    <meta name="color-scheme" content="light dark" />
    <meta property="og:type" content="article" />
    <meta property="og:site_name" content="Coglossa" />
    <meta property="og:url" content="${url}" />
    <meta property="og:title" content="${escapeHtml(fullTitle)}" />
    <meta property="og:description" content="${escapeHtml(doc.description)}" />
    <meta property="og:image" content="${ORIGIN}/og-image.png" />
    <meta property="og:image:width" content="1200" />
    <meta property="og:image:height" content="630" />
    <meta name="twitter:card" content="summary_large_image" />
${iconLinks("    ")}
    <link
      rel="preload"
      href="/fonts/archivo-latin-wght-normal.woff2"
      as="font"
      type="font/woff2"
      crossorigin
    />
    <link rel="stylesheet" href="/styles.css" />
  </head>
  <body>
    <a class="skip-link" href="#main">Skip to content</a>

    <header class="site-header">
      <div class="wrap">
        <a class="logo" href="/"><img class="logo-mark" src="/favicon.svg" alt="" aria-hidden="true" width="16" height="16" /><b>COGLOSSA</b> <span>by Bonham Technologies</span></a>
        <nav aria-label="Sections">
          <ul>
            <li><a href="/#how">How it works</a></li>
            <li><a href="/#demo">Demo</a></li>
            <li><a href="/#run">Run it</a></li>
            <li><a href="/docs/">Docs</a></li>
          </ul>
        </nav>
      </div>
    </header>

    <main id="main">
      <div class="wrap docs">
        <nav class="docs-menu" aria-label="Docs">
          <p class="label">Docs</p>
          <ul>
${menu}
          </ul>
        </nav>
        <article class="prose">
${body}
<p class="docs-note">
These pages also come in every offline bundle, in its <code>docs/</code> folder, beside the full
operator guide, <code>operator-guide.md</code>.
</p>
        </article>
      </div>
    </main>

    <footer class="site-footer">
      <div class="wrap">
        <p>
          <a href="/docs/">Documentation</a> · Coglossa is made by
          <a href="https://bonham.tech/">Bonham Technologies</a>. © 2026 Bonham Technologies, LLC.
        </p>
        <p>
          More from Bonham Technologies:
          <a href="https://unvarnish.tech/">unvarnish.tech</a> ·
          <a href="https://corelata.tech/">corelata.tech</a> ·
          <a href="https://escapesuite.tech/">escapesuite.tech</a>
        </p>
        <p>
          Set in Archivo and IBM Plex Mono, under the SIL Open Font Licence
          (<a href="/fonts/OFL-archivo.txt">1</a>, <a href="/fonts/OFL-ibm-plex-mono.txt">2</a>).
        </p>
      </div>
    </footer>
  </body>
</html>
`;
}

/** Every docs page, as a map from its path under public/ to its HTML. */
export async function build() {
  const out = new Map();
  for (const doc of DOCS) {
    const markdown = await readFile(join(SOURCE, doc.source), "utf-8");
    const file = docFile(doc);
    out.set(file, page(doc, render(markdown, `docs/user/${doc.source}`)));
  }
  return out;
}

/** The file under public/ a docs entry is built to. */
export const docFile = (doc) => `docs/${doc.slug ? `${doc.slug}/` : ""}index.html`;

/** What a docs page's date follows: its Markdown source and its description, nothing else, so a
 * change to the shared template or the renderer moves no date. */
export function contentHash(doc, markdown) {
  return createHash("sha256").update(markdown).update("\0").update(doc.description).digest("hex");
}

/** public/sitemap.xml: the home page with no date (it is written by hand), then each docs page in
 * menu order with the date docs.lock.json holds for it. */
export function sitemap(lock) {
  const url = (loc, lastmod) =>
    `  <url>\n    <loc>${loc}</loc>\n${lastmod ? `    <lastmod>${lastmod}</lastmod>\n` : ""}  </url>\n`;
  return (
    `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n` +
    url(`${ORIGIN}/`) +
    DOCS.map((d) => url(`${ORIGIN}/docs/${d.slug ? `${d.slug}/` : ""}`, lock.pages?.[docFile(d)]?.lastmod)).join("") +
    `</urlset>\n`
  );
}

/** The lock for the sources as they are now: an unchanged page keeps its date, a new or changed
 * one gets `today`. */
export async function nextLock(previous, today) {
  const pages = {};
  for (const doc of DOCS) {
    const sha256 = contentHash(doc, await readFile(join(SOURCE, doc.source), "utf-8"));
    const old = previous.pages?.[docFile(doc)];
    pages[docFile(doc)] = { sha256, lastmod: old?.sha256 === sha256 ? old.lastmod : today };
  }
  return { pages };
}

async function walk(dir) {
  const found = [];
  for (const e of await readdir(dir, { withFileTypes: true }).catch(() => [])) {
    const p = join(dir, e.name);
    if (e.isDirectory()) found.push(...(await walk(p)));
    else found.push(p);
  }
  return found;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const built = await build();
  const target = join(PUBLIC, "docs");
  for (const f of await walk(target)) {
    const rel = f.slice(PUBLIC.length + 1).split("\\").join("/");
    if (!built.has(rel)) await rm(f);
  }
  for (const [file, text] of built) {
    await mkdir(dirname(join(PUBLIC, file)), { recursive: true });
    await writeFile(join(PUBLIC, file), text);
  }
  const previous = JSON.parse(await readFile(LOCK, "utf-8").catch(() => "{}"));
  const lock = await nextLock(previous, new Date().toISOString().slice(0, 10));
  await writeFile(LOCK, `${JSON.stringify(lock, null, 2)}\n`);
  await writeFile(join(PUBLIC, "sitemap.xml"), sitemap(lock));
  console.log(`Built ${built.size} pages in public/docs/ from docs/user/, and the sitemap.`);
}
