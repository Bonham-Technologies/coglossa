"""CGL-160: scanned PDFs and pictures of text, read by the ocr role's model."""

import time
from datetime import UTC, datetime

import pytest

from coglossa.ingest import pictures as picture_module
from coglossa.ingest.base import UNREAD_PREFIX, IngestError
from coglossa.ingest.pdf import NeedsOCRError
from coglossa.ingest.registry import PictureNeedsOCRError, check_extension
from coglossa.llm.agent import StructuredOutputError
from coglossa.llm.types import PermanentBackendError, TransientBackendError
from coglossa.pipeline import RunOptions, run_document
from coglossa.prompts.check import run_prompt_ids, validate_prompts
from coglossa.prompts.library import PromptLibrary
from coglossa.schema import FlagCode, Report
from coglossa.stages.context import StageContext
from coglossa.stages.ocr import (
    DRAWING_AT_ONCE,
    READ_FROM_PICTURE,
    UNREADABLE,
    page_paragraphs,
    pages_text,
    read_file,
)
from coglossa.testing.pdf import make_pdf
from coglossa.testing.pictures import (
    BLUE,
    GREEN,
    GREY,
    PAGE_TEXTS,
    RED,
    jpeg_scan,
    solid,
    tiff_pages,
)
from tests.conftest import BASE_CONFIG, build_config

OCR_MODELS = {**BASE_CONFIG["models"], "vision": {"backend": "fake", "context_window": 32768}}
OCR_ROLES = {**BASE_CONFIG["roles"], "ocr": {"model": "vision"}}


def ocr_config(**overrides):
    return build_config(models=OCR_MODELS, roles=OCR_ROLES, **overrides)


@pytest.fixture
def ctx(make_runner):
    cfg = ocr_config()
    return StageContext(cfg=cfg, runner=make_runner(cfg), target_lang="en")


def _pdf(tmp_path, *pages, name="scan.pdf"):
    path = tmp_path / name
    path.write_bytes(make_pdf(list(pages)))
    return path


def _picture_requests(fake_backend):
    return [r for r in fake_backend.requests if any(m.images for m in r.messages)]


# ------------------------------------------------------------------ without an ocr role


async def test_without_an_ocr_role_a_scanned_pdf_is_refused_as_before(tmp_path, make_runner):
    cfg = build_config()
    ctx = StageContext(cfg=cfg, runner=make_runner(cfg), target_lang="en")
    with pytest.raises(NeedsOCRError) as e:
        await read_file(_pdf(tmp_path, ["Texte."], jpeg_scan(RED)), ctx)
    assert str(e.value) == (
        "scan.pdf needs OCR (needs_ocr): page(s) 2 have no text layer; scanned pages are not "
        "supported yet, use a PDF with a text layer"
    )


async def test_without_an_ocr_role_a_picture_is_refused_in_plain_words(
    tmp_path, make_runner, fake_backend
):
    cfg = build_config()
    ctx = StageContext(cfg=cfg, runner=make_runner(cfg), target_lang="en")
    path = tmp_path / "letter.png"
    path.write_bytes(solid(RED))
    with pytest.raises(PictureNeedsOCRError) as e:
        await read_file(path, ctx)
    assert str(e.value) == (
        "letter.png is a picture, and reading text in pictures needs OCR (needs_ocr), which is "
        "not set up here; use a file with text in it, or ask your administrator to add a model "
        "that reads pictures"
    )
    assert fake_backend.requests == []


def test_picture_uploads_are_accepted_only_with_an_ocr_role():
    with pytest.raises(PictureNeedsOCRError):
        check_extension("Scan.JPG")
    check_extension("Scan.JPG", pictures=True)
    with pytest.raises(IngestError, match=r"supported: .*\.png.*\.tiff"):
        check_extension("old.doc", pictures=True)


def test_without_an_ocr_role_the_prompts_are_unchanged():
    assert "ocr" not in run_prompt_ids(build_config())
    assert "ocr_picture" not in run_prompt_ids(build_config())  # CGL-241
    assert run_prompt_ids(ocr_config())[-2:] == ["ocr", "ocr_picture"]
    validate_prompts(ocr_config(), PromptLibrary())


# ------------------------------------------------------------------ with an ocr role


async def test_scanned_pages_are_read_and_marked_in_page_order(tmp_path, ctx, fake_backend):
    path = _pdf(tmp_path, jpeg_scan(BLUE), ["Une page de texte."], jpeg_scan(RED))
    doc = await read_file(path, ctx)
    assert [(b.id, b.provenance.page, b.text, b.provenance.from_picture) for b in doc.blocks] == [
        ("b1", 1, "Il pleut depuis ce matin.", True),
        ("b2", 1, "Nous partirons demain.", True),
        ("b3", 2, "Une page de texte.", False),
        ("b4", 3, "Le chat dort sur le tapis.", True),
    ]
    assert [b.provenance.index for b in doc.blocks] == [0, 1, 2, 3]
    assert doc.format == "pdf"
    assert doc.notices == []
    requests = _picture_requests(fake_backend)
    assert len(requests) == 2  # the text page is not sent
    prompts = sorted(r.messages[0].content for r in requests)
    assert "page 1 of a document" in prompts[0] and "page 3 of a document" in prompts[1]
    assert all(UNREADABLE in p for p in prompts)
    record = ctx.runner.log.records[0]
    assert record.role == "ocr" and record.prompt_id == "ocr"
    assert record.request is not None and record.request["pictures"] == 1
    assert "base64" not in str(record.request)  # the picture's bytes are not kept


async def test_a_pdf_with_a_text_layer_sends_nothing(tmp_path, ctx, fake_backend):
    doc = await read_file(_pdf(tmp_path, ["Bonjour."]), ctx)
    assert [b.text for b in doc.blocks] == ["Bonjour."]
    assert fake_backend.requests == []


async def test_a_page_the_model_cannot_read_is_listed_by_number(tmp_path, ctx):
    path = _pdf(tmp_path, jpeg_scan(RED), jpeg_scan(GREY), jpeg_scan(GREEN), jpeg_scan(GREY))
    doc = await read_file(path, ctx)
    assert [b.provenance.page for b in doc.blocks] == [1, 3]
    assert doc.notices == [
        f"{UNREAD_PREFIX}pages 2 and 4, which couldn't be read from their pictures."
    ]


async def test_a_page_that_cannot_be_drawn_is_listed_too(tmp_path, ctx, monkeypatch):
    path = _pdf(tmp_path, jpeg_scan(RED), jpeg_scan(GREEN))
    real = picture_module.render_pdf_page

    def render(p, number):
        if number == 2:
            raise picture_module.PictureError("its picture is stored as JBIG2")
        return real(p, number)

    monkeypatch.setattr("coglossa.stages.ocr.render_pdf_page", render)
    doc = await read_file(path, ctx)
    assert [b.provenance.page for b in doc.blocks] == [1]
    assert doc.notices == [f"{UNREAD_PREFIX}page 2, which couldn't be read from its picture."]


async def test_a_model_that_fails_on_a_page_lists_it(tmp_path, ctx, fake_backend):
    fake_backend.script("picture", PermanentBackendError("fake: HTTP 400: bad image"))
    doc = await read_file(_pdf(tmp_path, jpeg_scan(RED), jpeg_scan(GREEN)), ctx)
    assert len(doc.blocks) == 1
    assert doc.notices[0].startswith(UNREAD_PREFIX)


async def test_a_file_with_no_page_that_could_be_read_is_refused(tmp_path, ctx, fake_backend):
    fake_backend.script("picture", *[StructuredOutputError("garbled")] * 2)
    with pytest.raises(IngestError) as e:
        await read_file(_pdf(tmp_path, jpeg_scan(RED), jpeg_scan(GREY)), ctx)
    assert str(e.value) == (
        "scan.pdf contains no text that could be read: pages 1 and 2 couldn't be read from "
        "their pictures (the model couldn't read it: garbled)"
    )
    assert e.value.retryable  # the model may read them another time (CGL-170)


async def test_an_unreadable_picture_file_is_refused(tmp_path, ctx):
    path = tmp_path / "blank.png"
    path.write_bytes(solid(GREY))
    with pytest.raises(IngestError) as e:
        await read_file(path, ctx)
    assert str(e.value) == (
        "blank.png contains no text that could be read: page 1 couldn't be read from its "
        "picture (the model found no text it could read)"
    )
    assert not e.value.retryable  # the picture has no text: a retry finds none either (CGL-170)


async def test_a_model_that_cannot_be_reached_fails_the_file(tmp_path, ctx, fake_backend):
    fake_backend.script("picture", *[TransientBackendError("fake: timeout")] * 3)
    with pytest.raises(IngestError, match="didn't answer, so page 1 couldn't be read; try again"):
        await read_file(_pdf(tmp_path, jpeg_scan(RED), ["Texte."]), ctx)


async def test_a_failing_page_stops_the_pages_still_waiting(tmp_path, make_runner, fake_backend):
    cfg = ocr_config(backends={"fake": {"base_url": "http://127.0.0.1:9/v1", "max_concurrency": 1}})
    ctx = StageContext(cfg=cfg, runner=make_runner(cfg), target_lang="en")
    fake_backend.script("picture", *[TransientBackendError("fake: timeout")] * 3)
    path = _pdf(tmp_path, *[jpeg_scan(RED)] * 4)
    with pytest.raises(IngestError):
        await read_file(path, ctx)
    assert len(_picture_requests(fake_backend)) == 3  # one page's attempts; no other page asked


async def test_picture_files_are_read(tmp_path, ctx):
    path = tmp_path / "pages.tiff"
    path.write_bytes(tiff_pages(GREEN, RED))
    doc = await read_file(path, ctx)
    assert doc.format == "tiff"
    assert [(b.provenance.page, b.text) for b in doc.blocks] == [
        (1, PAGE_TEXTS[GREEN]),
        (2, PAGE_TEXTS[RED]),
    ]
    assert all(b.provenance.locator == f"page {b.provenance.page}" for b in doc.blocks)


async def test_a_damaged_picture_file_is_refused(tmp_path, ctx):
    path = tmp_path / "photo.jpg"
    path.write_bytes(b"not a picture")
    with pytest.raises(IngestError, match="photo.jpg can't be read: it is not a picture"):
        await read_file(path, ctx)


async def test_too_many_pages_to_read_from_pictures(tmp_path, ctx, monkeypatch, fake_backend):
    monkeypatch.setattr("coglossa.stages.ocr.MAX_PAGES", 1)
    with pytest.raises(IngestError, match="has 2 pages to read from pictures, and at most 1"):
        await read_file(_pdf(tmp_path, jpeg_scan(RED), jpeg_scan(RED)), ctx)
    assert fake_backend.requests == []


def test_a_models_answer_becomes_paragraphs():
    answer = "```text\nLe chat-\nbon dort\nsur le tapis.\n\n\n  Fin.  \n```"
    assert page_paragraphs(answer) == ["Le chatbon dort sur le tapis.", "Fin."]
    assert page_paragraphs(f"{UNREADABLE}.") == []
    assert page_paragraphs(f"**{UNREADABLE.lower()}**") == []
    assert page_paragraphs(f"Titre\n\n{UNREADABLE}") == ["Titre"]


def test_pages_in_words():
    assert pages_text([3]) == "page 3"
    assert pages_text([3, 7]) == "pages 3 and 7"
    assert pages_text([2, 4, 9]) == "pages 2, 4 and 9"


# ------------------------------------------------------------------ end to end


async def _no_sleep(_):
    return None


async def test_a_scanned_pdf_runs_end_to_end_with_a_note_on_each_passage_read(
    tmp_path, fake_backend
):
    cfg = ocr_config()
    path = _pdf(tmp_path, ["Une page de texte."], jpeg_scan(RED), jpeg_scan(GREY))
    report = await run_document(
        path,
        cfg,
        {"fake": fake_backend},
        RunOptions(target_lang="en", source_lang="fr"),
        sleep=_no_sleep,
        now=lambda: datetime(2026, 12, 6, tzinfo=UTC),
    )
    assert isinstance(report, Report)
    by_text = {s.text: s for s in report.spans}
    read = by_text["[en] Le chat dort sur le tapis."]
    typed = by_text["[en] Une page de texte."]
    notes = [f for f in read.flags if f.code is FlagCode.READ_FROM_PICTURE]
    assert [f.explanation for f in notes] == [READ_FROM_PICTURE]
    assert READ_FROM_PICTURE == "Read from a picture of the page; check it against the original."
    assert not any(f.code is FlagCode.READ_FROM_PICTURE for f in typed.flags)
    unread = [n for n in report.notices if n.code is FlagCode.UNREAD_CONTENT]
    assert [n.explanation for n in unread] == [
        f"{UNREAD_PREFIX}page 3, which couldn't be read from its picture."
    ]
    assert report.usage.by_role["ocr"]["calls"] == 2
    assert report.config.roles["ocr"] == "vision"
    assert "ocr" in report.config.prompt_versions


async def test_without_an_ocr_role_a_run_of_a_scanned_pdf_stops(tmp_path, fake_backend):
    path = _pdf(tmp_path, ["Texte."], jpeg_scan(RED))
    with pytest.raises(NeedsOCRError):
        await run_document(
            path, build_config(), {"fake": fake_backend}, RunOptions(target_lang="en")
        )
    assert fake_backend.requests == []


async def test_few_pages_are_drawn_at_once(tmp_path, make_runner, monkeypatch):
    # drawing a page can take hundreds of MB, so a backend that takes many requests at once
    # doesn't make the worker draw as many pages at once
    cfg = ocr_config(backends={"fake": {"base_url": "http://127.0.0.1:9/v1", "max_concurrency": 8}})
    ctx = StageContext(cfg=cfg, runner=make_runner(cfg), target_lang="en")
    drawing, most = 0, 0
    draw = picture_module.render_pdf_page

    def counted(path, number):
        nonlocal drawing, most
        drawing += 1
        most = max(most, drawing)
        try:
            time.sleep(0.02)
            return draw(path, number)
        finally:
            drawing -= 1

    monkeypatch.setattr("coglossa.stages.ocr.render_pdf_page", counted)
    doc = await read_file(_pdf(tmp_path, *[jpeg_scan(RED)] * 8), ctx)
    assert len(doc.blocks) == 8
    assert most == DRAWING_AT_ONCE
