"""CGL-160: the worker reads scanned pages and pictures with the ocr role's model."""

from coglossa import service
from coglossa.ingest.base import UNREAD_PREFIX
from coglossa.llm.types import TransientBackendError
from coglossa.schema import FlagCode, RunState
from coglossa.stages.ocr import READ_FROM_PICTURE
from coglossa.store import runs
from coglossa.testing.pdf import make_pdf
from coglossa.testing.pictures import GREY, PAGE_TEXTS, RED, jpeg_scan, solid
from tests.conftest import BASE_CONFIG
from tests.worker.conftest import drain, make_services

MODELS = {**BASE_CONFIG["models"], "vision": {"backend": "fake", "context_window": 8192}}
ROLES = {**BASE_CONFIG["roles"], "ocr": {"model": "vision"}}


async def _upload(svc, name, data):
    opts = service.RunOptions(target_lang="en", source_lang="fr")
    return await service.submit_bytes(
        svc.db, svc.storage, svc.queue, svc.cfg, svc.prompts, name, data, opts, project="scans"
    )


async def test_a_scanned_pdf_runs_end_to_end(db, fake_backend, tmp_path):
    svc = make_services(db, fake_backend, tmp_path, models=MODELS, roles=ROLES)
    pdf = make_pdf([["Une page de texte."], jpeg_scan(RED), jpeg_scan(GREY)])
    run_id = await _upload(svc, "lettre scannée.pdf", pdf)
    await drain(svc)
    report = await service.build_report(svc.db, run_id)
    by_text = {s.text: s for s in report.spans}
    read = by_text[f"[en] {PAGE_TEXTS[RED]}"]
    assert [f.explanation for f in read.flags if f.code is FlagCode.READ_FROM_PICTURE] == [
        READ_FROM_PICTURE
    ]
    assert all(
        f.code is not FlagCode.READ_FROM_PICTURE for f in by_text["[en] Une page de texte."].flags
    )
    assert [n.explanation for n in report.notices if n.code is FlagCode.UNREAD_CONTENT] == [
        f"{UNREAD_PREFIX}page 3, which couldn't be read from its picture."
    ]
    assert [b.provenance.from_picture for b in report.blocks] == [False, True]
    ocr_calls = [c for c in report.llm_calls if c.role == "ocr"]
    assert len(ocr_calls) == 2 and all(c.prompt_id == "ocr" for c in ocr_calls)


async def test_a_picture_upload_runs_end_to_end(db, fake_backend, tmp_path):
    svc = make_services(db, fake_backend, tmp_path, models=MODELS, roles=ROLES)
    run_id = await _upload(svc, "page.png", solid(RED))
    await drain(svc)
    report = await service.build_report(svc.db, run_id)
    assert report.document.format == "png"
    assert [s.text for s in report.spans] == [f"[en] {PAGE_TEXTS[RED]}"]
    assert [f.code for f in report.spans[0].flags] == [FlagCode.READ_FROM_PICTURE]


async def test_a_model_that_does_not_answer_fails_the_run_naming_the_file(
    db, fake_backend, tmp_path
):
    svc = make_services(db, fake_backend, tmp_path, models=MODELS, roles=ROLES)
    fake_backend.script("picture", *[TransientBackendError("fake: timeout")] * 3)
    run_id = await _upload(svc, "photo de page.jpg", solid(RED, fmt="JPEG"))
    await drain(svc)
    async with svc.db.session() as s:
        run = await runs.get_run(s, run_id)
    assert run.state == RunState.FAILED
    assert run.error.startswith(
        "photo de page.jpg: the model that reads pictures of pages didn't answer"
    )
    # the model may answer later: a retry can help (CGL-170)
    assert (await service.run_progress(svc.db, run_id)).retryable is True
