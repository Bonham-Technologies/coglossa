"""The quality scorecard (CGL-149): the errors the checking model (the judge) found, counted by
category and severity per file and per language of a set, with an MQM-style penalty per 1,000
source words. Read-only: there is no pass mark, and nothing here changes a score or a flag."""

from pydantic import BaseModel, Field

from coglossa.schema.translation import ErrorCategory


class CategoryErrors(BaseModel):
    """The errors of one category, by severity."""

    category: ErrorCategory
    minor: int
    major: int
    critical: int


class QualityScorecard(BaseModel):
    """The judge's errors over a set of passages, as the MQM Linear Calibrated Scoring Model
    counts them (Lommel, Gladkoff et al. 2024). The errors were found by the checking model, not
    by a human evaluation."""

    passages: int = Field(description="Passages in the translation.")
    judged: int = Field(description="Passages the checking model checked.")
    not_checked: int = Field(
        description="Passages the checking model never saw (no judge, it failed on them, or the "
        "passage was left as written); their errors are unknown, so they take no part in the "
        "penalty."
    )
    carried: int = Field(
        default=0,
        description="Passages kept from an earlier version of the file. The checking model "
        "checked them there, if at all, not in this translation: they are neither in `judged` "
        "nor in `not_checked`, and take no part in the penalty.",
    )
    judged_words: int = Field(
        description="Source words of the passages the checking model checked: the evaluation "
        "word count the penalty is divided by."
    )
    errors: list[CategoryErrors] = Field(
        description="One entry per error category, in a fixed order, with the errors still counted."
    )
    minor: int = Field(description="Minor errors counted, all categories.")
    major: int = Field(description="Major errors counted, all categories.")
    critical: int = Field(description="Critical errors counted, all categories.")
    dismissed: int = Field(
        description="Errors left out because a reviewer marked the flag that showed them "
        '"not a problem" (dismissed).'
    )
    penalty_total: int | None = Field(
        description="The sum of the counted errors' severity multipliers: minor 1, major 5, "
        "critical 25. Null when no passage was checked: never 0 for a translation nobody "
        "checked."
    )
    penalty_per_1000_words: float | None = Field(
        description="`penalty_total / judged_words * 1000`. Null when `penalty_total` is null "
        "or `judged_words` is 0."
    )


class RunScorecard(QualityScorecard):
    run_id: str
    filename: str
    target_lang: str


class LanguageScorecard(QualityScorecard):
    """One language of a set: the newest run of each file in that language, as the set page
    shows them, together and file by file. A file that a newer version replaces
    is left out."""

    target_lang: str
    files: list[RunScorecard] = Field(description="Each file's newest run in the language.")


class SetScorecard(BaseModel):
    project_id: str
    languages: list[LanguageScorecard] = Field(
        description="One entry per language of the set, in the set's order."
    )
