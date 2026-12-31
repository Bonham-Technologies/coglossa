"""XLIFF 2 (CGL-90): hand a translation to a CAT tool (Trados, memoQ, OmegaT) and take the edits
back. The file is XLIFF 2.1 core, which uses XLIFF 2.0's namespace, so tools that read 2.0 read
it too; reading accepts 2.0, 2.1 and 2.2 core files.

The contract, version 1 of Coglossa's extension namespace (`COGLOSSA_NS`):

- `<xliff version="2.1" srcLang trgLang xml:space="preserve">`: the run's languages as BCP-47
  tags; whitespace and line breaks in the text are kept.
- One `<file id="<run id>" original="<source file name>" canResegment="no">`: the run the file
  belongs to, so a file can only come back to the translation it was downloaded from, and no
  tool splits a passage into units of its own.
- One `<unit id="p<n>" cg:base="<sha256>">` per passage (span) in reading order, its id the
  report's span id. `cg:base` is the SHA-256 of the passage's text when the file was made: the
  import compares it with the text now, to refuse an edit to a passage someone changed in
  Coglossa meanwhile (CGL-36). The unit holds `<notes>` with the passage's open flags, one
  `<note category="<flag code>" appliesTo="target">` each, and first a `<note appliesTo="source">`
  when a person corrected the original (CGL-286), then one `<segment>` with the
  `<source>` and `<target>` and a `state`: `reviewed` when a person checked exactly this text,
  `translated` otherwise, `initial` (and no target) when the passage is blank.

Uploaded files are parsed with no DTD, no entities and no network; a file with a DOCTYPE is
refused, since XLIFF 2 never has one."""

import contextlib
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass

from lxml import etree

from coglossa.export.rows import ORIGINAL_CORRECTED, export_rows, flag_wording, source_name
from coglossa.export.tmx import tmx_lang
from coglossa.schema import Report
from coglossa.text import clean_text

XLIFF_NS = "urn:oasis:names:tc:xliff:document:2.0"  # XLIFF 2.0 and 2.1
XLIFF_22_NS = "urn:oasis:names:tc:xliff:document:2.2"
COGLOSSA_NS = "urn:coglossa:xliff:1"
VERSION = "2.1"
MAX_XLIFF_MB = 20  # a long book is a few MB; also capped by api.max_upload_mb
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_BASE = f"{{{COGLOSSA_NS}}}base"
_READABLE = {XLIFF_NS: ("2.0", "2.1"), XLIFF_22_NS: ("2.2",)}
_AGAIN = "Upload the XLIFF file you downloaded from Coglossa for this translation."


class XliffError(ValueError):
    """The uploaded file cannot be read back; the message is for the person uploading it."""


def text_digest(text: str) -> str:
    """The marker of a passage's text: the SHA-256 of its UTF-8, in hex."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_NAME_CHARS = 20  # a unit id from an uploaded file is echoed in a message: cut a long one short


def _name(span_id: str) -> str:
    if span_id.startswith("p") and span_id[1:].isdigit():
        span_id = span_id[1:]
    if not span_id.strip():
        return "(unnamed)"
    return span_id if len(span_id) <= _NAME_CHARS else span_id[: _NAME_CHARS - 1] + "…"


def passages(ids: list[str]) -> str:
    """ "passage 2", "passages 2 and 3", "passages 1, 2, 3, 4, 5 and 7 more". The ids come from
    an uploaded file: each is named once, and a long one is cut short."""
    names = [_name(i) for i in dict.fromkeys(ids)]
    if len(names) == 1:
        return f"passage {names[0]}"
    shown = names[:5]
    rest = len(names) - len(shown)
    if rest:
        return f"passages {', '.join(shown)} and {rest} more"
    return f"passages {', '.join(shown[:-1])} and {shown[-1]}"


def xliff_bytes(report: Report, *, run_id: str, checked: Mapping[str, str]) -> bytes:
    """The run as an XLIFF 2.1 file. `checked` is the text a person approved, by report span id
    (`coglossa.review.approved_texts`): a passage still saying exactly that is `reviewed`."""
    x = f"{{{XLIFF_NS}}}"
    root = etree.Element(
        f"{x}xliff",
        {
            "version": VERSION,
            "srcLang": tmx_lang(report.profile.source_lang),
            "trgLang": tmx_lang(report.profile.target_lang),
            _XML_SPACE: "preserve",
        },
        nsmap={None: XLIFF_NS, "cg": COGLOSSA_NS},
    )
    file = etree.SubElement(
        root,
        f"{x}file",
        {"id": run_id, "original": source_name(report).name, "canResegment": "no"},
    )
    for row in export_rows(report):
        span = row.span
        unit = etree.SubElement(file, f"{x}unit", {"id": span.id, _BASE: text_digest(span.text)})
        if span.kept is not None:
            unit.set("translate", "no")  # left as written (code…): not for a translator (CGL-175)
        if row.open_flags or row.corrected:
            notes = etree.SubElement(unit, f"{x}notes")
            if row.corrected:
                note = etree.SubElement(notes, f"{x}note", appliesTo="source")
                note.text = ORIGINAL_CORRECTED
            for flag in row.open_flags:
                note = etree.SubElement(
                    notes, f"{x}note", category=flag.code.value, appliesTo="target"
                )
                note.text = clean_text(flag_wording(flag))
        target = clean_text(span.text)
        if not target.strip():
            state = "initial"
        elif checked.get(span.id) == span.text:
            state = "reviewed"
        else:
            state = "translated"
        segment = etree.SubElement(unit, f"{x}segment", state=state)
        etree.SubElement(segment, f"{x}source").text = clean_text(row.source)
        if state != "initial":
            etree.SubElement(segment, f"{x}target").text = target
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)


@dataclass(frozen=True)
class XliffUnit:
    span_id: str  # the report's span id, p1, p2, …
    text: str | None  # the unit's translation; None: the file has none for it
    base: str  # the passage's text marker when the file was made (`text_digest`)


@dataclass(frozen=True)
class XliffFile:
    run_id: str  # the <file> id: the run it was downloaded from
    units: list[XliffUnit]


def _inline_text(el: etree._Element, ns: str) -> str:
    """The text of a <source> or <target>: annotations (<mrk>, <pc>) keep their text, <cp> is
    the character it stands for, and codes Coglossa never writes (<ph>, <sc>, <ec>, <sm>,
    <em>) are dropped."""
    parts = [el.text or ""]
    for child in el:
        if child.tag in (f"{{{ns}}}mrk", f"{{{ns}}}pc"):
            parts.append(_inline_text(child, ns))
        elif child.tag == f"{{{ns}}}cp":
            with contextlib.suppress(ValueError, OverflowError):  # not a code point: dropped
                parts.append(chr(int(child.get("hex", ""), 16)))
        parts.append(child.tail or "")
    return "".join(parts)


def _unit_text(unit: etree._Element, ns: str) -> str | None:
    """The unit's translation: its segments' targets in order, with the ignorable whitespace
    between them (an ignorable without a target keeps its source). None when a segment has no
    target: the passage is not translated in the file, so there is nothing to bring back."""
    parts: list[str] = []
    for part in unit.iterchildren(f"{{{ns}}}segment", f"{{{ns}}}ignorable"):
        target = part.find(f"{{{ns}}}target")
        if target is None:
            if part.tag == f"{{{ns}}}segment":
                return None
            target = part.find(f"{{{ns}}}source")
        parts.append(_inline_text(target, ns) if target is not None else "")
    return "".join(parts) if parts else None


def _root(data: bytes) -> etree._Element:
    # A parser per file: files are read in worker threads, and a parser is not thread-safe.
    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        huge_tree=False,
        remove_comments=True,
        remove_pis=True,
    )
    try:
        root = etree.fromstring(data, parser=parser)
    except etree.XMLSyntaxError as e:
        raise XliffError(f"This isn't an XLIFF file Coglossa can read. {_AGAIN}") from e
    if root.getroottree().docinfo.doctype:
        raise XliffError(f"This isn't an XLIFF file Coglossa can read. {_AGAIN}")
    return root


def read_xliff(data: bytes) -> XliffFile:
    """The run id and units of an XLIFF 2 file made by `xliff_bytes` and edited in a CAT tool,
    or XliffError saying, in plain words, why it can't be taken back."""
    if len(data) > MAX_XLIFF_MB * 1024 * 1024:
        raise XliffError(f"The file is larger than {MAX_XLIFF_MB} MB. {_AGAIN}")
    root = _root(data)
    ns = etree.QName(root).namespace or ""
    if etree.QName(root).localname == "xliff" and root.get("version", "").startswith("1."):
        raise XliffError(f"This is an XLIFF 1.2 file, which Coglossa can't take back. {_AGAIN}")
    if etree.QName(root).localname != "xliff" or root.get("version") not in _READABLE.get(ns, ()):
        raise XliffError(f"This isn't an XLIFF file Coglossa can read. {_AGAIN}")
    files = root.findall(f"{{{ns}}}file")
    if len(files) != 1 or not files[0].get("id"):
        raise XliffError(
            "This file should hold one translation, as Coglossa downloads it, and it doesn't. "
            + _AGAIN
        )
    units: list[XliffUnit] = []
    seen: set[str] = set()
    repeated: list[str] = []
    unmarked: list[str] = []
    for unit in files[0].iter(f"{{{ns}}}unit"):
        span_id = unit.get("id", "")
        if span_id in seen:
            repeated.append(span_id)
        seen.add(span_id)
        base = unit.get(_BASE)
        if not base:
            unmarked.append(span_id)
        units.append(XliffUnit(span_id=span_id, text=_unit_text(unit, ns), base=base or ""))
    if repeated:
        raise XliffError(f"The file has {passages(repeated)} more than once. {_AGAIN}")
    if unmarked:
        raise XliffError(
            f"In this file, {passages(unmarked)} lost the details Coglossa uses to tell whether "
            "someone changed them since the download. Download the file again, make your edits "
            "in that copy, and keep the translation tool from removing them."
        )
    return XliffFile(run_id=files[0].get("id", ""), units=units)
