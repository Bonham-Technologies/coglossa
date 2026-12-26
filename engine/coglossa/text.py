"""Text that every layer can store and export: XML 1.0 (DOCX) and Postgres refuse some
characters that documents, model replies and pasted edits can carry."""

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from coglossa.schema import Guide

_LINE_BREAKS = str.maketrans({"\x0b": "\n", "\x0c": "\n"})  # vertical tab, form feed
# NUL and the other C0 controls except tab, line feed and carriage return; the two
# non-characters U+FFFE and U+FFFF; lone surrogates.
_ILLEGAL = re.compile("[\x00-\x08\x0e-\x1f￾￿\ud800-\udfff]")


_LONE_SURROGATES = re.compile("[\ud800-\udfff]")


def drop_lone_surrogates(text: str) -> str:
    """`text` without lone surrogates (CGL-220): a badly decoded file can carry them, and they
    cannot be encoded as UTF-8 for Postgres or a download. Ingest and the store use this; it is
    the rule `clean_text` applies as part of its wider one."""
    return _LONE_SURROGATES.sub("", text)


def clean_text(text: str) -> str:
    """`text` with vertical tabs and form feeds as line breaks and every character XML 1.0
    forbids removed; tabs, line feeds and carriage returns stay."""
    return _ILLEGAL.sub("", text.translate(_LINE_BREAKS))


def tidy_instructions(text: str) -> str:
    """The set's instructions for the translators as they are kept (CGL-284): cleaned, with one
    kind of line break and no blank edges. Nothing changes them after this."""
    return clean_text(text).replace("\r\n", "\n").strip()


def entry_key(text: str) -> str:
    """The key that matches a guide term or name: trimmed and casefolded, so "Anna " and
    "anna" are one entry wherever entries are matched or merged."""
    return text.strip().casefold()


def clean_guide(guide: "Guide") -> "Guide":
    """`guide` with every text field cleaned: people paste guides from documents too."""
    return type(guide).model_validate(_clean(guide.model_dump()))


def _clean(value: object) -> object:
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    return value


# A cell starting with one of these is a formula to Excel, LibreOffice and Google Sheets.
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def csv_cell(text: str) -> str:
    """`text` as a spreadsheet shows it rather than runs it: a leading apostrophe defuses a
    cell that would start a formula (CSV injection). Used by every CSV download (CGL-112)."""
    return f"'{text}" if text.startswith(_FORMULA_START) else text


def read_csv_cell(text: str) -> str:
    """What a cell `csv_cell` defused held: without the apostrophe it added (CGL-150, for the
    glossary importer reading back a glossary download). An apostrophe before anything else is
    the text's own."""
    return text[1:] if text.startswith("'") and text[1:].startswith(_FORMULA_START) else text
