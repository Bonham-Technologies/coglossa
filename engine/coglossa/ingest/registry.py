"""Pick an ingestor by file extension; third parties add formats via coglossa.ingestors
(entry point value: an Ingestor class). Subtitle files (CGL-131) are text, read by their own
ingestor. Recordings of speech (CGL-198, WAV, MP3, M4A) are heard by a speech model, with a
transcribe role only (coglossa.stages.transcribe): without one they are refused as needing a
speech model; a video is always refused, with a hint to save its sound as an audio file.
Pictures of text (CGL-160) are read by a model, with an ocr role only (coglossa.stages.ocr):
without one they are refused as needing OCR. Software string files (CGL-163) are JSON and .NET
RESX; a translation tool's XLIFF file (CGL-195) is read unit by unit; RTF and other XML are not
read."""

from collections.abc import Callable
from importlib.metadata import entry_points
from pathlib import Path, PurePosixPath

from coglossa.ingest import docx, pdf, pptx
from coglossa.ingest.audio import (
    AUDIO_EXTENSIONS,
    AudioNeedsSpeechModelError,
    VideoNotReadError,
    is_audio,
    is_video,
)
from coglossa.ingest.base import IngestError, Ingestor, UnsupportedFormatError
from coglossa.ingest.docx import DocxIngestor
from coglossa.ingest.epub import EpubIngestor
from coglossa.ingest.html import HtmlIngestor
from coglossa.ingest.jsonfile import JsonIngestor
from coglossa.ingest.markdown import MarkdownIngestor
from coglossa.ingest.odf import OdpIngestor, OdsIngestor, OdtIngestor
from coglossa.ingest.pdf import PdfIngestor
from coglossa.ingest.pictures import PICTURE_EXTENSIONS, EmbeddedPicture, is_picture
from coglossa.ingest.pptx import PptxIngestor
from coglossa.ingest.resx import ResxIngestor
from coglossa.ingest.subtitles import SrtIngestor, VttIngestor
from coglossa.ingest.txt import TextIngestor
from coglossa.ingest.xliff import XliffIngestor, is_xliff_format
from coglossa.ingest.xlsx import XlsxIngestor
from coglossa.schema import Block, BlockKind, SourceDocument
from coglossa.segment.markup import char_keys, marks_from_keys
from coglossa.text import clean_text


def available_ingestors() -> list[Ingestor]:
    ingestors: list[Ingestor] = [
        TextIngestor(),
        MarkdownIngestor(),
        DocxIngestor(),
        HtmlIngestor(),
        EpubIngestor(),
        PdfIngestor(),
        PptxIngestor(),
        XlsxIngestor(),
        OdtIngestor(),
        OdsIngestor(),
        OdpIngestor(),
        SrtIngestor(),
        VttIngestor(),
        JsonIngestor(),
        ResxIngestor(),
        XliffIngestor(),
    ]
    ingestors += [ep.load()() for ep in entry_points(group="coglossa.ingestors")]
    return ingestors


class PictureNeedsOCRError(IngestError):
    """A picture of text, and no model to read it (CGL-160)."""

    retryable = True  # a model that reads pictures can be set up, and a retry then reads it

    def __init__(self, name: str) -> None:
        super().__init__(
            f"{name} is a picture, and reading text in pictures needs OCR (needs_ocr), which is "
            "not set up here; use a file with text in it, or ask your administrator to add a "
            "model that reads pictures"
        )


def check_extension(name: str, *, pictures: bool = False, audio: bool = False) -> None:
    """Fail fast on a file name no ingestor handles (uploads have no path to check).
    `pictures`: an ocr role reads pictures of text (CGL-160); without one they are refused.
    `audio`: a transcribe role hears recordings (CGL-198); without one they are refused."""
    ext = PurePosixPath(name).suffix.lower()
    if is_video(name):
        raise VideoNotReadError(PurePosixPath(name).name, audio=audio)
    if is_audio(name):
        if not audio:
            raise AudioNeedsSpeechModelError(PurePosixPath(name).name)
        return
    if is_picture(name):
        if not pictures:
            raise PictureNeedsOCRError(PurePosixPath(name).name)
        return
    ingestors = available_ingestors()
    if not any(ext in i.extensions for i in ingestors):
        supported = sorted({e for i in ingestors for e in i.extensions})
        if pictures:
            supported = sorted({*supported, *PICTURE_EXTENSIONS})
        if audio:
            supported = sorted({*supported, *AUDIO_EXTENSIONS})
        raise UnsupportedFormatError(
            f"unsupported file type '{ext or name}'; supported: {', '.join(supported)}"
        )


def check_supported(path: Path, *, pictures: bool = False, audio: bool = False) -> None:
    """Fail fast on a missing file or an extension no ingestor handles."""
    if not path.is_file():
        raise IngestError(f"input file not found: {path}")
    check_extension(path.name, pictures=pictures, audio=audio)


def _cleaned(block: Block) -> Block:
    """The block with clean text; its marks follow the characters they cover."""
    literals = [clean_text(t) for t in block.provenance.literals]
    if not block.provenance.marks:
        provenance = block.provenance.model_copy(update={"literals": literals})
        return block.model_copy(update={"text": clean_text(block.text), "provenance": provenance})
    keys = char_keys(len(block.text), block.provenance.marks)
    kept = [(clean_text(c), k) for c, k in zip(block.text, keys, strict=True)]
    text = "".join(c for c, _ in kept)
    marks = marks_from_keys(text, [k for c, k in kept if c])
    provenance = block.provenance.model_copy(update={"marks": marks, "literals": literals})
    return block.model_copy(update={"text": text, "provenance": provenance})


def ingest_file(path: Path) -> SourceDocument:
    check_supported(path)
    ext = path.suffix.lower()
    for ingestor in available_ingestors():
        if ext in ingestor.extensions:
            try:
                doc = ingestor.ingest(path)
            except OSError as e:
                message = f"{path.name} cannot be read: {e.strerror or e}"
                raise IngestError(message, retryable=True) from e  # the disk, not the file
            return finish_document(path, doc)
    raise AssertionError("unreachable")  # pragma: no cover - check_supported guarantees a match


# CGL-241: the formats whose pictures are read with an ocr role, and how each finds them
_PICTURE_READERS: dict[str, Callable[[Path], tuple[SourceDocument, list[EmbeddedPicture]]]] = {
    ".docx": docx.read_with_pictures,
    ".pptx": pptx.read_with_pictures,
    ".pdf": pdf.read_with_pictures,
}


def holds_pictures(name: str) -> bool:
    """A file whose pictures a model reads when there is an ocr role (CGL-241)."""
    return PurePosixPath(name).suffix.lower() in _PICTURE_READERS


def ingest_with_pictures(path: Path) -> tuple[SourceDocument, list[EmbeddedPicture]]:
    """As ingest_file, for a Word, PowerPoint or PDF file read with an ocr role (CGL-241): the
    document, not yet finished (finish_document comes once the text in its pictures is in),
    and the pictures in it."""
    check_supported(path, pictures=True)
    try:
        return _PICTURE_READERS[path.suffix.lower()](path)
    except OSError as e:
        message = f"{path.name} cannot be read: {e.strerror or e}"
        raise IngestError(message, retryable=True) from e  # the disk, not the file


def finish_document(path: Path, doc: SourceDocument) -> SourceDocument:
    """An ingested document with clean text; refused when it has nothing to translate."""
    if any(clean_text(b.text) != b.text for b in doc.blocks):  # NUL, form feeds, ...
        blocks = [_cleaned(b) for b in doc.blocks]
        doc = doc.model_copy(update={"blocks": blocks})
    texts = [b for b in doc.blocks if b.kind is not BlockKind.BREAK and b.text.strip()]
    if not texts:
        raise IngestError(f"{path.name} contains no translatable text")
    if all(b.provenance.keep is not None for b in texts) and is_xliff_format(doc.format):
        raise IngestError(
            f"{path.name} contains nothing to translate: every unit is final, locked or marked "
            "not to translate in the translation tool"
        )
    if all(b.provenance.keep is not None for b in texts):
        raise IngestError(
            f"{path.name} contains no translatable text: all of it is code or marked "
            "not to translate"
        )
    return doc
