"""The ledger rows' checks match the shared model-results ledger's own tests (CGL-230)."""

import pytest

from coglossa.bench.ledger import COLUMNS, check_rows, read_csv, row_problems, to_csv


def good_row(**changes) -> dict[str, str]:
    row = dict.fromkeys(COLUMNS, "")
    row.update(
        date="2026-12-20",
        test="bakeoff-coglossa",
        role="translation",
        model="lab/model",
        provider="Lab",
        open_weight="no",
        self_hostable="no",
        runs="1",
        score="52.5",
        score_max="100",
        cost_usd="0.5",
        cost_per_unit="0.07",
        unit="1,000 words translated",
        notes="n",
        source="Bonham-Technologies/coglossa:docs/model-bakeoff.md",
    )
    row.update(changes)
    return row


def test_a_good_row_passes():
    assert row_problems(good_row()) == []
    assert check_rows([good_row(), good_row()]) == []


@pytest.mark.parametrize("notes", ["failed: no group finished", "capped: HTTP 402, 3 of 22"])
def test_a_failed_or_capped_run_has_a_blank_score(notes):
    assert row_problems(good_row(score="", cost_per_unit="", unit="", notes=notes)) == []


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"score": ""}, "a blank score needs notes starting"),
        ({"score": "", "notes": "not measured"}, "a blank score needs notes starting"),
        ({"score": "", "notes": "Capped: the cap"}, "a blank score needs notes starting"),
        ({"score": "", "notes": "failed: "}, "a blank score needs notes starting"),
        ({"score": "", "notes": "capped: x", "score_max": ""}, "score_max must be a number"),
        (
            {"score": "", "notes": "capped: x", "cost_usd": "", "cost_per_unit": "", "unit": ""},
            "still needs its cost_usd",
        ),
        ({"score": "high"}, "score and score_max must be numbers"),
        ({"score": "101"}, "outside 0..100"),
        ({"score": "-1"}, "outside"),
        ({"runs": "0"}, "runs must be a positive whole number"),
        ({"runs": "1.5"}, "runs must be"),
        ({"date": "20 Dec"}, "not YYYY-MM-DD"),
        ({"model": " "}, "model is empty"),
        ({"open_weight": "maybe"}, "open_weight"),
        ({"self_hostable": "sometimes"}, "self_hostable"),
        ({"hard_rule_violations": "-1"}, "hard_rule_violations"),
        ({"cost_usd": "x"}, "cost_usd must be a number"),
        ({"unit": ""}, "cost_per_unit needs a unit"),
        ({"self_hostable": "yes"}, "self-hostable without open weights"),
        ({"open_weight": "", "notes": ""}, "a blank weights claim needs a note"),
        ({"licence": "MIT"}, "licence must be blank"),
    ],
)
def test_a_bad_row_is_refused(changes, problem):
    problems = row_problems(good_row(**changes))
    assert any(problem in p for p in problems), problems


def test_a_row_with_other_columns_is_refused():
    row = good_row()
    del row["quantisation"]
    assert row_problems(row) == [f"the columns must be exactly: {', '.join(COLUMNS)}"]
    assert check_rows([good_row(), row])[0].startswith("row 2: ")


def test_csv_round_trip(tmp_path):
    path = tmp_path / "rows.csv"
    path.write_text(to_csv([good_row(notes='a, "quoted" note')]), encoding="utf-8")
    header, rows = read_csv(path)
    assert header == list(COLUMNS)
    assert rows == [good_row(notes='a, "quoted" note')]
