"""Control plane (spec §7.1): submit runs, approve guides, cancel, retry, report progress and
build reports. The CLI uses it now and the REST API will in M4. It never calls a model: work
goes to the worker through a JobQueue."""

import asyncio
import contextlib
import dataclasses
import hashlib
import logging
import tempfile
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import anyio
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import coglossa
from coglossa.config import (
    CoglossaConfig,
    ProfilesConfig,
    config_hash,
    report_roles,
    route_names,
)
from coglossa.export.kept import kept_notices
from coglossa.export.subtitles import subtitle_notices
from coglossa.ingest.audio import AudioNeedsSpeechModelError, is_audio
from coglossa.ingest.base import IngestError
from coglossa.ingest.pairs import (
    ELSEWHERE_FORMATS,
    PAIRS_FORMAT,
    TWO_FILES_FORMAT,
    check_pairs,
    made_elsewhere,
)
from coglossa.ingest.pictures import is_picture
from coglossa.ingest.registry import check_extension, check_supported
from coglossa.ingest.two_files import ARCHIVE_NAME, check_two_files_name, pack, pairing
from coglossa.ingest.xliff import FORMATS as XLIFF_FORMATS
from coglossa.ingest.xliff import is_xliff, is_xliff_format
from coglossa.ingest.xliff import languages as xliff_languages
from coglossa.llm.agent import CallLog, usage_of
from coglossa.prompts.check import run_prompt_ids_for
from coglossa.prompts.library import PromptLibrary
from coglossa.schema import (
    TERMINAL_STATES,
    ConfigSnapshot,
    DocumentInfo,
    DocumentProfile,
    Guide,
    Pairing,
    PairingCounts,
    PipelineProfile,
    Reliability,
    Report,
    RunError,
    RunProgress,
    RunState,
    RunStatus,
    ScorerHealth,
)
from coglossa.schema.guide import avoid_problem
from coglossa.scoring.aggregate import any_scored, document_notices
from coglossa.stages.elsewhere import holds_given
from coglossa.stages.sweep import resolve_proposals
from coglossa.storage import Storage, StorageError, display_name, safe_filename
from coglossa.store import corrections, outputs, runs, versions
from coglossa.store.db import Database
from coglossa.store.models import Document, GuideVersion, Project, Run, StageResult, utcnow
from coglossa.store.search import MAX_SEARCH, InvalidSearchError, check_storable
from coglossa.text import clean_guide, tidy_instructions

log = logging.getLogger("coglossa.service")

TASK_START_RUN = "coglossa.start_run"
TASK_TRANSLATE_RUN = "coglossa.translate_run"
TASK_PROCESS_CHUNK = "coglossa.process_chunk"
TASK_FINISH_RUN = "coglossa.finish_run"
TASK_CORRECT_PASSAGE = "coglossa.correct_passage"
_LOCK_SUFFIX = {TASK_START_RUN: "start", TASK_TRANSLATE_RUN: "translate", TASK_FINISH_RUN: "finish"}


class JobQueue(Protocol):
    async def defer(self, task: str, *, lock: str | None = None, **kwargs: str) -> None: ...


class ConflictError(Exception):
    """The request conflicts with the current data; the message says why (HTTP 409). `code`
    names the conflicts a client handles specially; the API sends it beside the message."""

    code: str | None = None


class InvalidRunStateError(ConflictError):
    """The run is not in a state that allows the action; the message says why."""


class GuideChangedError(ConflictError):
    """The project guide changed after the edit or the draft was based on it: reload, redo."""

    code = "guide_changed"


class LanguageExistsError(ConflictError):
    """The set is already translated into that language (CGL-24)."""

    code = "language_exists"


class PassageChangedError(ConflictError):
    """A review action started from a passage text that someone else has changed since
    (CGL-36): `current_text` is what the passage says now."""

    code = "passage_changed"

    def __init__(self, current_text: str) -> None:
        super().__init__(
            "someone else changed this passage after you opened it; "
            "compare their text with yours and save the one to keep"
        )
        self.current_text = current_text


class BeingTranslatedError(ConflictError):
    """The passage is being translated again from a corrected original (CGL-286), so a change to it
    would be about a text that is on its way out."""

    code = "being_translated"

    def __init__(self) -> None:
        super().__init__(
            "this passage is being translated again from its corrected original; "
            "try again when it is done"
        )


class InvalidRequestError(ValueError):
    """The request itself is invalid; the message says why (HTTP 422)."""


def check_search(text: str | None) -> None:
    """A search the API or a page sent: at most MAX_SEARCH characters, each one a text can hold.
    The message never quotes it (CGL-151)."""
    if text is not None and len(text) > MAX_SEARCH:
        raise InvalidRequestError(f"a search is at most {MAX_SEARCH} characters")
    try:
        check_storable(text)
    except InvalidSearchError as e:
        raise InvalidRequestError(str(e)) from None


def check_avoid(guide: Guide) -> None:
    """CGL-147: a translation a guide entry says to avoid can't also be one it accepts."""
    if (problem := avoid_problem(guide)) is not None:
        raise InvalidRequestError(problem)


MAX_INSTRUCTIONS = 2_000


def check_instructions(text: str | None) -> str | None:
    """CGL-284: a set's instructions for the translators as they are kept, from what a person
    sent; None: none were sent, so the set's stay. More than MAX_INSTRUCTIONS are refused."""
    if text is None:
        return None
    text = tidy_instructions(text)
    if len(text) > MAX_INSTRUCTIONS:
        raise InvalidRequestError(
            "The instructions for the translators are too long: keep them to "
            f"{MAX_INSTRUCTIONS:,} characters or fewer."
        )
    return text


# CGL-145: the sweep rewrites passages to follow the guide; a translation made elsewhere is
# checked, never changed, so it is never swept
ELSEWHERE_NOT_SWEPT = (
    "this translation was made outside Coglossa, which checks it but doesn't change it, so it "
    "isn't rechecked against the translation guide"
)


def _sweep_setting(run: Run) -> bool | None:
    """Whether the run's snapshot (profiles.sweep) runs the sweep for its pipeline profile;
    False before profiling; None when the snapshot or the stored profile cannot be read
    (a run from an older version whose profiles section changed; CGL-54)."""
    if not run.profile:
        return False
    try:
        profiles = ProfilesConfig.model_validate((run.config_snapshot or {}).get("profiles") or {})
        profile = DocumentProfile.model_validate(run.profile).pipeline_profile
    except ValidationError:
        return None
    return profiles.sweep.get(profile, True)


def sweep_enabled(run: Run) -> bool:
    """Spec §8.3: whether the config the run was started with (its snapshot's profiles.sweep)
    runs the sweep for the run's pipeline profile. False before profiling, and for a snapshot
    this version cannot read."""
    return _sweep_setting(run) is True


@dataclass(frozen=True)
class RunOptions:
    target_lang: str
    source_lang: str | None = None
    pipeline_profile: PipelineProfile | None = None
    checkpoint: bool | None = None
    use_project_guide: bool = False


@dataclass(frozen=True)
class SubmitOptions(RunOptions):
    project: str = "default"  # documents in a project share one guide per language


async def queue_correction(queue: JobQueue, run_id: uuid.UUID, span_id: uuid.UUID) -> None:
    """CGL-286: the job that translates a passage again from its newest corrected original."""
    await queue.defer(
        TASK_CORRECT_PASSAGE,
        lock=f"{run_id}:correct:{span_id}",
        run_id=str(run_id),
        span_id=str(span_id),
    )


async def _queue_run_job(queue: JobQueue, task: str, run_id: uuid.UUID) -> None:
    await queue.defer(task, lock=f"{run_id}:{_LOCK_SUFFIX[task]}", run_id=str(run_id))


_MAX_FILENAME = 255


async def _new_run(
    s: AsyncSession,
    document_id: uuid.UUID,
    cfg: CoglossaConfig,
    prompts: PromptLibrary,
    opts: RunOptions,
) -> uuid.UUID:
    run = await runs.create_run(
        s,
        document_id,
        target_lang=opts.target_lang,
        source_lang=opts.source_lang,
        pipeline_profile=opts.pipeline_profile.value if opts.pipeline_profile else None,
        checkpoint=opts.checkpoint,
        use_project_guide=opts.use_project_guide,
        config_hash=config_hash(cfg),
        config_snapshot=cfg.model_dump(mode="json"),
        prompt_versions=prompts.versions(run_prompt_ids_for(cfg, opts.target_lang)),
    )
    return run.id


async def _in_set_spelling(s: AsyncSession, project: Project, opts: RunOptions) -> RunOptions:
    """`opts` with its language spelled as the set already spells it (CGL-24)."""
    lang = await runs.set_spelling(s, project, opts.target_lang)
    return dataclasses.replace(opts, target_lang=lang)


async def submit_bytes(
    db: Database,
    storage: Storage,
    queue: JobQueue,
    cfg: CoglossaConfig,
    prompts: PromptLibrary,
    filename: str,
    data: bytes,
    opts: RunOptions,
    *,
    project: str | uuid.UUID,
    all_languages: bool = False,
    instructions: str | None = None,
) -> uuid.UUID:
    """Store an uploaded document and queue a run for it. `project` is a name (created if
    missing, as the CLI does) or the id of an existing project. `all_languages`: also a run in
    every other language of the set (CGL-24), decided under the project lock so a language
    being added meanwhile is not missed; the run returned is the one in `opts.target_lang`.
    `instructions` (CGL-284): the set's instructions for the translators from here on, in that
    language only; None or blank leaves the set's."""
    instructions = check_instructions(instructions)
    name = _upload_name(filename, data)
    # CGL-214: with the set's languages, any one that reads pictures reads it for them all;
    # they are known under the project lock, where _store_and_queue checks again. Recordings
    # likewise (CGL-252).
    if all_languages:
        pictures, audio = cfg.reads_pictures(), cfg.reads_audio()
    else:
        pairs = [_pair(opts)]
        _refuse_unheard(cfg, name, pairs)
        pictures, audio = _reads_pictures(cfg, pairs), _hears(cfg, pairs)
    check_extension(name, pictures=pictures, audio=audio)
    if is_xliff(name):  # CGL-195: a translation tool's file, in its own two languages only
        opts = await asyncio.to_thread(_xliff_options, name, data, opts)
        all_languages = False
    run_ids = await _store_and_queue(
        db,
        storage,
        queue,
        cfg,
        prompts,
        name,
        data,
        opts,
        project=project,
        all_languages=all_languages,
        fmt=Path(name).suffix.lower().lstrip("."),
        instructions=instructions,
    )
    return run_ids[0]


async def submit_version(
    db: Database,
    storage: Storage,
    queue: JobQueue,
    cfg: CoglossaConfig,
    prompts: PromptLibrary,
    document_id: uuid.UUID,
    filename: str,
    data: bytes,
) -> list[uuid.UUID]:
    """CGL-244: store a new version of a file of a set, and queue a run of it in every language
    the file is translated into, with the languages and settings of the file's own runs and the
    set's guide. Each run keeps the passages a person checked in the earlier version whose
    original is unchanged (coglossa.versions) and translates the rest. A file has one next
    version at most (409); one that brings its own translations has none (422)."""
    name = _upload_name(filename, data)
    async with db.session() as s:  # refused before anything is stored; checked again under lock
        doc, _ = await _next_version(s, cfg, name, document_id)
    return await _store_and_queue(
        db,
        storage,
        queue,
        cfg,
        prompts,
        name,
        data,
        None,
        project=doc.project_id,
        fmt=Path(name).suffix.lower().lstrip("."),
        replaces=document_id,
    )


async def _next_version(
    s: AsyncSession, cfg: CoglossaConfig, name: str, document_id: uuid.UUID
) -> tuple[Document, list[RunOptions]]:
    """The document the file `name` would be the new version of, and the options of the new
    version's runs: one per language, as the document's newest run in it was asked for."""
    doc = await runs.get_document(s, document_id)
    if is_xliff(name) or made_elsewhere(doc.format) or is_xliff_format(doc.format):
        raise InvalidRequestError(
            "a file that brings its own translations can't have versions; add it to the set as "
            "a new file"
        )
    if await s.scalar(select(Document.id).where(Document.replaces_id == doc.id)) is not None:
        raise ConflictError(
            f"{doc.filename} already has a newer version; add the next one to that version"
        )
    by_language: dict[str, RunOptions] = {}
    for run in await s.scalars(
        select(Run).where(Run.document_id == doc.id).order_by(Run.created_at, Run.id)
    ):
        by_language[runs.language_key(run.target_lang)] = RunOptions(
            target_lang=run.target_lang,
            source_lang=run.source_lang,
            pipeline_profile=PipelineProfile(run.pipeline_profile)
            if run.pipeline_profile
            else None,
            checkpoint=run.checkpoint,
            use_project_guide=True,
        )
    options = list(by_language.values())
    pairs = [_pair(opts) for opts in options]
    if not pairs:  # pragma: no cover - a document is stored with its first run
        raise InvalidRequestError(f"{doc.filename} has no languages to translate it in")
    _refuse_unheard(cfg, name, pairs)
    check_extension(name, pictures=_reads_pictures(cfg, pairs), audio=_hears(cfg, pairs))
    return doc, options


def _pair(opts: RunOptions) -> tuple[str | None, str]:
    return opts.source_lang, opts.target_lang


def _reads_pictures(cfg: CoglossaConfig, pairs: list[tuple[str | None, str]]) -> bool:
    """CGL-160: an ocr role reads pictures of text. The runs of a file (`pairs`, oldest first)
    share the reader the worker picks for them (CGL-196, CGL-214)."""
    return cfg.picture_reader(pairs) is not None


def _hears(cfg: CoglossaConfig, pairs: list[tuple[str | None, str]]) -> bool:
    """CGL-198: a transcribe role hears recordings. The runs of a file (`pairs`, oldest first)
    share the speech model the worker picks for them, found as the picture reader is (CGL-252)."""
    return cfg.audio_reader(pairs) is not None


def _refuse_unheard(cfg: CoglossaConfig, name: str, pairs: list[tuple[str | None, str]]) -> None:
    """CGL-252: a recording no run of `pairs` can hear, where a speech model is set up for other
    languages, is refused naming its languages; with none set up, check_extension refuses it."""
    if is_audio(name) and cfg.reads_audio() and not _hears(cfg, pairs):
        raise AudioNeedsSpeechModelError(
            name, source=pairs[0][0], targets=[target for _, target in pairs]
        )


def _upload_name(filename: str, data: bytes) -> str:
    name = display_name(filename)
    if not name:
        raise InvalidRequestError("the upload has no file name")
    if len(name) > _MAX_FILENAME:
        raise InvalidRequestError(f"the file name is longer than {_MAX_FILENAME} characters")
    if not data:
        raise IngestError(f"{name} is empty")
    return name


def same_language(a: str, b: str) -> bool:
    """Two language codes name the same language: alike but for case and - or _, or one is the
    other without its region ("en" and "en-GB")."""
    a, b = runs.language_key(a), runs.language_key(b)
    return a == b or (("-" not in a or "-" not in b) and a.split("-")[0] == b.split("-")[0])


def _xliff_options[O: RunOptions](name: str, data: bytes, opts: O) -> O:
    """CGL-195: `opts` with the original's language a translation tool's XLIFF file names,
    which is refused when it names other languages than `opts`."""
    source, target = xliff_languages(data, name)
    if target is not None and not same_language(target, opts.target_lang):
        raise IngestError(
            f"{name} is a translation into {target}, not {opts.target_lang}; choose {target} as "
            "the language to translate into and try again"
        )
    if opts.source_lang and not same_language(source, opts.source_lang):
        raise IngestError(
            f"{name} is a translation from {source}, not {opts.source_lang}; choose {source} as "
            "the language of the original and try again"
        )
    return dataclasses.replace(opts, source_lang=opts.source_lang or source)


def _check_pairs(name: str, data: bytes, source_lang: str, target_lang: str) -> None:
    """Refuses at once a file the worker could find no pair in. The file is read only until
    its first pair in the two languages, so the check takes little memory and time whatever
    the upload's size; the worker reads it all."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / safe_filename(name)
        path.write_bytes(data)
        check_pairs(path, source_lang=source_lang, target_lang=target_lang, name=name)


async def submit_pairs(
    db: Database,
    storage: Storage,
    queue: JobQueue,
    cfg: CoglossaConfig,
    prompts: PromptLibrary,
    filename: str,
    data: bytes,
    *,
    project: uuid.UUID,
    source_lang: str,
    target_lang: str,
) -> uuid.UUID:
    """CGL-145: store a translation made elsewhere (a TMX file, or a CSV or Excel sheet of
    pairs) and queue a run that checks it: no translator or reviewer is asked, the judge,
    back-translation, scorer and exact checks are. The run never pauses for the guide and uses
    the set's guide in its language when there is one."""
    name = _upload_name(filename, data)
    await asyncio.to_thread(_check_pairs, name, data, source_lang, target_lang)
    opts = RunOptions(
        target_lang=target_lang,
        source_lang=source_lang,
        checkpoint=False,
        use_project_guide=True,
    )
    run_ids = await _store_and_queue(
        db, storage, queue, cfg, prompts, name, data, opts, project=project, fmt=PAIRS_FORMAT
    )
    return run_ids[0]


async def submit_two_files(
    db: Database,
    storage: Storage,
    queue: JobQueue,
    cfg: CoglossaConfig,
    prompts: PromptLibrary,
    original: tuple[str, bytes],
    translation: tuple[str, bytes],
    *,
    project: uuid.UUID,
    source_lang: str,
    target_lang: str,
) -> uuid.UUID:
    """CGL-285: store an original and its translation made elsewhere, two files (name, content),
    and queue a run that matches their passages and checks the pairs, as `submit_pairs` does
    those of one file. The document has the original's name."""
    if same_language(source_lang, target_lang):
        raise InvalidRequestError(
            f"the original and the translation can't both be in {target_lang}; choose the "
            "language of each"
        )
    files = [(_upload_name(name, data), data) for name, data in (original, translation)]
    pictures = _reads_pictures(cfg, [(source_lang, target_lang)])
    for name, _ in files:
        check_two_files_name(name)
        check_extension(name, pictures=pictures)
    opts = RunOptions(
        target_lang=target_lang,
        source_lang=source_lang,
        checkpoint=False,
        use_project_guide=True,
    )
    run_ids = await _store_and_queue(
        db,
        storage,
        queue,
        cfg,
        prompts,
        files[0][0],
        await asyncio.to_thread(pack, *files),
        opts,
        project=project,
        fmt=TWO_FILES_FORMAT,
        stored_as=ARCHIVE_NAME,
    )
    return run_ids[0]


async def _store_and_queue(
    db: Database,
    storage: Storage,
    queue: JobQueue,
    cfg: CoglossaConfig,
    prompts: PromptLibrary,
    name: str,
    data: bytes,
    opts: RunOptions | None,
    *,
    project: str | uuid.UUID,
    fmt: str,
    all_languages: bool = False,
    replaces: uuid.UUID | None = None,
    stored_as: str | None = None,
    instructions: str | None = None,
) -> list[uuid.UUID]:
    """The runs of the stored file: the one `opts` asks for first, or, for a new version of the
    document `replaces` (CGL-244, no `opts`), one per language of that document. `stored_as`:
    the stored file's name when `data` is not the file `name` itself (CGL-285)."""
    document_id = uuid.uuid4()
    stored_dir: str | None = None
    committing = False
    try:
        async with db.session() as s, s.begin():
            if isinstance(project, uuid.UUID):
                row = await runs.get_project(s, project)
            else:
                row = await runs.get_or_create_project(s, project)
            stored_dir = f"projects/{row.id}/documents/{document_id}/"
            key = stored_dir + (stored_as or safe_filename(name))
            # storage is blocking I/O (a bucket upload): off the event loop, and waited for
            # even when cancelled, so the clean-up below runs after the file has landed
            await _to_the_end(storage.put, key, data)
            # after the file is stored: the lock orders this upload with a language being added
            row = await runs.lock_project(s, row.id)
            version: int | None = None
            if replaces is not None:
                before, options = await _next_version(s, cfg, name, replaces)
                version = versions.number(before) + 1
            else:
                assert opts is not None
                opts = await _in_set_spelling(s, row, opts)
                wanted = runs.language_key(opts.target_lang)
                also = (
                    [
                        lang
                        for lang in await runs.set_languages(s, row)
                        if runs.language_key(lang) != wanted
                    ]
                    if all_languages
                    else []
                )
                options = [opts, *(dataclasses.replace(opts, target_lang=lang) for lang in also)]
            pairs = [_pair(o) for o in options]
            if is_picture(name) and all_languages:  # CGL-214: refused unless one of them reads it
                check_extension(name, pictures=_reads_pictures(cfg, pairs))
            if all_languages:  # CGL-252: a recording likewise, unless one of them hears it
                _refuse_unheard(cfg, name, pairs)
            doc = await runs.add_document(
                s,
                row.id,
                document_id=document_id,
                filename=name,
                format=fmt,
                sha256=hashlib.sha256(data).hexdigest(),
                storage_key=key,
                replaces_id=replaces,
                version=version,
            )
            run_ids = [await _new_run(s, doc.id, cfg, prompts, o) for o in options]
            if instructions:  # CGL-284: with the file or not at all, in its own language
                lang = options[0].target_lang
                if instructions != await runs.current_instructions(s, row.id, lang):
                    await runs.add_instructions(s, row.id, instructions, target_lang=lang)
            committing = True  # the commit follows: from here the run may exist
    except BaseException:
        if stored_dir is None:
            raise
        if committing:
            # CGL-236: ended (cancelled, say) during or after the commit, which may have landed;
            # a run whose file was deleted fails in the worker, a file no run uses only takes room
            log.warning(
                "kept %s: the submit ended once its commit had begun, so a run may use it",
                stored_dir,
            )
            raise
        with contextlib.suppress(StorageError):  # rolled back: nothing points at the file
            await _to_the_end(storage.delete_prefix, stored_dir)
        raise
    for queued in run_ids:
        await _queue_run_job(queue, TASK_START_RUN, queued)
    return run_ids


async def _to_the_end[T](fn: Callable[..., T], *args: Any) -> T:
    """fn(*args) in a thread, waited for to the end even when this task is cancelled meanwhile
    (CGL-215). A thread cannot be stopped: an upload whose wait was cancelled would store its
    file after the clean-up had looked, and leave it orphaned. The cancellation is raised once
    fn has returned, as the CancelledError that was delivered: its message is how a cancel scope
    (anyio's, under Starlette) knows the cancellation for its own. A cancelled task ends
    cancelled even when fn failed meanwhile; fn's error is chained to it. The wait is shielded
    from anyio's cancel scopes (CGL-236): a cancelled scope cancels its task again on every pass
    of the event loop until the task leaves it, and would keep this loop busy; it cancels the
    task at its first await after this returns instead."""
    work = asyncio.ensure_future(asyncio.to_thread(fn, *args))
    cancelled: asyncio.CancelledError | None = None
    with anyio.CancelScope(shield=True):
        while not work.done():
            try:
                await asyncio.wait([work])  # never cancels work, and never raises its error
            except asyncio.CancelledError as e:
                cancelled = cancelled or e  # the first, if cancelled again meanwhile
    if cancelled is not None:
        raise cancelled from (None if work.cancelled() else work.exception())
    return work.result()


async def submit_run(
    db: Database,
    storage: Storage,
    queue: JobQueue,
    cfg: CoglossaConfig,
    prompts: PromptLibrary,
    path: Path,
    opts: SubmitOptions,
) -> uuid.UUID:
    pairs = [_pair(opts)]
    if path.is_file():  # a missing file is said to be missing first
        _refuse_unheard(cfg, path.name, pairs)
    check_supported(path, pictures=_reads_pictures(cfg, pairs), audio=_hears(cfg, pairs))
    try:
        data = path.read_bytes()
    except OSError as e:
        raise IngestError(f"{path.name} cannot be read: {e.strerror or e}") from e
    return await submit_bytes(
        db, storage, queue, cfg, prompts, path.name, data, opts, project=opts.project
    )


async def submit_existing(
    db: Database,
    queue: JobQueue,
    cfg: CoglossaConfig,
    prompts: PromptLibrary,
    document_id: uuid.UUID,
    opts: RunOptions,
) -> uuid.UUID:
    """A new run of a document already uploaded (spec §5: re-running creates a new run). A
    translation made elsewhere (CGL-145) is checked again, and a translation tool's XLIFF file
    (CGL-195) translated again, in its own two languages only."""
    async with db.session() as s, s.begin():
        doc = await runs.get_document(s, document_id)
        project = await runs.lock_project(s, doc.project_id)
        doc = await runs.get_document(s, document_id, fresh=True)  # removed meanwhile (CGL-293)
        opts = await _in_set_spelling(s, project, opts)
        if made_elsewhere(doc.format):
            opts = await _check_again(s, doc, opts)
        elif is_xliff_format(doc.format):
            opts = await _xliff_again(s, doc, opts)
        run_id = await _new_run(s, doc.id, cfg, prompts, opts)
    await _queue_run_job(queue, TASK_START_RUN, run_id)
    return run_id


async def _first_run(s: AsyncSession, doc: Document) -> Run:
    first = await s.scalar(
        select(Run).where(Run.document_id == doc.id).order_by(Run.created_at, Run.id).limit(1)
    )
    if first is None:  # pragma: no cover - a document is stored with its first run
        raise InvalidRequestError(f"{doc.filename} has no languages to translate it in")
    return first


async def _xliff_again(s: AsyncSession, doc: Document, opts: RunOptions) -> RunOptions:
    """A translation tool's XLIFF file translated again (CGL-195): in its own languages only."""
    first = await _first_run(s, doc)
    if runs.language_key(first.target_lang) != runs.language_key(opts.target_lang):
        raise InvalidRequestError(
            f"{doc.filename} is a translation tool's file for {first.target_lang}, so it can "
            f"only be translated into {first.target_lang}"
        )
    return dataclasses.replace(opts, target_lang=first.target_lang, source_lang=first.source_lang)


async def _check_again(s: AsyncSession, doc: Document, opts: RunOptions) -> RunOptions:
    """The options of another check of a translation made elsewhere (CGL-145): the languages of
    its first check, which are the file's."""
    first = await s.scalar(
        select(Run).where(Run.document_id == doc.id).order_by(Run.created_at, Run.id).limit(1)
    )
    if first is None:  # its runs are gone and its passages are not: the languages asked for
        if opts.source_lang is None:
            raise InvalidRequestError(f"choose the language of the original of {doc.filename}")
        return dataclasses.replace(opts, checkpoint=False, use_project_guide=True)
    if runs.language_key(first.target_lang) != runs.language_key(opts.target_lang):
        raise InvalidRequestError(
            f"{doc.filename} holds a translation into {first.target_lang} made outside "
            f"Coglossa, so it can only be checked again in {first.target_lang}"
        )
    return RunOptions(
        target_lang=first.target_lang,
        source_lang=first.source_lang,
        checkpoint=False,
        use_project_guide=True,
    )


async def add_language(
    db: Database,
    queue: JobQueue,
    cfg: CoglossaConfig,
    prompts: PromptLibrary,
    project_id: uuid.UUID,
    opts: RunOptions,
) -> list[uuid.UUID]:
    """Every file of a set in another language, with nothing uploaded again (CGL-24). One
    transaction under the project lock: every file gets a run or none does. The runs build the
    new language's own guide and never pause for it. A translation made elsewhere (CGL-145) and
    a translation tool's XLIFF file (CGL-195) are in their own language only, so they get no
    run; nor does a file with a newer version (CGL-244)."""
    opts = dataclasses.replace(opts, checkpoint=False, use_project_guide=False)
    async with db.session() as s, s.begin():
        project = await runs.lock_project(s, project_id)
        wanted = runs.language_key(opts.target_lang)
        if any(runs.language_key(lang) == wanted for lang in await runs.set_languages(s, project)):
            raise LanguageExistsError(
                f"project '{project.name}' is already translated into {opts.target_lang}"
            )
        documents = list(
            await s.scalars(
                select(Document.id)
                .where(
                    Document.project_id == project_id,
                    # in their own language only (CGL-145, CGL-195)
                    Document.format.not_in((*ELSEWHERE_FORMATS, *XLIFF_FORMATS)),
                    # the newest version of each file only (CGL-244)
                    Document.id.not_in(runs.replaced_documents()),
                )
                .order_by(Document.created_at, Document.id)
            )
        )
        if not documents:
            raise InvalidRequestError(f"project '{project.name}' has no files to translate")
        run_ids = [await _new_run(s, doc_id, cfg, prompts, opts) for doc_id in documents]
    for run_id in run_ids:
        await _queue_run_job(queue, TASK_START_RUN, run_id)
    return run_ids


async def run_guide_row(s: AsyncSession, run_id: uuid.UUID) -> GuideVersion:
    """The guide version a run uses; a run that has not produced one yet is refused."""
    run = await runs.get_run(s, run_id)
    if run.guide_version_id is None:
        raise InvalidRunStateError(f"the guide is not ready yet; run {run_id} is {run.state}")
    return await runs.get_guide_version(s, run.guide_version_id)


async def run_guide(db: Database, run_id: uuid.UUID) -> Guide:
    async with db.session() as s:
        return Guide.model_validate((await run_guide_row(s, run_id)).content)


async def approve_guide(
    db: Database,
    queue: JobQueue,
    run_id: uuid.UUID,
    guide: Guide | None = None,
    *,
    base_version: int | None = None,
    instructions: str | None = None,
) -> int:
    """Approve the guide of a run waiting at the checkpoint: `guide` (an edit) or the draft.
    `base_version` is the version the edit started from: the run's draft (the default), or the
    project guide the editor loaded. A version approved or saved by a person after the draft's
    base refuses the approval, as a stale save is refused. Another run's unapproved draft does
    not: while nothing is approved it is the project guide, and approving this run's guide
    supersedes it. Any other `base_version` is refused. The draft as generated is always based
    on itself, so `base_version` needs a `guide`. `instructions` (CGL-284), with or without a
    `guide`: the set's instructions for the translators from here on; None keeps them."""
    instructions = check_instructions(instructions)
    if guide is None and base_version is not None:
        raise InvalidRequestError(
            "base_version is only used with an edited guide; send the guide you approve"
        )
    async with db.session() as s, s.begin():
        run = await runs.get_run(s, run_id, lock=True)
        if run.state != RunState.AWAITING_GUIDE_APPROVAL or run.guide_version_id is None:
            raise InvalidRunStateError(
                f"run {run_id} is {run.state}; only a run awaiting guide approval can be approved"
            )
        draft = await runs.get_guide_version(s, run.guide_version_id)
        generated = Guide.model_validate(draft.content)
        content = clean_guide(guide) if guide is not None else generated
        check_avoid(content)
        doc = await runs.get_document(s, run.document_id)
        await runs.lock_project(s, doc.project_id)  # lock order: run, then project
        project = await runs.prior_guide(s, doc.project_id, run.target_lang)
        current = project.version if project is not None else None
        if base_version is None or base_version == draft.version:
            base = draft.built_from_version  # the project guide the draft was built from
        elif current is not None and base_version <= current:
            base = base_version  # the project guide the editor loaded: current, or stale
        else:
            raise InvalidRequestError(
                f"base_version {base_version} is neither this run's draft (version "
                f"{draft.version}) nor the project guide (version {current or 'none'})"
            )
        approved = await runs.latest_guide(s, doc.project_id, run.target_lang, approved_only=True)
        if approved is not None and approved.version > (base or 0):
            raise GuideChangedError(
                f"the project guide changed since this draft (now version {approved.version}); "
                "reload it and approve the current guide"
            )
        version = await runs.add_guide_version(
            s,
            doc.project_id,
            content,
            target_lang=run.target_lang,
            status=runs.APPROVED,
            author=runs.ENGINE if content == generated else runs.USER,
            source_run_id=run.id,
            instructions=instructions,
        )
        run.guide_version_id = version.id
        run.state = RunState.TRANSLATING
        number = version.version
    await _queue_run_job(queue, TASK_TRANSLATE_RUN, run_id)
    return number


async def cancel_run(db: Database, run_id: uuid.UUID) -> RunState:
    async with db.session() as s, s.begin():
        run = await runs.get_run(s, run_id, lock=True)
        state = RunState(run.state)
        if state in TERMINAL_STATES:
            raise InvalidRunStateError(f"run {run_id} is already {state}")
        if run.finished_at is not None:  # a re-sweep or chunk retry: cancelling would lose it
            raise InvalidRunStateError(
                f"run {run_id} is reworking a finished translation and cannot be cancelled; it "
                "finishes on its own"
            )
        run.cancel_requested = True
        if state in (RunState.CREATED, RunState.AWAITING_GUIDE_APPROVAL):
            run.state = RunState.CANCELLED  # nothing is running for it
            run.finished_at = utcnow()
        return RunState(run.state)


async def retry_run(db: Database, queue: JobQueue, run_id: uuid.UUID) -> str:
    async with db.session() as s, s.begin():
        run = await runs.get_run(s, run_id, lock=True)
        state = RunState(run.state)
        if state is RunState.COMPLETE:
            raise InvalidRunStateError(f"run {run_id} completed without errors; nothing to retry")
        if state is RunState.CANCELLED:
            raise InvalidRunStateError(f"run {run_id} was cancelled; submit a new run")
        if state is RunState.AWAITING_GUIDE_APPROVAL:
            raise InvalidRunStateError(
                f"run {run_id} is waiting for guide approval; approve the guide to continue"
            )
        if state is RunState.FAILED:
            await runs.delete_stages(s, run_id, status=runs.FAILED)
            run.state, run.error, run.finished_at = RunState.CREATED, None, None
            task, message = TASK_START_RUN, "restarting from the failed stage"
        elif state is RunState.COMPLETE_WITH_ERRORS:
            failed, sweep_error = await _retry_scope(s, run_id)
            if not failed and not sweep_error:
                stages = sorted(
                    {r.stage for r in await runs.stage_rows(s, run_id) if r.error_count}
                )
                raise InvalidRunStateError(
                    f"run {run_id} has no failed chunks or sweep errors; its errors "
                    f"({', '.join(stages)}) come from earlier stages, which a retry does not "
                    "re-run: submit the document again for a new run"
                )
            if failed:
                await corrections.delete_jobs(s, run_id, failed)
                await outputs.delete_chunk_outputs(s, run_id, failed)
                await runs.delete_stages(s, run_id, chunk_ids=failed)
                await outputs.undo_sweep(s, run_id)
                await runs.delete_stages(s, run_id, stages=["sweep"])
                run.state = RunState.TRANSLATING  # finished_at marks the rework (see cancel_run)
                task, message = TASK_TRANSLATE_RUN, f"retrying {len(failed)} chunk(s)"
            else:  # a re-sweep: earlier revisions stay, finished_at marks it (see cancel_run)
                await runs.delete_stages(s, run_id, stages=["sweep"])
                run.state = RunState.SWEEPING
                task, message = TASK_FINISH_RUN, "re-running the sweep"
        elif state is RunState.TRANSLATING:
            task, message = TASK_TRANSLATE_RUN, "resumed"
        elif state is RunState.SWEEPING:
            task, message = TASK_FINISH_RUN, "resumed"
        else:  # created, ingesting, profiling, building_guide
            task, message = TASK_START_RUN, "resumed"
        run.cancel_requested = False  # a retry is a later, explicit intent
    await _queue_run_job(queue, task, run_id)
    return message


async def _retry_scope(s: AsyncSession, run_id: uuid.UUID) -> tuple[list[str], bool]:
    """What a retry of a complete_with_errors run can redo: the chunks with errors, and the
    sweep when it had errors. Errors of earlier run-level stages are out of its reach."""
    failed = await runs.chunks_with_errors(s, run_id)
    sweep = await runs.get_stage(s, run_id, "sweep")
    return failed, sweep is not None and sweep.error_count > 0


async def run_progress(db: Database, run_id: uuid.UUID) -> RunProgress:
    async with db.session() as s:
        # Only the columns progress shows: streams poll this every second (CGL-101).
        row = (await s.execute(select(Run.state, Run.error).where(Run.id == run_id))).one_or_none()
        if row is None:
            raise runs.NotFoundError(f"run {run_id} not found")
        state = RunState(row.state)
        total = await runs.chunk_count(s, run_id)
        done = await runs.chunk_progress(s, run_id)
        done["score"] = await runs.finished_chunk_count(s, run_id)  # failed chunks are done too
        failed, sweep_error = await _retry_scope(s, run_id)
        # a file that can't be read fails the same way again (CGL-170)
        unreadable = state is RunState.FAILED and runs.failed_unreadable(
            await runs.get_stage(s, run_id, "ingest")
        )
    retryable = (state is RunState.FAILED and not unreadable) or (
        state is RunState.COMPLETE_WITH_ERRORS and (bool(failed) or sweep_error)
    )
    return RunProgress(
        run_id=str(run_id),
        state=state,
        chunks_total=total,
        chunks_done={stage: done.get(stage, 0) for stage in ("translate", "reconcile", "score")},
        chunks_with_errors=len(failed),
        error=row.error,
        retryable=retryable,
    )


def stage_errors(rows: list[StageResult]) -> list[RunError]:
    """Every error a run's stages recorded: a failed stage's own, and the notes of the rest."""
    errors: list[RunError] = []
    for row in rows:
        if row.status == runs.FAILED:
            errors.append(
                RunError(stage=row.stage, chunk_id=row.chunk_id or None, message=row.error or "")
            )
        elif row.output:
            errors.extend(RunError.model_validate(e) for e in row.output.get("errors") or [])
    return errors


def ingest_notices(rows: list[StageResult]) -> list[str]:
    """What the run's ingest found in the file and could not read (CGL-87)."""
    for row in rows:
        if row.stage == "ingest" and row.status == runs.COMPLETE and row.output:
            return [str(n) for n in row.output.get("notices") or []]
    return []


def ingest_pairing(row: StageResult | None) -> PairingCounts | None:
    """How a run's original and translation, two files, were matched (CGL-285), as its ingest
    counted them; None for any other run. Its floor is the one the run's flags, report and
    downloads go by, whatever the settings say later."""
    found = row.output.get("pairing") if row is not None and row.output else None
    return PairingCounts.model_validate(found) if found else None


async def run_pairing(db: Database, run_id: uuid.UUID) -> Pairing:
    """How a run's original and translation, two files, were matched, with the passages that
    have no counterpart (CGL-285)."""
    async with db.session() as s:
        run = await runs.get_run(s, run_id)
        counts = ingest_pairing(await runs.get_stage(s, run_id, "ingest"))
        if counts is None:
            raise runs.NotFoundError(f"run {run_id} compares no two files, or hasn't matched them")
        blocks, _ = await runs.load_source(s, run.document_id)
    return pairing(blocks, counts)


def run_instructions(rows: list[StageResult]) -> str:
    """The instructions for the translators the run ran with (CGL-284): its own copy, made before
    its first passage was translated. "" when there were none, and for a run from before them."""
    output = next((r.output for r in rows if r.stage == runs.INSTRUCTIONS), None)
    return str((output or {}).get("text") or "")


async def original_file(db: Database, storage: Storage, run_id: uuid.UUID) -> bytes:
    """The file a run translated, as it was uploaded (CGL-110: the PowerPoint and Excel
    downloads write the translation back into a copy of it)."""
    async with db.session() as s:
        run = await runs.get_run(s, run_id)
        doc = await runs.get_document(s, run.document_id)
    return await asyncio.to_thread(storage.get, doc.storage_key)


async def build_report(
    db: Database, run_id: uuid.UUID, *, include_llm_calls: bool = True
) -> Report:
    async with db.session() as s:
        run = await runs.get_run(s, run_id)
        state = RunState(run.state)
        if state not in (RunState.COMPLETE, RunState.COMPLETE_WITH_ERRORS):
            raise InvalidRunStateError(
                f"run {run_id} is {state}; a report is available once it is complete"
            )
        doc = await runs.get_document(s, run.document_id)
        blocks, segments = await runs.load_source(s, doc.id)
        chunks = await runs.load_chunks(s, run_id)
        guide = await runs.load_guide(s, run.guide_version_id)
        stored = await outputs.load_spans(s, run_id)
        candidates = await outputs.load_candidates(s, run_id)
        revisions = await outputs.load_revisions(
            s, run_id, {row: sid for sid, row in stored.row_ids.items()}
        )
        if include_llm_calls:
            llm_calls = await runs.load_llm_calls(s, run_id)
            usage = CallLog(records=llm_calls).usage()
        else:
            llm_calls = []
            usage = usage_of(await runs.load_llm_usage(s, run_id))
        rows = await runs.stage_rows(s, run_id)
        errors = stage_errors(rows)
        # CGL-196: the models that read the file (whichever run read it) and profiled it
        routed = bool((run.config_snapshot or {}).get("routes"))
        read_with = await runs.first_ingest_output(s, doc.id) if routed else {}
    profiled_with = next(
        (r.output.get("profiler_model") for r in rows if r.stage == "profile" and r.output),
        None,
    )
    elsewhere = made_elsewhere(doc.format)
    counts = ingest_pairing(next((r for r in rows if r.stage == "ingest"), None))
    profile = DocumentProfile.model_validate(run.profile)
    tier = Reliability(run.language_tier)
    snapshot = CoglossaConfig.model_validate(run.config_snapshot)
    route, profile_route = route_names(
        snapshot, run.source_lang, profile.source_lang, run.target_lang
    )
    return Report(
        run_id=str(run.id),
        coglossa_version=coglossa.__version__,
        created_at=run.finished_at or run.created_at,
        status=RunStatus(state.value),
        document=DocumentInfo(source_path=doc.filename, format=doc.format, sha256=doc.sha256),
        profile=profile,
        guide=guide,
        instructions=run_instructions(rows),
        guide_proposals=resolve_proposals(guide, stored.proposed_terms),
        blocks=blocks,
        segments=segments,
        chunks=chunks,
        candidates=candidates,
        spans=stored.spans,
        revisions=revisions,
        language_tier=tier,
        translated_elsewhere=elsewhere,
        pairing=pairing(blocks, counts) if counts is not None else None,
        notices=[
            *document_notices(
                tier,
                profile.source_lang,
                profile.target_lang,
                scored=any_scored(stored.spans),
                unread=ingest_notices(rows),
                elsewhere=elsewhere,
                some_elsewhere=not elsewhere and holds_given(blocks),  # CGL-203
                pairing=counts,
            ),
            *subtitle_notices(doc.format, blocks, segments, stored.spans),
            *kept_notices(doc.format, blocks, segments, stored.spans, profile.target_lang),
        ],
        errors=errors,
        usage=usage,
        config=ConfigSnapshot(
            hash=run.config_hash,
            roles=report_roles(
                snapshot.for_pair(profile.source_lang, run.target_lang),
                ocr=read_with.get("ocr_model"),
                transcribe=read_with.get("transcribe_model"),
                profiler=profiled_with,
            ),
            route=route,
            profile_route=profile_route,
            prompt_versions=dict(run.prompt_versions),
            scorer=ScorerHealth.model_validate(run.scorer_health) if run.scorer_health else None,
        ),
        llm_calls=llm_calls,
    )


async def _delete(
    db: Database, storage: Storage, find: Callable[[AsyncSession], Awaitable[Project]]
) -> None:
    """Spec §5: deleting a project removes every row, stored file and model-call payload."""
    async with db.session() as s, s.begin():
        project = await find(s)
        await runs.delete_project(s, project.id)
    await _delete_files(storage, f"set {project.id}", f"projects/{project.id}/")


async def _delete_files(storage: Storage, what: str, prefix: str) -> None:
    """The stored files of something whose rows are deleted. It is gone once they are, so a failed
    file clean-up does not fail the delete (CGL-84): it is logged, and `coglossa doctor` lists the
    folder under "leftover files", or under "leftover documents" for a version of a file."""
    try:
        await asyncio.to_thread(storage.delete_prefix, prefix)
    except StorageError as e:
        log.error("%s was deleted but its files under %s were not: %s", what, prefix, e)


async def delete_project(db: Database, storage: Storage, name: str) -> None:
    await _delete(db, storage, lambda s: runs.find_project(s, name))


async def delete_project_id(db: Database, storage: Storage, project_id: uuid.UUID) -> None:
    await _delete(db, storage, lambda s: runs.get_project(s, project_id))


async def _removable(s: AsyncSession, document_id: uuid.UUID) -> Document:
    doc = await runs.get_document(s, document_id, fresh=True)
    if doc.replaces_id is None:
        raise ConflictError(
            f"this is the first version of {doc.filename}; only a later version can be removed"
        )
    if await s.scalar(select(Document.id).where(Document.replaces_id == doc.id)) is not None:
        raise ConflictError(
            f"version {versions.number(doc)} of {doc.filename} has a later version; "
            "remove that one first"
        )
    return doc


async def removable_version(db: Database, document_id: uuid.UUID) -> Document:
    """CGL-293: the file `remove_version` would remove, to name it and its version before a person
    confirms; refused as `remove_version` refuses it."""
    async with db.session() as s:
        return await _removable(s, document_id)


async def remove_version(db: Database, storage: Storage, document_id: uuid.UUID) -> None:
    """CGL-293: remove the newest version of a file, its stored file, its translation in every
    language and every review decision made in it. The version before it is the newest again, with
    its checks, and takes a new version. Refused (409): a file's first version, and a version that
    has a later one. One still being translated can go: the worker skips jobs of a run that is
    gone."""
    async with db.session() as s, s.begin():
        doc = await runs.get_document(s, document_id)
        unchanged = await versions.lock(s, doc)
        doc = await _removable(s, document_id)
        if not unchanged:
            raise ConflictError(
                f"a translation of {doc.filename} was just started; try again in a moment"
            )
        prefix = f"projects/{doc.project_id}/documents/{document_id}/"
        await versions.remove(s, doc)
    log.info("removed document %s, the newest version of its file", document_id)
    await _delete_files(storage, f"document {document_id}", prefix)


async def rerun_sweep(db: Database, queue: JobQueue, run_id: uuid.UUID) -> str:
    """Spec §8.3: after a locked guide entry changes, re-run the consistency sweep of a
    finished run. The run takes the latest approved version as its own guide, and the sweep
    enforces the project guide's locked entries (runs.prior_guide, which may be a newer draft of
    a file translating alongside this one; CGL-23, CGL-28), so the message names that version.
    Earlier revisions stay: the new sweep works on the current text, reviewers' edits
    included."""
    async with db.session() as s, s.begin():
        run = await runs.get_run(s, run_id, lock=True)
        state = RunState(run.state)
        if state not in (RunState.COMPLETE, RunState.COMPLETE_WITH_ERRORS):
            raise InvalidRunStateError(
                f"run {run_id} is {state}; the sweep can be re-run once the run is complete"
            )
        doc = await runs.get_document(s, run.document_id)
        if made_elsewhere(doc.format):
            raise InvalidRunStateError(ELSEWHERE_NOT_SWEPT)
        setting = _sweep_setting(run)
        if setting is None:
            raise InvalidRunStateError(
                "the settings this file was translated with can't be read, so it can't be rechecked"
            )
        if not setting:
            profile = DocumentProfile.model_validate(run.profile).pipeline_profile
            raise InvalidRunStateError(
                f"the sweep is off for {profile} documents (profiles.sweep in the config)"
            )
        approved = await runs.latest_guide(s, doc.project_id, run.target_lang, approved_only=True)
        if approved is not None:
            run.guide_version_id = approved.id
        current = await runs.prior_guide(s, doc.project_id, run.target_lang)
        version = (current or await runs.get_guide_version(s, run.guide_version_id)).version
        await runs.delete_stages(s, run_id, stages=["sweep"])
        run.state, run.cancel_requested = RunState.SWEEPING, False  # finished_at marks a re-sweep
    await _queue_run_job(queue, TASK_FINISH_RUN, run_id)
    return f"re-running the sweep with the project guide, version {version}"
