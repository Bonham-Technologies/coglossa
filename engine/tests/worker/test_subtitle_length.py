"""CGL-148: a queued SRT or WebVTT run flags the passages in a subtitle too long to read, as the
passage panel, the report and the HTML download show them, with the run's own limits."""

from sqlalchemy import select

from coglossa import review, service
from coglossa.export.html import render_html
from coglossa.schema import FlagCode, FlagStatus, RunState
from coglossa.store import runs, subtitles
from coglossa.store.models import FlagRow, SpanRow
from tests.worker.conftest import drain, make_services, submit

CODE = FlagCode.SUBTITLE_TOO_LONG
# the fake models translate as "[en] <original>": cue 1 comes back 44 characters long
TEXT = (
    "1\n00:00:01,000 --> 00:00:10,000\nBonjour à toi et à tous tes amis venus.\n\n"
    "2\n00:00:11,000 --> 00:00:12,000\nNon.\n"
)


async def _spans(svc, run_id):
    async with svc.db.session() as s:
        return list(
            await s.scalars(
                select(SpanRow).where(SpanRow.run_id == run_id).order_by(SpanRow.ordinal)
            )
        )


async def test_a_long_cue_is_flagged_on_its_passage_in_the_panel_report_and_download(
    services, tmp_path
):
    run_id = await submit(services, tmp_path, TEXT, name="film.srt")
    await drain(services)
    assert await _state(services, run_id) is RunState.COMPLETE
    first, second = await _spans(services, run_id)
    detail = await review.span_detail(services.db, run_id, first.id)
    [flag] = [f for f in detail.flags if f.code is CODE]
    assert flag.status is FlagStatus.OPEN
    assert flag.explanation == (
        "In cue 1 at 00:00:01,000 the translation has a line of 44 characters (42 at most)."
    )
    assert flag.evidence["cues"][0]["over"] == [
        {"limit": "chars_per_line", "measured": 44, "allowed": 42, "original": 39}
    ]
    assert [f for f in (await review.span_detail(services.db, run_id, second.id)).flags] == []
    report = await service.build_report(services.db, run_id)
    assert [[f.code for f in s.flags if f.code is CODE] for s in report.spans] == [[CODE], []]
    assert "<b>This subtitle may be too long to read</b>: In cue 1" in render_html(report)


async def test_the_runs_own_limits_apply_and_a_plain_text_run_is_never_checked(
    db, fake_backend, tmp_path
):
    svc = make_services(db, fake_backend, tmp_path, subtitles={"max_chars_per_line": False})
    run_id = await submit(svc, tmp_path, TEXT, name="film.srt")
    plain = await submit(svc, tmp_path, "Bonjour à toi et à tous tes amis venus.", name="a.txt")
    await drain(svc)
    for run in (run_id, plain):
        report = await service.build_report(svc.db, run)
        assert all(f.code is not CODE for s in report.spans for f in s.flags)


async def test_refreshing_again_keeps_one_flag_and_what_a_person_decided(services, tmp_path):
    run_id = await submit(services, tmp_path, TEXT, name="film.srt")
    await drain(services)
    first, _ = await _spans(services, run_id)
    async with services.db.session() as s, s.begin():
        await subtitles.refresh(s, await runs.get_run(s, run_id))
    [flag] = [f for f in (await review.span_detail(services.db, run_id, first.id)).flags]
    await review.set_flag_status(services.db, run_id, int(flag.id), FlagStatus.ACCEPTED)
    async with services.db.session() as s, s.begin():
        await subtitles.refresh(s, await runs.get_run(s, run_id))
    async with services.db.session() as s:
        rows = list(await s.scalars(select(FlagRow).where(FlagRow.code == CODE.value)))
    assert [(r.span_id, r.status) for r in rows] == [(first.id, FlagStatus.ACCEPTED.value)]


async def test_a_reviewers_edit_brings_the_flags_up_to_date(services, tmp_path):
    run_id = await submit(services, tmp_path, TEXT, name="film.srt")
    await drain(services)
    first, second = await _spans(services, run_id)
    # the open flag goes once the cue fits
    detail = await review.edit_span(services.db, run_id, first.id, "Hello to all of you.")
    assert detail.flags == []
    # a cue made too long to read in its one second is flagged
    detail = await review.edit_span(services.db, run_id, second.id, "No, no, no, never, no way!")
    [flag] = detail.flags
    assert flag.code is CODE and flag.evidence["cues"][0]["over"][0]["limit"] == (
        "chars_per_second"
    )


async def _too_long(svc, run_id, span_id) -> list[str]:
    detail = await review.span_detail(svc.db, run_id, span_id)
    return [
        o["limit"] for f in detail.flags if f.code is CODE for o in f.evidence["cues"][0]["over"]
    ]


async def test_an_xliff_upload_use_everywhere_and_a_translators_version_bring_them_up_to_date(
    services, tmp_path
):
    from coglossa.export.xliff import read_xliff
    from tests.test_review_xliff import _download, _edit

    a = await submit(services, tmp_path, TEXT, name="a.srt")
    b = await submit(services, tmp_path, TEXT, name="b.srt")
    await drain(services)
    _, a2 = await _spans(services, a)
    _, b2 = await _spans(services, b)
    fast = "No, no, no, never, no way!"  # 26 characters in cue 2's one second
    # an XLIFF upload that makes a's cue 2 too fast to read flags it
    result = await review.import_xliff(
        services.db, a, read_xliff(_edit(await _download(services.db, a), p2=fast))
    )
    assert result.changed == 1
    assert await _too_long(services, a, a2.id) == ["chars_per_second"]
    # "use this version everywhere" writes it into b.srt too, which is flagged as well
    used = await review.use_everywhere(services.db, a, a2.id)
    assert used.changed == 1
    assert await _too_long(services, b, b2.id) == ["chars_per_second"]
    # a translator's version that fits takes the open flag off again
    candidates = (await review.span_detail(services.db, b, b2.id)).candidates
    await review.use_candidate(services.db, b, b2.id, sorted(c.translator for c in candidates)[0])
    assert await _too_long(services, b, b2.id) == []


async def _state(svc, run_id) -> RunState:
    async with svc.db.session() as s:
        return RunState((await runs.get_run(s, run_id)).state)
