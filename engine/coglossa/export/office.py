"""What the PowerPoint, Excel (CGL-110), OpenDocument (CGL-146) and same-file Word (CGL-240)
downloads share: they write the translation back into a copy of the original file, so they need
the file the run translated, unchanged."""

import hashlib
import io
import zipfile
from collections.abc import Callable
from collections.abc import Set as AbstractSet
from typing import Any, Protocol

from lxml import etree

from coglossa.export.rows import TranslatedBlock, source_name, translated_blocks
from coglossa.ingest.base import IngestError, check_office_zip, xml_parser
from coglossa.schema import Block, Report
from coglossa.text import clean_text


def a_file(app: str) -> str:
    """ "a PowerPoint file", "an Excel file", "an HTML file" """
    return f"{'an' if app[0] in 'AEIOU' or app == 'HTML' else 'a'} {app} file"


class ExportError(ValueError):
    """The download cannot be made; the message is for the person asking for it."""


def check_original(
    report: Report, original: bytes, fmt: str, app: str, ext: str, editor: str | None = None
) -> None:
    """Refuse what `check_unchanged` refuses, and a file that is not a package of the format."""
    check_unchanged(report, original, {fmt}, app)
    name = source_name(report).name
    try:
        is_zip = zipfile.is_zipfile(io.BytesIO(original))
        check_office_zip(name, original[:8], is_zip, app, ext, editor)
    except IngestError as e:
        raise ExportError(str(e)) from e


def check_unchanged(report: Report, original: bytes, formats: AbstractSet[str], app: str) -> None:
    """Refuse a run of a format not in `formats`, and a file that is not the one the run
    translated."""
    if report.document.format not in formats:
        raise ExportError(f"only a translation of {a_file(app)} can be downloaded as one")
    if hashlib.sha256(original).hexdigest() != report.document.sha256:
        name = source_name(report).name
        raise ExportError(f"the stored copy of {name} is not the file that was translated")


def blocks_in_order(report: Report) -> list[Block]:
    return sorted(report.blocks, key=lambda b: b.provenance.index)


def translations(
    report: Report, kept: AbstractSet[str] = frozenset()
) -> dict[str, TranslatedBlock]:
    """Each block's translation by block id, but for the blocks that keep their original words
    (`coglossa.export.kept`). Any other block left out had its sentences translated in an earlier
    block's passage, so its place is left empty."""
    return {i.block.id: i for i in translated_blocks(report) if i.block.id not in kept}


class _Located(Protocol):
    @property
    def locator(self) -> str: ...


def present_alt[T: _Located](
    items: list[T], report: Report, is_alt: Callable[[T], bool]
) -> list[T]:
    """The items a download walks, without the alt text (CGL-197), or a chart's or diagram's
    text (CGL-201), the run has no block for (`is_alt`): a file translated before such text was
    read keeps it as written. Every other item must still
    match a block, and every block an item."""
    located = {b.provenance.locator for b in report.blocks}
    return [i for i in items if not is_alt(i) or i.locator in located]


def alt_translation(item: TranslatedBlock | None) -> str | None:
    """The translation to write in place of an alt text; None keeps the original, which is never
    left empty (CGL-197)."""
    text = clean_text(item.text).strip() if item is not None else ""
    return text or None


def mismatch(report: Report, app: str) -> ExportError:
    return ExportError(
        f"{source_name(report).name} could not be written back as {a_file(app)}: it does "
        "not match the text that was translated"
    )


class ZipPackage:
    """A zip package edited as XML: the parts read with `xml` and marked in `changed` are
    written again; every other part is copied as it is, in its place and with its compression
    (an OpenDocument file's uncompressed `mimetype` stays first). A changed part the package
    didn't have (CGL-240: the relationships of a part that had none) is added at its end."""

    def __init__(self, data: bytes) -> None:
        self.zip = zipfile.ZipFile(io.BytesIO(data))
        self.changed: dict[str, bytes] = {}
        self.trees: dict[str, Any] = {}

    def xml(self, name: str) -> Any:
        if name not in self.trees:
            self.trees[name] = etree.fromstring(self.zip.read(name), xml_parser())
        return self.trees[name]

    def save(self, *, standalone: bool | None = True) -> bytes:
        for name, tree in self.trees.items():
            if name in self.changed:
                self.changed[name] = etree.tostring(
                    tree, xml_declaration=True, encoding="UTF-8", standalone=standalone
                )
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            for info in self.zip.infolist():
                z.writestr(info, self.changed.get(info.filename) or self.zip.read(info))
            for name in sorted(self.changed.keys() - set(self.zip.namelist())):
                z.writestr(name, self.changed[name], zipfile.ZIP_DEFLATED)
        return out.getvalue()
