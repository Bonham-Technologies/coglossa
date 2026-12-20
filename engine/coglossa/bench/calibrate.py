"""`coglossa bench calibrate`: turn the bench results into a suggested `scoring:` section (meaning
thresholds per tier and one style threshold), a calibrated language-tiers file, and suggested
signal weights per tier, written apart and never applied (CGL-245)."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml
from pydantic import ValidationError

from coglossa.bench.config import TierCuts
from coglossa.bench.flagtest import (
    CLEAN,
    MAX_FALSE_POSITIVE_RATE,
    SIGNAL_KINDS,
    WEIGHTED_SIGNALS,
    SignalMetrics,
    SpanRecord,
    signal_metrics,
)
from coglossa.bench.inject import STYLE_KINDS, InjectionKind
from coglossa.bench.metrics import SummaryRow
from coglossa.bench.run import META_FILE, write_atomic
from coglossa.config import ConfigError, ScoringConfig, SignalWeights, load_config
from coglossa.scoring.aggregate import MODEL_SIGNALS, SIGNALS, _weighted_meaning
from coglossa.scoring.tiers import LanguageTiers

MIN_SAMPLES = 30  # positives and negatives needed per tier before a threshold is fitted
MIN_KIND_SAMPLES = 10  # injected spans a kind needs to count in the recall average
TIER_NAMES = ("A", "B", "C")
# The meaning kinds less those only rules are meant to catch (flagtest.RULE_ONLY_KINDS): their
# detection does not depend on the threshold, and would inflate recall.
_FITTED_MEANING = SIGNAL_KINDS
WEIGHTS_FILE = "weights.suggested.yaml"
_STYLE = [k.value for k in InjectionKind if k in STYLE_KINDS]

HEADER = (
    "Suggested by `coglossa bench calibrate` from the bench run in {run}, on {today}.\n"
    "Each threshold is the highest that flags at most {target} of clean spans\n"
    "with its own flag (low_meaning for meaning, style_drift for style) or a critical error\n"
    "found by the judge: the clean false-positive rate, which carries over to real use.\n"
    "Other flags (terminology, omission) also fire on some clean spans; flag-summary.md\n"
    "gives the rate for all flags together. Recall is the share of injected errors caught,\n"
    "averaged over the kinds of error with at least {min_kind} examples, so that each kind\n"
    "weighs the same.\n"
    "Paste the `scoring:` section below into coglossa.yaml.\n"
    "{scores}\n"
    "Read these thresholds with two caveats:\n"
    "- Injected spans carry no agreement signal (a reference has no translators to agree or\n"
    "  disagree), so meaning was fitted without it; real runs add it.\n"
    "- The meaning threshold that applies to a pair depends on its tier. If you also apply\n"
    "  tiers.calibrated.yaml, rerun `bench flags` and `bench calibrate` with the new tiers\n"
    "  before trusting these thresholds.\n"
)

WEIGHTS_HEADER = (
    "Suggested signal weights from `coglossa bench calibrate`, from the bench run in {run}, on\n"
    "{today}.\n"
    "NOT APPLIED: Coglossa never reads this file. Runs keep the weights in coglossa.yaml until\n"
    "you copy a tier's weights under `scoring: weights_by_tier:` there yourself.\n"
    "The rule: in each tier with at least {min} injected and {min} clean spans, each signal is\n"
    "measured alone on the injected {kinds} errors against the clean spans\n"
    "(AUC: the chance a clean span's value is above an injected one's; 0.5 is chance).\n"
    "The signals found on at least {min} of each share the weight the current config gives\n"
    "them together (1 if that is 0), in proportion to AUC - 0.5; one at or below 0.5 gets 0.\n"
    "A signal on fewer spans keeps its current weight; agreement always does, since injected\n"
    "spans carry none.\n"
    "Recall is the share of injected errors caught, averaged over the kinds with at least\n"
    "{min_kind} examples, at the threshold refitted for each set of weights to flag at most\n"
    "{target} of clean spans.\n"
    "Thresholds belong to the weights they were fitted with: if you take new weights,\n"
    "rerun `bench flags` and `bench calibrate` before trusting calibration.yaml's thresholds.\n"
    "{lines}\n"
)

Item = tuple[float | None, bool]  # (score, critical error)


@dataclass(frozen=True)
class Fit:
    threshold: int
    false_positive_rate: float  # flagged clean spans over clean spans, at the threshold
    recall: float | None  # averaged over the kinds with MIN_KIND_SAMPLES spans; None if none
    kinds: dict[str, float]  # recall per kind
    counts: dict[str, tuple[int, int]]  # (caught, total) per kind


@dataclass(frozen=True)
class WeightSuggestion:
    """One tier's suggested signal weights (CGL-245), with each set's recall at the cap."""

    current: SignalWeights
    suggested: SignalWeights
    signals: dict[str, SignalMetrics]  # every weighted signal, measured alone
    measured: dict[str, SignalMetrics]  # those with MIN_SAMPLES injected and clean spans
    current_fit: Fit | None  # the threshold fitted with the current weights, or None
    suggested_fit: Fit | None


@dataclass
class Calibration:
    meaning: dict[str, float]
    style: float
    max_false_positive_rate: float = MAX_FALSE_POSITIVE_RATE
    notes: list[str] = field(default_factory=list)
    scores: dict[str, Fit] = field(default_factory=dict)  # "tier A", "tier B", "tier C", "style"
    tier_system: str = ""
    weights: dict[str, WeightSuggestion] = field(default_factory=dict)  # by tier
    weight_notes: dict[str, str] = field(default_factory=dict)  # by tier, when none is suggested


def _flagged(item: Item, t: int) -> bool:
    score, critical = item
    return critical or (score is not None and score < t)


def _rate(items: list[Item], t: int) -> float:
    return sum(_flagged(i, t) for i in items) / len(items)


def _fit(positives: dict[str, list[Item]], negatives: list[Item], max_fpr: float) -> Fit | None:
    """The highest integer t in 0..100 at which "score < t or critical" flags at most `max_fpr`
    of the clean spans, with its recall per kind, the counts, and the average over the kinds
    with MIN_KIND_SAMPLES spans. None when even t = 0 flags more (critical errors alone). Unlike
    F1, this does not depend on how many injected spans the bench has per clean one."""
    for t in range(100, -1, -1):  # the rate only grows with t, so the first fit is the highest
        fpr = _rate(negatives, t)
        if fpr <= max_fpr:
            kinds = {k: _rate(items, t) for k, items in positives.items() if items}
            counts = {
                k: (sum(_flagged(i, t) for i in items), len(items))
                for k, items in positives.items()
                if items
            }
            enough = [kinds[k] for k, (_, total) in counts.items() if total >= MIN_KIND_SAMPLES]
            recall = sum(enough) / len(enough) if enough else None
            return Fit(t, fpr, recall, kinds, counts)
    return None


def calibrate(
    records: list[SpanRecord],
    current: ScoringConfig,
    max_false_positive_rate: float = MAX_FALSE_POSITIVE_RATE,
) -> Calibration:
    cal = Calibration(
        meaning=dict(current.thresholds.meaning),
        style=current.thresholds.style,
        max_false_positive_rate=max_false_positive_rate,
    )
    errored = sum(bool(r.errors) for r in records)
    if errored:
        cal.notes.append(
            f"{errored} span{_s(errored)} had a scoring error (a failed judge, back-translation "
            "or scorer call), so their flags may be missing; left out"
        )
    records = [r for r in records if not r.errors]
    unscored = sum(
        r.meaning is None for r in records if r.kind == CLEAN or r.kind in _FITTED_MEANING
    )

    def fit(label: str, rows: list[SpanRecord], style: bool, kept: float) -> float:
        def item(r: SpanRecord) -> Item:
            if style:
                return r.style, r.critical_style
            return r.meaning, r.critical_accuracy

        kinds = _STYLE if style else _FITTED_MEANING
        positives = {k: [item(r) for r in rows if r.kind == k] for k in kinds}
        negatives = [item(r) for r in rows if r.kind == CLEAN]
        injected = sum(map(len, positives.values()))
        stays = f"so its threshold stays {kept:g}"
        if min(injected, len(negatives)) < MIN_SAMPLES:
            cal.notes.append(
                f"{label}: {injected} injected and {len(negatives)} clean spans; at least "
                f"{MIN_SAMPLES} of each are needed, {stays}"
            )
            return kept
        if all(score is None for items in positives.values() for score, _ in items):
            cal.notes.append(f"{label}: no injected span has a score, {stays}")
            return kept
        result = _fit(positives, negatives, max_false_positive_rate)
        if result is None:
            cal.notes.append(
                f"{label}: critical errors alone flag {_percent(_rate(negatives, 0))} of clean "
                f"spans, above the {_percent(max_false_positive_rate)} target, {stays}"
            )
            return kept
        if not any(caught for caught, _ in result.counts.values()):
            cal.notes.append(
                f"{label}: at threshold {result.threshold} (the highest within the "
                f"{_percent(max_false_positive_rate)} target) no injected error is caught, {stays}"
            )
            return kept
        cal.scores[label] = result
        return result.threshold

    for tier in TIER_NAMES:
        rows = [r for r in records if r.tier == tier]
        cal.meaning[tier] = fit(f"tier {tier}", rows, False, cal.meaning[tier])
        weights = _suggest_weights(rows, current.weights_by_tier[tier], max_false_positive_rate)
        if isinstance(weights, str):
            cal.weight_notes[tier] = weights
        else:
            cal.weights[tier] = weights
    cal.style = fit("style", records, True, cal.style)
    if unscored:
        cal.notes.append(
            f"{unscored} span{_s(unscored)} had no meaning score; only a critical error flags them"
        )
    return cal


def _meaning(signals: dict[str, float | None], weights: SignalWeights) -> float | None:
    """The meaning score the scoring stage gives a bench span's signals with `weights` (the bench
    document's genre is "other": no literary roundtrip factor)."""
    full = {name: signals.get(name) for name in SIGNALS}
    scored = any(full[name] is not None for name in MODEL_SIGNALS)
    meaning = _weighted_meaning(full, weights, 1.0) if scored else None
    return None if meaning is None else round(meaning, 1)


def _weights_fit(rows: list[SpanRecord], weights: SignalWeights, max_fpr: float) -> Fit | None:
    def item(r: SpanRecord) -> Item:
        return _meaning(r.signals, weights), r.critical_accuracy

    positives = {k: [item(r) for r in rows if r.kind == k] for k in _FITTED_MEANING}
    return _fit(positives, [item(r) for r in rows if r.kind == CLEAN], max_fpr)


def _suggest_weights(
    rows: list[SpanRecord], current: SignalWeights, max_fpr: float
) -> WeightSuggestion | str:
    """A tier's suggested weights, or why there are none: the signals measured on MIN_SAMPLES
    injected and clean spans share the current weight of those signals (1 when that is 0) in
    proportion to AUC - 0.5; every other signal keeps its current weight."""
    injected = sum(r.kind in _FITTED_MEANING for r in rows)
    clean = sum(r.kind == CLEAN for r in rows)
    if min(injected, clean) < MIN_SAMPLES:
        return (
            f"not enough data ({injected} injected and {clean} clean spans; at least "
            f"{MIN_SAMPLES} of each are needed)"
        )
    signals = signal_metrics(rows, max_fpr)
    measured = {s: m for s, m in signals.items() if min(m.injected, m.clean) >= MIN_SAMPLES}
    if not measured:
        return (
            f"not enough data (no signal is on {MIN_SAMPLES} injected and {MIN_SAMPLES} clean "
            "spans)"
        )
    gains = {s: max(m.auc - 0.5, 0.0) for s, m in measured.items()}
    gain = sum(gains.values())
    if not gain:
        return (
            "no signal separates injected errors from clean spans better than chance, no suggestion"
        )
    share = sum(getattr(current, s) for s in measured) or 1.0
    suggested = current.model_copy(update={s: round(share * g / gain, 3) for s, g in gains.items()})
    return WeightSuggestion(
        current=current,
        suggested=suggested,
        signals=signals,
        measured=measured,
        current_fit=_weights_fit(rows, current, max_fpr),
        suggested_fit=_weights_fit(rows, suggested, max_fpr),
    )


def weight_lines(cal: Calibration) -> list[str]:
    """Per tier, the suggested weights against the current ones with each set's recall at the
    cap and each signal's numbers, or why nothing is suggested: for the weights file and the
    CLI."""
    cap = _percent(cal.max_false_positive_rate)
    lines = []
    for tier in TIER_NAMES:
        label = f"tier {tier} weights"
        if tier in cal.weight_notes:
            lines.append(f"{label}: {cal.weight_notes[tier]}")
            continue
        w = cal.weights[tier]
        suggested, now = _weights_text(w.suggested), _weights_text(w.current)
        lines.append(
            f"{label}: suggested {suggested} (current {now}); "
            f"recall with at most {cap} of clean spans flagged: current "
            f"{_fit_text(w.current_fit)}, suggested {_fit_text(w.suggested_fit)}"
        )
        for name, m in w.signals.items():
            kept = f"weight kept at {getattr(w.current, name):g}"
            if name in w.measured:
                lines.append(
                    f"  {name}: AUC {m.auc:.2f}, recall {_percent(m.recall)} at {cap} false "
                    f"positives ({m.injected} injected, {m.clean} clean)"
                )
            elif not m.injected and not m.clean:
                lines.append(f"  {name}: missing on every span, no suggestion; {kept}")
            else:
                lines.append(
                    f"  {name}: {m.injected} injected and {m.clean} clean spans have it, too "
                    f"few; {kept}"
                )
    return lines


def _weights_text(w: SignalWeights) -> str:
    return ", ".join(f"{name} {getattr(w, name):g}" for name in WEIGHTED_SIGNALS)


def _fit_text(f: Fit | None) -> str:
    if f is None:
        return "n/a (critical errors alone flag more clean spans)"
    if f.recall is None:
        return f"n/a at threshold {f.threshold} (too few examples of each kind to average)"
    return f"{_percent(f.recall)} at threshold {f.threshold}"


def _s(n: int) -> str:
    return "" if n == 1 else "s"


def result_lines(cal: Calibration) -> list[str]:
    """One line per fitted threshold, then the notes: for calibration.yaml and the CLI."""
    lines = []
    for label, f in cal.scores.items():
        kinds = ", ".join(_kind_text(k, f) for k in f.kinds)
        lines.append(
            f"{label}: threshold {f.threshold} flags {_percent(f.false_positive_rate)} of clean "
            f"spans; {_recall_text(f)} ({kinds})"
        )
    return lines + cal.notes


def _kind_text(kind: str, f: Fit) -> str:
    caught, total = f.counts[kind]
    few = ", too few to average" if total < MIN_KIND_SAMPLES else ""
    return f"{kind} {_percent(f.kinds[kind])} ({caught}/{total}{few})"


def _recall_text(f: Fit) -> str:
    if f.recall is None:
        return "recall: too few examples of each kind to average"
    n = sum(total >= MIN_KIND_SAMPLES for _, total in f.counts.values())
    return f"recall averaged over {n} kind{_s(n)}: {_percent(f.recall)}"


def suggest_tiers(rows: list[SummaryRow], system: str, cuts: TierCuts) -> dict[str, str]:
    """Pair label to tier, from the system's mean MetricX (lower is better)."""
    out: dict[str, str] = {}
    for r in rows:
        if r.system != system or r.status != "complete" or r.metricx_mean is None:
            continue
        out[r.pair] = (
            "A" if r.metricx_mean <= cuts.a_max else "B" if r.metricx_mean <= cuts.b_max else "C"
        )
    return out


def _read_records(out: Path) -> list[SpanRecord]:
    files = sorted((out / "flags").glob("*.jsonl"))
    if not files:
        raise ConfigError(f"no flag records in {out / 'flags'}; run `coglossa bench flags` first")
    try:
        return [
            SpanRecord.model_validate_json(line)
            for f in files
            for line in f.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    except ValidationError as e:
        raise ConfigError(
            f"{out / 'flags'}: not a flag record file: {e.error_count()} errors"
        ) from e


def _read_summary(out: Path) -> list[SummaryRow]:
    path = out / "summary.json"
    if not path.is_file():
        raise ConfigError(f"{path} not found; run `coglossa bench run` first")
    try:
        return [SummaryRow.model_validate(r) for r in json.loads(path.read_text(encoding="utf-8"))]
    except ValidationError as e:
        raise ConfigError(f"{path}: not a bench summary: {e.error_count()} errors") from e
    except (ValueError, TypeError) as e:
        raise ConfigError(f"{path}: not a bench summary: {_one_line(str(e))}") from e


def _read_meta(out: Path, log: Callable[[str], None]) -> tuple[TierCuts, list[dict]]:
    """The tier cuts and the systems (in bench-config order) from bench-meta.json; defaults,
    with a note, when there is no such file."""
    path = out / META_FILE
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
        cuts = TierCuts.model_validate(meta["tier_cuts"])
        systems = meta.get("systems", [])
        if not isinstance(systems, list) or not all(
            isinstance(s, dict) and {"name", "kind"} <= s.keys() for s in systems
        ):
            raise ValueError("systems must be a list of names and kinds")
        return cuts, systems
    except FileNotFoundError:
        log(f"{META_FILE} not found in {out}; using the default tier cuts")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise ConfigError(f"{path}: not a bench meta file: {_one_line(str(e))}") from e
    return TierCuts(), []


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _percent(value: float) -> str:
    return f"{value * 100:.0f}%"


def _calibration_yaml(cal: Calibration, run: str, today: date) -> str:
    scores = "\n".join(f"  {line}" for line in result_lines(cal))
    header = HEADER.format(
        run=run,
        today=today.isoformat(),
        target=_percent(cal.max_false_positive_rate),
        scores=scores,
        min_kind=MIN_KIND_SAMPLES,
    )
    body = {
        "scoring": {
            "thresholds": {
                "meaning": {
                    k: int(v) if float(v).is_integer() else v for k, v in cal.meaning.items()
                },
                "style": int(cal.style) if float(cal.style).is_integer() else cal.style,
            }
        }
    }
    comment = "".join(f"# {line}".rstrip() + "\n" for line in header.splitlines())
    return comment + yaml.safe_dump(body, sort_keys=False)


def _weights_yaml(cal: Calibration, run: str, today: date) -> str:
    header = WEIGHTS_HEADER.format(
        run=run,
        today=today.isoformat(),
        min=MIN_SAMPLES,
        min_kind=MIN_KIND_SAMPLES,
        kinds=", ".join(_FITTED_MEANING),
        target=_percent(cal.max_false_positive_rate),
        lines="\n".join(f"  {line}" for line in weight_lines(cal)),
    )
    body = {
        "scoring": {
            "weights_by_tier": {
                tier: w.suggested.model_dump() for tier, w in cal.weights.items()
            }  # only the tiers with enough data
        }
    }
    comment = "".join(f"# {line}".rstrip() + "\n" for line in header.splitlines())
    return comment + yaml.safe_dump(body, sort_keys=False)


def _tiers_yaml(current: LanguageTiers, suggested: dict[str, str]) -> str:
    languages: dict[str, list[str]] = {}
    for code, tier in sorted(current.languages.items()):
        languages.setdefault(str(tier.value), []).append(code)
    pairs = {f"{s}>{t}": str(tier.value) for (s, t), tier in sorted(current.pairs.items())}
    pairs.update(suggested)
    body = {"default": str(current.default.value), "languages": dict(sorted(languages.items())),
            "pairs": dict(sorted(pairs.items()))}  # fmt: skip
    return (
        "# Calibrated by `coglossa bench calibrate`: pairs are tiered from the bench's MetricX.\n"
        + yaml.safe_dump(body, sort_keys=False)
    )


def run_calibrate(
    out: Path,
    scoring_config: Path,
    tier_system: str | None,
    *,
    max_false_positive_rate: float = MAX_FALSE_POSITIVE_RATE,
    log: Callable[[str], None] = print,
    today: Callable[[], date] = date.today,
) -> Calibration:
    if not 0 < max_false_positive_rate < 1:
        raise ConfigError(
            f"--max-false-positive-rate must be between 0 and 1, not {max_false_positive_rate:g}"
        )
    scoring = load_config(scoring_config)[0].scoring
    rows = _read_summary(out)
    records = _read_records(out)
    cuts, meta_systems = _read_meta(out, log)
    systems = list(dict.fromkeys(r.system for r in rows))
    # the bench config's order (bench-meta.json); older results only have the summary's
    order = meta_systems or [{"name": r.system, "kind": r.kind} for r in rows]
    system = tier_system or next((s["name"] for s in order if s["kind"] == "pipeline"), "")
    if not system:
        raise ConfigError(
            f"no pipeline system in {out / 'summary.json'}; pass --tier-system to pick one"
        )
    if system not in systems:
        raise ConfigError(f"no system '{system}' in {out / 'summary.json'}")
    cal = calibrate(records, scoring, max_false_positive_rate)
    cal.tier_system = system
    write_atomic(out / "calibration.yaml", _calibration_yaml(cal, str(out), today()))
    write_atomic(out / WEIGHTS_FILE, _weights_yaml(cal, str(out), today()))
    tiers = LanguageTiers.load(scoring.language_tiers_file)
    write_atomic(
        out / "tiers.calibrated.yaml", _tiers_yaml(tiers, suggest_tiers(rows, system, cuts))
    )
    return cal
