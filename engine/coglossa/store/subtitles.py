"""Subtitles too long to read (CGL-148), for a stored run: when an SRT or WebVTT run finishes, and
when a reviewer changes a passage (an edit, a translator's version, an XLIFF upload, "use this
version everywhere"), each passage's flag is brought up to date from its current text and the
limits of the run's config snapshot. A flag a person accepted or dismissed is left as it is.
Functions take an AsyncSession and never commit."""

import uuid
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from coglossa.config import CoglossaConfig
from coglossa.ingest.subtitles import SRT, VTT
from coglossa.schema import FlagCode
from coglossa.stages.subtitle_length import long_cue_flags
from coglossa.store import outputs, runs
from coglossa.store.models import FlagRow, Run, SpanRow
from coglossa.store.repeats import sync_flag

CODE = FlagCode.SUBTITLE_TOO_LONG.value


async def refresh(s: AsyncSession, run: Run) -> None:
    """Flags each passage of `run` whose translation is in a subtitle too long to read, and
    takes the open flag off one that no longer is. Nothing for a run of another format."""
    doc = await runs.get_document(s, run.document_id)
    if doc.format not in (SRT, VTT):
        return
    limits = CoglossaConfig.model_validate(run.config_snapshot).subtitles
    blocks, segments = await runs.load_source(s, doc.id)
    stored = await outputs.load_spans(s, run.id)
    wanted = long_cue_flags(doc.format, blocks, segments, stored.spans, limits)
    rows: dict[uuid.UUID, list[FlagRow]] = defaultdict(list)
    for flag in await s.scalars(
        select(FlagRow)
        .join(SpanRow, SpanRow.id == FlagRow.span_id)
        .where(SpanRow.run_id == run.id, FlagRow.code == CODE)
        .order_by(FlagRow.id)
    ):
        rows[flag.span_id].append(flag)
    for span_id, row_id in stored.row_ids.items():
        await sync_flag(s, row_id, wanted.get(span_id), rows[row_id], code=CODE)
    await s.flush()
