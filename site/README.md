# coglossa.tech

The public site for Coglossa: static pages (plain HTML and CSS, no JavaScript): the home page,
with the writeup, a recorded walkthrough and sample output from a real run, and the docs under
`/docs/`, built from the user docs in `docs/user/`. Its own Vercel project deploys it, with
`site/` as the root directory; nothing else in the repository is served.

| Path | What it is |
|---|---|
| `public/` | Everything that is served (`vercel.json` sets it as the output directory) |
| `public/index.html`, `public/styles.css` | The page and its styles; colours are tokens with a light and a dark theme |
| `public/assets/demo/` | The walkthrough (WebM, with captions) and the screenshots (WebP) |
| `public/sample/` | The run's quality report (`report.json`, sanitised) and its web-page export |
| `public/fonts/` | Archivo and IBM Plex Mono (Latin subsets, SIL Open Font Licence) |
| `public/docs/` | The docs pages, built by `tools/build-docs.mjs` from `docs/user/`; never edit them by hand (below) |
| `vercel.json` | Security headers, the CSP, `noindex` for the licence, data and caption files, clean URLs, and the Ignored Build Step |
| `check.mjs` | The pre-launch check (below) |
| `release-formats.json` | The formats each release reads, written by `tools/release_formats.py` ("The docs" below); not served |
| `tools/` | How the docs, the demo and the fixed images are made (below); not deployed |

## Design

The site is built on the Bonham Technologies design system (the parent brand at bonham.tech):
warm paper and ink tokens with a Daylight (default) and a Night theme, Archivo for text, IBM
Plex Mono for technical content only (step numbers, scores, tags, code), square corners,
hairlines, no shadows or gradients. Safety orange (`--signal-fill`) is the action colour: one
primary button per view, and nothing else is orange.

Coglossa's own identity inside that system (owner, 2026-11-17):

- **Accent: berry** (`--product-accent`, `#8f2d5e` Daylight, `#f09bc0` Night). It colours the
  eyebrows, link underlines and the gloss marks. It never styles a button.
- **Motif: gloss marks.** An underline in the text tied to a note in the margin: the drawing in
  the hero (`.gloss`, an inline SVG coloured from `styles.css`, because the CSP allows no inline
  style), the underline under the headline's key phrase, the short rule before each flag, and
  the highlighted word in the sample.
- **Mark: "Two voices"** (owner, 2026-12-14): two speech bubbles, the second holding a line of
  text, in white on a square berry tile (`#8f2d5e`, the Daylight accent, in both themes: the
  Night accent is too light under a white glyph). The one source is `brand/coglossa-mark.svg`;
  every icon is made from it (below, "The icons").
- **Lockup:** the mark, `COGLOSSA`, "by Bonham Technologies". The mark is an `<img>` of
  `/favicon.svg` with `aria-hidden="true"`, so the link's name stays the text; at night a
  hairline of the Night accent outlines the tile.
- The parent's terrain imagery (mountains, ridgeline, contours) and forest green stay on
  bonham.tech and are not used here.


```bash
cd site
pnpm install --frozen-lockfile   # axe-core and playwright-core, pinned; nothing else
node check.mjs                   # node check.mjs --launch also fails on owner placeholders
```

It checks that every internal link, fragment and asset resolves; that each page has its title,
description and `lang`, and the home page a title under 60 characters that says "offline" or
"air-gapped" and "AI translation" or "document translation", a description of 150-160
characters (CGL-187), its canonical URL, Open Graph tags and a 1200 × 630 OG image; that each
docs page has a description of 140-160 characters, a canonical URL with a trailing slash that is
served as it is, Open Graph tags and a place in the sitemap, that every page with the site's
navigation links `/docs/` from its nav and its footer, that no two pages share a title or a
description, and that the docs match what `tools/build-docs.mjs` builds from `docs/user/` (see
"The docs" below) (CGL-190); that the home page has one JSON-LD block (`<script type="application/ld+json">`, data
the browser never runs, so the CSP needs nothing for it) that parses and describes Bonham
Technologies (`Organization`) and Coglossa (`SoftwareApplication`, publisher, Apache-2.0
licence, version from `engine/pyproject.toml`, download (latest release), GitHub `sameAs` and a price-0
offer) (CGL-85, CGL-188); that there is no other script, inline style or event handler; that
`vercel.json` sends HSTS, nosniff, Referrer-Policy, Permissions-Policy and COOP, a CSP with no
`unsafe-inline` or `unsafe-eval` for scripts, and `X-Robots-Tag: noindex` on the font licences,
the sample's JSON and the captions and on nothing else (CGL-186); that `robots.txt` does not
disallow the site (only the private preview does that); that the sample export is `noindex` and
`sitemap.xml` lists only indexable pages, its docs pages' `lastmod` dates match `docs.lock.json` and the home page has none (CGL-228); that the export's one inline `<style>` matches the hash its CSP
allows; that the sample passage on the page still matches `sample/report.json`; that nothing
links to GitHub yet (CGL-78); and that `public/` stays under 3 MB. Then it serves `public/` the
way Vercel does (clean URLs, both forms of each page, and the headers from `vercel.json`) and, in Chromium at 1280 px and
360 px and in both themes, runs axe-core (0 violations), checks there is no sideways scrolling,
and fails on any failed request or CSP violation.

Chromium: `CHROMIUM=/path/to/chrome`, else `/opt/pw-browsers/chromium` when it exists, else
Playwright's own (`pnpm exec playwright-core install chromium`).

## The docs

`coglossa.tech/docs/` is built from the user docs in `docs/user/`: the same Markdown files
every release bundle ships in its `docs/` folder (`deploy/bundle.sh`, checked by
`deploy/tests/check-bundle.sh`), so readers on a closed network have the same pages. After
changing a file there, rebuild the pages and commit them with it:

```bash
cd site
node tools/build-docs.mjs        # writes public/docs/, public/sitemap.xml and docs.lock.json; check.mjs fails while they differ
```

The generator needs nothing installed. It renders a strict subset of Markdown (headings, paragraphs,
lists one level deep, fenced code, tables, inline code, bold and links) and stops with the file
and line on anything else; all text is escaped, so no source can add a script or a style. Links
go to `https:` or `mailto:`, to another page (`install.md#part`), or to the operator guide
(`../operator-guide.md#part`), which works in the repository and in the bundle but is not
published, so on the site it is plain text. Any other link stops the build, so nothing from the
internal notes (`docs/m*-followups.md`, `docs/superpowers/`, bench notes) can be linked or
published; `check.mjs` also refuses ticket keys and similar internal markers on the pages. Each
page's search description is in the page list at the top of the generator.

`check.mjs` checks that every page with the site's navigation links bonham.tech, unvarnish.tech, corelata.tech and escapesuite.tech from its footer, and no other site (CGL-189). It also holds the pages to their sources: the install pages' commands must appear word
for word in the operator guide, the README or the home page; the settings on the model servers
page must be in `deploy/config/coglossa.example.yaml`; the language tiers must match
`engine/coglossa/scoring/tiers.yaml`; and the web app's labels in bold on the first-document page
must be strings in `web/src`.

**Formats and the linked release** (CGL-250). The docs are built from `main`, and the site offers
the latest release, which can read fewer formats. `release-formats.json` lists the formats `main`
reads and the formats each release reads; `check.mjs` compares the formats each docs page names
with the list of the version the home page links, and fails when that version has no list. For now
a format the release does not read is a note in the check's output (a warning on the run in GitHub
Actions), not a failure. It looks for the extensions and the words in the file and nothing else, so
it cannot see a format described in other words, or a feature that is not a format. After a change
to the formats the engine reads (an engine test fails until you do), and when a release is prepared:

```bash
cd engine
uv run python ../site/tools/release_formats.py                  # updates "main"
uv run python ../site/tools/release_formats.py --release 0.2.0  # also copies it to the version being released
```

A new format needs a line in `"formats"` first: its extensions, and the words the docs use for it.

**Sitemap dates** (CGL-228). Each docs page's `<lastmod>` in `public/sitemap.xml` is made by the
same command, from `docs.lock.json` (outside `public/`, so it is never served): for each page, a
SHA-256 of its Markdown source and description, and the date (UTC) that hash was first seen. The
tool keeps the date while the hash is unchanged and sets today's when it changes, so a rebuild
after editing a page moves that page's date and no other. The shared template and renderer are
not hashed, so changing them moves no date. Git history is not used, because CI checks out a
shallow clone. The home page has no `<lastmod>`: it is written by hand and has no source to hash.
`check.mjs` fails when the sitemap differs from what the tool makes from the lock, when a hash no
longer matches its source or description, when a date is not a real date or is in the future, or
when a non-docs URL has a `<lastmod>`. It cannot tell a hand-edited date in the lock from a
generated one when the hash still matches, so change dates only by running the tool.

**URLs.** Each page is a folder's `index.html` (`public/docs/install/index.html`), and its
canonical URL ends with a slash (`https://coglossa.tech/docs/install/`). `vercel.json` leaves
`trailingSlash` unset: then Vercel redirects neither form, serves a static page at both `/about`
and `/about/`, and matches header sources against the exact path
([vercel.json, trailingSlash](https://vercel.com/docs/project-configuration/vercel-json#trailingslash)).
So `/docs/install/` is served as it is, with no redirect away from its canonical URL, the
existing URLs (`/`, `/sample/export`) are unchanged, and the canonical tag tells search engines
which form counts. `trailingSlash: false` would redirect `/docs/install/` to `/docs/install`, and
`true` would move `/sample/export` to `/sample/export/`. Links to docs pages always use the slash
form, and every page uses absolute paths, so both forms render the same.

## The icons

`tools/make-icons.mjs` makes every icon from the mark, `brand/coglossa-mark.svg` (not served),
with Chromium: `favicon.svg` (the mark), `favicon.ico` (16, 32 and 48 px), `apple-touch-icon.png`
(180 px), `icon-192.png`, `icon-512.png`, `icon-maskable-512.png` (the glyph scaled into the
central 80%, where a launcher's mask can't cut it) and `site.webmanifest`, all in `public/`, and
records the source's hash and each file's in `brand/icons.lock.json`. After changing the mark:

```bash
cd site
node tools/make-icons.mjs        # check.mjs fails while the icons and the mark differ
```

`check.mjs` fails when the mark changed since the icons were made, an icon differs from what the
script wrote, an icon is the wrong size, not opaque or doesn't show the mark (the berry ground and
the white glyph where the drawing puts them), the manifest lists a missing icon or a wrong size,
or any page's icon links differ from `ICON_LINKS` in `tools/icons.mjs` (which `build-docs.mjs` and
`sanitise-report.mjs` use). Both CSPs in `vercel.json` allow `img-src 'self'` and
`manifest-src 'self'`, and `check.mjs` pins them.

## Owner steps before launch

1. **Vercel project.** In the team that already holds the hosted preview, add a project from
   this repository with **Root Directory** `site`, framework preset **Other**, and leave the
   build, install and output settings empty: `vercel.json` sets them (nothing is installed or
   built; `public/` is served).
   - **Production branch:** Settings ▸ Git ▸ Production Branch `main`, and deploy production
     from `main` only.
   - **Git Fork Protection:** Settings ▸ Git ▸ Git Fork Protection on, so a pull request from a
     fork never deploys without approval.
   - **No secrets and no environment variables.** The site needs none; add none.
   - **Ignored Build Step:** leave it as configured. `vercel.json`'s
     `git diff --quiet HEAD^ HEAD -- .` skips a deploy unless the commit changed `site/` (the
     command runs in the root directory, so `.` is `site/`). Exit 0 skips the deploy; any
     other exit (a change, or no `HEAD^` to compare with) builds it. If the first production
     deployment is cancelled because its commit didn't touch `site/`, redeploy it from
     Deployments ▸ ⋯ ▸ Redeploy with **Use project's Ignore Build Step** unchecked.
2. **Domains.** Settings ▸ Domains: add `coglossa.tech` (the canonical URL), `www.coglossa.tech`,
   `coglossa.com` and `www.coglossa.com`, and set the last three to redirect (308) to
   `coglossa.tech`.
3. **DNS at Porkbun.** Enter the records Vercel shows for each domain (usually an `A` record
   for the apex and a `CNAME` for `www`), and delete Porkbun's default parking records. If the
   domain has CAA records, allow the certificate authority Vercel names.
4. **Registrar lock.** At Porkbun, turn on the domain's transfer lock, and auto-renew.
5. **Accounts.** Passkeys or 2FA on GitHub, Vercel and Porkbun, for everyone with access.
6. **GitHub Actions.** The repository is public (CGL-78, 2026-11-18): Settings ▸ Actions ▸
   General ▸ require approval for workflows from outside contributors (all outside collaborators).
7. **Vercel plan.** Hobby is for non-commercial use only. Confirm the team the project lands in
   is on Pro (the hosted preview's README says that team is), or move it to one that is.
8. **Before you share the link,** read "Owner checks" below and run `node check.mjs --launch`.

## Owner checks

- **Licence.** The page says "Coglossa is licensed under the Apache License 2.0" and links the
  repository, whose `LICENSE` is Apache-2.0 (CGL-77). That link is the only GitHub link
  `check.mjs` allows (`REPO_URL`).
- **Contact.** The page gives `support@bonham.tech`, as Corelata's and Unvarnish's sites do (owner,
  2026-11-15: mail and contact for the product domains go through bonham.tech). So does
  `public/.well-known/security.txt`, whose `Expires:` must stay under a year out: move it
  before 2027-11-01.
- **The demo uses the practice models.** They repeat the source with a language tag, and the
  page says so. A recording from real models would read better: run the capture against a
  stack whose config points at real model servers.
- **The hosted preview.** The page says it exists for demonstrations, with accounts by
  invitation, and uses hosted models.
- **Structured data.** The JSON-LD in `index.html` gives Bonham Technologies the logo
  `apple-touch-icon.png`, which is Coglossa's mark: the site has no Bonham logo. Point `logo` at
  a Bonham logo (112 × 112 or larger) when there is one. The JSON-LD now carries a
  price-0 USD offer; merging it is the owner's decision to make that claim (CGL-188). Its
  `softwareVersion` follows `engine/pyproject.toml`, like the Download paragraph's version.
- **HSTS** is two years with `includeSubDomains`, without `preload`: preloading is hard to undo.

## Regenerating the demo

The demo is captured from a real local Coglossa with the practice models, from the repository
root:

```bash
cd web && pnpm install --frozen-lockfile && pnpm build && cd ..
cd api && COGLOSSA_TEST_DATABASE_URL=... uv run python devstack.py --port 8781 --web-dir ../web/dist
```

Then, in `site/`, with the stack running:

```bash
node tools/capture-demo.mjs          # screenshots, the raw video and the exports, in tools/.raw and tools/.exports
tools/optimise.sh tools/.raw         # WebP screenshots and a small VP9 WebM in public/assets/demo/ (needs ffmpeg)
node tools/sanitise-report.mjs       # public/sample/: the report without prompts, model calls or config
node tools/make-images.mjs           # only when the OG card changes
node check.mjs
```

- `capture-demo.mjs` translates the same short story each time, opens the flagged passage, edits
  it, adds "always translate Kerlann as Kerlann" and opens the guide and the download menu. It
  deletes the sets it made, so the sidebar starts empty.
- Video needs the ffmpeg build of the Playwright version in use. If Playwright reports it
  missing, run `pnpm exec playwright-core install ffmpeg`, or point `PLAYWRIGHT_MODULE` at a
  Playwright package whose ffmpeg is installed (for example
  `PLAYWRIGHT_MODULE=/opt/node22/lib/node_modules/playwright/index.mjs`).
- After a new capture, update the caption times in `public/assets/demo/walkthrough.vtt` if the
  steps moved, and the sample passage in `index.html` if the report changed (`check.mjs` tells
  you). If the app's web-page export changes its inline style, update the hash in
  `vercel.json` (`check.mjs` prints the one it needs).
