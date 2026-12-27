"""The JSON and RESX downloads (CGL-163): the software string file the run translated, with each
string's translation in its place.

JSON: every character outside the translated strings' quotes stays as it was (keys, numbers,
spacing, key order and escapes), so the file parses to the same shape; a translation is written
as JSON with its letters as they are (no \\u escapes) and every character JSON needs escaped.
RESX: each translated resource's `<value>` gets its translation, in a CDATA section when it was
in one; the XML declaration, the comments and spaces around `<root>` stay as they were, and
inside it the comments, CDATA sections, `xml:space`, other resources and the schema are kept
(an attribute's quotes, and the order of namespace declarations, may be written differently).
The file is written in the original's encoding and line breaks.

Each string keeps the spaces at its ends. A string with a part that was not translated keeps its
original text whole (CGL-277): a value is never left empty or cut short, and the run's notices
name it (`coglossa.export.kept`). A passage may not join two strings (the translate stage holds
each on its own); if one still does, the download is refused rather than written with a string's
translation inside another's."""

import hashlib
import json
import re
from collections.abc import Sequence
from typing import Any

from lxml import etree

from coglossa.export.kept import kept_blocks
from coglossa.export.office import ExportError, a_file, blocks_in_order, mismatch, translations
from coglossa.export.rows import source_name
from coglossa.ingest import jsonfile, resx
from coglossa.ingest.base import IngestError
from coglossa.ingest.strings import ends, translatable
from coglossa.schema import Block, Report
from coglossa.text import clean_text

JSON_APP, RESX_APP = "JSON", "RESX"
# What may come before the top element: spaces, processing instructions (the XML declaration
# among them) and comments. Each ends at its first "?>" or "-->", which it cannot hold.
_PROLOG = re.compile(r"(?:\s+|<\?.*?\?>|<!--.*?-->)*", re.DOTALL)
_XML_SPACE = " \t\r\n"


def _epilog_start(text: str, root: Any) -> int | None:
    """Where the text after the top element starts: the comments and processing instructions
    the tree has after it, and the spaces around them, read back from the end of the file.
    None when they are not found there as the tree has them."""
    end = len(text)
    for node in reversed(list(root.itersiblings())):
        while end and text[end - 1] in _XML_SPACE:
            end -= 1
        comment = node.tag is etree.Comment
        close, opening = ("-->", "<!--") if comment else ("?>", f"<?{node.target}")
        if not text.endswith(close, 0, end):  # pragma: no cover - the tree was read from it
            return None
        end = text.rfind(opening, 0, end - len(close))
        if end < 0:  # pragma: no cover - the tree was read from it
            return None
    while end and text[end - 1] in _XML_SPACE:
        end -= 1
    return end if text.endswith(">", 0, end) else None


def _check(report: Report, original: bytes, fmt: str, app: str) -> str:
    """The file's name. Refuses a run of another format, and a file that is not the one the
    run translated."""
    name = source_name(report).name
    if report.document.format != fmt:
        raise ExportError(f"only a translation of {a_file(app)} can be downloaded as one")
    if hashlib.sha256(original).hexdigest() != report.document.sha256:
        raise ExportError(f"the stored copy of {name} is not the file that was translated")
    return name


def string_translations(report: Report, app: str) -> dict[str, str]:
    """Each translated string's text by block id, cleaned of characters no file can hold; a
    string with a passage that has no translation, or with no text left, is not in it, so it keeps
    its original whole (CGL-277). A passage that joins two strings is refused, naming the string
    it ran into."""
    block_of = {seg.id: seg.block_id for seg in report.segments}
    order = [seg.id for seg in report.segments]
    position = {sid: i for i, sid in enumerate(order)}
    locators = {b.id: b.provenance.locator for b in report.blocks}
    for span in report.spans:
        covered = order[position[span.start] : position[span.end] + 1]
        joined = next((block_of[s] for s in covered if block_of[s] != block_of[span.start]), None)
        if joined is not None:
            raise ExportError(
                f"{source_name(report).name} could not be written back as {a_file(app)}: the "
                f"translation of {locators[joined]} was joined with the string before it"
            )
    kept = kept_blocks(report.blocks, report.segments, report.spans)
    cleaned = {i: clean_text(t.text) for i, t in translations(report, kept).items()}
    return {block_id: text for block_id, text in cleaned.items() if text.strip()}


def _in_place(original: str, text: str) -> str:
    """A string's new text: its translation with the original's spaces around it."""
    lead, _, trail = ends(original)
    return f"{lead}{text.strip()}{trail}"


def _matched(report: Report, locators: Sequence[str], app: str) -> list[Block]:
    blocks = blocks_in_order(report)
    if list(locators) != [b.provenance.locator for b in blocks]:
        raise mismatch(report, app)
    return blocks


def translated_json(report: Report, original: bytes) -> bytes:
    """The JSON file the run translated, with each string's translation in its quotes."""
    name = _check(report, original, jsonfile.FORMAT, JSON_APP)
    try:
        text, bom = jsonfile.decode(original, name)
        strings = jsonfile.read_strings(text, name)
    except IngestError as e:  # pragma: no cover - the file the run read
        raise ExportError(f"{name} could not be read again ({e})") from e
    found = [s for s in strings if translatable(ends(s.text)[1])]
    blocks = _matched(report, [s.locator for s in found], JSON_APP)
    texts = string_translations(report, JSON_APP)
    out: list[str] = []
    pos = 0
    for s, block in zip(found, blocks, strict=True):
        if block.id not in texts:
            continue  # not all of it was translated: it keeps its text
        new = _in_place(s.text, texts[block.id])
        out += [text[pos : s.start], json.dumps(new, ensure_ascii=False)]
        pos = s.end
    out.append(text[pos:])
    return (b"\xef\xbb\xbf" if bom else b"") + "".join(out).encode("utf-8")


def translated_resx(report: Report, original: bytes) -> bytes:
    """The RESX file the run translated, with each string resource's translation."""
    name = _check(report, original, resx.FORMAT, RESX_APP)
    try:
        tree, text, encoding = resx.parse(original, name)
    except IngestError as e:  # pragma: no cover - the file the run read
        raise ExportError(f"{name} could not be read again ({e})") from e
    found, _ = resx.resources(tree)
    blocks = _matched(report, [r.locator for r in found], RESX_APP)
    texts = string_translations(report, RESX_APP)
    for r, block in zip(found, blocks, strict=True):
        if block.id not in texts:
            continue
        new = _in_place(r.value.text, texts[block.id])
        cdata = b"<![CDATA[" in etree.tostring(r.value, with_tail=False)
        r.value.text = etree.CDATA(new) if cdata and "]]>" not in new else new
    start = _PROLOG.match(text).end()  # type: ignore[union-attr] # it matches nothing at worst
    end = _epilog_start(text, tree.getroot())
    if end is None or end <= start:  # a processing instruction holding "<?" and its name
        raise mismatch(report, RESX_APP)
    body = etree.tostring(tree.getroot(), encoding="unicode", with_tail=False)
    if "\r\n" in text[start:end]:  # XML reads every line break as \n; write them as they were
        body = body.replace("\n", "\r\n")
    return encoding.encode(text[:start] + body + text[end:])
