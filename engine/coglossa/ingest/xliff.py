"""A translation tool's own XLIFF file as a document (CGL-195): what Trados, memoQ and other CAT
tools hand a translator, read unit by unit and given back with its targets filled in
(`coglossa.export.xliff_file`). Coglossa's own XLIFF 2 export and its re-import (CGL-90,
`coglossa.export.xliff`) are another thing: such a file is refused here, with a pointer to
where it goes.

XLIFF 1.2 (with its namespace, or none) and XLIFF 2.0, 2.1 and 2.2 are read. Each 1.2
`<trans-unit>` is one block, or one per segment (`<mrk mtype="seg">`, also inside a code) when
it has a `<seg-source>`; each 2.x `<segment>` is one block. A block holds its source text
without the spaces at its ends, which the download puts back, and is translated on its own
(`separate`), as one passage. A unit with no letter in it is not a block and is left as it is. The
languages are the file's: 1.2's `source-language` and `target-language` on each `<file>` (the
target may be left out), 2.x's `srcLang` and `trgLang` (both needed); a file whose `<file>`
elements name different languages is refused.

Inline codes (1.2's g, x, bx, ex, bpt, ept, ph, it and mrk; 2.x's pc, ph, sc, ec, cp, sm, em
and mrk) are numbered tokens in the text: a code with text inside it (g, pc, mrk) is a pair,
"⟦1⟧Save⟦/1⟧", whose text is translated; every other code is "⟦2⟧", kept whole with whatever
it holds, and so is a mark not to translate (1.2 `mtype="protected"`, 2.x `translate="no"`).
Tokens count from 1 in each block and are its literals, so the literals check expects each one
back (`coglossa.scoring.literals`). A unit whose own text holds ⟦ or ⟧ is left as it is, and
the document's notices count them.

Left as written, each with its reason (`KeepReason`), and never written to by the download:
a unit marked `translate="no"` (on it, its group or, in 2.x, its file); a unit memoQ or Trados
marks as locked; and one already final (a 1.2 target in state final or signed-off, a unit marked
approved, a Trados segment confirmed as approved or signed off, a 2.x segment in state final).
Such a passage shows the file's translation when it has one.

A unit or segment that already has a translation is given, as made elsewhere (CGL-203): its
block's `Provenance.translation` is checked and scored, not translated again, and the download
writes it only when a person edits it. A target is no translation when it is empty (a target of
empty segment marks only, as Trados writes, is empty), or when it is a copy of the source a tool
prefilled and says so: a 1.2 target in state new or needs-translation, a 2.x segment in state
initial. In a 1.2 unit with segments each segment is given by its own mark; a target with text
that is not one mark per segment, in the seg-source's order and inside the same codes (a mark
missing, repeated or not in the seg-source, text or a code of its own outside the marks, or no
marks at all), can't be matched to the segments, so the unit is left out and the document's
notices count it: the download, which writes such a target from the seg-source, never drops
what the tool put there.

Safety: the file is read with no document type declaration (DTD), no entities and no network.
A file with a DOCTYPE or ENTITY declaration is refused before it is parsed, and the parser
refuses one again; an entity other than XML's own five is an error. Elements nest at most
`MAX_DEPTH` deep, and a file is read only up to the string files' size limit. A file is UTF-8
or UTF-16, as `coglossa.ingest.resx` reads it; the download is written in the same."""

import re
import uuid
import xml.parsers.expat as expat
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from coglossa.ingest import strings
from coglossa.ingest.base import IngestError, file_sha256, unread_notices
from coglossa.ingest.resx import Encoding, decode
from coglossa.ingest.strings import ends, read_bounded, translatable
from coglossa.schema import Block, BlockKind, KeepReason, Provenance, SourceDocument

FORMATS = ("xlf", "xliff")  # a document's format is its file's extension
EXTENSIONS = (".xlf", ".xliff")
NS_12 = "urn:oasis:names:tc:xliff:document:1.2"
NS_20 = "urn:oasis:names:tc:xliff:document:2.0"  # XLIFF 2.0 and 2.1
NS_22 = "urn:oasis:names:tc:xliff:document:2.2"
COGLOSSA_NS = "urn:coglossa:xliff:1"  # Coglossa's own export (CGL-90)
_MQ_NS = "MQXliff"  # memoQ
_SDL_NS = "http://sdl.com/FileTypes/SdlXliff/1.0"  # Trados
TOKEN = re.compile(r"⟦(/?)(\d+)⟧")
MAX_DEPTH = 1000
_FINAL_STATES = frozenset({"final", "signed-off"})
_NEW_STATES = frozenset({"new", "needs-translation"})  # 1.2: not translated yet (CGL-203)
_SDL_FINAL = frozenset({"ApprovedTranslation", "ApprovedSignOff"})
_DECLARATION = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)", re.IGNORECASE)
_NAME = re.compile(rb"<([^\s/>]+)")
_PAIRED_12 = frozenset({"g", "mrk"})
_PAIRED_20 = frozenset({"pc", "mrk"})


def is_xliff(name: str) -> bool:
    return Path(name).suffix.lower() in EXTENSIONS


def is_xliff_format(fmt: str) -> bool:
    return fmt in FORMATS


@dataclass
class Code:
    """An inline code: its token number and where it is in the file (byte offsets into the
    file as UTF-8). A pair's start and end tags are apart; any other code is one piece,
    `start` to `end_end`."""

    number: int
    kind: str  # the element's local name, or "#" for a comment or processing instruction
    ref: str | None  # its id (2.x `ec`: its startRef), which matches a target's code to it
    paired: bool
    start: int = -1
    start_end: int = -1
    end: int = -1
    end_end: int = -1


@dataclass
class Content:
    """A source, target, seg-source or segment mark: where it is, and its text with tokens."""

    start: int
    name: str  # the element's name as written, with its prefix
    start_end: int = -1
    end: int = -1
    end_end: int = -1
    parts: list[str] = field(default_factory=list)
    codes: list[Code] = field(default_factory=list)
    brackets: bool = False  # its own text holds ⟦ or ⟧
    any_element: bool = False

    @property
    def text(self) -> str:
        return "".join(self.parts)

    @property
    def empty(self) -> bool:
        return not self.text.strip() and not self.codes and not self.any_element

    @property
    def prefix(self) -> str:
        return self.name.rpartition(":")[0] + ":" if ":" in self.name else ""


@dataclass
class Group:
    """What the download writes in one place: a unit's (1.2) or a segment's (2.x) target. A new
    target goes right after `after`; a 1.2 unit with segments copies its seg-source."""

    after: int
    prefix: str
    target: Content | None
    template: Content | None = None
    parts: list["Part"] = field(default_factory=list)


@dataclass
class Part:
    """One passage: a unit, or one of its segments."""

    file_no: int
    unit_id: str
    seg: str | None  # the segment's name in the locator; None for a whole unit
    source: Content
    keep: KeepReason | None
    # the file's translation: shown in a kept passage, checked in any other (CGL-203)
    target_text: str | None
    group: Group
    locator: str = ""
    # the existing target (a 1.2 segment's: its mark in the unit's <target>, which keeps its
    # contents when the segment is not written)
    target: Content | None = None
    # in a unit whose target can't be matched to its segments (CGL-203): left out
    unmatched: bool = False


@dataclass
class Scan:
    version: str  # "1.2" or "2"
    source_lang: str
    target_lang: str | None
    parts: list[Part]
    utf8: bytes  # the file as UTF-8, which the offsets count in
    encoding: Encoding


class XliffFileError(IngestError):
    """The file can't be read as a translation tool's XLIFF; the message is plain."""


def _split(name: str) -> tuple[str, str]:
    ns, _, local = name.rpartition(" ")
    return ns, local


class _Capture:
    """Reads a source or target's text, numbering its inline codes."""

    def __init__(self, content: Content, version: str, ns: str, known: dict | None) -> None:
        self.content = content
        self.version = version
        self.ns = ns
        self.open: list[Code | None] = []  # per element inside: its pair, or None
        self.opaque = 0  # depth inside a code kept whole
        self.opaque_code: Code | None = None
        self.known = known  # a target's: the source's codes by (kind, ref, paired)
        self.taken: set[int] = set()
        self.next = 1 + max((c.number for c in (known or {}).values()), default=0)

    def _number(self, kind: str, ref: str | None, paired: bool) -> int:
        if self.known is not None:
            code = self.known.get((kind, ref, paired))
            if code is not None and code.number not in self.taken:
                self.taken.add(code.number)
                return code.number
        number = self.next
        self.next += 1
        return number

    def _paired(self, ns: str, local: str, attrs: dict[str, str]) -> bool:
        if ns != self.ns:
            return False
        if self.version == "1.2":
            return local in _PAIRED_12 and attrs.get("mtype") != "protected"
        return local in _PAIRED_20 and attrs.get("translate") != "no"


class _Scanner:
    def __init__(self, utf8: bytes, name: str) -> None:
        self.utf8 = utf8
        self.name = name
        self.pending: list[Callable[[int], None]] = []
        self.depth = 0
        self.version = ""
        self.ns = ""
        self.own = False
        self.files: list[tuple[str | None, str | None]] = []
        self.file_attrs: list[dict[str, str]] = []
        self.translate: list[tuple[int, bool]] = []  # (depth, translate no) of file, group, unit
        self.parts: list[Part] = []
        self.unit: dict | None = None
        self.unit_depth = -1
        self.cap: _Capture | None = None
        self.cap_depth = -1
        self.cap_done: Callable[[Content], None] | None = None
        self.container: dict | None = None  # a 1.2 seg-source or segmented target
        self.segment: dict | None = None  # a 2.x segment
        self.skip_depth = -1  # inside an element read no further (alt-trans, notes, …)
        self.root_src: str | None = None
        self.root_trg: str | None = None

    # -- offsets

    def _tick(self, index: int) -> None:
        if self.pending:
            for resolve in self.pending:
                resolve(index)
            self.pending = []

    def _raw_name(self, index: int) -> str:
        m = _NAME.match(self.utf8, index)
        return m.group(1).decode("utf-8") if m else ""

    def _ended(self, start_end: int, index: int) -> bool:
        """Whether an element that ends at `index` was an empty-element tag (<x/>)."""
        return start_end == index and self.utf8[index - 2 : index] == b"/>"

    def _open(self, obj: Content | Code, index: int) -> None:
        obj.start = index
        self.pending.append(lambda i: setattr(obj, "start_end", i))

    def _close(self, obj: Content | Code, index: int) -> bool:
        """Records where `obj` ends; True when it was an empty-element tag."""
        obj.end = index
        if self._ended(obj.start_end, index):
            obj.end_end = index
            return True
        self.pending.append(lambda i: setattr(obj, "end_end", i))
        return False

    # -- refusals

    def refuse(self, message: str) -> XliffFileError:
        return XliffFileError(f"{self.name} {message}")

    def _declaration(self, *_: object) -> None:
        raise declaration_error(self.name)

    def _xml_decl(self, _version: str, encoding: str | None, _standalone: int) -> None:
        declared = (encoding or "UTF-8").lower().replace("_", "-")
        if not declared.startswith(("utf-8", "utf8", "utf-16", "utf16")):
            raise self.refuse(f"is saved as {encoding}; re-save it as UTF-8 and try again")

    def _namespace(self, _prefix: str | None, uri: str) -> None:
        if uri == COGLOSSA_NS:
            self.own = True

    # -- events

    def start(self, name: str, attrs: dict[str, str]) -> None:
        index = self.parser.CurrentByteIndex
        self._tick(index)
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise self.refuse(f"nests its elements more than {MAX_DEPTH} deep, so it can't be read")
        ns, local = _split(name)
        if self.depth == 1:
            self._root(ns, local, attrs)
            return
        if self.cap is not None:
            self._cap_start(ns, local, attrs, index)
            return
        if self.skip_depth >= 0:
            return
        if self.container is not None:
            self._container_start(ns, local, attrs, index)
            return
        if ns != self.ns:
            if self.unit is not None and ns == _SDL_NS and local == "seg":
                self.unit["sdl"][attrs.get("id", "")] = attrs
            elif self.unit is not None and not (ns == _SDL_NS and local == "seg-defs"):
                self.skip_depth = self.depth
            return
        self._xliff_start(local, attrs, index)

    def _root(self, ns: str, local: str, attrs: dict[str, str]) -> None:
        if local != "xliff":
            raise self.refuse(f"is not an XLIFF file: its top element is <{local}>, not <xliff>")
        version = attrs.get("version", "")
        if (ns in (NS_12, "") and version == "1.2") or (ns == NS_20 and version in ("2.0", "2.1")):
            self.version = "1.2" if version == "1.2" else "2"
        elif ns == NS_22 and version == "2.2":
            self.version = "2"
        else:
            shown = version or "of an unknown version"
            raise self.refuse(
                f"is XLIFF {shown}; Coglossa reads XLIFF 1.2 or 2 files. Save it as XLIFF 1.2 "
                "or 2 in your translation tool and try again"
            )
        self.ns = ns
        self.root_src, self.root_trg = attrs.get("srcLang"), attrs.get("trgLang")

    def _translate_no(self) -> bool:
        return bool(self.translate) and self.translate[-1][1]

    def _push_translate(self, attrs: dict[str, str]) -> None:
        value = attrs.get("translate")
        no = value == "no" if value is not None else self._translate_no()
        self.translate.append((self.depth, no))

    def _xliff_start(self, local: str, attrs: dict[str, str], index: int) -> None:
        unit_tag = "trans-unit" if self.version == "1.2" else "unit"
        if self.unit is None:
            if local == "file":
                self.files.append((attrs.get("source-language"), attrs.get("target-language")))
                self.file_attrs.append(attrs)
                if self.version == "2":
                    self._push_translate(attrs)
            elif local == "group":
                self._push_translate(attrs)
            elif local == unit_tag:
                self._push_translate(attrs)
                self.unit = {
                    "id": attrs.get("id", ""),
                    "file": len(self.files),
                    "attrs": attrs,
                    "no": self._translate_no(),
                    "source": None,
                    "segsource": None,
                    "target": None,
                    "target_attrs": {},
                    "target_segs": None,
                    "target_outside": False,  # text outside a segmented target's marks
                    "segsource_shape": None,
                    "target_shape": None,
                    "segments": [],
                    "sdl": {},
                }
                self.unit_depth = self.depth
            elif local in ("bin-unit", "header", "note", "notes", "skl"):
                self.skip_depth = self.depth
            return
        if self.version == "1.2" and self.depth == self.unit_depth + 1:
            if local == "source":
                self._capture(index, lambda c: self.unit.__setitem__("source", c))  # type: ignore[union-attr]
            elif local == "target":
                self.unit["target_attrs"] = attrs
                if self.unit["segsource"] is not None:
                    self._contain(index, "target")
                else:
                    self._capture(
                        index,
                        lambda c: self.unit.__setitem__("target", c),  # type: ignore[union-attr]
                        known=self._known(self.unit["source"]),
                    )
            elif local == "seg-source":
                self._contain(index, "segsource")
            else:
                self.skip_depth = self.depth
            return
        if self.version == "2":
            if self.depth == self.unit_depth + 1:
                if local == "segment":
                    self.segment = {"attrs": attrs, "source": None, "target": None}
                else:
                    self.skip_depth = self.depth
                return
            if self.segment is not None and self.depth == self.unit_depth + 2:
                if local == "source":
                    self._capture(index, lambda c: self.segment.__setitem__("source", c))  # type: ignore[union-attr]
                elif local == "target":
                    self._capture(
                        index,
                        lambda c: self.segment.__setitem__("target", c),  # type: ignore[union-attr]
                        known=self._known(self.segment["source"]),
                    )
                else:
                    self.skip_depth = self.depth
                return
        self.skip_depth = self.depth

    @staticmethod
    def _known(source: Content | None) -> dict:
        if source is None:
            return {}
        return {(c.kind, c.ref, c.paired): c for c in source.codes}

    def _capture(
        self, index: int, done: Callable[[Content], None], known: dict | None = None
    ) -> None:
        content = Content(start=index, name=self._raw_name(index))
        self._open(content, index)
        self.cap = _Capture(content, self.version, self.ns, known)
        self.cap_depth = self.depth
        self.cap_done = done

    def _contain(self, index: int, role: str) -> None:
        content = Content(start=index, name=self._raw_name(index))
        self._open(content, index)
        self.container = {
            "content": content,
            "role": role,
            "depth": self.depth,
            "segs": {},
            "elements": False,  # an element other than a segment mark
            "text": False,  # text outside the segment marks
            # its marks and the elements around them, in order: (depth, mark id) for a mark,
            # (depth, name, attributes) for another element (CGL-203)
            "shape": [],
        }

    def _container_start(self, ns: str, local: str, attrs: dict[str, str], index: int) -> None:
        """A segment mark at any depth (Trados wraps them in a unit's <g>), or another element:
        a code around the segments, copied as it is."""
        box = self.container
        assert box is not None
        depth = self.depth - box["depth"]
        if ns == self.ns and local == "mrk" and attrs.get("mtype") == "seg":
            mid = attrs.get("mid", "")
            box["shape"].append((depth, mid))
            known = None
            if box["role"] == "target":
                seg = (self.unit or {}).get("segsource_segs", {}).get(mid)
                known = self._known(seg)
            self._capture(index, lambda c: box["segs"].__setitem__(mid, c), known=known)
        else:
            box["elements"] = True
            box["shape"].append((depth, f"{ns} {local}", tuple(sorted(attrs.items()))))

    def _cap_start(self, ns: str, local: str, attrs: dict[str, str], index: int) -> None:
        cap = self.cap
        assert cap is not None
        if cap.opaque:
            cap.opaque += 1
            return
        ref = attrs.get("id") or attrs.get("startRef") or attrs.get("mid")
        paired = cap._paired(ns, local, attrs)
        code = Code(number=cap._number(local, ref, paired), kind=local, ref=ref, paired=paired)
        self._open(code, index)
        cap.content.codes.append(code)
        cap.content.parts.append(f"⟦{code.number}⟧")
        if paired:
            cap.open.append(code)
        else:
            cap.opaque = 1
            cap.opaque_code = code

    def end(self, name: str) -> None:
        index = self.parser.CurrentByteIndex
        self._tick(index)
        depth = self.depth
        self.depth -= 1
        if self.cap is not None:
            if depth == self.cap_depth:
                content = self.cap.content
                self._close(content, index)
                done = self.cap_done
                self.cap, self.cap_done, self.cap_depth = None, None, -1
                assert done is not None
                done(content)
            else:
                self._cap_end(index)
            return
        if self.skip_depth >= 0:
            if depth == self.skip_depth:
                self.skip_depth = -1
            return
        if self.container is not None:
            if depth == self.container["depth"]:
                self._container_end(index)
            return
        if self.translate and self.translate[-1][0] == depth:
            self.translate.pop()
        if self.unit is not None:
            if depth == self.unit_depth:
                self._unit_end()
            elif self.version == "2" and self.segment is not None and depth == self.unit_depth + 1:
                self.unit["segments"].append(self.segment)
                self.segment = None

    def _cap_end(self, index: int) -> None:
        cap = self.cap
        assert cap is not None
        if cap.opaque:
            cap.opaque -= 1
            if cap.opaque == 0:
                assert cap.opaque_code is not None
                self._close(cap.opaque_code, index)
                cap.opaque_code = None
            return
        code = cap.open.pop()
        assert code is not None
        if self._close(code, index):  # <g id="1"/>: a code on its own, with no text inside
            code.paired = False
        else:
            cap.content.parts.append(f"⟦/{code.number}⟧")

    def _container_end(self, index: int) -> None:
        box = self.container
        assert box is not None and self.unit is not None
        content = box["content"]
        self._close(content, index)
        # a target of empty segment marks (as Trados writes an untranslated unit) is empty
        content.any_element = box["text"] or (box["elements"] and not box["segs"])
        if box["role"] == "segsource":
            self.unit["segsource"] = content
            self.unit["segsource_segs"] = box["segs"]
            self.unit["segsource_shape"] = box["shape"]
        else:
            content.parts = [c.text for c in box["segs"].values()]
            self.unit["target"] = content
            self.unit["target_segs"] = box["segs"]
            self.unit["target_outside"] = box["text"]
            self.unit["target_shape"] = box["shape"]
        self.container = None

    def text(self, data: str) -> None:
        self._tick(self.parser.CurrentByteIndex)
        cap = self.cap
        if cap is not None:
            if not cap.opaque:
                cap.content.parts.append(data)
                if "⟦" in data or "⟧" in data:
                    cap.content.brackets = True
        elif self.container is not None and data.strip():
            self.container["text"] = True

    def other(self, *_: object) -> None:
        """A comment or processing instruction: a code kept whole inside a text."""
        index = self.parser.CurrentByteIndex
        self._tick(index)
        cap = self.cap
        if cap is None or cap.opaque:
            return
        code = Code(number=cap._number("#", None, False), kind="#", ref=None, paired=False)
        code.start = code.start_end = code.end = index
        self.pending.append(lambda i: setattr(code, "end_end", i))
        cap.content.codes.append(code)
        cap.content.parts.append(f"⟦{code.number}⟧")

    def tick(self, *_: object) -> None:
        self._tick(self.parser.CurrentByteIndex)

    # -- units

    def _unit_end(self) -> None:
        unit = self.unit
        assert unit is not None
        self.unit, self.unit_depth = None, -1
        if self.version == "1.2":
            self._unit_12(unit)
        else:
            self._unit_20(unit)

    def _unit_12(self, unit: dict) -> None:
        source: Content | None = unit["source"]
        if source is None:
            return
        attrs = unit["attrs"]
        target: Content | None = unit["target"]
        has_target = target is not None and not target.empty
        state = unit["target_attrs"].get("state", "")
        new = state in _NEW_STATES
        locked = attrs.get(f"{_MQ_NS} locked") == "locked"
        final = target is not None and (
            state in _FINAL_STATES or (has_target and attrs.get("approved") == "yes")
        )

        def reason(sdl: dict[str, str] | None = None) -> KeepReason | None:
            sdl = sdl or {}
            if unit["no"]:
                return KeepReason.NO_TRANSLATE
            if locked or sdl.get("locked") == "true":
                return KeepReason.LOCKED
            if final or sdl.get("conf") in _SDL_FINAL:
                return KeepReason.FINAL
            return None

        segsource: Content | None = unit["segsource"]
        segs: dict[str, Content] = unit.get("segsource_segs") or {}
        if segsource is not None and segs:
            group = Group(after=segsource.end_end, prefix=source.prefix, target=target)
            group.template = segsource
            target_segs: dict[str, Content] | None = unit["target_segs"]
            # a translation that is not one mark per segment, in the seg-source's order and
            # within the same elements, can't be matched to them: the download would rewrite
            # what lies outside the marks (a mark the seg-source lacks, a second mark with an
            # id, a code of the target's own around them)
            unmatched = has_target and (
                target_segs is None
                or unit["target_outside"]
                or unit["target_shape"] != unit["segsource_shape"]
            )
            for mid, content in segs.items():
                shown = (target_segs or {}).get(mid)
                keep = reason(unit["sdl"].get(mid))
                text = _shown(shown) if keep else _given(shown, content, new)
                part = self._part(unit, f"'{mid}'", content, keep, text, group, target=shown)
                part.unmatched = unmatched and keep is None
            return
        after = segsource.end_end if segsource is not None else source.end_end
        group = Group(after=after, prefix=source.prefix, target=target)
        keep = reason()
        text = _shown(target) if keep else _given(target, source, new)
        self._part(unit, None, source, keep, text, group, target=target)

    def _unit_20(self, unit: dict) -> None:
        segments = [s for s in unit["segments"] if s["source"] is not None]
        for n, seg in enumerate(segments, start=1):
            source: Content = seg["source"]
            target: Content | None = seg["target"]
            state = seg["attrs"].get("state")
            if unit["no"]:
                keep: KeepReason | None = KeepReason.NO_TRANSLATE
            elif state == "final":
                keep = KeepReason.FINAL
            else:
                keep = None
            # only an explicit initial state says a copy of the source isn't translated
            text = _shown(target) if keep else _given(target, source, state == "initial")
            group = Group(after=source.end_end, prefix=source.prefix, target=target)
            label = None
            if len(segments) > 1:
                label = f"'{seg['attrs']['id']}'" if seg["attrs"].get("id") else str(n)
            self._part(unit, label, source, keep, text, group, target=target)

    def _part(
        self,
        unit: dict,
        seg: str | None,
        source: Content,
        keep: KeepReason | None,
        text: str | None,
        group: Group,
        target: Content | None = None,
    ) -> Part:
        part = Part(unit["file"], unit["id"], seg, source, keep, text, group, target=target)
        group.parts.append(part)
        self.parts.append(part)
        return part

    # -- the whole file

    def run(self, text: str) -> None:
        parser = expat.ParserCreate(namespace_separator=" ")
        parser.buffer_text = False
        parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
        parser.StartDoctypeDeclHandler = self._declaration
        parser.EntityDeclHandler = self._declaration
        parser.UnparsedEntityDeclHandler = self._declaration
        parser.ExternalEntityRefHandler = self._declaration
        parser.XmlDeclHandler = self._xml_decl
        parser.StartNamespaceDeclHandler = self._namespace
        parser.StartElementHandler = self.start
        parser.EndElementHandler = self.end
        parser.CharacterDataHandler = self.text
        parser.CommentHandler = self.other
        parser.ProcessingInstructionHandler = self.other
        parser.StartCdataSectionHandler = self.tick
        parser.EndCdataSectionHandler = self.tick
        parser.DefaultHandler = self.tick
        self.parser = parser
        try:
            parser.Parse(text, True)  # a str: read as UTF-8 whatever the file declares
        except expat.ExpatError as e:
            reason = expat.ErrorString(e.code)
            raise self.refuse(
                f"is not a readable XLIFF file ({reason}, line {e.lineno}, column {e.offset})"
            ) from e
        self._tick(len(self.utf8))


def _shown(target: Content | None) -> str | None:
    """A kept unit's translation, shown in its passage."""
    return target.text.strip() if target is not None and not target.empty else None


def _given(target: Content | None, source: Content, new: bool) -> str | None:
    """The translation a target holds, to be checked (CGL-203): None when it is empty or, in a
    state that says it is not translated yet (`new`), a copy of the source a tool prefilled."""
    if target is None or target.empty:
        return None
    text = target.text.strip()
    if not text or (new and text == source.text.strip()):
        return None
    return text


def declaration_error(name: str) -> XliffFileError:
    return XliffFileError(
        f"{name} has a document type or entity declaration, which is not read, for safety; "
        "remove it (translation tools write XLIFF without one) and try again"
    )


def _own_export(scanner: _Scanner) -> bool:
    """Coglossa's own XLIFF 2 (CGL-90): its namespace, or, if a tool dropped it, one <file>
    named by a run id that may not be split."""
    if scanner.own:
        return True
    if scanner.version != "2" or len(scanner.file_attrs) != 1:
        return False
    attrs = scanner.file_attrs[0]
    try:
        uuid.UUID(attrs.get("id", ""))
    except ValueError:
        return False
    return attrs.get("canResegment") == "no"


def _same(a: str, b: str) -> bool:
    return a.casefold().replace("_", "-") == b.casefold().replace("_", "-")


def check_size(data: bytes, name: str) -> None:
    limit = strings.MAX_STRING_FILE_BYTES
    if len(data) > limit:
        raise XliffFileError(
            f"{name} is too large to translate as an XLIFF file (more than {limit // 2**20} "
            "MB); split it into smaller files and try again"
        )


def scan(data: bytes, name: str) -> Scan:
    """The file's units and where everything is in it, or XliffFileError in plain words."""
    check_size(data, name)
    text, encoding = decode(data, name)
    if _DECLARATION.search(text):
        raise declaration_error(name)
    utf8 = text.encode("utf-8")
    scanner = _Scanner(utf8, name)
    scanner.run(text)
    if _own_export(scanner):
        raise XliffFileError(
            f"{name} is a file Coglossa made for a translation tool. To bring its edits back, "
            "open the translation it came from and choose “Bring back edits from a translation "
            "tool”; to translate a file, upload the XLIFF file your translation tool made"
        )
    unknown = (
        f"{name} doesn't say which language it is translated from and into; set the languages "
        "of the project in your translation tool, save the XLIFF file again and try again"
    )
    if scanner.version == "2":
        if not scanner.root_src or not scanner.root_trg:
            raise XliffFileError(unknown)
        source, target = scanner.root_src, scanner.root_trg
    else:
        sources = [s for s, _ in scanner.files]
        if not sources or any(not s for s in sources):
            raise XliffFileError(unknown)
        targets = [t for _, t in scanner.files if t]
        if any(not _same(s, sources[0]) for s in sources) or any(
            not _same(t, targets[0]) for t in targets
        ):
            raise XliffFileError(
                f"{name} holds files in more than one pair of languages; save one XLIFF file "
                "per pair of languages in your translation tool and try again"
            )
        source, target = sources[0] or "", targets[0] if targets else None
    several = len(scanner.files) > 1
    for part in scanner.parts:
        where = f"file {part.file_no}, " if several else ""
        seg = f", segment {part.seg}" if part.seg is not None else ""
        part.locator = f"{where}unit '{part.unit_id}'{seg}"
    return Scan(scanner.version, source, target, scanner.parts, utf8, encoding)


def languages(data: bytes, name: str) -> tuple[str, str | None]:
    """The languages a translation tool's XLIFF file is translated from and into (the target
    may be unknown in XLIFF 1.2); refuses, in plain words, a file that can't be read."""
    found = scan(data, name)
    return found.source_lang, found.target_lang


def passages(found: Scan, before_cgl_203: bool = False) -> tuple[list[tuple[Part, str]], int, int]:
    """The parts that are blocks, each with its text without the spaces at its ends; how many
    were left out for holding ⟦ or ⟧ (in the source, or in a translation to check); and how many
    units were left out for a translation that doesn't match their segments (CGL-203).
    `before_cgl_203`: the parts of a document read before CGL-203, which kept every unit with a
    translation as already translated, so left none out for its translation."""
    out: list[tuple[Part, str]] = []
    brackets = 0
    unmatched: set[int] = set()
    for part in found.parts:
        core = ends(part.source.text)[1]
        if not translatable(core):
            continue
        given = part.keep is None and part.target_text is not None and not before_cgl_203
        if part.source.brackets or (given and part.target is not None and part.target.brackets):
            brackets += 1
            continue
        if part.unmatched and not before_cgl_203:
            unmatched.add(id(part.group))
            continue
        out.append((part, core))
    return out, brackets, len(unmatched)


class XliffIngestor:
    format = "xliff"
    extensions = EXTENSIONS

    def ingest(self, path: Path) -> SourceDocument:
        found = scan(read_bounded(path, "an XLIFF file"), path.name)
        found_parts, brackets, unmatched = passages(found)
        blocks = [
            Block(
                id=f"b{i + 1}",
                kind=BlockKind.PARAGRAPH,
                text=core,
                provenance=Provenance(
                    source_path=str(path),
                    index=i,
                    locator=part.locator,
                    keep=part.keep,
                    literals=[m.group() for m in TOKEN.finditer(core)],
                    translation=part.target_text,
                    separate=True,
                ),
            )
            for i, (part, core) in enumerate(found_parts)
        ]
        suffix = path.suffix.lower().lstrip(".")
        return SourceDocument(
            source_path=str(path),
            format=suffix if suffix in FORMATS else FORMATS[0],
            sha256=file_sha256(path),
            blocks=blocks,
            notices=unread_notices(
                [
                    (brackets, "unit with ⟦ or ⟧ in its text", "units with ⟦ or ⟧ in their text"),
                    (
                        unmatched,
                        "unit whose translation doesn't match its segments",
                        "units whose translations don't match their segments",
                    ),
                ]
            ),
        )
