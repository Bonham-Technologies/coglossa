"""CGL-149: the quality scorecard, the judge's errors by category and severity with an MQM-style
penalty per 1,000 source words."""

import codecs
import csv
import io

import pytest
from sqlalchemy import update

from coglossa import review, scorecard
from coglossa.schema import ErrorCategory, ErrorSeverity, FlagStatus, JudgeError
from coglossa.scoring.scorecard import Passage, dismissed_categories, tally
from coglossa.store import runs
from coglossa.store.models import SpanRow
from coglossa.testing.seed import seed_run

C = ErrorCategory
S = ErrorSeverity


def _error(category: ErrorCategory, severity: ErrorSeverity) -> JudgeError:
    return JudgeError(category=category, severity=severity, explanation="x")


def _counts(card) -> dict[tuple[str, str], int]:
    return {
        (e.category.value, severity): getattr(e, severity)
        for e in card.errors
        for severity in ("minor", "major", "critical")
        if getattr(e, severity)
    }


def test_the_penalty_of_a_hand_worked_example():
    # p1: 120 words, a minor mistranslation and a major terminology error  -> 1 + 5 = 6
    # p2: 80 words, a critical omission and a minor fluency error           -> 25 + 1 = 26
    # p3: 200 words, checked, no errors                                     -> 0
    # p4: 50 words, never checked: not in the penalty, nor in the word count
    # penalty total 32 over 120 + 80 + 200 = 400 words: 32 / 400 * 1000 = 80 per 1,000 words
    card = tally(
        [
            Passage(120, [_error(C.MISTRANSLATION, S.MINOR), _error(C.TERMINOLOGY, S.MAJOR)]),
            Passage(80, [_error(C.OMISSION, S.CRITICAL), _error(C.FLUENCY, S.MINOR)]),
            Passage(200, []),
            Passage(50, None),
        ]
    )
    assert (card.passages, card.judged, card.not_checked, card.judged_words) == (4, 3, 1, 400)
    assert (card.minor, card.major, card.critical, card.dismissed) == (2, 1, 1, 0)
    assert _counts(card) == {
        ("accuracy/mistranslation", "minor"): 1,
        ("terminology", "major"): 1,
        ("accuracy/omission", "critical"): 1,
        ("fluency", "minor"): 1,
    }
    assert [e.category for e in card.errors] == list(ErrorCategory)  # every category, in order
    assert card.penalty_total == 32
    assert card.penalty_per_1000_words == pytest.approx(80.0)


@pytest.mark.parametrize(("severity", "multiplier"), [(S.MINOR, 1), (S.MAJOR, 5), (S.CRITICAL, 25)])
def test_each_severity_weighs_its_multiplier(severity, multiplier):
    card = tally([Passage(1000, [_error(C.STYLE, severity)])])
    assert card.penalty_total == multiplier
    assert card.penalty_per_1000_words == multiplier


def test_passages_nobody_checked_have_no_penalty_never_zero():
    card = tally([Passage(10, None), Passage(5, None)])
    assert (card.passages, card.judged, card.not_checked) == (2, 0, 2)
    assert card.penalty_total is None and card.penalty_per_1000_words is None
    empty = tally([])
    assert empty.penalty_total is None and empty.penalty_per_1000_words is None
    # checked, but no source words to divide by: a total and no rate
    wordless = tally([Passage(0, [_error(C.LOCALE, S.MINOR)])])
    assert (wordless.penalty_total, wordless.penalty_per_1000_words) == (1, None)


def test_errors_marked_not_a_problem_are_left_out_and_counted():
    errors = [
        _error(C.MISTRANSLATION, S.MAJOR),
        _error(C.OMISSION, S.CRITICAL),
        _error(C.STYLE, S.MINOR),
    ]
    # the low meaning flag cites the accuracy errors; its dismissal leaves the style error
    card = tally([Passage(100, errors, dismissed_categories(["low_meaning"]))])
    assert (card.dismissed, card.minor, card.major, card.critical) == (2, 1, 0, 0)
    assert card.penalty_total == 1 and card.penalty_per_1000_words == pytest.approx(10.0)
    # possible omission cites only the omission; style drift the other categories
    assert dismissed_categories(["possible_omission"]) == {C.OMISSION}
    assert dismissed_categories(["style_drift"]) == {C.FLUENCY, C.STYLE, C.LOCALE}
    assert dismissed_categories(["terminology_violation", "agent_disagreement"]) == set()
    # CGL-162: the answer flag cites only its own category, which low meaning also cites
    assert dismissed_categories(["not_a_translation"]) == {C.NOT_A_TRANSLATION}
    assert C.NOT_A_TRANSLATION in dismissed_categories(["low_meaning"])


async def test_a_run_scorecard_from_the_stored_errors(db):
    # the seed: p1 "Chapitre un" (2 words) checked, no errors; p2 "Le chat dort. Il pleut."
    # (5 words) a major mistranslation; p3 "Fin." never checked
    seeded = await seed_run(db)
    card = await scorecard.run_scorecard(db, seeded.run_id)
    assert (card.filename, card.target_lang, card.run_id) == ("story.txt", "en", str(seeded.run_id))
    assert (card.passages, card.judged, card.not_checked, card.judged_words) == (3, 2, 1, 7)
    assert _counts(card) == {("accuracy/mistranslation", "major"): 1}
    assert card.penalty_total == 5
    assert card.penalty_per_1000_words == pytest.approx(5 / 7 * 1000)


async def test_a_dismissed_flag_leaves_its_errors_out(db):
    seeded = await seed_run(db)
    await review.set_flag_status(
        db,
        seeded.run_id,
        seeded.flag_ids["p2:low_meaning"],
        FlagStatus.DISMISSED,
        reason="The tense is right here",
        user="Ana",
    )
    card = await scorecard.run_scorecard(db, seeded.run_id)
    assert (card.dismissed, card.major, card.penalty_total) == (1, 0, 0)
    assert card.penalty_per_1000_words == 0.0
    # an accepted flag ("checked") keeps them
    await review.set_flag_status(
        db, seeded.run_id, seeded.flag_ids["p2:low_meaning"], FlagStatus.ACCEPTED, user="Ana"
    )
    card = await scorecard.run_scorecard(db, seeded.run_id)
    assert (card.dismissed, card.major, card.penalty_total) == (0, 1, 5)


async def test_a_set_scorecard_per_language_and_file(db):
    first = await seed_run(db, project="desk")
    second = await seed_run(db, project="desk", filename="other.txt")
    await seed_run(db, project="desk", filename="third.txt", target_lang="de")
    card = await scorecard.set_scorecard(db, first.project_id)
    assert card.project_id == str(first.project_id)
    assert [lang.target_lang for lang in card.languages] == ["en", "de"]
    en = card.languages[0]
    assert [f.run_id for f in en.files] == [str(first.run_id), str(second.run_id)]
    assert (en.passages, en.judged, en.not_checked, en.judged_words) == (6, 4, 2, 14)
    assert (en.major, en.penalty_total) == (2, 10)
    assert en.penalty_per_1000_words == pytest.approx(10 / 14 * 1000)
    assert [f.filename for f in card.languages[1].files] == ["third.txt"]


def _rows(body: bytes) -> list[dict[str, str]]:
    assert body.startswith(codecs.BOM_UTF8)
    return list(csv.DictReader(io.StringIO(body.decode("utf-8-sig"))))


async def test_the_csv_downloads(db):
    first = await seed_run(db, project="desk")
    await seed_run(db, project="desk", filename="other.txt", target_lang="de")
    name, body = await scorecard.run_csv(db, first.run_id)
    assert name == "story.en.scorecard.csv"
    [row] = _rows(body)
    assert row["file"] == "story.txt" and row["language"] == "en"
    assert (row["checked_by_model"], row["not_checked"], row["source_words_checked"]) == (
        "2",
        "1",
        "7",
    )
    assert (row["penalty_total"], row["penalty_per_1000_words"]) == ("5", "714.29")
    assert row["accuracy/mistranslation major"] == "1"
    assert row["fluency minor"] == "0" and row["dismissed_errors"] == "0"
    assert row["accuracy/not_a_translation critical"] == "0"  # CGL-162: a column of its own

    name, body = await scorecard.set_csv(db, first.project_id)
    assert name == "desk.scorecard.csv"
    assert [(r["file"], r["language"]) for r in _rows(body)] == [
        ("story.txt", "en"),
        (scorecard.ALL_FILES, "en"),
        ("other.txt", "de"),
        (scorecard.ALL_FILES, "de"),
    ]
    name, body = await scorecard.set_csv(db, first.project_id, target_lang="DE")
    assert name == "desk.de.scorecard.csv"
    assert [r["file"] for r in _rows(body)] == ["other.txt", scorecard.ALL_FILES]


async def test_a_run_nobody_checked_leaves_the_penalty_cells_empty(db):
    seeded = await seed_run(db)
    async with db.session() as s, s.begin():
        await s.execute(
            update(SpanRow).where(SpanRow.run_id == seeded.run_id).values(judge_errors=None)
        )
    card = await scorecard.run_scorecard(db, seeded.run_id)
    assert (card.judged, card.not_checked, card.penalty_total) == (0, 3, None)
    assert card.penalty_per_1000_words is None
    [row] = _rows((await scorecard.run_csv(db, seeded.run_id))[1])
    assert (row["penalty_total"], row["penalty_per_1000_words"]) == ("", "")


async def test_an_empty_set_has_no_rows(db):
    async with db.session() as s, s.begin():
        project = await runs.get_or_create_project(s, "empty")
    card = await scorecard.set_scorecard(db, project.id)
    assert card.languages == [] or all(lang.files == [] for lang in card.languages)
    assert all(lang.penalty_total is None for lang in card.languages)
