"""Projects, documents and runs in the shapes the REST API returns (spec §8.1, §8.2). Reads use
one short session each; writes take the locks the run lifecycle uses."""

import asyncio
import dataclasses
import tempfile
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import Select, func, not_, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from coglossa import access, service
from coglossa.access import EVERYONE, Viewer
from coglossa.concordance import OTHERS, TermView
from coglossa.export.glossary import (
    GlossaryDownloadFormat,
    glossary_csv,
    glossary_entries,
    glossary_tbx,
)
from coglossa.export.kept import KEPT_FORMATS, kept_notices
from coglossa.export.subtitles import subtitle_notices
from coglossa.glossary_import import (
    ImportStatus,
    ParsedGlossary,
    glossary_format,
    merge_import,
    parse_glossary,
    plan_import,
)
from coglossa.ingest.markdown import MARKDOWN_FORMATS
from coglossa.ingest.pairs import made_elsewhere
from coglossa.ingest.subtitles import is_timed
from coglossa.ingest.xliff import is_xliff_format
from coglossa.memory import TmxRead, read_tmx
from coglossa.people import People, TeamFilter, nfc, team_key
from coglossa.problems import run_problems
from coglossa.schema import (
    DocumentProfile,
    FlagStatus,
    Guide,
    PipelineProfile,
    Reliability,
    RunState,
)
from coglossa.schema.views import (
    DocumentRun,
    DocumentSummary,
    GlossaryImportPreview,
    GlossaryImportResult,
    GlossaryImportTerm,
    GuideVersionInfo,
    GuideView,
    MemoryFound,
    MemoryImportResult,
    MemoryPair,
    MemoryRemoveResult,
    MemoryTerm,
    MemoryUnitView,
    ProjectInfo,
    RunDetail,
    RunSummary,
    SetLanguage,
    TermRendering,
)
from coglossa.scoring.aggregate import document_notices, elsewhere_notices, unread_notices
from coglossa.store import memory as memory_store
from coglossa.store import outputs, runs, versions
from coglossa.store import review as review_store
from coglossa.store.db import Database
from coglossa.store.models import Document, FlagRow, GuideVersion, Project, Run, SpanRow
from coglossa.store.search import search_needle
from coglossa.text import clean_guide, clean_text

MAX_PROJECT_NAME = 200
_NO_GUIDE = Guide(summary="", style_guide="")
_REPORTABLE = frozenset({RunState.COMPLETE, RunState.COMPLETE_WITH_ERRORS})


def _projects_query() -> Select[tuple[Project, int, int]]:
    documents = (
        select(func.count(Document.id)).where(Document.project_id == Project.id).scalar_subquery()
    )
    run_count = (
        select(func.count(Run.id))
        .join(Document, Run.document_id == Document.id)
        .where(Document.project_id == Project.id)
        .scalar_subquery()
    )
    return select(Project, documents, run_count)


async def _set_languages(
    s: AsyncSession, projects: list[Project]
) -> dict[uuid.UUID, list[SetLanguage]]:
    """Three queries for the whole list: the languages of the runs, each language's set guide
    version (runs.prior_guide's SQL mirror) and its instructions for the translators (CGL-284)."""
    ids = [p.id for p in projects]
    if not ids:
        return {}
    first = func.min(Run.created_at)
    used: dict[uuid.UUID, list[str]] = defaultdict(list)
    for project_id, lang, _ in await s.execute(
        select(Document.project_id, Run.target_lang, first)
        .join(Run, Run.document_id == Document.id)
        .where(Document.project_id.in_(ids))
        .group_by(Document.project_id, Run.target_lang)
        .order_by(Document.project_id, first, Run.target_lang)
    ):
        used[project_id].append(lang)
    versions = {
        (project_id, lang): version
        for project_id, lang, version in await s.execute(
            select(
                GuideVersion.project_id, GuideVersion.target_lang, func.max(GuideVersion.version)
            )
            .outerjoin(Run, Run.id == GuideVersion.source_run_id)
            .where(GuideVersion.project_id.in_(ids), runs.usable_guide_version())
            .group_by(GuideVersion.project_id, GuideVersion.target_lang)
        )
    }
    # runs.current_instructions for the whole list, from each language's newest version alone
    key = (GuideVersion.project_id, GuideVersion.target_lang)
    newest = (
        select(*key, func.max(GuideVersion.version))
        .where(GuideVersion.project_id.in_(ids))
        .group_by(*key)
    )
    instructions = {
        (project_id, lang): text
        for project_id, lang, text in await s.execute(
            select(*key, GuideVersion.content[runs.INSTRUCTIONS].astext).where(
                tuple_(*key, GuideVersion.version).in_(newest)
            )
        )
    }
    return {
        p.id: [
            SetLanguage(
                target_lang=lang,
                guide_version=versions.get((p.id, lang)),
                instructions=instructions.get((p.id, lang)) or "",
            )
            for lang in runs.ordered_languages(p.target_lang, used[p.id])
        ]
        for p in projects
    }


_STOPPED = frozenset({RunState.FAILED, RunState.CANCELLED})
_FINISHED = frozenset({RunState.COMPLETE, RunState.COMPLETE_WITH_ERRORS})


@dataclass(frozen=True)
class _SetSummary:
    """What the web app's sidebar shows for a project (UI spec §8.1)."""

    last_activity_at: datetime | None = None
    translating: int = 0
    ready: int = 0
    failed: int = 0
    open_flags: int = 0


async def _set_summaries(
    s: AsyncSession, project_ids: list[uuid.UUID]
) -> dict[uuid.UUID, _SetSummary]:
    """Three grouped queries for the whole list, never one per project."""
    if not project_ids:
        return {}
    rank = func.row_number().over(
        partition_by=(Run.document_id, Run.target_lang),
        order_by=(Run.created_at.desc(), Run.id.desc()),
    )
    ranked = (
        select(Run.id, Run.state, Document.project_id, rank.label("rank"))
        .join(Document, Run.document_id == Document.id)
        .where(
            Document.project_id.in_(project_ids),
            Document.id.not_in(runs.replaced_documents()),  # CGL-271
        )
        .subquery()
    )
    newest = (
        await s.execute(
            select(ranked.c.id, ranked.c.state, ranked.c.project_id).where(ranked.c.rank == 1)
        )
    ).all()
    open_by_run: dict[uuid.UUID, int] = {}
    if newest:
        open_by_run = dict(
            (
                await s.execute(
                    select(SpanRow.run_id, func.count(FlagRow.id))
                    .join(FlagRow, FlagRow.span_id == SpanRow.id)
                    .where(
                        SpanRow.run_id.in_([row.id for row in newest]),
                        FlagRow.status == FlagStatus.OPEN.value,
                    )
                    .group_by(SpanRow.run_id)
                )
            ).all()
        )
    latest = func.greatest(Run.created_at, func.coalesce(Run.finished_at, Run.created_at))
    activity = dict(
        (
            await s.execute(
                select(Document.project_id, func.max(latest))
                .join(Run, Run.document_id == Document.id)
                .where(Document.project_id.in_(project_ids))
                .group_by(Document.project_id)
            )
        ).all()
    )
    counts: dict[uuid.UUID, dict[str, int]] = defaultdict(
        lambda: {"translating": 0, "ready": 0, "failed": 0, "open_flags": 0}
    )
    for row in newest:
        c = counts[row.project_id]
        # compared as strings: a state a newer version wrote is not in RunState, and counts as
        # in progress rather than as ready
        if row.state in _STOPPED:
            c["failed"] += 1
        elif row.state in _FINISHED:
            c["ready"] += 1
        else:
            c["translating"] += 1
        c["open_flags"] += open_by_run.get(row.id, 0)
    return {
        pid: _SetSummary(last_activity_at=activity.get(pid), **counts[pid]) for pid in project_ids
    }


def _project_info(
    project: Project,
    documents: int,
    run_count: int,
    languages: list[SetLanguage],
    summary: _SetSummary,
) -> ProjectInfo:
    activity = summary.last_activity_at
    return ProjectInfo(
        id=str(project.id),
        name=project.name,
        target_lang=project.target_lang,
        source_lang=project.source_lang,
        pipeline_profile=PipelineProfile(project.pipeline_profile)
        if project.pipeline_profile
        else None,
        team=project.team,
        created_by=project.created_by,
        created_at=project.created_at,
        documents=documents,
        runs=run_count,
        guide_version=languages[0].guide_version if languages else None,
        languages=languages,
        last_activity_at=max(project.created_at, activity) if activity else project.created_at,
        files_translating=summary.translating,
        files_ready=summary.ready,
        files_failed=summary.failed,
        open_flags=summary.open_flags,
    )


def _clean_name(name: str) -> str:
    name = clean_text(name).strip()
    if not name:
        raise service.InvalidRequestError("a project needs a name")
    if len(name) > MAX_PROJECT_NAME:
        raise service.InvalidRequestError(
            f"project names are at most {MAX_PROJECT_NAME} characters"
        )
    return name


async def create_project(
    db: Database,
    name: str,
    *,
    target_lang: str,
    source_lang: str | None = None,
    pipeline_profile: PipelineProfile | None = None,
    team: str | None = None,
    created_by: str | None = None,
) -> ProjectInfo:
    name = _clean_name(name)
    project = Project(
        name=name,
        target_lang=target_lang,
        source_lang=source_lang,
        pipeline_profile=pipeline_profile.value if pipeline_profile else None,
        team=team,
        created_by=None if created_by is None else nfc(created_by),  # access._sql_key
    )
    try:
        async with db.session() as s, s.begin():
            s.add(project)
            await s.flush()
    except IntegrityError as e:  # the name is unique
        raise service.ConflictError(f"a project named '{name}' already exists") from e
    return await get_project(db, project.id)


async def rename_project(db: Database, project_id: uuid.UUID, name: str) -> ProjectInfo:
    return await update_project(db, project_id, name=name)


async def set_team(db: Database, project_id: uuid.UUID, team: str | None) -> ProjectInfo:
    """CGL-26: an admin moves a set into a team (None: personal to its creator)."""
    return await update_project(db, project_id, team=team, move=True)


async def update_project(
    db: Database,
    project_id: uuid.UUID,
    *,
    name: str | None = None,
    team: str | None = None,
    move: bool = False,
) -> ProjectInfo:
    """Renames the set (`name`) and/or, with `move`, sets its team, in one transaction: a taken
    name (409) or a blank one (422) changes nothing (CGL-31)."""
    if name is not None:
        name = _clean_name(name)
    try:
        async with db.session() as s, s.begin():
            project = await runs.lock_project(s, project_id)
            if move:
                project.team = team
            if name is not None:
                project.name = name
    except IntegrityError as e:  # the name is unique
        if name is None:
            raise
        raise service.ConflictError(f"a project named '{name}' already exists") from e
    return await get_project(db, project_id)


async def known_teams(db: Database, people: People, viewer: Viewer, teams: TeamFilter) -> list[str]:
    """Teams to suggest when moving a set: the people file's, those of existing sets and the
    viewer's own, one spelling each; only those `teams` allows (CGL-74), so a set already in
    a broad group's team does not bring that group back into the picker."""
    async with db.session() as s:
        on_sets = list(  # the earliest set's spelling of a team wins
            await s.scalars(
                select(Project.team)
                .where(Project.team.is_not(None))
                .order_by(Project.created_at, Project.id)
            )
        )
    names: dict[str, str] = {}
    for team in [*people.all_teams(), *on_sets, *viewer.team_names]:
        if teams.allows(team):
            names.setdefault(team_key(team), team)
    return sorted(names.values(), key=team_key)


async def list_projects(db: Database, viewer: Viewer = EVERYONE) -> list[ProjectInfo]:
    """The sets `viewer` may see (CGL-26); everyone's for the CLI."""
    async with db.session() as s:
        query = _projects_query().where(access.visible(viewer)).order_by(Project.name)
        rows = (await s.execute(query)).all()
        summaries = await _set_summaries(s, [row[0].id for row in rows])
        languages = await _set_languages(s, [row[0] for row in rows])
    return [_project_info(*row, languages[row[0].id], summaries[row[0].id]) for row in rows]


async def get_project(db: Database, project_id: uuid.UUID) -> ProjectInfo:
    async with db.session() as s:
        row = (await s.execute(_projects_query().where(Project.id == project_id))).one_or_none()
        if row is None:
            raise runs.NotFoundError(f"project {project_id} not found")
        summaries = await _set_summaries(s, [project_id])
        languages = await _set_languages(s, [row[0]])
    return _project_info(*row, languages[project_id], summaries[project_id])


async def document_project(db: Database, document_id: uuid.UUID) -> ProjectInfo:
    """The project a document belongs to (its defaults apply to a new run of it)."""
    async with db.session() as s:
        doc = await runs.get_document(s, document_id)
    return await get_project(db, doc.project_id)


# A run summary reads neither column; the polled list reads skip them (CGL-101). raiseload
# turns a stray read into an error rather than a lazy load the async session cannot run.
_SUMMARY_ONLY = (
    defer(Run.config_snapshot, raiseload=True),
    defer(Run.prompt_versions, raiseload=True),
)


def run_summary(run: Run, doc: Document) -> RunSummary:
    profile = run.profile or {}
    chosen = profile.get("pipeline_profile") or run.pipeline_profile
    return RunSummary(
        id=str(run.id),
        project_id=str(doc.project_id),
        document_id=str(doc.id),
        filename=doc.filename,
        state=RunState(run.state),
        target_lang=run.target_lang,
        source_lang=profile.get("source_lang") or run.source_lang,
        pipeline_profile=PipelineProfile(chosen) if chosen else None,
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
        error=run.error,
        translated_elsewhere=made_elsewhere(doc.format),
    )


async def list_documents(db: Database, project_id: uuid.UUID) -> list[DocumentSummary]:
    async with db.session() as s:
        await runs.get_project(s, project_id)
        docs = list(
            await s.scalars(
                select(Document)
                .where(Document.project_id == project_id)
                .order_by(Document.created_at.desc(), Document.id)
            )
        )
        run_rows = await s.scalars(
            select(Run)
            .options(*_SUMMARY_ONLY)
            .where(Run.document_id.in_([d.id for d in docs]))
            .order_by(Run.created_at.desc(), Run.id)
        )
        by_document: dict[uuid.UUID, list[Run]] = defaultdict(list)
        for run in run_rows:
            by_document[run.document_id].append(run)
        to_check = await review_store.to_check_counts(
            s, [run.id for listed in by_document.values() for run in listed]
        )
    return [
        DocumentSummary(
            id=str(d.id),
            project_id=str(d.project_id),
            filename=d.filename,
            format=d.format,
            created_at=d.created_at,
            ingested=d.ingested_at is not None,
            version=versions.number(d),
            replaces=str(d.replaces_id) if d.replaces_id is not None else None,
            runs=[
                DocumentRun(**dict(run_summary(r, d)), to_check=to_check.get(r.id, 0))
                for r in by_document[d.id]
            ],
        )
        for d in docs
    ]


async def list_runs(
    db: Database,
    *,
    project_id: uuid.UUID | None = None,
    document_id: uuid.UUID | None = None,
    limit: int = 100,
    viewer: Viewer = EVERYONE,
) -> list[RunSummary]:
    query = (
        select(Run, Document)
        .options(*_SUMMARY_ONLY)
        .join(Document, Run.document_id == Document.id)
        .join(Project, Project.id == Document.project_id)
        .where(access.visible(viewer))
    )
    if project_id is not None:
        query = query.where(Document.project_id == project_id)
    if document_id is not None:
        query = query.where(Run.document_id == document_id)
    async with db.session() as s:
        rows = (await s.execute(query.order_by(Run.created_at.desc(), Run.id).limit(limit))).all()
    return [run_summary(run, doc) for run, doc in rows]


async def run_summaries(db: Database, run_ids: list[uuid.UUID]) -> list[RunSummary]:
    """Several runs' summaries in one query, in the order asked; a run that does not exist is
    left out."""
    async with db.session() as s:
        rows = (
            await s.execute(
                select(Run, Document)
                .join(Document, Run.document_id == Document.id)
                .where(Run.id.in_(run_ids))
            )
        ).all()
    found = {run.id: run_summary(run, doc) for run, doc in rows}
    return [found[run_id] for run_id in run_ids if run_id in found]


async def run_detail(db: Database, run_id: uuid.UUID) -> RunDetail:
    async with db.session() as s:
        run = await runs.get_run(s, run_id)
        doc = await runs.get_document(s, run.document_id)
        guide = (
            await runs.get_guide_version(s, run.guide_version_id) if run.guide_version_id else None
        )
        stats = await review_store.review_stats(s, run_id)
        # CGL-203: a translation tool's file whose units came with translations to check
        some_elsewhere = is_xliff_format(doc.format) and await runs.holds_given(s, doc.id)
        scored = await review_store.has_scores(s, run_id)
        rows = await runs.stage_rows(s, run_id)
        problems = run_problems(service.stage_errors(rows))
        unread = service.ingest_notices(rows)
        pairing = service.ingest_pairing(next((r for r in rows if r.stage == "ingest"), None))
        compared = await versions.comparison(s, run_id, rows)
        downloads = []
        # CGL-136, CGL-138: the cues the subtitle download leaves empty, and a download saved as
        # UTF-8; CGL-240, CGL-273: the paragraphs and cells a same-file download leaves in the
        # original language; from the current passages
        if RunState(run.state) in _REPORTABLE and (
            is_timed(doc.format)
            or doc.format
            in MARKDOWN_FORMATS  # whether one is kept shows only in its text (CGL-280)
            or doc.format in KEPT_FORMATS
            and (
                await runs.holds_word_kept(s, doc.id) or await outputs.holds_untranslated(s, run_id)
            )
        ):
            blocks, segments = await runs.load_source(s, doc.id)
            spans = (await outputs.load_spans(s, run_id)).spans
            downloads = [
                *subtitle_notices(doc.format, blocks, segments, spans),
                *kept_notices(doc.format, blocks, segments, spans, run.target_lang),
            ]
    progress = await service.run_progress(db, run_id)
    profile = DocumentProfile.model_validate(run.profile) if run.profile else None
    tier = Reliability(run.language_tier) if run.language_tier else None
    elsewhere = made_elsewhere(doc.format)
    notices = (
        document_notices(
            tier,
            profile.source_lang,
            profile.target_lang,
            scored=scored,
            unread=unread,
            elsewhere=elsewhere,
            some_elsewhere=some_elsewhere,
            pairing=pairing,
        )
        if profile is not None and tier is not None and stats.spans
        else elsewhere_notices(elsewhere, some_elsewhere, pairing) + unread_notices(unread)
    ) + downloads
    return RunDetail(
        run=run_summary(run, doc),
        progress=progress,
        profile=profile,
        language_tier=tier,
        notices=notices,
        problems=problems,
        summary=Guide.model_validate(guide.content).summary if guide else None,
        guide_version=guide.version if guide else None,
        stats=stats,
        report_available=RunState(run.state) in _REPORTABLE,
        sweep_enabled=service.sweep_enabled(run) and not elsewhere,
        versions=compared,
        pairing=pairing,
    )


def _version_info(row: GuideVersion) -> GuideVersionInfo:
    return GuideVersionInfo(
        version=row.version,
        target_lang=row.target_lang,
        status=row.status,
        author=row.author,
        source_run_id=str(row.source_run_id) if row.source_run_id else None,
        created_at=row.created_at,
    )


def guide_view(row: GuideVersion) -> GuideView:
    return GuideView(info=_version_info(row), guide=Guide.model_validate(row.content))


async def _guide_language(
    s: AsyncSession, project_id: uuid.UUID, target_lang: str | None
) -> str | None:
    """The language a set-guide request is about: the one asked for, else the set's first
    (CGL-24). None: the set has no language yet."""
    project = await runs.get_project(s, project_id)
    if target_lang is not None:
        return await runs.set_spelling(s, project, target_lang)
    languages = await runs.set_languages(s, project)
    return languages[0] if languages else None


async def guide_versions(
    db: Database, project_id: uuid.UUID, target_lang: str | None = None
) -> list[GuideVersionInfo]:
    async with db.session() as s:
        lang = await _guide_language(s, project_id, target_lang)
        rows = await s.scalars(
            select(GuideVersion)
            .where(
                GuideVersion.project_id == project_id,
                GuideVersion.target_lang == lang,
                not_(runs.only_instructions()),  # CGL-284: no guide in them
            )
            .order_by(GuideVersion.version.desc())
        )
        return [_version_info(r) for r in rows]


async def project_guide(
    db: Database,
    project_id: uuid.UUID,
    version: int | None = None,
    target_lang: str | None = None,
) -> GuideView:
    async with db.session() as s:
        lang = await _guide_language(s, project_id, target_lang)
        if version is None:
            row = await runs.prior_guide(s, project_id, lang) if lang is not None else None
            if row is None:
                raise runs.NotFoundError(
                    f"project {project_id} has no guide yet; it gets one when a run's guide is "
                    "approved, a run finishes or someone saves one"
                )
        else:
            row = await s.scalar(
                select(GuideVersion).where(
                    GuideVersion.project_id == project_id,
                    GuideVersion.target_lang == lang,
                    GuideVersion.version == version,
                    not_(runs.only_instructions()),
                )
            )
            if row is None:
                raise runs.NotFoundError(f"guide version {version} not found")
        return guide_view(row)


async def run_guide(db: Database, run_id: uuid.UUID) -> GuideView:
    async with db.session() as s:
        return guide_view(await service.run_guide_row(s, run_id))


async def _guide_to_edit(
    s: AsyncSession, project_id: uuid.UUID, target_lang: str | None
) -> tuple[Project, str, GuideVersion | None]:
    """The set (locked), the language and the current guide a person's change applies to."""
    project = await runs.lock_project(s, project_id)
    lang = await _guide_language(s, project_id, target_lang)
    if lang is None:
        raise _no_language(project)
    return project, lang, await runs.prior_guide(s, project_id, lang)


def _no_language(project: Project) -> service.InvalidRequestError:
    return service.InvalidRequestError(
        f"choose a target language: project '{project.name}' has none yet"
    )


def _guide_of(version: GuideVersion | None) -> Guide | None:
    return Guide.model_validate(version.content) if version else None


def _check_base(latest: GuideVersion | None, base_version: int | None) -> None:
    current = latest.version if latest else None
    if base_version != current:
        raise service.GuideChangedError(
            f"the guide changed since you opened it (now version {current or 'none'}, you "
            f"edited version {base_version or 'none'}); reload it and apply your changes again"
        )


async def save_project_guide(
    db: Database,
    project_id: uuid.UUID,
    guide: Guide,
    *,
    base_version: int | None,
    target_lang: str | None = None,
    instructions: str | None = None,
) -> GuideView:
    """A person's edit of the project guide: a new approved version. `base_version` is the
    version the edit started from; a newer save in between refuses this one. `instructions`
    (CGL-284): the set's instructions for the translators in that language from here on; None
    keeps them. Changed ones sent with the guide as it is are saved alone, so they make no
    waiting approval or open editor stale: the view is then the current guide. So are any sent
    with an empty guide for a set without one: that view is a draft, not the set's guide."""
    guide = clean_guide(guide)
    service.check_avoid(guide)
    instructions = service.check_instructions(instructions)
    async with db.session() as s, s.begin():
        _, lang, latest = await _guide_to_edit(s, project_id, target_lang)
        _check_base(latest, base_version)
        if instructions is not None and latest is None and guide == _NO_GUIDE:
            # an approved empty guide would be the set's, and a recheck would take it for its own
            return guide_view(
                await runs.add_instructions(s, project_id, instructions, target_lang=lang)
            )
        if (
            instructions is not None
            and latest is not None
            and guide == _guide_of(latest)
            and instructions != await runs.current_instructions(s, project_id, lang)
        ):
            await runs.add_instructions(s, project_id, instructions, target_lang=lang)
            return guide_view(latest)
        row = await runs.add_guide_version(
            s,
            project_id,
            guide,
            target_lang=lang,
            status=runs.APPROVED,
            author=runs.USER,
            instructions=instructions,
        )
        return guide_view(row)


async def glossary_download(
    db: Database,
    project_id: uuid.UUID,
    fmt: GlossaryDownloadFormat,
    *,
    target_lang: str | None = None,
    only_locked: bool = False,
) -> tuple[str, bytes]:
    """The file name and contents of one language's set guide as a glossary file (CGL-150):
    its terms and names, only the locked ones with `only_locked`, in the languages of the set,
    else of its documents. A guide with nothing to put in the file is refused (NotFoundError)
    rather than downloaded empty."""
    async with db.session() as s:
        project = await runs.get_project(s, project_id)
        lang = await _guide_language(s, project_id, target_lang)
        row = await runs.prior_guide(s, project_id, lang) if lang is not None else None
        source_lang = project.source_lang or await _documents_language(s, project_id)
    guide = _guide_of(row) or Guide(summary="", style_guide="")
    if lang is None or not (guide.glossary or guide.entities):
        raise runs.NotFoundError(
            "This guide has no terms or names yet, so there is nothing to download."
        )
    entries = glossary_entries(guide, only_locked=only_locked)
    if not entries:
        raise runs.NotFoundError(
            "None of this guide's terms or names are set to always use their translation, so "
            "there is nothing to download. Download all of them instead."
        )
    if fmt == "csv":
        data = glossary_csv(entries, source_lang, lang)
    else:
        data = glossary_tbx(entries, source_lang, lang, title=project.name)
    return f"{project.name}.{lang}.glossary.{fmt}", data


@dataclass(frozen=True)
class GlossaryFile:
    """A glossary file to import into a set guide (CGL-88)."""

    data: bytes
    filename: str
    source_lang: str | None = None  # the terms' language; None: the set's, else the file's


async def _documents_language(s: AsyncSession, project_id: uuid.UUID) -> str | None:
    """The language of the set's latest document whose language is known: chosen for its run,
    or detected when the run was profiled. It picks a TBX file's source language among several
    when neither the person nor the set names one."""
    rows = await s.execute(
        select(Run.source_lang, Run.profile)
        .join(Document, Run.document_id == Document.id)
        .where(Document.project_id == project_id)
        .order_by(Run.created_at.desc())
        .limit(20)  # runs still waiting for their profile come first
    )
    for chosen, profile in rows:
        found = chosen or (profile or {}).get("source_lang")
        if found:
            return str(found)
    return None


async def _read_glossary(
    db: Database, project_id: uuid.UUID, file: GlossaryFile, target_lang: str | None
) -> tuple[str, ParsedGlossary]:
    """The guide's language and the file's terms. A large file takes seconds to read: it is
    read in a worker thread, so other requests go on, and outside the set's lock, so saves and
    runs are not held up; the import then checks the guide did not change meanwhile."""
    async with db.session() as s:
        project = await runs.get_project(s, project_id)
        lang = await _guide_language(s, project_id, target_lang)
        if lang is None:
            raise _no_language(project)
        source_lang = file.source_lang or project.source_lang
        hint = None
        if source_lang is None and glossary_format(file.filename) == "tbx":
            hint = await _documents_language(s, project_id)
    parsed = await asyncio.to_thread(
        parse_glossary,
        file.data,
        file.filename,
        target_lang=lang,
        source_lang=source_lang,
        source_hint=hint,
    )
    return lang, parsed


async def preview_glossary_import(
    db: Database, project_id: uuid.UUID, file: GlossaryFile, *, target_lang: str | None = None
) -> GlossaryImportPreview:
    """What importing `file` into one language's set guide would do; writes nothing."""
    lang, parsed = await _read_glossary(db, project_id, file, target_lang)
    async with db.session() as s:
        latest = await runs.prior_guide(s, project_id, lang)
    plan = plan_import(_guide_of(latest), parsed.terms)
    counts = Counter(p.status for p in plan)
    return GlossaryImportPreview(
        format=parsed.format,
        target_lang=lang,
        source_lang=parsed.source_lang,
        base_version=latest.version if latest else None,
        new=counts[ImportStatus.NEW],
        identical=counts[ImportStatus.IDENTICAL],
        conflicts=counts[ImportStatus.CONFLICT],
        locked_conflicts=sum(p.status is ImportStatus.CONFLICT and p.current_locked for p in plan),
        duplicates=counts[ImportStatus.DUPLICATE],
        skipped_entries=parsed.skipped_entries,
        to_avoid=sum(len(p.term.avoid) for p in plan if p.status is not ImportStatus.DUPLICATE),
        terms=[
            GlossaryImportTerm(
                line=p.term.line,
                term=p.term.term,
                rendering=p.term.rendering,
                status=p.status.value,
                current_rendering=p.current,
                current_locked=p.current_locked,
                first_line=p.first_line,
            )
            for p in plan
        ],
    )


async def import_glossary(
    db: Database,
    project_id: uuid.UUID,
    file: GlossaryFile,
    *,
    base_version: int | None,
    target_lang: str | None = None,
    lock_all: bool = False,
    overwrite_conflicts: bool = False,
) -> GlossaryImportResult:
    """Import `file` into one language's set guide as a new approved version by the user, all
    or nothing. `base_version` is the version the preview compared with; a newer one since
    refuses the import. A conflict replaces the guide's translation, a locked one's too, only
    with `overwrite_conflicts`; `lock_all` locks every imported term. With nothing to change,
    no version is added."""
    lang, parsed = await _read_glossary(db, project_id, file, target_lang)
    async with db.session() as s, s.begin():
        _, lang, latest = await _guide_to_edit(s, project_id, lang)
        _check_base(latest, base_version)
        current = _guide_of(latest)
        plan = plan_import(current, parsed.terms)
        merged, counts = merge_import(
            current, plan, lock_all=lock_all, overwrite_conflicts=overwrite_conflicts
        )
        merged = clean_guide(merged)
        row = latest
        if row is None or merged != current:
            row = await runs.add_guide_version(
                s, project_id, merged, target_lang=lang, status=runs.APPROVED, author=runs.USER
            )
        return GlossaryImportResult(
            view=guide_view(row),
            created_version=row is not latest,
            added=counts.added,
            updated=counts.updated,
            locked=counts.locked,
            kept=counts.kept,
            duplicates=sum(p.status is ImportStatus.DUPLICATE for p in plan),
        )


# CGL-92: past approved translations --------------------------------------------------------


async def memory_pairs(db: Database, project_id: uuid.UUID) -> list[MemoryPair]:
    """The language pairs of the set's past translations, with how many each holds."""
    async with db.session() as s:
        await runs.get_project(s, project_id)
        return [
            MemoryPair(source_lang=p.source_lang, target_lang=p.target_lang, units=p.units)
            for p in await memory_store.memory_pairs(s, project_id)
        ]


FOUND_PAIRS = 20  # past translations a search lists; its count is of all of them
TERM_UNITS = 10_000  # the newest past translations a term is looked for in once it may be there


def _unit_views(rows: list[memory_store.Texts]) -> list[MemoryUnitView]:
    return [MemoryUnitView(id=i, source=source, target=target) for i, source, target in rows]


async def found_in_memory(
    db: Database,
    project_id: uuid.UUID,
    text: str | None,
    *,
    source_lang: str | None,
    target_lang: str,
) -> MemoryFound:
    """CGL-287: the set's past translations whose original or translation has `text`, whatever
    its case and accents; without one, only how many the set has for the languages.
    InvalidRequestError for a search too long, or that no text can hold."""
    service.check_search(text)
    needle = search_needle(text)
    async with db.session() as s:
        await runs.get_project(s, project_id)
        held = await memory_store.held_for(s, project_id, source_lang, target_lang)
        if held is None or needle is None:
            return MemoryFound(units=held.units if held is not None else 0)
        pair = (held.source_lang, held.target_lang)
        count, rows = await memory_store.found_units(s, project_id, pair, needle, limit=FOUND_PAIRS)
    return MemoryFound(units=held.units, count=count, pairs=_unit_views(rows))


async def term_in_memory(
    db: Database,
    project_id: uuid.UUID,
    term: str,
    *,
    source_lang: str | None,
    target_lang: str,
) -> MemoryTerm:
    """CGL-287: how often the set's past translations have `term` in their original, and how
    they most often translate it. Nothing is added to the guide. InvalidRequestError as above."""
    service.check_search(term)
    needle = search_needle(term)
    async with db.session() as s:
        await runs.get_project(s, project_id)
        held = await memory_store.held_for(s, project_id, source_lang, target_lang)
        if held is None or needle is None:
            return MemoryTerm(units=held.units if held is not None else 0)
        pair = (held.source_lang, held.target_lang)
        view = TermView(needle)
        looked_at = 0
        # the text work is done off the event loop, a batch at a time
        async for rows in memory_store.units_with_term(
            s, project_id, pair, needle, limit=TERM_UNITS
        ):
            looked_at += len(rows)
            await asyncio.to_thread(view.add, rows)
        if view.count:
            async for rows in memory_store.units_with_term(
                s, project_id, pair, needle, limit=OTHERS, without=True
            ):
                await asyncio.to_thread(view.compare, rows)
    rendering = view.rendering()
    return MemoryTerm(
        units=held.units,
        count=view.count,
        at_least=looked_at == TERM_UNITS,
        rendering=TermRendering(**dataclasses.asdict(rendering)) if rendering else None,
        pairs=_unit_views(view.pairs),
    )


async def remove_memory(
    db: Database, project_id: uuid.UUID, source_lang: str, target_lang: str
) -> MemoryRemoveResult:
    """Deletes the set's past translations for exactly this pair, in one transaction. Later
    runs of the set take no examples from it. A pair the set does not hold removes nothing."""
    async with db.session() as s, s.begin():
        await runs.get_project(s, project_id)
        removed = await memory_store.remove_pair(s, project_id, source_lang, target_lang)
    return MemoryRemoveResult(
        source_lang=memory_store.language_key(source_lang),
        target_lang=memory_store.language_key(target_lang),
        removed=removed,
    )


def _read_memory_file(data: bytes, filename: str, source_lang: str, target_lang: str) -> TmxRead:
    with tempfile.TemporaryDirectory(prefix="coglossa-memory-") as tmp:
        path = Path(tmp) / "memory.tmx"
        path.write_bytes(data)
        return read_tmx(path, source_lang=source_lang, target_lang=target_lang, name=filename)


async def import_memory(
    db: Database,
    project_id: uuid.UUID,
    data: bytes,
    filename: str,
    *,
    source_lang: str | None = None,
    target_lang: str | None = None,
) -> MemoryImportResult:
    """Adds a TMX file's units in the two languages (default: the set's source language and
    its first language) to the set's past translations, all or nothing. The file is read in a
    worker thread, outside any lock."""
    async with db.session() as s:
        project = await runs.get_project(s, project_id)
        languages = await runs.set_languages(s, project)
    source = source_lang or project.source_lang
    target = target_lang or next(iter(languages), None)
    if not source or not target:
        raise service.InvalidRequestError(
            "say which language the originals are in and which language they were translated into"
        )
    read = await asyncio.to_thread(
        _read_memory_file, data, filename or "memory.tmx", source, target
    )
    async with db.session() as s, s.begin():
        await runs.get_project(s, project_id)
        added = await memory_store.import_units(s, project_id, source, target, read.units)
        held = (memory_store.language_key(source), memory_store.language_key(target))
        total = next(
            (
                p.units
                for p in await memory_store.memory_pairs(s, project_id)
                if (p.source_lang, p.target_lang) == held
            ),
            0,
        )
    return MemoryImportResult(
        source_lang=held[0],
        target_lang=held[1],
        added=added,
        already_there=read.repeated + len(read.units) - added,
        other_languages=read.other_languages,
        left_out=read.left_out,
        units=total,
    )
