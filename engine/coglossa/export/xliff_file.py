"""The XLIFF download (CGL-195): a translation tool's XLIFF file the run translated, with the
targets filled in and every byte outside them as it was.

Each unit or segment Coglossa translated gets its translation: an empty `<target>` (or
`<target/>`) is filled, keeping its own attributes, and a unit or segment with none gets a new
bare `<target>` right after its `<source>`. A 1.2 unit with segments gets a copy of its
`<seg-source>` with each segment's translation in its mark: in place of a target of empty
segment marks (as Trados writes one), or after the `<seg-source>`; a segment not written keeps
what its mark in that target held, or, with no target, its original text. A unit left as
written (not to translate, locked or final) is not touched, and nor is one with no letter in it
or one nothing of which was translated; a reviewer's edit to a passage left as written does not
reach the file.

A translation the file already held (CGL-203) was checked, not made here: it is written only
when a person's edit changed its passage's text, and then with the target's own codes (a code
only the target has included) and the spaces at the target's ends. Whether a passage held one
is read from the block stored when the file was read, so a run from before CGL-203, which kept
such a unit as already translated, leaves it as it was (and still matches the units CGL-203
leaves out, which it read).

Inline codes come back as the original wrote them, from the tokens in the translation
(`coglossa.ingest.xliff`). A translation whose tokens are not the original's, one each and
properly nested, is still written as valid XLIFF with every code once: a token the original
does not have, or a repeat of one, is left out; a pair whose two tokens are missing, reversed
or crossing another pair loses its tags and keeps its text; and every code still missing is
added at the end of the target, in the original's order (a pair with nothing inside). The
literals check flags such a passage (`coglossa.scoring.literals`)."""

import hashlib
from collections.abc import Container

from coglossa.export.office import ExportError, blocks_in_order
from coglossa.export.rows import source_name
from coglossa.export.strings import string_translations
from coglossa.ingest.base import IngestError
from coglossa.ingest.strings import ends
from coglossa.ingest.xliff import TOKEN, Code, Group, Part, is_xliff_format, passages, scan
from coglossa.schema import KeepReason, Report, RevisionSource
from coglossa.text import clean_text

APP = "XLIFF"


def _escape(text: str) -> bytes:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").encode("utf-8")


def _placed(text: str, codes: dict[int, Code]) -> list[tuple[int, int, bool, int]]:
    """The tokens of `text` that are written as codes: (start, end, closes, number)."""
    found = [(m.start(), m.end(), m.group(1) == "/", int(m.group(2))) for m in TOKEN.finditer(text)]
    keep = [False] * len(found)
    opens: dict[int, int] = {}
    closes: dict[int, int] = {}
    single: set[int] = set()
    for k, (_, _, close, n) in enumerate(found):
        code = codes.get(n)
        if code is None or (close and not code.paired):
            continue  # a token the original doesn't have
        if not code.paired:
            if n not in single:
                single.add(n)
                keep[k] = True
            continue
        seen = closes if close else opens
        seen.setdefault(n, k)  # a repeat is left out
    broken = {n for n in opens.keys() | closes.keys() if not (n in opens and n in closes)}
    broken |= {n for n in opens if n in closes and closes[n] < opens[n]}
    while True:
        stack: list[int] = []
        crossing = None
        for k, (_, _, close, n) in enumerate(found):
            if n in broken or k not in (opens.get(n), closes.get(n)):
                continue
            if not close:
                stack.append(n)
            elif stack and stack[-1] == n:
                stack.pop()
            else:
                crossing = n
                break
        if crossing is None:
            break
        broken.add(crossing)
    for n, k in [*opens.items(), *closes.items()]:
        if n not in broken:
            keep[k] = True
    return [t for t, kept in zip(found, keep, strict=True) if kept]


def rebuild(text: str, codes: dict[int, Code], required: list[Code], utf8: bytes) -> bytes:
    """`text` as XLIFF: its tokens as `codes`, and each of `required` (the source's codes, in
    order) once, as the module docstring says."""
    out: list[bytes] = []
    pos = 0
    written: set[int] = set()
    for start, end, close, n in _placed(text, codes):
        code = codes[n]
        out.append(_escape(_unplaced(text[pos:start])))
        if not code.paired:
            out.append(utf8[code.start : code.end_end])
        elif close:
            out.append(utf8[code.end : code.end_end])
        else:
            out.append(utf8[code.start : code.start_end])
        written.add(n)
        pos = end
    out.append(_escape(_unplaced(text[pos:])))
    for code in required:
        if code.number in written:
            continue
        if code.paired:
            out += [utf8[code.start : code.start_end], utf8[code.end : code.end_end]]
        else:
            out.append(utf8[code.start : code.end_end])
    return b"".join(out)


def _unplaced(text: str) -> str:
    """Text with the tokens no code is written for taken out."""
    return TOKEN.sub("", text)


def _target_text(part: Part, translation: str, utf8: bytes, held: bool = False) -> bytes:
    """A part's new target text. `held`: an edit of the translation the target held (CGL-203),
    written with the target's codes (the source's for a number it lacks) and its end spaces."""
    source = part.source
    codes = {c.number: c for c in source.codes}
    edge = source
    if held and part.target is not None:
        codes |= {c.number: c for c in part.target.codes}
        edge = part.target
    required = [codes[c.number] for c in source.codes]
    lead, _, trail = ends(edge.text)
    return _escape(lead) + rebuild(translation.strip(), codes, required, utf8) + _escape(trail)


def _inside(
    group: Group, texts: dict[int, str], utf8: bytes, held: Container[int] = frozenset()
) -> bytes | None:
    """The new target's contents, or None when nothing of the group is written."""
    if not any(id(p) in texts for p in group.parts):
        return None
    if group.template is None:
        part = group.parts[0]
        return _target_text(part, texts[id(part)], utf8, id(part) in held)
    template = group.template
    out: list[bytes] = []
    pos = template.start_end
    for part in group.parts:  # each segment's mark, in order
        if id(part) in texts:
            inner = _target_text(part, texts[id(part)], utf8, id(part) in held)
        elif part.target is not None and part.source.end_end != part.source.end:
            inner = utf8[part.target.start_end : part.target.end]  # as the target had it
        else:
            continue  # the seg-source's own text
        out += [utf8[pos : part.source.start_end], inner]
        pos = part.source.end
    out.append(utf8[pos : template.end])
    return b"".join(out)


def _edit(group: Group, inside: bytes, utf8: bytes) -> tuple[int, int, bytes]:
    """Where the group's target goes in the file, and its bytes."""
    target = group.target
    if target is None:
        tag = f"{group.prefix}target".encode()
        return group.after, group.after, b"<" + tag + b">" + inside + b"</" + tag + b">"
    if target.end_end == target.end:  # <target/>: its attributes stay
        opening = utf8[target.start : target.end].removesuffix(b"/>").rstrip() + b">"
        closing = b"</" + target.name.encode("utf-8") + b">"
        return target.start, target.end, opening + inside + closing
    return target.start_end, target.end, inside


def _edited_blocks(report: Report) -> set[str]:
    """The blocks whose passage a person edited (CGL-203)."""
    by_person = {r.span_id for r in report.revisions if r.source is RevisionSource.USER}
    block_of = {s.id: s.block_id for s in report.segments}
    return {block_of[span.start] for span in report.spans if span.id in by_person}


def translated_xliff(report: Report, original: bytes) -> bytes:
    """The XLIFF file the run translated, with the targets of what it translated filled in."""
    name = source_name(report).name
    if not is_xliff_format(report.document.format):
        raise ExportError("only a translation of an XLIFF file can be downloaded as one")
    if hashlib.sha256(original).hexdigest() != report.document.sha256:
        raise ExportError(f"the stored copy of {name} is not the file that was translated")
    try:
        found = scan(original, name)
    except IngestError as e:  # pragma: no cover - the file the run read
        raise ExportError(f"{name} could not be read again ({e})") from e
    blocks = blocks_in_order(report)
    # a document read before CGL-203 kept such units as already translated, left out none
    old = any(b.provenance.keep is KeepReason.TRANSLATED for b in blocks)
    parts = [part for part, _ in passages(found, before_cgl_203=old)[0]]
    if [p.locator for p in parts] != [b.provenance.locator for b in blocks]:
        raise ExportError(
            f"{name} could not be written back as an XLIFF file: it does not match the text "
            "that was translated"
        )
    translated = string_translations(report, APP)
    edited = _edited_blocks(report)
    texts: dict[int, str] = {}
    held: set[int] = set()
    for part, block in zip(parts, blocks, strict=True):
        # left as written, as stored when the file was read: never written
        if block.provenance.keep is not None or block.id not in translated:
            continue
        made = block.provenance.translation
        if made is not None:  # the file's own translation (CGL-203): only a person's edit
            if block.id not in edited or translated[block.id].strip() == clean_text(made).strip():
                continue
            held.add(id(part))
        texts[id(part)] = translated[block.id]
    utf8 = found.utf8
    edits: list[tuple[int, int, bytes]] = []
    seen: set[int] = set()
    for part in parts:
        group = part.group
        if id(group) in seen:
            continue
        seen.add(id(group))
        inside = _inside(group, texts, utf8, held)
        if inside is not None:
            edits.append(_edit(group, inside, utf8))
    pieces: list[bytes] = []
    pos = 0
    for start, end, data in sorted(edits):  # in the file's order: no two overlap
        pieces += [utf8[pos:start], data]
        pos = end
    pieces.append(utf8[pos:])
    return found.encoding.encode(b"".join(pieces).decode("utf-8"))
