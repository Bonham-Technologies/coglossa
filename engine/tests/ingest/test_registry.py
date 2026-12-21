from pathlib import Path

import pytest

from coglossa.ingest import registry
from coglossa.ingest.audio import AudioNeedsSpeechModelError
from coglossa.ingest.base import IngestError, UnsupportedFormatError
from coglossa.schema import SourceDocument


def test_dispatches_by_extension_case_insensitively(tmp_path):
    path = tmp_path / "A.TXT"
    path.write_text("Hello.", encoding="utf-8")
    assert registry.ingest_file(path).format == "txt"


def test_unsupported_extension(tmp_path):
    path = tmp_path / "scan.rtf"
    path.write_bytes(b"x")
    with pytest.raises(UnsupportedFormatError, match=r"unsupported file type '\.rtf'") as e:
        registry.ingest_file(path)
    assert ".pptx" in str(e.value) and ".xlsx" in str(e.value)  # CGL-110
    assert ".srt" in str(e.value) and ".vtt" in str(e.value)  # CGL-131
    assert all(ext in str(e.value) for ext in (".odt", ".ods", ".odp"))  # CGL-146


def test_opendocument_files_are_accepted():
    """CGL-146: OpenDocument text, spreadsheets and presentations, not drawings or formulas."""
    for name in ("Rapport.ODT", "ventes.ods", "slides.odp"):
        registry.check_extension(name)
    for name in ("dessin.odg", "formule.odf", "plat.fodt"):
        with pytest.raises(UnsupportedFormatError):
            registry.check_extension(name)


def test_powerpoint_and_excel_files_are_accepted():
    registry.check_extension("Slides.PPTX")
    registry.check_extension("Budget.xlsx")
    with pytest.raises(UnsupportedFormatError):
        registry.check_extension("old.ppt")


def test_subtitle_files_are_accepted():
    """CGL-131: subtitle files are text, read by their own ingestor; speech is not (CGL-198: a
    recording needs a speech model)."""
    registry.check_extension("Film.SRT")
    registry.check_extension("film.vtt")
    for name in ("film.ass", "film.mp4"):
        with pytest.raises(UnsupportedFormatError):
            registry.check_extension(name)
    with pytest.raises(AudioNeedsSpeechModelError):
        registry.check_extension("film.wav")


def test_software_string_files_are_accepted():
    """CGL-163: JSON and RESX string files; RTF and other XML are not read."""
    registry.check_extension("en.JSON")
    registry.check_extension("Strings.resx")
    for name in ("letter.rtf", "data.xml", "Strings.resw"):
        with pytest.raises(UnsupportedFormatError):
            registry.check_extension(name)


def test_missing_file(tmp_path):
    with pytest.raises(IngestError, match="not found"):
        registry.ingest_file(tmp_path / "nope.txt")


def test_document_without_text_is_rejected(tmp_path):
    path = tmp_path / "breaks.txt"
    path.write_text("* * *\n\n---\n", encoding="utf-8")
    with pytest.raises(IngestError, match="no translatable text"):
        registry.ingest_file(path)


def test_plugin_ingestors(tmp_path, monkeypatch):
    class RtfIngestor:
        format = "rtf"
        extensions = (".rtf",)

        def ingest(self, path):
            return SourceDocument(source_path=str(path), format="rtf", sha256="0", blocks=[])

    class EP:
        name = "rtf"

        def load(self):
            return RtfIngestor

    monkeypatch.setattr(registry, "entry_points", lambda group: [EP()])
    path = tmp_path / "x.rtf"
    path.write_bytes(b"")
    with pytest.raises(IngestError, match="no translatable text"):
        registry.ingest_file(path)


def test_unreadable_file_is_ingest_error(tmp_path, monkeypatch):
    path = tmp_path / "locked.txt"
    path.write_text("Hello.", encoding="utf-8")

    def deny(self):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "read_bytes", deny)
    with pytest.raises(IngestError, match="cannot be read: Permission denied") as exc_info:
        registry.ingest_file(path)
    assert isinstance(exc_info.value.__cause__, PermissionError)


def test_nul_characters_are_removed_from_text_files(tmp_path):
    path = tmp_path / "nul.txt"
    path.write_text("Le chat\x00 dort.\n\n\x00\n\nIl pleut.", encoding="utf-8")
    doc = registry.ingest_file(path)
    assert [b.text for b in doc.blocks] == ["Le chat dort.", "Il pleut."]


def test_control_characters_are_cleaned_from_every_block(tmp_path):
    path = tmp_path / "controls.txt"
    path.write_text("Le chat\x0cdort.\x01\n\nIl\x0bpleut.\x1f", encoding="utf-8")
    doc = registry.ingest_file(path)
    assert [b.text for b in doc.blocks] == ["Le chat\ndort.", "Il\npleut."]


def test_nul_characters_are_removed_from_plugin_ingestor_blocks(tmp_path, monkeypatch):
    from coglossa.ingest.base import make_blocks
    from coglossa.schema import BlockKind

    class RtfIngestor:
        format = "rtf"
        extensions = (".rtf",)

        def ingest(self, path):
            blocks = make_blocks(str(path), [(BlockKind.PARAGRAPH, "Bon\x00jour\x0c.", None)])
            return SourceDocument(source_path=str(path), format="rtf", sha256="0", blocks=blocks)

    class EP:
        name = "rtf"

        def load(self):
            return RtfIngestor

    monkeypatch.setattr(registry, "entry_points", lambda group: [EP()])
    path = tmp_path / "x.rtf"
    path.write_bytes(b"")
    assert [b.text for b in registry.ingest_file(path).blocks] == ["Bonjour\n."]


def test_cleaning_a_blocks_text_keeps_its_marks_on_their_words(tmp_path, monkeypatch):
    """CGL-108: characters the registry removes shift the marks after them."""
    from coglossa.ingest.base import make_blocks
    from coglossa.schema import BlockKind, InlineMark, MarkKind

    class RtfIngestor:
        format = "rtf"
        extensions = (".rtf",)

        def ingest(self, path):
            text = "Bon\x00jour \x01chat."
            mark = InlineMark(start=10, end=14, kind=MarkKind.BOLD)
            blocks = make_blocks(str(path), [(BlockKind.PARAGRAPH, text, None)], [[mark]])
            return SourceDocument(source_path=str(path), format="rtf", sha256="0", blocks=blocks)

    class EP:
        name = "rtf"

        def load(self):
            return RtfIngestor

    monkeypatch.setattr(registry, "entry_points", lambda group: [EP()])
    path = tmp_path / "x.rtf"
    path.write_bytes(b"")
    block = registry.ingest_file(path).blocks[0]
    assert block.text == "Bonjour chat."
    assert [block.text[m.start : m.end] for m in block.provenance.marks] == ["chat"]


@pytest.mark.parametrize("marked", [False, True])
def test_cleaning_a_blocks_text_cleans_its_literals_too(tmp_path, monkeypatch, marked):
    """CGL-111: protected text inside a block stays a piece of its cleaned text."""
    from coglossa.ingest.base import make_blocks
    from coglossa.schema import BlockKind, InlineMark, MarkKind

    class RtfIngestor:
        format = "rtf"
        extensions = (".rtf",)

        def ingest(self, path):
            text = "Run make\x00 test."
            marks = [[InlineMark(start=0, end=3, kind=MarkKind.BOLD)]] if marked else None
            blocks = make_blocks(
                str(path),
                [(BlockKind.PARAGRAPH, text, None)],
                marks,
                [(None, ["make\x00 test"])],
            )
            return SourceDocument(source_path=str(path), format="rtf", sha256="0", blocks=blocks)

    class EP:
        name = "rtf"

        def load(self):
            return RtfIngestor

    monkeypatch.setattr(registry, "entry_points", lambda group: [EP()])
    path = tmp_path / "x.rtf"
    path.write_bytes(b"")
    block = registry.ingest_file(path).blocks[0]
    assert block.text == "Run make test." and block.provenance.literals == ["make test"]


def test_a_refusal_names_each_language_once():
    """CGL-252: languages a speech model does not hear are named, each name once."""
    message = str(AudioNeedsSpeechModelError("talk.mp3", source="fr", targets=["pt-BR", "pt-PT"]))
    assert "not set up for French into Portuguese;" in message
    unknown = str(AudioNeedsSpeechModelError("talk.mp3", targets=["en", "de"]))
    assert "not set up for translations into English or German;" in unknown
