"""The same-file Markdown download (CGL-280): the translation written back into a copy of the
original .md or .markdown file.

The file's own text is edited, never made again: each block's words give way to its translation, at
the place the reader found them (`coglossa.ingest.markdown.pieces`). Every other character stays as
it was: heading and list markers, blank lines, code, scene breaks, line ends, the byte order mark. A
block's bold, italic, links and code are Markdown inside its text, so they come back as the
translation has them. The front matter keeps its words, but for a language it names (`lang`,
`language` or `locale`), which is set for the translation.

These keep their original words, and the run's notices name them: front matter, HTML blocks, link
and footnote definitions and code by its indent (`word_kept`), a block with a part that was not
translated, one whose translation would read as something else or has not the same links, labels,
tags and code (`coglossa.export.md_text`), and every block that shares a passage with one of them.

The finished file is read again before it is given. Should it not read as it was meant to, the
blocks where it differs keep their words too, and after a second such reading it is refused: never a
wrong file."""

import re
from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence

from coglossa.export.kept import kept_blocks
from coglossa.export.md_text import markdown_texts, unsafe_blocks
from coglossa.export.office import (
    ExportError,
    a_file,
    blocks_in_order,
    check_unchanged,
    mismatch,
)
from coglossa.export.rows import source_name
from coglossa.ingest.markdown import MARKDOWN_FORMATS, Piece, front_matter, pieces
from coglossa.schema import BlockKind, Report

APP = "Markdown"
_BOM = b"\xef\xbb\xbf"
_DROPPED = re.compile("\x00|\r(?=\x00*\n)")  # what the reader leaves out of a file
_LINE_END = re.compile(r"\r\n|\n|\r")
_LANGUAGE = re.compile(
    r"(?:lang|language|locale)[ \t]*[:=][ \t]*(?P<quote>[\"']?)"
    r"(?P<tag>[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*)(?P=quote)[ \t]*(?:#.*)?"
)
_YAML_WORDS = frozenset({"no", "on"})  # not text to YAML unless in quotes
# what a page about code says its `language` is: no language a text is written in
_CODE_NAMES = frozenset(
    {"cpp", "css", "js", "jsx", "php", "py", "rb", "rs", "sh", "sql", "tsx", "vue", "xml", "yml"}
)


def translated_markdown(report: Report, original: bytes) -> bytes:
    check_unchanged(report, original, MARKDOWN_FORMATS, APP)
    source = _Source(original)
    blocks = blocks_in_order(report)
    if [(b.kind, b.text) for b in blocks] != [(p.kind, p.text) for p in source.pieces]:
        raise mismatch(report, APP)
    segments, spans, lang = report.segments, report.spans, report.profile.target_lang
    texts = markdown_texts(blocks, segments, spans, lang)
    # also what is held now: a file read before blocks were marked has no `word_kept`
    held = {b.id for b, p in zip(blocks, source.pieces, strict=True) if p.held}
    unsafe = unsafe_blocks(blocks, segments, spans, texts) | held
    for _ in range(2):
        kept = kept_blocks(blocks, segments, spans, unsafe)
        new = {
            n: texts.get(b.id, "")
            for n, b in enumerate(blocks)
            if b.kind is not BlockKind.BREAK
            and b.provenance.keep is None
            and b.id not in kept
            and texts.get(b.id, "") != b.text.strip()  # also of an empty item
        }
        if not new:
            return original
        written = source.write(new)
        wrong = _differing(source.pieces, new, _Source(written).pieces)
        if not wrong:
            return _Source(written).set_language(lang)
        unsafe |= {blocks[n].id for n in wrong}
    raise ExportError(
        f"{source_name(report).name} could not be written back as {a_file(APP)}: with the "
        "translation in it, parts of it would no longer read as they should"
    )


class _Source:
    """A file's text as the reader sees it, and where each character of it is in the file."""

    def __init__(self, data: bytes) -> None:
        self.bom = data[:3] if data.startswith(_BOM) else b""
        self.raw = data[len(self.bom) :].decode("utf-8")
        self.dropped = [m.start() - n for n, m in enumerate(_DROPPED.finditer(self.raw))]
        self.text = _DROPPED.sub("", self.raw).replace("\r", "\n")
        self.pieces = pieces(self.text)
        first = _LINE_END.search(self.raw)
        self.line_end = first.group() if first else "\n"

    def _range(self, start: int, end: int) -> tuple[int, int]:
        """Where a stretch of the text is in the file."""
        return start + bisect_right(self.dropped, start), end + bisect_left(self.dropped, end)

    def _with_line_ends(self, text: str, raw: str) -> str:
        """`text` with the line ends of the words it replaces, one by one when it has as many
        lines, else the first of them, or of the file."""
        ends = _LINE_END.findall(raw.replace("\x00", ""))
        lines = text.split("\n")
        if len(ends) != len(lines) - 1:
            first = ends[0] if ends else self.line_end
            ends = [first] * (len(lines) - 1)
        return "".join(x for pair in zip(lines, [*ends, ""], strict=True) for x in pair)

    def write(self, new: Mapping[int, str]) -> bytes:
        """The file with the words of these blocks, by their number, replaced."""
        out, at = [], 0
        for n in sorted(new):
            piece = self.pieces[n]
            # a list item's text may end in spaces that make a line break
            lead = len(piece.text) - len(piece.text.lstrip())
            trail = len(piece.text) - len(piece.text.rstrip())
            start, end = self._range(piece.start + lead, piece.end - trail)
            out += [self.raw[at:start], self._with_line_ends(new[n], self.raw[start:end])]
            at = end
        out.append(self.raw[at:])
        return self.bom + "".join(out).encode("utf-8")

    def set_language(self, lang: str) -> bytes:
        """The file with the language its front matter names, if it names one, set to `lang`."""
        lines = self.text.split("\n")
        count = front_matter(lines)
        out, at, pos = [], 0, 0
        for line in lines[:count]:
            if line.startswith("["):  # TOML's keys from here on are a table's
                break
            m = _LANGUAGE.fullmatch(line)
            if m and m["tag"].lower() not in _CODE_NAMES:
                start, end = self._range(pos + m.start("tag"), pos + m.end("tag"))
                tag = lang.replace("-", "_") if "_" in m["tag"] else lang
                if tag in _YAML_WORDS and not m["quote"]:
                    tag = f'"{tag}"'
                out += [self.raw[at:start], tag]
                at = end
            pos += len(line) + 1
        return self.bom + "".join([*out, self.raw[at:]]).encode("utf-8")


def _differing(was: Sequence[Piece], new: Mapping[int, str], now: Sequence[Piece]) -> set[int]:
    """The written blocks, by their number, from the first place to the last where a file reads
    otherwise than `was` with the `new` words, and the one before them, whose words may be why;
    empty when it reads as it was meant to."""
    meant = [
        (n, (p.kind, new.get(n, p.text).strip(), p.keep, p.held))
        for n, p in enumerate(was)
        if n not in new or new[n]
    ]
    read = [(p.kind, p.text.strip(), p.keep, p.held) for p in now]
    if [m for _, m in meant] == read:
        return set()
    short = min(len(meant), len(read))
    first = next((k for k in range(short) if meant[k][1] != read[k]), short)
    last = next(
        (k for k in range(short - first) if meant[-1 - k][1] != read[-1 - k]), short - first
    )
    inside = {n for n, _ in meant[max(first - 1, 0) : len(meant) - last]}
    return {n for n in new if n in inside} or set(new)
