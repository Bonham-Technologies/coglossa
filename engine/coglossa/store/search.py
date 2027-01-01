"""Finding a word or phrase in texts the database holds, ignoring case and accents (CGL-151): the
rules the search of passages (`store.review`) and of past translations (`store.memory`) share."""

import re
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import ColumnElement, func, literal, literal_column
from sqlalchemy import text as sql_text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

# Longest search, in characters.
MAX_SEARCH = 200
# The combining accents a search ignores (Latin, Greek, Cyrillic diacritics): never the vowel
# signs of Indic or other scripts, which change the letter.
_MARKS = ((0x0300, 0x036F), (0x1AB0, 0x1AFF), (0x1DC0, 0x1DFF), (0x20D0, 0x20FF), (0xFE20, 0xFE2F))
_MARKS_SQL = "[" + "".join(f"\\u{a:04x}-\\u{b:04x}" for a, b in _MARKS) + "]"
_MARKS_RE = re.compile("[" + "".join(f"{chr(a)}-{chr(b)}" for a, b in _MARKS) + "]")


def _fold_python(text: str) -> str:
    """The Python side of `fold`, used only to tell whether a search has anything to find."""
    return _MARKS_RE.sub("", unicodedata.normalize("NFKD", text)).lower().replace("ς", "σ")


# What a database text value cannot hold: NUL, and halves of a UTF-16 pair standing alone.
_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")


class InvalidSearchError(ValueError):
    """A search holding a character no text can hold (_UNSTORABLE). The message never quotes it."""


def check_storable(text: str | None) -> None:
    if text is not None and _UNSTORABLE.search(text):
        raise InvalidSearchError(
            "a search can't hold a NUL character or half of a UTF-16 surrogate pair"
        )


def search_needle(text: str | None) -> str | None:
    """The search as typed, without the spaces around it; None when nothing is left to find once
    accents and spaces are set aside (no search at all). InvalidSearchError for a search no text
    can hold."""
    check_storable(text)
    if text is None or not _fold_python(text).strip():
        return None
    return text.strip()


def fold(value: Any) -> ColumnElement[str]:
    """Compatibility forms decomposed (ﬁ: fi), accents dropped, then lower case (the database's
    ctype: a UTF-8 database with a non-C ctype folds every script, as the shipped image does),
    with Greek's final sigma as any other."""
    decomposed = func.normalize(value, literal_column("NFKD"))
    lower = func.lower(func.regexp_replace(decomposed, _MARKS_SQL, "", "g"))
    return func.translate(lower, "ς", "σ")


def folded_needle(needle: str) -> ColumnElement[str]:
    """What `fold`ed texts are searched for (`search_needle`'s text)."""
    return func.btrim(fold(literal(needle)))


class _HiddenDriverError(Exception):
    """Stands in for the driver's error of a failed search: its class and SQLSTATE only."""

    def __init__(self, error: BaseException) -> None:
        self.sqlstate = getattr(error, "sqlstate", None)
        super().__init__(f"{type(error).__name__} (SQLSTATE {self.sqlstate or 'unknown'})")


@contextmanager
def kept_private(needle: str | None) -> Iterator[None]:
    """CGL-151: what a person searches for stays out of the server log. A failed statement's
    error carries the statement, its bound parameters (the search) and the driver's message,
    which may quote a parameter too; a search's error is raised again as the same kind of error
    (so a lost connection still answers 503) with none of them and no chained original."""
    if needle is None:
        yield
        return
    try:
        yield
    except DBAPIError as e:
        hidden = type(e)(
            None,
            None,
            _HiddenDriverError(e.orig),
            connection_invalidated=e.connection_invalidated,
        )
        raise hidden from None


async def without_jit(s: AsyncSession, needle: str | None) -> None:
    """A search folds every passage's text through subqueries, which the planner prices high
    enough to compile the query first; compiling costs far more than the search on a file of
    thousands of passages. For this transaction only."""
    if needle is not None:
        await s.execute(sql_text("SET LOCAL jit = off"))
