# Model bake-off: translation

Status: **not run yet.** Suite version 1 is fixed and proven end to end with a stub model (the
dry run below). No model has been scored on it, and nothing here is a result. October's
comparison of Gemma 4 26B-A4B and Qwen3.6-35B-A3B on the wider FLORES bench is in
[bench-results-2026-10.md](bench-results-2026-10.md).

The bake-off scores any model on one fixed set of language pairs and documents, the same way
every time, so that models can be compared row by row in a shared results ledger. It follows
the shared bake-off methodology of Bonham Technologies' operations repository (`bonham-ops`,
`docs/bakeoff/methodology.md`); its rows use that repository's ledger format
(`docs/package/model-results.csv`).

## What it measures

Each model runs twice on every group:

- **pipeline**: the whole Coglossa pipeline (profile, guide, translators, reviewer, judge,
  back-translation, sweep), with the model filling every role;
- **baseline**: one pass, one translator call per chunk, with no guide, reviewer or checks.

The suite (`bench/bakeoff/`) has 22 groups:

- **Sentences.** 20 FLORES-200 devtest sentences in each of 10 pairs: en>es, en>zh-Hans,
  en>ar, en>ja, en>sw, en>am, en>ha, en>km, sw>en and ar>en. Amharic, Hausa, Khmer and
  Swahili are the low-resource targets that separated the models in October.
- **Documents.** Two NTREX-128 news documents (14 lines each) into am, ha, km, sw, es and
  zh-Hans, cut into chunks of about 100 words. FLORES sentences are unrelated to each other,
  so they cannot show what the pipeline adds; a document makes the guide, names and terms hold
  across chunks. Their recurring names are organisations, places and public figures.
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
| groups complete, failed, and capped or not run, apart | `pairs.csv`, ledger notes |
| calls stopped as a repetition loop, and calls that ran to the output limit | `pairs.csv`, ledger notes |
| flag precision with its counts (caught of injected, flagged of clean) | `flags.json`, pipeline row's notes |
| tokens in and out, calls, cost and cost per 1,000 source words | `spend.json`, `pairs.csv`, ledger |

## Data and licences

`bench/bakeoff/v1/` is licensed **CC BY-SA 4.0** and is outside the repository's Apache
License 2.0; `bench/bakeoff/v1/ATTRIBUTION.txt` has the citations, the exact lines taken and
the upstream commits.

- FLORES-200 (NLLB Team et al., 2022): an excerpt of 20 of the 1,012 devtest lines in each
  language, text unchanged, fetched by `coglossa bench`'s pinned FLORES download.
- NTREX-128 (Federmann et al., 2022), released under CC BY-SA 4.0: two documents, lines
  1731-1744 and 1885-1898, at commit 468c6b69. Their English side is the WMT19 news test
  source (Barrault et al., 2019); the other languages are NTREX's human translations.

Every model folder gets its own `ATTRIBUTION.txt`, and the flag test's altered references are
marked as modified.

`bench/bakeoff/v1/SHA256SUMS` lists every data file. The run refuses a file that is missing,
changed or not listed. The suite's digest (settings, manifest and checksums) is stamped in
each model folder, and a folder made with a different digest is refused, so rows of one suite
version all ran on the same data and settings. A test pins version 1's digest: changing any of
it is a new suite version.

## The ledger's single score

The ledger has one `score` column and needs a number in it. Version 1's rule:

- `score` is **chrF, the mean over all 22 groups, each weighted equally** (`score_max` 100).
  MetricX, flag precision, loops and failed groups go in the notes, and in `pairs.csv`.
- A group that failed, hit the spend cap or was not run has no chrF: `pairs.csv` leaves it
  blank. **In the ledger's mean only**, it counts as an empty translation, chrF 0, so a model
  cannot raise its score by failing the hard pairs. This is one reading of the methodology's
  "not measured is left blank" against a score column that must hold a number. The other
  reading, a blank score with the reason in notes, needs the ledger's test in bonham-ops to
  allow a blank score; that is a follow-up there.
- Roles: the pipeline row's `role` is `translation` (the manifest's `job`, as the methodology
  says) and the baseline row's is `translation-baseline`. The ledger says rows of one test and
  role ran on one harness and prompt, and the baseline is a different harness, so it takes a
  role of its own. The other reading, both rows under `translation` with the system in notes,
  keeps role = job but breaks that rule. Which one the ledger wants is the same bonham-ops
  follow-up.

The quality floor, set before any run, is chrF 45. In October, on these 10 sentence pairs,
Gemma 4 26B-A4B's pipeline averaged 53.1 and Qwen3.6-35B-A3B's 47.3 with its failed Amharic
counted as 0 (52.6 over the 9 it finished).

## Cost

- `cost_usd` is the model's metered tokens (every call that answered, in every group of the
  folder, failed groups and re-runs included) at the price listed in `candidates.yaml` for the
  one provider the model is pinned to. It is the listed price, not a billed amount.
- `cost_per_unit` divides it by the source words of the complete groups, in thousands.
- **Excluded from `cost_usd`, and named in each row's notes:** the flag test's spend, shown on
  its own (it measures the checks, not the translation); the tokens of a call that was cut off
  (a server that stops an answer at the output limit or a loop reports no usage, so its
  tokens are not known); and the calls of a group interrupted by a crash before its spend was
  saved.
- An answer of HTTP 402 (no credit left) stops the run: later calls are not sent, the
  remaining groups are "not run" (apart from "failed"), and the row's notes start with
  "Capped: not comparable".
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

To publish, copy the folder's `model-results.csv` rows into bonham-ops'
`docs/package/model-results.csv`, and the run's `manifest.json` beside them, as that
repository's methodology says.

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
  results.md            one table: chrF, MetricX, groups, loops, flag precision, $ per 1,000 words
  <key>/                one model
    suite.json          the suite, version, digest and candidate this folder ran
    configs/            the Coglossa configs it ran (sentences and documents)
    pipeline/ baseline/ each group's bench results
    flags/ flags.json   the flag test, per pair and overall
    pairs.csv           every group: status, chrF, MetricX, words, tokens, calls, loops, error
    spend.json          metered tokens and calls: pipeline, baseline and flag test
    result.json         the summary the rows are made from
    ATTRIBUTION.txt     the data's licence and sources
```

## Results

Not run yet.

## Limits

- NTREX's English side is WMT19 news; models trained on WMT data may have seen it.
- The flag test's judge is the model under test, so its flags are not independent of its
  translations; it measures how well a model checks its own kind of output.
- Reasoning effort is `low` for every reasoning model; October ran Qwen3.6 with reasoning off.
- There are no into-English documents; into-English is measured on sentences only (sw>en,
  ar>en).
