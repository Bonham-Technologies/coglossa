"""The quality scorecard (CGL-149) per file and per language of a set, read from the judge's
errors and the flags the database stores, and its CSV download. The arithmetic and what counts
are in `coglossa.scoring.scorecard`. It only reads."""

import csv
import io
import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence

from sqlalchemy import select

from coglossa.review_summary import _Counted, _newest_runs, _stem
from coglossa.schema import ErrorCategory, ErrorSeverity, FlagStatus, JudgeError
from coglossa.schema.scorecard import (
    LanguageScorecard,
    QualityScorecard,
    RunScorecard,
    SetScorecard,
)
from coglossa.scoring.scorecard import FLAG_CATEGORIES, Passage, dismissed_categories, tally
from coglossa.segment.text_metrics import count_words
from coglossa.store import runs
from coglossa.store.db import Database
from coglossa.store.models import FlagRow, Run, SegmentRow, SpanRow
from coglossa.store.review import segment_range
from coglossa.text import csv_cell


async def _passages(db: Database, run_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, list[Passage]]:
    """Each run's passages, from three queries whatever the number of runs or passages. The words
    are those of the original as it was read, also where a person corrected it (CGL-286)."""
    by_run: dict[uuid.UUID, list[Passage]] = {run_id: [] for run_id in run_ids}
    if not run_ids:
        return by_run
    async with db.session() as s:
        in_runs = SpanRow.run_id.in_(run_ids)
        # each document's source words once, however many languages its runs are in
        words: dict[tuple[uuid.UUID, str], int] = {}
        for document_id, segment_id, text in await s.execute(
            select(SegmentRow.document_id, SegmentRow.segment_id, SegmentRow.text).where(
                SegmentRow.document_id.in_(
                    select(Run.document_id).where(Run.id.in_(run_ids)).distinct()
                )
            )
        ):
            words[document_id, segment_id] = count_words(text)
        codes: dict[uuid.UUID, list[str]] = defaultdict(list)
        for span_id, code in await s.execute(
            select(FlagRow.span_id, FlagRow.code)
            .join(SpanRow, SpanRow.id == FlagRow.span_id)
            .where(
                in_runs,
                FlagRow.status == FlagStatus.DISMISSED.value,
                FlagRow.code.in_(list(FLAG_CATEGORIES)),
            )
        ):
            codes[span_id].append(code)
        for span_id, run_id, document_id, start, end, errors, carried in await s.execute(
            select(
                SpanRow.id,
                SpanRow.run_id,
                Run.document_id,
                SpanRow.seg_start,
                SpanRow.seg_end,
                SpanRow.judge_errors,
                SpanRow.carried_version,
            )
            .join(Run, Run.id == SpanRow.run_id)
            .where(in_runs)
        ):
            by_run[run_id].append(
                Passage(
                    words=sum(
                        words.get((document_id, seg), 0) for seg in segment_range(start, end)
                    ),
                    errors=None
                    if errors is None
                    else [JudgeError.model_validate(e) for e in errors],
                    dismissed=dismissed_categories(codes.get(span_id, ())),
                    carried=carried is not None,
                )
            )
    return by_run


def _run_card(counted: _Counted, passages: list[Passage]) -> RunScorecard:
    return RunScorecard(
        run_id=str(counted.run_id),
        filename=counted.filename,
        target_lang=counted.target_lang,
        **dict(tally(passages)),
    )


async def _counted_run(db: Database, run_id: uuid.UUID) -> _Counted:
    async with db.session() as s:
        run = await runs.get_run(s, run_id)
        doc = await runs.get_document(s, run.document_id)
    return _Counted(run_id, doc.filename, run.target_lang)


async def run_scorecard(db: Database, run_id: uuid.UUID) -> RunScorecard:
    counted = await _counted_run(db, run_id)
    return _run_card(counted, (await _passages(db, [run_id]))[run_id])


async def _languages(
    db: Database, counted: Mapping[str, list[_Counted]]
) -> list[LanguageScorecard]:
    passages = await _passages(db, [c.run_id for listed in counted.values() for c in listed])
    return [
        LanguageScorecard(
            target_lang=lang,
            files=[_run_card(c, passages[c.run_id]) for c in listed],
            **dict(tally(p for c in listed for p in passages[c.run_id])),
        )
        for lang, listed in counted.items()
    ]


async def set_scorecard(db: Database, project_id: uuid.UUID) -> SetScorecard:
    async with db.session() as s:
        counted = await _newest_runs(s, project_id)
    return SetScorecard(project_id=str(project_id), languages=await _languages(db, counted))


ALL_FILES = "(all files)"
CSV_HEADER = [
    "file",
    "language",
    "passages",
    "checked_by_model",
    "not_checked",
    "source_words_checked",
    "dismissed_errors",
    "minor",
    "major",
    "critical",
    "penalty_total",
    "penalty_per_1000_words",
    *(f"{c.value} {s.value}" for c in ErrorCategory for s in ErrorSeverity),
    "carried_over",  # CGL-244: after the older columns, so a sheet built on them still works
]


def _row(file: str, lang: str, card: QualityScorecard) -> list[str]:
    by_category = {e.category: e for e in card.errors}
    cells = [
        file,
        lang,
        str(card.passages),
        str(card.judged),
        str(card.not_checked),
        str(card.judged_words),
        str(card.dismissed),
        str(card.minor),
        str(card.major),
        str(card.critical),
        "" if card.penalty_total is None else str(card.penalty_total),
        "" if card.penalty_per_1000_words is None else f"{card.penalty_per_1000_words:.2f}",
        *(str(getattr(by_category[c], s.value)) for c in ErrorCategory for s in ErrorSeverity),
        str(card.carried),
    ]
    return [csv_cell(c) for c in cells]


def _csv(rows: list[list[str]]) -> bytes:
    """UTF-8 with a byte order mark so Excel reads the accents, as the review summary."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(CSV_HEADER)
    writer.writerows(rows)
    return out.getvalue().encode("utf-8-sig")


async def run_csv(db: Database, run_id: uuid.UUID) -> tuple[str, bytes]:
    """The file name and the CSV of one run's scorecard: one row."""
    card = await run_scorecard(db, run_id)
    filename = f"{_stem(card.filename)}.{card.target_lang}.scorecard.csv"
    return filename, _csv([_row(card.filename, card.target_lang, card)])


async def set_csv(
    db: Database, project_id: uuid.UUID, *, target_lang: str | None = None
) -> tuple[str, bytes]:
    """The file name and the CSV of the set's scorecard: per language, a row per file and one
    for all its files; `target_lang` keeps one language."""
    async with db.session() as s:
        project = await runs.get_project(s, project_id)
        counted = await _newest_runs(s, project_id)
    if target_lang is not None:
        wanted = runs.language_key(target_lang)
        counted = {k: v for k, v in counted.items() if runs.language_key(k) == wanted}
    rows = []
    for lang in await _languages(db, counted):
        rows.extend(_row(f.filename, lang.target_lang, f) for f in lang.files)
        rows.append(_row(ALL_FILES, lang.target_lang, lang))
    name = project.name or "translation"
    if target_lang is not None:
        name = f"{name}.{next(iter(counted), target_lang)}"
    return f"{name}.scorecard.csv", _csv(rows)
