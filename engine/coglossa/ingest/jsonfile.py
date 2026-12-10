"""JSON string files (.json), such as an app's `en.json` (CGL-163).

Only the string values are read, in the order of the file: object keys, numbers, true, false,
null (and NaN or Infinity, which some tools write) are never part of a block, so they cannot
change, and neither can the file's shape. Each string value with a letter in it is one block
(`coglossa.ingest.strings`), whose locator is its JSON Pointer (RFC 6901), such as
"value at /menu/items/0/label". A key that appears twice in one object gives two strings with
the same locator; the download (`coglossa.export.strings`) finds each again by its order.

The download writes each translation in place of its string's quotes and leaves every other
character of the file as it was: spacing, key order, escapes and numbers as written. A JSON
file is UTF-8, as its standard says; a UTF-8 byte order mark is read and written back, and a
file saved as UTF-16 or UTF-32 is refused in plain words. A file nested too deeply, or with a
number too long to read, is refused too."""

import codecs
import json
import re
from dataclasses import dataclass
from pathlib import Path

from coglossa.ingest.base import IngestError, error_reason, file_sha256
from coglossa.ingest.strings import ends, read_bounded, string_block, translatable
from coglossa.schema import SourceDocument

FORMAT, EXTENSION = "json", ".json"
_WS = re.compile(r"[ \t\n\r]*")
# a number, true, false, null, NaN, Infinity or -Infinity: what a value that is not a string,
# an object or an array can be once the file has been read as JSON
_BARE = re.compile(r"[^ \t\n\r,:\[\]{}\"]+")
_WIDE_BOMS = (codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)


@dataclass(frozen=True)
class JsonString:
    """A string value: where its token (with its quotes) is in the text, and what it says."""

    start: int
    end: int
    text: str
    pointer: str

    @property
    def locator(self) -> str:
        return f"value at {self.pointer}" if self.pointer else "value at the top level"


def decode(data: bytes, name: str) -> tuple[str, bool]:
    """The file's text and whether it starts with a UTF-8 byte order mark."""
    if data.startswith(_WIDE_BOMS) or b"\x00" in data:
        # JSON text holds no NUL byte outside an escape: one is a sign of UTF-16 or UTF-32
        raise IngestError(f"{name} is saved as UTF-16 or UTF-32; re-save it as UTF-8 and try again")
    bom = data.startswith(codecs.BOM_UTF8)
    try:
        return data[len(codecs.BOM_UTF8) if bom else 0 :].decode("utf-8"), bom
    except UnicodeDecodeError as e:
        raise IngestError(
            f"{name} is not valid UTF-8 (byte {e.start}); re-save it as UTF-8 and try again"
        ) from e


def _ws(text: str, pos: int) -> int:
    """Where the spaces from `pos` end."""
    return _WS.match(text, pos).end()  # type: ignore[union-attr] # it matches nothing at worst


def _pointer(path: list[str]) -> str:
    return "".join("/" + p.replace("~", "~0").replace("/", "~1") for p in path)


def read_strings(text: str, name: str) -> list[JsonString]:
    """Every string value of a JSON text, in the order of the file."""
    try:
        json.loads(text)  # the file is JSON: the walk below may then trust its shape
    except (ValueError, RecursionError) as e:  # bad JSON, a number too long, too deep
        reason = "it is nested too deeply" if isinstance(e, RecursionError) else error_reason(e)
        raise IngestError(f"{name} is not a readable JSON file ({reason})") from e
    out: list[JsonString] = []
    path: list[str] = []  # the pointer's parts down to the value being read
    stack: list[list[int]] = []  # each open container: [] for an object, [index] for an array
    pos = _ws(text, 0)
    state = "value"
    while True:
        if state == "key":
            key, pos = json.decoder.scanstring(text, pos + 1)
            pos = _ws(text, pos)
            pos = _ws(text, pos + 1)  # after the ":"
            path.append(key)
            state = "value"
            continue
        if state == "value":
            c = text[pos]
            if c in "{[":
                pos = _ws(text, pos + 1)
                if text[pos] in "}]":
                    pos += 1  # an empty object or array
                elif c == "{":
                    stack.append([])
                    state = "key"
                    continue
                else:
                    stack.append([0])
                    path.append("0")
                    continue
            elif c == '"':
                value, end = json.decoder.scanstring(text, pos + 1)
                out.append(JsonString(pos, end, value, _pointer(path)))
                pos = end
            else:
                pos = _BARE.match(text, pos).end()  # type: ignore[union-attr]
            state = "after"
        pos = _ws(text, pos)
        if not stack:
            return out
        frame = stack[-1]
        path.pop()
        if text[pos] == ",":
            pos = _ws(text, pos + 1)
            if frame:
                frame[0] += 1
                path.append(str(frame[0]))
                state = "value"
            else:
                state = "key"
        else:  # the "}" or "]" that closes it
            pos += 1
            stack.pop()


class JsonIngestor:
    format = FORMAT
    extensions = (EXTENSION,)

    def ingest(self, path: Path) -> SourceDocument:
        text, _ = decode(read_bounded(path, "a JSON file"), path.name)
        blocks = []
        for s in read_strings(text, path.name):
            core = ends(s.text)[1]
            if translatable(core):
                blocks.append(string_block(str(path), len(blocks), core, s.locator))
        return SourceDocument(
            source_path=str(path), format=self.format, sha256=file_sha256(path), blocks=blocks
        )
