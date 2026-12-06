"""A translation made elsewhere, as a file of pairs (CGL-145): a TMX translation memory, or a
CSV or Excel (.xlsx) sheet with the original in one column and its translation in the next.
Each pair becomes one block holding the original, with its translation in the block's
provenance; a run of the file checks those translations instead of translating.

TMX: each translation unit gives the pair its variants in the two languages (`xml:lang`, or
`lang` in TMX 1.1), matched as the glossary import matches them: case-insensitively, a bare
language for a regional one and the other way round, never a sibling region. Inline codes
(`bpt`, `ept`, `ph`, `it`, `ut`) are left out of the text. The XML is read without a DTD,
entities or network access.

CSV and Excel: the original in the first column and its translation in the second. A first row
that names the columns ("source, target", "original, translation", or the two languages, as
codes or English names, in either order) is a header and is skipped; a header that names two
other languages is refused. Excel: the first sheet. CSV: UTF-8 with or without a byte-order
mark, or UTF-16 with one, split on commas, semicolons or tabs, whichever the file uses.

A pair with no original or no translation is left out, and the document's notices count them.
A file with no pair in the two languages is refused with a plain message."""

import csv
import io
from collections.abc import Iterable, Iterator
from pathlib import Path

import openpyxl
from lxml import etree

from coglossa.glossary_import import (
    GlossaryFileError,
    _decode,
    _delimiter,
    _is_language,
    _names_language,
    language_rank,
)
from coglossa.ingest.base import IngestError, check_office_file, error_reason, file_sha256
from coglossa.ingest.xlsx import _plain
from coglossa.languages import label
from coglossa.schema import Block, BlockKind, Provenance, SourceDocument
from coglossa.text import clean_text

PAIRS_FORMAT = "pairs"  # the document format of a file of pairs
PAIR_EXTENSIONS = (".tmx", ".csv", ".xlsx")
_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
_CODES = frozenset({"bpt", "ept", "ph", "it", "ut"})  # TMX inline codes: never text
_SOURCE_WORDS = frozenset(
    {"source", "source text", "original", "original text", "term", "source language"}
)
_TARGET_WORDS = frozenset(
    {"target", "target text", "translation", "translated text", "target language"}
)


class PairsError(IngestError):
    """The file of pairs cannot be checked; the message is plain."""


class _SheetError(PairsError):
    """A problem in a CSV or Excel file; read_pairs puts the file's name in front of it."""


def made_elsewhere(fmt: str) -> bool:
    """Whether a document of this format holds a translation made outside Coglossa."""
    return fmt == PAIRS_FORMAT


def is_pairs_file(name: str) -> bool:
    return Path(name).suffix.lower() in PAIR_EXTENSIONS


def same_language(a: str, b: str) -> bool:
    return a.strip().casefold().replace("_", "-") == b.strip().casefold().replace("_", "-")


Pair = tuple[str, str, str]  # original, translation, where it is in the file


def read_pairs(
    path: Path, *, source_lang: str, target_lang: str, name: str | None = None
) -> SourceDocument:
    """The pairs of `path` in `source_lang` and `target_lang`. `name`: the file's name in
    messages (an upload is stored under a safe name of its own)."""
    shown = name or path.name
    ext = Path(shown).suffix.lower() or path.suffix.lower()
    if ext not in PAIR_EXTENSIONS:
        raise PairsError(
            f"{shown} is not a file of translations Coglossa can check: choose a TMX file, "
            "or a CSV or Excel file with the original in one column and its translation in "
            "the next"
        )
    if same_language(source_lang, target_lang):
        raise PairsError("the original and the translation can't be in the same language")
    try:
        if ext == ".tmx":
            pairs, skipped = _tmx_pairs(path.read_bytes(), shown, source_lang, target_lang)
        else:
            rows = _xlsx_rows(path, shown) if ext == ".xlsx" else _csv_rows(path.read_bytes())
            pairs, skipped = _table_pairs(rows, source_lang, target_lang)
    except (GlossaryFileError, _SheetError) as e:  # GlossaryFileError: its CSV decoding
        raise PairsError(f"{shown}: {e}") from e
    except OSError as e:
        raise PairsError(f"{shown} cannot be read: {e.strerror or e}") from e
    if not pairs:
        raise PairsError(
            f"{shown} has no pairs to check: each one needs the original and its translation"
        )
    blocks = [
        Block(
            id=f"b{i + 1}",
            kind=BlockKind.PARAGRAPH,
            text=original,
            provenance=Provenance(
                source_path=str(path), index=i, locator=where, translation=translation
            ),
        )
        for i, (original, translation, where) in enumerate(pairs)
    ]
    return SourceDocument(
        source_path=str(path),
        format=PAIRS_FORMAT,
        sha256=file_sha256(path),
        blocks=blocks,
        notices=_left_out(skipped),
    )


def _left_out(skipped: int) -> list[str]:
    if not skipped:
        return []
    what = "1 pair was" if skipped == 1 else f"{skipped:,} pairs were"
    return [f"{what} left out because the original or its translation is missing or empty."]


def _cell(value: object) -> str:
    return clean_text("" if value is None else str(value)).strip()


# TMX ---------------------------------------------------------------------------------------


def _seg_text(el: etree._Element) -> str:
    """The text of a TMX `seg` (or `hi`), without its inline codes."""
    parts = [el.text or ""]
    for child in el:
        if isinstance(child.tag, str) and etree.QName(child).localname not in _CODES:
            parts.append(_seg_text(child))
        parts.append(child.tail or "")
    return "".join(parts)


def _read_tmx(data: bytes, name: str) -> etree._Element:
    # A parser per file: files are read in worker threads, and a parser is not thread-safe.
    parser = etree.XMLParser(
        resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False
    )
    try:
        root = etree.fromstring(data, parser=parser)
    except etree.XMLSyntaxError as e:
        raise PairsError(
            f"{name} is not a TMX file Coglossa can read (line {e.lineno or 1}: {e.msg})"
        ) from e
    dtd = root.getroottree().docinfo.internalDTD
    if dtd is not None and any(True for _ in dtd.iterentities()):
        raise PairsError(f"{name} declares its own XML entities, which Coglossa does not read")
    if not isinstance(root.tag, str) or etree.QName(root).localname != "tmx":
        raise PairsError(f"{name} is not a TMX file: it has no <tmx> element")
    return root


def _best(variants: list[tuple[str, etree._Element]], wanted: str) -> etree._Element | None:
    ranked = [
        (rank, i, el)
        for i, (code, el) in enumerate(variants)
        if (rank := language_rank(code, wanted)) is not None
    ]
    return min(ranked, key=lambda r: (r[0], r[1]))[2] if ranked else None


def _tmx_pairs(
    data: bytes, name: str, source_lang: str, target_lang: str
) -> tuple[list[Pair], int]:
    root = _read_tmx(data, name)
    pairs: list[Pair] = []
    skipped = units = 0
    seen: dict[str, str] = {}  # the languages the file has, for a message
    both = False
    for number, tu in enumerate(root.iter("{*}tu"), start=1):
        units += 1
        variants: list[tuple[str, etree._Element]] = []
        for tuv in tu.iterchildren("{*}tuv"):
            code = tuv.get(_XML_LANG) or tuv.get("lang")
            if code:
                seen.setdefault(code.casefold(), code)
                variants.append((code, tuv))
        source, target = _best(variants, source_lang), _best(variants, target_lang)
        both = both or (source is not None and target is not None and source is not target)
        texts = [
            _cell(_seg_text(seg)) if (seg := v.find("{*}seg")) is not None else ""
            for v in (source, target)
            if v is not None
        ]
        if source is None or target is None or source is target or not all(texts):
            skipped += 1
            continue
        pairs.append((texts[0], texts[1], f"translation unit {number}"))
    if not units:
        raise PairsError(f"{name} has no translation units (<tu>) in it")
    if not both:
        found = ", ".join(label(c) for c in sorted(seen.values(), key=str.casefold)) or "none"
        raise PairsError(
            f"{name} has no pairs in {label(source_lang)} and {label(target_lang)}: the "
            f"languages in it are {found}"
        )
    return pairs, skipped


# CSV and Excel -----------------------------------------------------------------------------


def _csv_rows(data: bytes) -> Iterator[tuple[str, list[str]]]:
    text = _decode(data)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=_delimiter(text), strict=True)
    while True:
        try:
            row = next(reader)
        except StopIteration:
            return
        except csv.Error as e:
            raise _SheetError(
                f"line {reader.line_num} cannot be read ({error_reason(e)}): check its "
                "quotation marks"
            ) from e
        yield f"line {reader.line_num}", [_cell(c) for c in row]


def _xlsx_rows(path: Path, name: str) -> Iterator[tuple[str, list[str]]]:
    try:
        check_office_file(path, "Excel", ".xlsx")  # passwords, zip bombs (CGL-110, CGL-132)
    except IngestError as e:
        raise PairsError(str(e).replace(path.name, name)) from e
    try:
        workbook = openpyxl.load_workbook(path, data_only=True)
        sheet = workbook.worksheets[0]
        # the cells that exist, row by row: a sheet's recorded size can be far larger
        by_row: dict[int, dict[int, object]] = {}
        for (row, column), cell in sorted(sheet._cells.items()):
            by_row.setdefault(row, {})[column] = cell.value
    except Exception as e:  # openpyxl raises several unrelated types for bad files
        raise PairsError(f"{name} is not a readable Excel file ({error_reason(e)})") from e
    for row, cells in by_row.items():
        width = max(cells)
        yield f"row {row}", [_xlsx_cell(cells.get(c)) for c in range(1, width + 1)]


def _xlsx_cell(value: object) -> str:
    # a line break Excel writes as `_x000D_` is read as the Excel ingestor reads it
    return _cell(_plain(value) if isinstance(value, str) else value)


def _header(cells: list[str], source_lang: str, target_lang: str) -> tuple[int, int] | None:
    """The original's and the translation's columns when `cells` is a header row; None when it
    is not. A header that names two languages other than these is refused."""
    first = [c.casefold() for c in cells[:2]]
    words = _SOURCE_WORDS | _TARGET_WORDS
    if len(first) < 2 or not all(c in words or _is_language(c) for c in first):
        return None

    def names(cell: str, lang: str, said: frozenset[str]) -> bool:
        return cell in said or _names_language(cell, lang)

    a, b = first
    if names(a, source_lang, _SOURCE_WORDS) and names(b, target_lang, _TARGET_WORDS):
        return 0, 1
    if names(a, target_lang, _TARGET_WORDS) and names(b, source_lang, _SOURCE_WORDS):
        return 1, 0
    if all(_is_language(c) for c in first):
        raise _SheetError(
            f"the columns are headed “{cells[0]}” and “{cells[1]}”, not "
            f"{label(source_lang)} and {label(target_lang)}"
        )
    return 0, 1


def _table_pairs(
    rows: Iterable[tuple[str, list[str]]], source_lang: str, target_lang: str
) -> tuple[list[Pair], int]:
    pairs: list[Pair] = []
    skipped = 0
    columns: tuple[int, int] | None = None
    for where, cells in rows:
        if not any(cells):
            continue
        if columns is None:
            columns = _header(cells, source_lang, target_lang)
            if columns is not None:
                continue
            columns = (0, 1)
        original, translation = (cells[c] if c < len(cells) else "" for c in columns)
        if original and translation:
            pairs.append((original, translation, where))
        else:
            skipped += 1
    return pairs, skipped
