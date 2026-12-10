"""What the readers of software string files, JSON (`coglossa.ingest.jsonfile`) and .NET
RESX (`coglossa.ingest.resx`), share (CGL-163).

Each string is one block, marked `separate`: the strings of such a file are shown one at a
time, in any order, so no passage may join two of them (`coglossa.stages.translate`). A
block holds the string without the spaces at its ends, which its download puts back. A
string with no letter outside its placeholders, web and email addresses ("{0}", "%s",
"https://example.com", "00123") is not translated, so it cannot change.

Placeholders inside a string ({0}, {name}, %s, %1$s, ${x}, {{x}}) are checked by the literals
check like those of every other file (`coglossa.scoring.literals`); a .NET composite format
item with an alignment, such as {0,-10} or {1,8:N2}, which that check does not read, is
protected as text the translation must keep (CGL-111), one entry per occurrence.

The upload limit (`api.max_upload_mb`) applies to these files as to any other; a file read
from disk (the command line) is read only up to `MAX_STRING_FILE_BYTES`."""

import re
from pathlib import Path

from coglossa.ingest.base import IngestError
from coglossa.schema import Block, BlockKind, Provenance
from coglossa.scoring.literals import find_literals

# Far more than any real file of strings; a larger file is refused before it is read whole
MAX_STRING_FILE_BYTES = 64 * 1024 * 1024
# A .NET composite format item with an alignment: {0,-10}, {1, 8:N2}. Not inside escaped
# braces ({{0,5}} is text, and a placeholder of the literals check already)
_ALIGNED = re.compile(r"(?<!\{)\{\d+\s*,\s*-?\d+(?::[^{}\n]{0,40})?\}(?!\})")


def read_bounded(path: Path, kind: str) -> bytes:
    """The file's bytes, refused in plain words when it is larger than
    `MAX_STRING_FILE_BYTES`: at most one byte more than that is read."""
    with path.open("rb") as f:
        data = f.read(MAX_STRING_FILE_BYTES + 1)
    if len(data) > MAX_STRING_FILE_BYTES:
        raise IngestError(
            f"{path.name} is too large to translate as {kind} (more than "
            f"{MAX_STRING_FILE_BYTES // 2**20} MB); split it into smaller files and try again"
        )
    return data


def aligned_placeholders(text: str) -> list[str]:
    """The .NET format items with an alignment in `text`, one entry per occurrence."""
    return _ALIGNED.findall(text)


def translatable(text: str) -> bool:
    """Whether a string has a letter outside its placeholders and addresses."""
    rest = _ALIGNED.sub(" ", text)
    for literal in find_literals(rest):
        rest = rest.replace(literal.text, " ")
    return any(c.isalpha() for c in rest)


def ends(text: str) -> tuple[str, str, str]:
    """The spaces before a string's text, its text, and the spaces after it."""
    core = text.strip()
    if not core:
        return text, "", ""
    lead = text[: len(text) - len(text.lstrip())]
    return lead, core, text[len(lead) + len(core) :]


def string_block(source_path: str, index: int, text: str, locator: str) -> Block:
    """One string of the file as a block of its own."""
    return Block(
        id=f"b{index + 1}",
        kind=BlockKind.PARAGRAPH,
        text=text,
        provenance=Provenance(
            source_path=source_path,
            index=index,
            locator=locator,
            literals=aligned_placeholders(text),
            separate=True,
        ),
    )
