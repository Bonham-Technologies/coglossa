"""A translation made elsewhere, as a file of pairs (CGL-145): a TMX translation memory, or a
CSV or Excel (.xlsx) sheet with the original in one column and its translation in the next.
Each pair becomes one block holding the original, with its translation in the block's
provenance; a run of the file checks those translations instead of translating.

TMX: each translation unit gives the pair its variants in the two languages (`xml:lang`, or
`lang` in TMX 1.1), matched as the glossary import matches them: case-insensitively, a bare
language for a regional one and the other way round, never a sibling region. Inline codes
(`bpt`, `ept`, `ph`, `it`, `ut`) are left out of the text. The XML is read without a DTD,
entities or network access. A character named as in HTML (`&nbsp;`, `&eacute;`), as TMX files
naming the TMX DTD often have them, is read from a fixed table of those names; any other entity
in a pair's text refuses the file, rather than leave its text out.

CSV and Excel: the original in the first column and its translation in the second. A first row
of column names ("source, target", "id, original, translation", or the two languages, as codes
or English names) is a header: the original and the translation are the columns it names, in
any order and among other columns, and a header that doesn't name both is refused rather than
guessed. Excel: the first sheet. CSV: UTF-8 with or without a byte-order mark, or UTF-16 with
one, split on commas, semicolons or tabs, whichever the file uses.

A pair with no original or no translation is left out, and the document's notices count them.
A file with no pair in the two languages is refused with a plain message.

Every file is read as a stream, a translation unit or a row at a time, so memory stays small
whatever its size; a TMX unit over 2 MB or 10,000 elements is refused. `check_pairs`, which
the API runs before it stores an upload, reads only until it finds one pair in the two
languages; the worker's `read_pairs` reads it all."""

import codecs
import contextlib
import csv
import html.entities
import io
from collections.abc import Callable, Iterable, Iterator
from enum import Enum
from pathlib import Path

import openpyxl
from lxml import etree

from coglossa.glossary_import import (
    _SNIFF_CHARS,
    _TERM_WORDS,
    _TRANSLATION_WORDS,
    _UNUSED_WORDS,
    GlossaryFileError,
    _delimiter,
    _is_language,
    _names_language,
    _not_text,
    language_rank,
)
from coglossa.ingest.base import IngestError, check_office_file, error_reason, file_sha256
from coglossa.ingest.xlsx import _plain
from coglossa.languages import label
from coglossa.schema import Block, BlockKind, Provenance, SourceDocument
from coglossa.text import clean_text

PAIRS_FORMAT = "pairs"  # the document format of a file of pairs
TWO_FILES_FORMAT = "two_files"  # an original and its translation, uploaded as two files (CGL-285)
# the formats that hold a translation made outside Coglossa, in its own two languages only
ELSEWHERE_FORMATS = (PAIRS_FORMAT, TWO_FILES_FORMAT)
PAIR_EXTENSIONS = (".tmx", ".csv", ".xlsx")
_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
_CODES = frozenset({"bpt", "ept", "ph", "it", "ut"})  # TMX inline codes: never text
# header cells that name the original's column and the translation's, as the glossary import
# reads them, and those that name neither
_SOURCE_WORDS = _TERM_WORDS | {"original", "original text", "source language"}
_TARGET_WORDS = _TRANSLATION_WORDS | {"translated text", "target language"}
_LABELS = _SOURCE_WORDS | _TARGET_WORDS | _UNUSED_WORDS
_CHUNK = 1 << 16  # bytes read at a time when a CSV file's bad character is looked for
_TMX_CHUNK = 1 << 16  # bytes of a TMX file parsed at a time
# A translation unit is held whole until it ends, so one past these is refused as soon as it is,
# closed or not. Real units hold a few KB and a few dozen elements; 2 MB still takes a pair of
# two cells as long as a CSV cell can be (the csv module's 131,072 characters) in any script,
# 4 bytes a character, and 10,000 elements and character names (the costly part: about 150
# bytes each in the tree) hold a unit to a few MB whatever it is made of.
_MAX_UNIT_BYTES = 2 << 20
_MAX_UNIT_NODES = 10_000


class PairsError(IngestError):
    """The file of pairs cannot be checked; the message is plain."""


class _SheetError(PairsError):
    """A problem in a CSV or Excel file; read_pairs puts the file's name in front of it."""


def made_elsewhere(fmt: str) -> bool:
    """Whether a document of this format holds a translation made outside Coglossa."""
    return fmt in ELSEWHERE_FORMATS


def is_pairs_file(name: str) -> bool:
    return Path(name).suffix.lower() in PAIR_EXTENSIONS


def same_language(a: str, b: str) -> bool:
    return a.strip().casefold().replace("_", "-") == b.strip().casefold().replace("_", "-")


Pair = tuple[str, str, str]  # original, translation, where it is in the file


class Skipped(Enum):
    """Why a TMX unit gave no pair (CGL-92 counts them apart; `read_pairs` counts them all)."""

    OTHER_LANGUAGES = "other_languages"  # no variant in one of the two languages
    EMPTY = "empty"  # both there, but one has no text


def read_pairs(
    path: Path, *, source_lang: str, target_lang: str, name: str | None = None
) -> SourceDocument:
    """The pairs of `path` in `source_lang` and `target_lang`. `name`: the file's name in
    messages (an upload is stored under a safe name of its own)."""
    shown = name or path.name
    pairs: list[Pair] = []
    skipped = 0
    with contextlib.closing(_each_pair(path, shown, source_lang, target_lang)) as each:
        for pair in each:
            if isinstance(pair, tuple):
                pairs.append(pair)
            else:
                skipped += 1
    if not pairs:
        raise _no_pairs(shown)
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


def check_pairs(path: Path, *, source_lang: str, target_lang: str, name: str | None = None) -> None:
    """Refuses, as `read_pairs` would, a file with no pair in `source_lang` and `target_lang`,
    reading it only until it finds one: the API checks an upload with this before storing it,
    in little memory and time whatever the file's size. A fault further on is the worker's to
    find, when its full read fails the run with a plain message."""
    shown = name or path.name
    with contextlib.closing(_each_pair(path, shown, source_lang, target_lang)) as each:
        if any(isinstance(pair, tuple) for pair in each):
            return
    raise _no_pairs(shown)


def _no_pairs(shown: str) -> PairsError:
    return PairsError(
        f"{shown} has no pairs to check: each one needs the original and its translation"
    )


def tmx_units(
    path: Path, *, source_lang: str, target_lang: str, name: str | None = None
) -> Iterator[Pair | Skipped]:
    """The pairs of a TMX file in the two languages as it is read, and why each other unit gave
    none (CGL-92's memory import). Refused as `read_pairs` refuses it: a file that is not TMX,
    with no pair in the two languages, or with a unit too large or an unknown entity."""
    shown = name or path.name
    if (Path(shown).suffix.lower() or path.suffix.lower()) != ".tmx":
        raise PairsError(f"{shown} is not a TMX file: choose a translation memory saved as TMX")
    for unit in _each_pair(path, shown, source_lang, target_lang):
        assert unit is not None  # only a sheet's rows are None
        yield unit


def _each_pair(
    path: Path, shown: str, source_lang: str, target_lang: str
) -> Iterator[Pair | Skipped | None]:
    """The file's pairs as it is read; for each one left out, why (TMX) or None (a sheet)."""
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
            yield from _tmx_pairs(path, shown, source_lang, target_lang)
        else:
            rows = _xlsx_rows(path, shown) if ext == ".xlsx" else _csv_rows(path)
            yield from _table_pairs(rows, source_lang, target_lang)
    except (GlossaryFileError, _SheetError) as e:  # GlossaryFileError: its CSV decoding
        raise PairsError(f"{shown}: {e}") from e
    except OSError as e:
        message = f"{shown} cannot be read: {e.strerror or e}"
        raise PairsError(message, retryable=True) from e  # the disk, not the file (CGL-170)


def _left_out(skipped: int) -> list[str]:
    if not skipped:
        return []
    what = "1 pair was" if skipped == 1 else f"{skipped:,} pairs were"
    return [f"{what} left out because the original or its translation is missing or empty."]


def _cell(value: object) -> str:
    return clean_text("" if value is None else str(value)).strip()


# TMX ---------------------------------------------------------------------------------------


class _UnitTooLarge(Exception):
    """The translation unit being read is past a limit; the message says which."""


class _UnknownEntity(Exception):
    """An entity in a pair's text that is not an HTML character name."""


def _seg_text(el: etree._Element) -> str:
    """The text of a TMX `seg` (or `hi`), without its inline codes. The parser leaves an entity
    it has no declaration for (the DTD is never read) as a reference: one that HTML names is
    read as its character, any other is refused."""
    parts = [el.text or ""]
    for child in el:
        if child.tag is etree.Entity:
            char = html.entities.html5.get(f"{child.name};")
            if char is None:
                raise _UnknownEntity(f"&{child.name};")
            parts.append(char)
        elif isinstance(child.tag, str) and etree.QName(child).localname not in _CODES:
            parts.append(_seg_text(child))
        parts.append(child.tail or "")
    return "".join(parts)


def _check_root(root: etree._Element, name: str) -> None:
    dtd = root.getroottree().docinfo.internalDTD
    if dtd is not None and any(True for _ in dtd.iterentities()):
        raise PairsError(f"{name} declares its own XML entities, which Coglossa does not read")
    if not isinstance(root.tag, str) or etree.QName(root).localname != "tmx":
        raise PairsError(f"{name} is not a TMX file: it has no <tmx> element")


def _is_unit(tag: object) -> bool:
    return isinstance(tag, str) and (tag == "tu" or tag.endswith("}tu"))


def _best(variants: list[tuple[str, etree._Element]], wanted: str) -> etree._Element | None:
    ranked = [
        (rank, i, el)
        for i, (code, el) in enumerate(variants)
        if (rank := language_rank(code, wanted)) is not None
    ]
    return min(ranked, key=lambda r: (r[0], r[1]))[2] if ranked else None


def _trim(open_elements: list[etree._Element]) -> None:
    """Drops what the tree holds outside the unit being read: of each element still open
    outside a unit, every child but the last (the one still being read, or the last one read)
    and the text before them. Elements, entity references and text with no end event between
    them are dropped too, so the tree never holds more than one chunk and one unit."""
    for el in open_elements:
        if len(el) > 1:
            del el[:-1]
        if len(el):
            el.text = None


def _tmx_root_and_units(f: io.BufferedReader) -> Iterator[etree._Element]:
    """The file's root element once it starts, then each unit once read (a unit inside a unit
    is part of it), the tree trimmed after each chunk. A unit is kept whole until it ends, so
    after each chunk the one being read is measured, and refused (`_UnitTooLarge`) once more
    than `_MAX_UNIT_BYTES` were read into it or it holds more than `_MAX_UNIT_NODES` nodes. The
    parser reads no DTD, entities or network, and refuses very deep trees and huge text nodes;
    one per file, as files are read in worker threads and a parser is not thread-safe."""
    etree.clear_error_log()  # this thread's: what is logged from here on is this file's
    parser = etree.XMLPullParser(
        events=("start", "end"),
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        huge_tree=False,
        remove_comments=True,
        remove_pis=True,
    )
    root = None
    open_elements: list[etree._Element] = []  # open outside a unit, the root first
    in_unit = 0  # how deep in a unit the parser is, 0 outside one
    unit: etree._Element | None = None  # the unit being read
    unit_bytes = 0  # bytes read into it, after the chunk it starts in
    chunks = iter(lambda: f.read(_TMX_CHUNK), b"")
    while True:
        chunk = next(chunks, None)
        error: etree.XMLSyntaxError | None = None
        try:
            parser.feed(chunk) if chunk is not None else parser.close()
        except etree.XMLSyntaxError as e:
            error = e  # the events before it come first
        for event, el in parser.read_events():
            if event == "start":
                if root is None:
                    root = el
                    yield el
                if in_unit or _is_unit(el.tag):
                    if not in_unit:
                        # the chunk it starts in is not all its own: not counted
                        unit, unit_bytes = el, -len(chunk or b"")
                    in_unit += 1
                else:
                    open_elements.append(el)
                continue
            if in_unit:
                in_unit -= 1
                if in_unit:
                    continue
                yield el
            else:
                open_elements.pop()
            el.clear()  # a unit once read, or an element outside one
        if error is not None:
            raise error
        if chunk is None:
            return
        if in_unit:
            assert unit is not None  # set when the unit started
            unit_bytes += len(chunk)
            if unit_bytes > _MAX_UNIT_BYTES:
                raise _UnitTooLarge(f"more than {_MAX_UNIT_BYTES / (1 << 20):g} MB")
            if sum(1 for _ in unit.iter()) > _MAX_UNIT_NODES:
                raise _UnitTooLarge(f"more than {_MAX_UNIT_NODES:,} elements")
        _trim(open_elements)


def _tmx_pairs(
    path: Path, name: str, source_lang: str, target_lang: str
) -> Iterator[Pair | Skipped]:
    """Unit by unit, each dropped once read, and nothing kept outside them: a large memory, or
    a file holding other things, never becomes one tree."""
    units = 0
    seen: dict[str, str] = {}  # the languages the file has, for a message
    both = False
    with path.open("rb") as f:
        try:
            for el in _tmx_root_and_units(f):
                if el.getparent() is None:
                    _check_root(el, name)
                    continue
                units += 1
                variants: list[tuple[str, etree._Element]] = []
                for tuv in el.iterchildren("{*}tuv"):
                    code = tuv.get(_XML_LANG) or tuv.get("lang")
                    if code:
                        seen.setdefault(code.casefold(), code)
                        variants.append((code, tuv))
                source, target = _best(variants, source_lang), _best(variants, target_lang)
                paired = source is not None and target is not None and source is not target
                try:
                    texts = [
                        _cell(_seg_text(seg)) if (seg := v.find("{*}seg")) is not None else ""
                        for v in (source, target)
                        if v is not None
                    ]
                except _UnknownEntity as e:
                    raise PairsError(
                        f"{name}: translation unit {units} uses {e}, which is not a character "
                        "Coglossa knows: write the character itself"
                    ) from None
                both = both or paired
                if not paired:
                    yield Skipped.OTHER_LANGUAGES
                elif not all(texts):
                    yield Skipped.EMPTY
                else:
                    yield (texts[0], texts[1], f"translation unit {units}")
        except _UnitTooLarge as e:
            raise PairsError(
                f"{name}: translation unit {units + 1} is too large to check ({e}): split it "
                "into smaller units"
            ) from None
        except etree.XMLSyntaxError as e:
            # the fatal error is the cause: lxml can raise with a generic "no element found"
            # (an entity no DOCTYPE could name) or an earlier error it went on from
            fatal = e.error_log.filter_from_fatals()
            line, msg = (fatal[-1].line, fatal[-1].message) if fatal else (e.lineno, e.msg)
            raise PairsError(
                f"{name} is not a TMX file Coglossa can read (line {line or 1}: {msg})"
            ) from e
    if not units:
        raise PairsError(f"{name} has no translation units (<tu>) in it")
    if not both:
        found = ", ".join(label(c) for c in sorted(seen.values(), key=str.casefold)) or "none"
        raise PairsError(
            f"{name} has no pairs in {label(source_lang)} and {label(target_lang)}: the "
            f"languages in it are {found}"
        )


# CSV and Excel -----------------------------------------------------------------------------


def _csv_rows(path: Path) -> Iterator[tuple[str, list[str]]]:
    with path.open("rb") as raw:
        utf16 = raw.read(2) in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)
        raw.seek(0)
        text = io.TextIOWrapper(raw, encoding="utf-16" if utf16 else "utf-8-sig", newline="")
        try:
            delimiter = _delimiter(text.read(_SNIFF_CHARS))
            text.seek(0)
            reader = csv.reader(text, delimiter=delimiter, strict=True)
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
        except UnicodeDecodeError as e:
            raise _not_text(_bad_line(path, utf16)) from e


def _bad_line(path: Path, utf16: bool) -> int:
    """The line of the first bytes that aren't text in the file's encoding. The text is read in
    chunks, so where in a line a decoding error arises is not known until it is looked for."""
    count: Callable[[bytes], int]
    with path.open("rb") as f:
        if utf16:
            order = "utf-16-le" if f.read(2) == codecs.BOM_UTF16_LE else "utf-16-be"
            f.seek(0)
            decoder = codecs.getincrementaldecoder("utf-16")()

            def count(b: bytes) -> int:
                return b.decode(order, errors="replace").count("\n")
        else:
            decoder = codecs.getincrementaldecoder("utf-8")()

            def count(b: bytes) -> int:
                return b.count(b"\n")

        line = 1
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            try:
                decoder.decode(chunk)
            except UnicodeDecodeError as e:
                return line + count(chunk[: e.start])
            line += count(chunk)
    return line  # the file ends inside a character


def _xlsx_rows(path: Path, name: str) -> Iterator[tuple[str, list[str]]]:
    try:
        check_office_file(path, "Excel", ".xlsx")  # passwords, zip bombs (CGL-110, CGL-132)
    except IngestError as e:
        raise PairsError(str(e).replace(path.name, name)) from e
    # read-only: the sheet's rows are read one at a time, never loaded whole
    rows: Iterator[tuple[int, tuple[object, ...]]] | None = None
    try:
        workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception as e:  # openpyxl raises several unrelated types for bad files
        raise _not_excel(name, e) from e
    try:
        while True:
            try:
                if rows is None:
                    sheet = workbook.worksheets[0]
                    sheet.reset_dimensions()  # its recorded size can be far larger than its cells
                    rows = enumerate(sheet.iter_rows(values_only=True), start=1)
                number, values = next(rows)
            except StopIteration:
                return
            except Exception as e:  # rows are parsed as they are read
                raise _not_excel(name, e) from e
            yield f"row {number}", [_xlsx_cell(v) for v in values]
    finally:
        workbook.close()


def _not_excel(name: str, e: Exception) -> PairsError:
    return PairsError(f"{name} is not a readable Excel file ({error_reason(e)})")


def _xlsx_cell(value: object) -> str:
    # a line break Excel writes as `_x000D_` is read as the Excel ingestor reads it
    return _cell(_plain(value) if isinstance(value, str) else value)


def _header(cells: list[str], source_lang: str, target_lang: str) -> tuple[int, int] | None:
    """The original's and the translation's columns when `cells` is a header row, None when it
    is not: a header's first two cells are column names, words or languages. The columns are
    found by name, a word ("source", "translation"…) before a language, so a column of ids
    ("id" is also Indonesian) is never taken for one; a header that doesn't name both columns
    is refused rather than guessed."""
    folded = [c.casefold() for c in cells]
    if len(folded) < 2 or not all(c in _LABELS or _is_language(c) for c in folded[:2]):
        return None

    def column(found: Callable[[str], bool], other: int | None = None) -> int | None:
        return next((i for i, c in enumerate(folded) if i != other and found(c)), None)

    target = column(lambda c: c in _TARGET_WORDS)
    if target is None:
        target = column(lambda c: _names_language(c, target_lang))
    source = column(lambda c: c in _SOURCE_WORDS, target)
    if source is None:
        source = column(lambda c: _names_language(c, source_lang), target)
    if source is not None and target is not None:
        return source, target
    headed = [f"“{c}”" for c in cells if c]
    headed_as = f"{', '.join(headed[:-1])} and {headed[-1]}"
    if source is None and target is None:
        raise _SheetError(
            f"the columns are headed {headed_as}, not {label(source_lang)} and {label(target_lang)}"
        )
    what, word = (
        (f"original in {label(source_lang)}", "source")
        if source is None
        else (f"translation in {label(target_lang)}", "target")
    )
    raise _SheetError(
        f"the columns are headed {headed_as}: none of them is the {what}. Head that column "
        f"“{word}”, or with its language"
    )


def _table_pairs(
    rows: Iterable[tuple[str, list[str]]], source_lang: str, target_lang: str
) -> Iterator[Pair | None]:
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
        yield (original, translation, where) if original and translation else None
