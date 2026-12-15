import asyncio
import logging
import threading
import uuid

import anyio
import pytest
from sqlalchemy import select

from coglossa import service
from coglossa.ingest.base import IngestError, UnsupportedFormatError
from coglossa.prompts.library import PromptLibrary
from coglossa.schema import PipelineProfile, RunState
from coglossa.storage import LocalStorage, StorageError
from coglossa.store import models, runs
from coglossa.store.runs import NotFoundError
from coglossa.testing.queue import RecordingQueue
from tests.conftest import build_config


@pytest.fixture
def env(db, tmp_path):
    return (
        db,
        LocalStorage(tmp_path / "files"),
        RecordingQueue(),
        build_config(),
        PromptLibrary(None),
    )


async def _submit(env, filename="story.txt", data=b"Il pleut.", project="novel", **opts):
    db, storage, queue, cfg, prompts = env
    options = service.RunOptions(target_lang="en", **opts)
    return await service.submit_bytes(
        db, storage, queue, cfg, prompts, filename, data, options, project=project
    )


async def _document(db, run_id):
    async with db.session() as s:
        run = await runs.get_run(s, run_id)
        return run, await runs.get_document(s, run.document_id)


@pytest.mark.parametrize(
    ("filename", "shown", "key_name"),
    [
        ("رواية.txt", "رواية.txt", "_____.txt"),
        ("café notes.docx", "café notes.docx", "caf__notes.docx"),
        ("../../etc/passwd.txt", "passwd.txt", "passwd.txt"),
    ],
)
async def test_submit_bytes_keeps_the_visible_name_and_a_safe_key(env, filename, shown, key_name):
    db, storage, queue, *_ = env
    run_id = await _submit(env, filename=filename, source_lang="fr")
    run, doc = await _document(db, run_id)
    assert doc.filename == shown
    assert doc.storage_key == f"projects/{doc.project_id}/documents/{doc.id}/{key_name}"
    assert storage.get(doc.storage_key) == b"Il pleut."
    assert (run.target_lang, run.source_lang, run.state) == ("en", "fr", RunState.CREATED)
    assert [(j.task, j.kwargs) for j in queue.jobs] == [
        (service.TASK_START_RUN, {"run_id": str(run_id)})
    ]


async def test_submit_bytes_into_an_existing_project_by_id(env):
    db, *_ = env
    first = await _submit(env, project="novel")
    _, doc = await _document(db, first)
    second = await _submit(env, project=doc.project_id, pipeline_profile=PipelineProfile.SHORT)
    run, doc2 = await _document(db, second)
    assert doc2.project_id == doc.project_id
    assert run.pipeline_profile == "short"
    with pytest.raises(NotFoundError, match="project .* not found"):
        await _submit(env, project=uuid.uuid4())


@pytest.mark.parametrize(
    ("filename", "data", "error", "message"),
    [
        ("", b"x", service.InvalidRequestError, "the upload has no file name"),
        ("/", b"x", service.InvalidRequestError, "the upload has no file name"),
        ("a" * 252 + ".txt", b"x", service.InvalidRequestError, "longer than 255 characters"),
        ("notes.rtf", b"x", UnsupportedFormatError, "unsupported file type '.rtf'"),
        ("README", b"x", UnsupportedFormatError, "unsupported file type 'README'"),
        ("empty.txt", b"", IngestError, "empty.txt is empty"),
    ],
)
async def test_submit_bytes_refuses_bad_uploads(env, filename, data, error, message):
    db, storage, queue, *_ = env
    with pytest.raises(error, match=message):
        await _submit(env, filename=filename, data=data)
    assert queue.jobs == []
    assert not (storage.root / "projects").exists()
    async with db.session() as s:
        with pytest.raises(NotFoundError):
            await runs.find_project(s, "novel")


async def test_a_failed_submit_leaves_no_stored_file(env, monkeypatch):
    db, storage, queue, *_ = env

    async def broken(*args, **kwargs):
        raise RuntimeError("database said no")

    monkeypatch.setattr(runs, "create_run", broken)
    with pytest.raises(RuntimeError, match="database said no"):
        await _submit(env)
    assert list((storage.root / "projects").rglob("*.txt")) == []
    assert queue.jobs == []


class _HeldStorage:
    """A storage whose put waits in its thread until the test releases it, so a submit can be
    cancelled while the upload is still running."""

    def __init__(self, inner: LocalStorage, hold: str) -> None:
        self.inner = inner
        self.hold = hold
        self.started = threading.Event()
        self.released = threading.Event()
        self.finished = threading.Event()

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def _held(self, name, *args):
        if name != self.hold:
            return getattr(self.inner, name)(*args)
        self.started.set()
        self.released.wait(timeout=10)
        try:
            return getattr(self.inner, name)(*args)
        finally:
            self.finished.set()

    def put(self, key, data):
        return self._held("put", key, data)


async def _cancel_once_started(task, held: _HeldStorage) -> None:
    while not held.started.is_set():
        await asyncio.sleep(0.01)
    task.cancel()


def _stored(storage: LocalStorage) -> list:
    return sorted(p for p in (storage.root / "projects").rglob("*") if p.is_file())


async def test_a_submit_cancelled_during_the_upload_leaves_no_stored_file(env):
    """CGL-215: the upload runs in a thread that a cancellation cannot stop; the clean-up waits
    for it, so the file it stores after the cancellation is deleted too."""
    db, storage, queue, cfg, prompts = env
    held = _HeldStorage(storage, "put")
    task = asyncio.create_task(_submit((db, held, queue, cfg, prompts)))
    await _cancel_once_started(task, held)
    await asyncio.sleep(0.05)  # the cancellation has reached the submit; the upload is held
    held.released.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert held.finished.wait(timeout=10)
    assert _stored(storage) == []
    assert queue.jobs == []
    async with db.session() as s:
        with pytest.raises(NotFoundError):
            await runs.find_project(s, "novel")


async def test_a_submit_cancelled_again_during_the_upload_leaves_no_stored_file(env):
    """A server shutting down may cancel what is left more than once: the upload and its
    clean-up still finish."""
    db, storage, queue, cfg, prompts = env
    held = _HeldStorage(storage, "put")
    task = asyncio.create_task(_submit((db, held, queue, cfg, prompts)))
    await _cancel_once_started(task, held)
    for _ in range(3):
        await asyncio.sleep(0.02)
        task.cancel()
    held.released.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert held.finished.wait(timeout=10)
    assert _stored(storage) == []
    assert queue.jobs == []


class _HeldAfterCommit:
    """A database whose sessions, once their transaction has committed, wait before closing
    until the test cancels the submit: a cancellation that lands after the commit."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.committed = asyncio.Event()

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def session(self):
        return _SessionHeldAfterCommit(self.inner.session(), self.committed)


class _SessionHeldAfterCommit:
    def __init__(self, inner, committed: asyncio.Event) -> None:
        self.inner = inner
        self.committed = committed

    async def __aenter__(self):
        return await self.inner.__aenter__()

    async def __aexit__(self, *exc):
        try:
            if exc[0] is None:  # the transaction inside has committed
                self.committed.set()
                await asyncio.Event().wait()  # until cancelled
        finally:
            await self.inner.__aexit__(*exc)


async def test_a_submit_cancelled_after_its_commit_keeps_the_run_and_its_file(env, caplog):
    """CGL-236: once the run is committed its file stays, even when the submit is cancelled
    before it returns: a run whose file was deleted would fail in the worker."""
    db, storage, queue, cfg, prompts = env
    held = _HeldAfterCommit(db)
    task = asyncio.create_task(_submit((held, storage, queue, cfg, prompts)))
    await asyncio.wait_for(held.committed.wait(), timeout=10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with db.session() as s:
        docs = (await s.scalars(select(models.Document))).all()
        doc_runs = (await s.scalars(select(models.Run))).all()
    assert len(docs) == 1
    assert [r.document_id for r in doc_runs] == [docs[0].id]
    assert storage.get(docs[0].storage_key) == b"Il pleut."
    assert _stored(storage) == [storage.root / docs[0].storage_key]
    assert f"projects/{docs[0].project_id}/documents/{docs[0].id}/" in caplog.text


async def test_a_submit_cancelled_by_an_anyio_scope_during_the_upload_leaves_no_stored_file(env):
    """CGL-236: the shielded wait lets the upload finish; the scope's cancellation then lands
    inside the transaction, which rolls back, and the clean-up deletes the file."""
    db, storage, queue, cfg, prompts = env
    held = _HeldStorage(storage, "put")
    scope = anyio.CancelScope()

    async def submit():
        with scope:
            await _submit((db, held, queue, cfg, prompts))

    task = asyncio.create_task(submit())
    while not held.started.is_set():
        await asyncio.sleep(0.01)
    scope.cancel()
    await asyncio.sleep(0.05)
    held.released.set()
    await asyncio.wait_for(task, timeout=10)
    assert scope.cancelled_caught and held.finished.is_set()
    assert _stored(storage) == []
    assert queue.jobs == []


async def _held_to_the_end(fn, *cancels: str):
    """Run fn under service._to_the_end, cancelled once per message while fn is held."""
    started, released = threading.Event(), threading.Event()

    def held():
        started.set()
        released.wait(timeout=10)
        return fn()

    task = asyncio.create_task(service._to_the_end(held))
    while not started.is_set():
        await asyncio.sleep(0.01)
    for message in cancels:
        task.cancel(message)
        await asyncio.sleep(0.01)
    released.set()
    return task


async def test_to_the_end_raises_the_cancellation_it_was_given():
    """The CancelledError delivered is the one raised: anyio's cancel scopes (Starlette's)
    know their own cancellation by its message, and would let a new one escape them."""
    task = await _held_to_the_end(lambda: "stored", "Cancelled by cancel scope 1", "again")
    with pytest.raises(asyncio.CancelledError) as raised:
        await task
    assert raised.value.args == ("Cancelled by cancel scope 1",)


async def test_to_the_end_ends_cancelled_when_fn_fails_after_the_cancellation():
    def fails():
        raise StorageError("bucket gone")

    task = await _held_to_the_end(fails, "stop")
    with pytest.raises(asyncio.CancelledError) as raised:
        await task
    assert isinstance(raised.value.__cause__, StorageError)


async def test_to_the_end_returns_or_raises_as_fn_does_when_not_cancelled():
    assert await service._to_the_end(lambda: 7) == 7

    def fails():
        raise StorageError("bucket gone")

    with pytest.raises(StorageError, match="bucket gone"):
        await service._to_the_end(fails)


async def test_to_the_end_does_not_spin_under_a_cancelled_anyio_scope(monkeypatch):
    """CGL-236: an anyio cancel scope (Starlette's) cancels its task again on every pass of the
    event loop until the task leaves it; the wait for fn is shielded from it, so it wakes once,
    and the scope's cancellation lands at the first await after fn has returned."""
    waits = 0
    real_wait = asyncio.wait

    async def counted(*args, **kwargs):
        nonlocal waits
        waits += 1
        return await real_wait(*args, **kwargs)

    monkeypatch.setattr(asyncio, "wait", counted)
    started, released, finished = threading.Event(), threading.Event(), threading.Event()

    def held():
        started.set()
        released.wait(timeout=10)
        finished.set()
        return "stored"

    scope = anyio.CancelScope()

    async def upload():
        with scope:
            await service._to_the_end(held)
            await asyncio.sleep(10)  # never reached in full: the scope was cancelled

    task = asyncio.create_task(upload())
    while not started.is_set():
        await asyncio.sleep(0.01)
    scope.cancel()
    await asyncio.sleep(0.2)  # unshielded, the wait would be woken thousands of times here
    released.set()
    await asyncio.wait_for(task, timeout=10)
    assert finished.is_set() and scope.cancelled_caught
    assert waits <= 3


async def test_cleanup_errors_do_not_hide_the_original_error(env, monkeypatch):
    db, storage, *_ = env

    async def broken(*args, **kwargs):
        raise RuntimeError("database said no")

    def cannot_delete(prefix):
        raise StorageError("disk gone")

    monkeypatch.setattr(runs, "create_run", broken)
    monkeypatch.setattr(storage, "delete_prefix", cannot_delete)
    with pytest.raises(RuntimeError, match="database said no"):
        await _submit(env)


async def test_submit_run_from_a_path_still_works(env, tmp_path):
    db, storage, queue, cfg, prompts = env
    path = tmp_path / "chapter.md"
    path.write_text("# Titre\n\nTexte.", encoding="utf-8")
    opts = service.SubmitOptions(project="book", target_lang="de")
    run_id = await service.submit_run(db, storage, queue, cfg, prompts, path, opts)
    run, doc = await _document(db, run_id)
    assert (doc.filename, doc.format, run.target_lang) == ("chapter.md", "md", "de")


async def test_submit_existing_creates_a_new_run_for_the_document(env):
    db, storage, queue, cfg, prompts = env
    first = await _submit(env)
    _, doc = await _document(db, first)
    second = await service.submit_existing(
        db, queue, cfg, prompts, doc.id, service.RunOptions(target_lang="de", checkpoint=False)
    )
    run, doc2 = await _document(db, second)
    assert second != first
    assert doc2.id == doc.id
    assert (run.target_lang, run.checkpoint) == ("de", False)
    assert [j.kwargs["run_id"] for j in queue.jobs] == [str(first), str(second)]
    with pytest.raises(NotFoundError, match="document .* not found"):
        await service.submit_existing(
            db, queue, cfg, prompts, uuid.uuid4(), service.RunOptions(target_lang="de")
        )


async def test_delete_project_by_id(env):
    db, storage, *_ = env
    run_id = await _submit(env)
    _, doc = await _document(db, run_id)
    await service.delete_project_id(db, storage, doc.project_id)
    assert not (storage.root / "projects" / str(doc.project_id)).exists()
    with pytest.raises(NotFoundError):
        await service.delete_project_id(db, storage, doc.project_id)


async def test_a_file_cleanup_failure_after_the_delete_is_logged_not_raised(
    env, monkeypatch, caplog
):
    """CGL-84: the rows are gone once the delete commits; a storage error after that must not
    report the delete as failed. It is logged with the prefix, and doctor lists the leftover."""
    db, storage, *_ = env
    run_id = await _submit(env)
    _, doc = await _document(db, run_id)

    def cannot_delete(prefix):
        raise StorageError(f"cannot delete {prefix}: Permission denied")

    monkeypatch.setattr(storage, "delete_prefix", cannot_delete)
    with caplog.at_level(logging.ERROR, logger="coglossa"):
        await service.delete_project_id(db, storage, doc.project_id)
    prefix = f"projects/{doc.project_id}/"
    assert [r.levelno for r in caplog.records] == [logging.ERROR]
    assert prefix in caplog.text and "Permission denied" in caplog.text
    with pytest.raises(NotFoundError):
        await service.delete_project_id(db, storage, doc.project_id)
    assert (storage.root / "projects" / str(doc.project_id)).exists()


def test_conflicts_and_invalid_requests_are_distinct():
    assert issubclass(service.InvalidRunStateError, service.ConflictError)
    assert issubclass(service.InvalidRequestError, ValueError)
    assert not issubclass(service.InvalidRequestError, service.ConflictError)


async def test_storage_calls_run_off_the_event_loop(env, monkeypatch):
    import threading

    db, storage, *_ = env
    loop_thread = threading.current_thread()
    threads: dict[str, list[threading.Thread]] = {"put": [], "delete_prefix": []}
    for name in threads:
        real = getattr(storage, name)

        def spy(*args, _name=name, _real=real):
            threads[_name].append(threading.current_thread())
            return _real(*args)

        monkeypatch.setattr(storage, name, spy)
    await _submit(env)

    async def broken(*args, **kwargs):
        raise RuntimeError("database said no")

    with monkeypatch.context() as m:  # the clean-up after a failed submit
        m.setattr(runs, "create_run", broken)
        with pytest.raises(RuntimeError):
            await _submit(env)
    await service.delete_project(db, storage, "novel")
    assert len(threads["put"]) == 2 and len(threads["delete_prefix"]) == 2
    assert all(t is not loop_thread for ts in threads.values() for t in ts)
