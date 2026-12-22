"""The quality scorecard's arithmetic (CGL-149), as library code: the judge's errors counted by
category and severity, and the MQM Linear Calibrated Scoring Model's penalty (Lommel, Gladkoff
et al. 2024): the penalty total is the sum of the counted errors' severity multipliers (minor 1,
major 5, critical 25), and the per-word penalty that total divided by the evaluation word count,
here the source words of the passages the judge checked; the scorecard shows it per 1,000 words.
There is no pass mark, and nothing here changes a threshold, a score or a flag.

- not checked: a passage the judge never saw (its errors are None: no judge, it failed, or the
  passage was left as written). It takes no part in the penalty; with no passage checked there is
  no penalty at all, never 0.
- carried: a passage kept from an earlier version of the file (CGL-244). Its errors were copied
  from there, so they are not counted again: neither checked nor not checked.
- dismissed: the judge's errors reach a reviewer through the flags that cite them
  (`scoring.aggregate`): low meaning cites the accuracy errors, style drift the others, possible
  omission the omissions. An error whose category a dismissed ("not a problem") flag of its
  passage cites is left out, and counted in `dismissed`.
"""

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from coglossa.schema import (
    ACCURACY_CATEGORIES,
    ErrorCategory,
    ErrorSeverity,
    FlagCode,
    FlagStatus,
    JudgeError,
)
from coglossa.schema.report import Report
from coglossa.schema.scorecard import CategoryErrors, QualityScorecard
from coglossa.segment.text_metrics import count_words

SEVERITY_MULTIPLIERS: dict[ErrorSeverity, int] = {
    ErrorSeverity.MINOR: 1,
    ErrorSeverity.MAJOR: 5,
    ErrorSeverity.CRITICAL: 25,
}
PER_WORDS = 1000

# The flags that show a passage's judge errors, and the categories each one cites.
FLAG_CATEGORIES: dict[str, frozenset[ErrorCategory]] = {
    FlagCode.LOW_MEANING.value: frozenset(ACCURACY_CATEGORIES),
    FlagCode.STYLE_DRIFT.value: frozenset(ErrorCategory) - ACCURACY_CATEGORIES,
    FlagCode.POSSIBLE_OMISSION.value: frozenset({ErrorCategory.OMISSION}),
    FlagCode.NOT_A_TRANSLATION.value: frozenset({ErrorCategory.NOT_A_TRANSLATION}),
}


@dataclass(frozen=True)
class Passage:
    words: int  # source words
    errors: Sequence[JudgeError] | None  # None: the judge never saw it
    dismissed: frozenset[ErrorCategory] = frozenset()  # categories marked "not a problem"
    carried: bool = False  # kept from an earlier version of the file (CGL-244)


def dismissed_categories(codes: Iterable[str]) -> frozenset[ErrorCategory]:
    """The error categories cited by a passage's dismissed flags, given their codes."""
    return frozenset(c for code in codes for c in FLAG_CATEGORIES.get(code, ()))


def tally(passages: Iterable[Passage]) -> QualityScorecard:
    counts: Counter[tuple[ErrorCategory, ErrorSeverity]] = Counter()
    total = judged = words = dismissed = carried = 0
    for p in passages:
        total += 1
        if p.carried:
            carried += 1
            continue
        if p.errors is None:
            continue
        judged += 1
        words += p.words
        for e in p.errors:
            if e.category in p.dismissed:
                dismissed += 1
            else:
                counts[e.category, e.severity] += 1
    by_severity = {
        s: sum(n for (_, severity), n in counts.items() if severity is s) for s in ErrorSeverity
    }
    penalty = sum(SEVERITY_MULTIPLIERS[s] * n for s, n in by_severity.items()) if judged else None
    return QualityScorecard(
        passages=total,
        judged=judged,
        not_checked=total - judged - carried,
        carried=carried,
        judged_words=words,
        errors=[
            CategoryErrors(
                category=c,
                minor=counts[c, ErrorSeverity.MINOR],
                major=counts[c, ErrorSeverity.MAJOR],
                critical=counts[c, ErrorSeverity.CRITICAL],
            )
            for c in ErrorCategory
        ],
        minor=by_severity[ErrorSeverity.MINOR],
        major=by_severity[ErrorSeverity.MAJOR],
        critical=by_severity[ErrorSeverity.CRITICAL],
        dismissed=dismissed,
        penalty_total=penalty,
        penalty_per_1000_words=(
            None if penalty is None or not words else penalty * PER_WORDS / words
        ),
    )


def report_scorecard(report: Report) -> QualityScorecard:
    """The scorecard of a finished run's report (`coglossa bench run`)."""
    words = [count_words(seg.text) for seg in report.segments]
    at = {seg.id: i for i, seg in enumerate(report.segments)}
    return tally(
        Passage(
            words=sum(words[at[span.start] : at[span.end] + 1]),
            errors=span.judge_errors,
            dismissed=dismissed_categories(
                f.code for f in span.flags if f.status is FlagStatus.DISMISSED
            ),
            carried=span.carried_from is not None,
        )
        for span in report.spans
    )
