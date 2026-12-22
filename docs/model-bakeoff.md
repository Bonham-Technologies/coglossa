# Model bake-off: translation

Status: **not run yet.** Suite version 1 is fixed and proven end to end with a stub model (the
dry run below). No model has been scored on it, and nothing here is a result. October's
comparison of Gemma 4 26B-A4B and Qwen3.6-35B-A3B on the wider FLORES bench is in
[bench-results-2026-10.md](bench-results-2026-10.md).

The bake-off scores any model on one fixed set of language pairs and documents, the same way
every time, so that models can be compared row by row. Its rows are in the format of the model
results ledger Bonham Technologies keeps for all its products: one CSV, one row per model, per
test, per role, with the columns in `engine/coglossa/bench/ledger.py`.

## What it measures

Each model runs twice on every group:

- **pipeline**: the whole Coglossa pipeline (profile, guide, translators, reviewer, judge,
  back-translation, sweep), with the model filling every role;
- **baseline**: one pass, one translator call per chunk, with no guide, reviewer or checks.

The suite (`bench/bakeoff/`) has 22 groups:

- **Sentences.** 20 FLORES-200 devtest sentences in each of 10 pairs: en>es, en>zh-Hans,
  en>ar, en>ja, en>sw, en>am, en>ha, en>km, sw>en and ar>en. Amharic, Hausa, Khmer and
  Swahili are the low-resource targets that separated the models in October.
- **Documents.** Two Wikinews articles (15 and 13 lines) into am, ha, km, sw, es and
  zh-Hans, with the human translations of TICO-19, cut into chunks of about 100 words. FLORES
  sentences are unrelated to each other, so they cannot show what the pipeline adds; a document
  makes the guide, names and terms hold across chunks. Their recurring names are organisations,
  places and public figures.
- **Flag test.** October's method on 10 sentences of 6 pairs (en>es, en>zh-Hans, en>ar,
  en>sw, en>ha, en>km): rule-made errors (omissions, changed numbers and names, locked and
  avoided terms, untranslated text) are injected into reference translations and the pipeline's checks, with the model under test as judge and
  back-translator, must flag them. Negation and register errors need an injector model and are
  not tested, so every model faces the same errors.

Per model and system it records:

| measure | where |
|---|---|
| chrF per group (0-100, higher is better) against the human reference | `pairs.csv`, ledger `score` (the mean) |
| MetricX-24 hybrid large per group (0-25, lower is better), with `--scorer-url` | `pairs.csv`, ledger notes |
| coverage: groups complete, incomplete, and capped or not run, apart | `pairs.csv`, `results.md`, ledger notes |
| calls stopped as a repetition loop, and calls that ran to the output limit | `pairs.csv`, ledger notes |
| flag precision with its counts (caught of injected, flagged of clean) | `flags.json`, pipeline row's notes |
| tokens in and out, calls, cost and cost per 1,000 source words | `spend.json`, `pairs.csv`, ledger |

## Data and licences

The data in `bench/bakeoff/v1/` keeps its own licences and is outside the repository's Apache
License 2.0; `bench/bakeoff/v1/ATTRIBUTION.txt` has the citations, the exact lines taken, the
downloads' checksums and every change.

- FLORES-200 (NLLB Team et al., 2022), CC BY-SA 4.0: an excerpt of 20 of the 1,012 devtest lines
  in each language, text unchanged, fetched by `coglossa bench`'s pinned FLORES download.
- Two Wikinews articles of March and April 2020, CC BY 2.5: "World Health Organization declares
  COVID-19 pandemic" and "SARS-CoV-2 surpasses one million infections worldwide". Both name only
  public figures.
- Their translations from TICO-19 (Anastasopoulos et al., 2020), CC0 1.0.

The manifest's shape is fixed by `bench/bakeoff/schema/suite-manifest.schema.json`, and a test
holds `manifest.json` to it.

Every model folder gets its own `ATTRIBUTION.txt`, and the flag test's altered references are
marked as modified.

`bench/bakeoff/v1/SHA256SUMS` lists every data file. The run refuses a file that is missing,
changed or not listed. The suite's digest (settings, manifest and checksums) is stamped in
each model folder, and a folder made with a different digest is refused, so rows of one suite
version all ran on the same data and settings. A test pins version 1's digest: changing any of
it is a new suite version.

## The score, and who is ranked

- `score` is **chrF, the mean over all 22 groups, each weighted equally** (`score_max` 100).
  MetricX, flag precision and loops go in the notes, and in `pairs.csv`.
- **An incomplete group scores 0 and is flagged.** A group is incomplete when it failed, or when
  any of its sentences came back untranslated. The mean still divides by 22, so a model cannot
  raise its score by failing the hard pairs. `pairs.csv` shows its `score` as 0.00 and its `chrf`
  blank (nothing was measured), and the row's notes and `results.md` name it.
- **Coverage is always reported**: how many of the 22 groups are complete, and how many of the
  source words they hold.
- **A capped run is never ranked.** When the spending cap stops a run, the groups it did not
  reach say nothing about the model, so the row's `score` is blank and its notes start
  `capped: ` and the reason. A run in which no group finished has a blank score too, and its
  notes start `failed: `. Both rows still say what was spent, and `results.md` lists them under
  "Not ranked". This is judged for each system: a pipeline that finished all 22 groups before the
  cap keeps its score.
- **The one-pass baseline is ranked apart.** The pipeline's row has the role `translation` and
  the baseline's `translation-baseline`: they are two ways of using a model, so `results.md` has
  one ranking for each and never compares a model's pipeline with another's baseline.

The quality floor, set before any run, is chrF 45. In October, on these 10 sentence pairs,
Gemma 4 26B-A4B's pipeline averaged 53.1 and Qwen3.6-35B-A3B's 47.3 with its failed Amharic
counted as 0 (52.6 over the 9 it finished).

## Cost

- `cost_usd` is the model's metered tokens (every call that answered, in every group of the
  folder, incomplete groups and re-runs included) at the price listed in `candidates.yaml` for the
  one provider the model is pinned to. It is the listed price, not a billed amount.
- `cost_per_unit` divides it by the source words of the complete groups, in thousands.
- **Excluded from `cost_usd`, and named in each row's notes:** the flag test's spend, shown on
  its own (it measures the checks, not the translation); the tokens of a call that was cut off
  (a server that stops an answer at the output limit or a loop reports no usage, so its
  tokens are not known); and the calls of a group interrupted by a crash before its spend was
  saved.
- An answer that says the money is spent stops the run: HTTP 402 (no credit left), or HTTP 403
  for the key's own limit or a budget. Later calls are not sent, the remaining groups are "not
  attempted" (apart from "incomplete") unless an earlier run finished them, and the run is not
  ranked. The group the cap cut short is not kept, so running again after a top-up does it and
  the remaining ones, and the run can then be ranked.
- Each open-weight model is pinned to one host from the suite's allowed list (coreweave,
  deepinfra, parasail) at bf16 or fp8, with no fallback; a closed model is pinned to its own
  lab. So the provider in the row is the one that served. A new host is a new suite version.
- Prices and model facts in `candidates.yaml` come only from pages read when the model was
  added, with the URL and date. A model with no price cannot be estimated or run.

`--estimate` prints what a run would cost from October's measured tokens per source word
(`bench/m6-calibration/results/summary.md`), flag test included, and calls nothing. For the two
current candidates it is about $0.21 (Gemma 4 26B-A4B) and $0.47 (Qwen3.6-35B-A3B). The suite
is sized for a few dollars a model at open-weight prices; a model priced like a frontier one
($5 in, $25 out per million tokens) would cost about $15.

## How to run it

A run spends money, so it needs the owner's go-ahead on the estimate first. From the
repository root:

```bash
# what it would cost; calls nothing
uv run --project engine coglossa bench bakeoff bench/bakeoff/suite.yaml --estimate

# the whole pipeline with a stub model: no network, no spend, not a result
uv run --project engine coglossa bench bakeoff bench/bakeoff/suite.yaml --out /tmp/bakeoff-dry --dry-run

# a real run: every candidate, or one with --model (repeatable)
export OPENROUTER_BAKEOFF_KEY=...   # never in a file
uv run --project engine coglossa bench bakeoff bench/bakeoff/suite.yaml \
  --out bench/bakeoff/results --scorer-url "$SCORER_URL" --model qwen/qwen3.6-35b-a3b
```

A run resumes: groups that finished are kept unless `--force`. Running one model at a time
joins its rows to the folder's other rows of the same suite version; rows of another version
are left out of the folder's ledger and logged. Without `--scorer-url` only chrF is measured,
and the notes say "MetricX not measured". The rows name the checkout's commit
(`--harness-commit` overrides it).

To publish, add the folder's `model-results.csv` rows to the shared ledger, with the run's
`manifest.json` beside them, and the tables of `results.md` under **Results** below.

### Adding a model

Add an entry to `bench/bakeoff/candidates.yaml`: the model id, a short key, its lab, whether
its weights are open, its provider (one host from the allowed list, or its own lab),
`reasoning: none` for a model with no reasoning control (otherwise the suite's effort, `low`,
is sent), and its price, licence and
parameter counts, each from a page read that day with its URL and date. A blank claim is
written as not confirmed. Then run `--estimate` and, with a go-ahead, `--model <id>`.

## Results folder

```
<out>/
  model-results.csv     ledger rows of this suite version, every model run here
  manifest.json         the suite manifest these rows ran on
  results.md            the pipeline's ranking, the baseline's, and the runs not ranked
  <key>/                one model
    suite.json          the suite, version, digest and candidate this folder ran
    configs/            the Coglossa configs it ran (sentences and documents)
    pipeline/ baseline/ each group's bench results
    flags/ flags.json   the flag test, per pair and overall
    pairs.csv           every group: status, score, chrF, MetricX, words, tokens, calls, loops, error
    spend.json          metered tokens and calls: pipeline, baseline and flag test
    result.json         the summary the rows are made from
    ATTRIBUTION.txt     the data's licence and sources
```

## Results

Not run yet.

## Limits

- FLORES-200 and TICO-19 are public test sets; a model may have seen them in training.
- Both documents are news of the COVID-19 pandemic from early 2020: one subject and one register.
- TICO-19's references are human but not flawless (some Amharic lines have typing errors), and its
  Spanish is Latin American. Every model is scored against the same ones, so compare models with
  each other, not chrF with a perfect 100.
- The flag test's judge is the model under test, so its flags are not independent of its
  translations; it measures how well a model checks its own kind of output.
- Reasoning effort is `low` for every reasoning model; October ran Qwen3.6 with reasoning off.
- There are no into-English documents; into-English is measured on sentences only (sw>en,
  ar>en).
