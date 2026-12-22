"""Rows of the shared model-results ledger (CGL-230).

The bake-off's rows go into a ledger kept outside this repository: one CSV, one row per
model, per test, per role, with the columns below. `check_rows` holds a row to the same
rules as that ledger's own tests (the header, the required fields, the allowed values, numbers
that parse, a score no higher than its maximum, a unit with every cost per unit, and the
weights columns blank for a closed model), so a row written here can be added there as it is.
A score may be blank only on a run that failed or hit its spending cap: its notes start
`failed: <reason>` or `capped: <reason>`, and score_max and cost_usd are still filled.
"""

import csv
import datetime
import io
import re
from collections.abc import Iterable, Mapping
from pathlib import Path

COLUMNS: tuple[str, ...] = (
    "date",
    "test",
    "role",
    "model",
    "provider",
    "open_weight",
    "self_hostable",
    "reasoning_effort",
    "runs",
    "score",
    "score_max",
    "score_unit",
    "hard_rule_violations",
    "cost_usd",
    "cost_per_unit",
    "unit",
    "grader",
    "notes",
    "source",
    "suite",
    "suite_version",
    "harness_commit",
    "licence",
    "params_total",
    "params_active",
    "serve_memory_gb",
    "quantisation",
)
REQUIRED = ("date", "test", "role", "model", "provider", "source")
NO_SCORE = re.compile(r"(failed|capped):\s*\S")  # how the notes of a row with no score start
WEIGHTS_ONLY = ("licence", "params_total", "params_active", "serve_memory_gb", "quantisation")


def _number(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def _whole(text: str) -> int | None:
    try:
        return int(text)
    except ValueError:
        return None


def row_problems(row: Mapping[str, str]) -> list[str]:
    """What keeps one row out of the ledger; empty when it fits."""
    problems = []
    if list(row) != list(COLUMNS):
        return [f"the columns must be exactly: {', '.join(COLUMNS)}"]
    problems += [f"{col} is empty" for col in REQUIRED if not row[col].strip()]
    if row["open_weight"] not in {"yes", "no", ""}:
        problems.append(f"open_weight {row['open_weight']!r}")
    if row["self_hostable"] not in {"yes", "no", "partial", ""}:
        problems.append(f"self_hostable {row['self_hostable']!r}")
    try:
        datetime.date.fromisoformat(row["date"])
    except ValueError:
        problems.append(f"date {row['date']!r} is not YYYY-MM-DD")
    runs = _whole(row["runs"])
    if runs is None or runs <= 0:
        problems.append("runs must be a positive whole number")
    score, score_max = _number(row["score"]), _number(row["score_max"])
    if not row["score"].strip():
        if not NO_SCORE.match(row["notes"].lstrip()):
            problems.append(
                "a blank score needs notes starting `failed: <reason>` or `capped: <reason>`"
            )
        if not row["cost_usd"].strip():
            problems.append("a failed or capped run still needs its cost_usd")
        if score_max is None:
            problems.append("score_max must be a number")
    elif score is None or score_max is None:
        problems.append("score and score_max must be numbers")
    elif not 0 <= score <= score_max:
        problems.append(f"score {score:g} outside 0..{score_max:g}")
    if row["hard_rule_violations"]:
        violations = _whole(row["hard_rule_violations"])
        if violations is None or violations < 0:
            problems.append("hard_rule_violations must be a whole number, 0 or more")
    for col in ("cost_usd", "cost_per_unit"):
        if row[col]:
            value = _number(row[col])
            if value is None or value < 0:
                problems.append(f"{col} must be a number, 0 or more")
    if bool(row["cost_per_unit"]) != bool(row["unit"]):
        problems.append("cost_per_unit needs a unit, and a unit needs a cost_per_unit")
    if row["self_hostable"] in {"yes", "partial"} and row["open_weight"] != "yes":
        problems.append("self-hostable without open weights")
    if (not row["open_weight"] or not row["self_hostable"]) and not row["notes"].strip():
        problems.append("a blank weights claim needs a note saying why")
    if row["open_weight"] == "no":
        problems += [
            f"{col} must be blank for a closed-weight model" for col in WEIGHTS_ONLY if row[col]
        ]
    return problems


def check_rows(rows: Iterable[Mapping[str, str]]) -> list[str]:
    """Every problem of every row, each with its row number (from 1)."""
    return [f"row {n}: {p}" for n, row in enumerate(rows, 1) for p in row_problems(row)]


def to_csv(rows: Iterable[Mapping[str, str]]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f, strict=True)
        rows = list(reader)
        return list(reader.fieldnames or []), rows
