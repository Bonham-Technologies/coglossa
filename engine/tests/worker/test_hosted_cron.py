"""The hosted cron's one retry over the real queue check and a real Postgres. ticks.py belongs to
deploy/hosted/modal, whose own tests have no database, so it is loaded from there by its path."""

import asyncio
import importlib.util
import json
from pathlib import Path

import psycopg_pool
import pytest
from sqlalchemy import text

from coglossa import service
from coglossa.worker import app as worker_app
from coglossa.worker.app import QUEUE, ProcrastinateQueue, open_app, queue_status
from tests.worker.test_app import _defer_finish, _register_worker

TICKS = Path(__file__).parents[3] / "deploy" / "hosted" / "modal" / "ticks.py"
CLOSED_PORT = "postgresql://u:p@127.0.0.1:9/none"


@pytest.fixture(scope="module")
def ticks():
    spec = importlib.util.spec_from_file_location("hosted_ticks", TICKS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def pools(monkeypatch):
    """Every pool that was opened. One that can't connect gives up after 0.3 s, not 30."""
    opened = []
    real = psycopg_pool.AsyncConnectionPool.wait

    async def wait(self, timeout):
        opened.append(self)
        away = ":9/" in self.conninfo or "no_such" in self.conninfo
        await real(self, 0.3 if away else timeout)

    monkeypatch.setattr(psycopg_pool.AsyncConnectionPool, "wait", wait)
    return opened


class Cron:
    """One tick of the hosted cron, reading the queue at each of `urls` in turn."""

    def __init__(self, ticks, *urls):
        self.ticks, self.urls = ticks, list(urls)
        self.lines, self.spawns = [], 0

    def _spawn(self):
        self.spawns += 1

    async def tick(self):
        tick = self.ticks.Tick(
            "coglossa", {}, emit=lambda line: self.lines.append(json.loads(line))
        )
        await asyncio.to_thread(  # a thread of its own: the cron starts its own event loop
            self.ticks.run_tick,
            tick,
            load=lambda: (
                lambda **options: queue_status(
                    self.urls.pop(0), 60, explain_timeout=True, **options
                )
            ),
            spawn=self._spawn,
            jitter=lambda low, high: 0,
        )
        return self.lines[-1]["outcome"]


async def _doing(db, worker_id):
    async with db.engine.begin() as conn:
        await conn.execute(
            text("UPDATE procrastinate_jobs SET status = 'doing', worker_id = :w"),
            {"w": worker_id},
        )


async def _empty(db, pg_url):
    pass


async def _due(db, pg_url):
    await _defer_finish(pg_url)


async def _due_with_a_live_worker(db, pg_url):
    await _defer_finish(pg_url)
    await _register_worker(db)


async def _stalled(db, pg_url):
    await _defer_finish(pg_url)
    await _doing(db, await _register_worker(db, heartbeat_age_s=600))


async def _retry_later(db, pg_url):
    async with open_app(pg_url) as opened:
        later = opened.configure_task(
            service.TASK_FINISH_RUN, queue=QUEUE, schedule_in={"hours": 1}
        )
        await later.defer_async(run_id="1")


async def _blocked_by_a_running_job(db, pg_url):
    await _defer_finish(pg_url)
    await _doing(db, await _register_worker(db))
    async with open_app(pg_url) as opened:  # waits for the running job's lock
        await ProcrastinateQueue(opened).defer(service.TASK_START_RUN, lock="run:1", run_id="1")


@pytest.mark.parametrize(
    ("queue", "outcome"),
    [
        (_empty, "idle"),
        (_due, "spawn_requested"),
        (_due_with_a_live_worker, "live_worker"),
        (_stalled, "spawn_requested"),
        (_retry_later, "idle"),
        (_blocked_by_a_running_job, "idle"),
    ],
)
async def test_a_timeout_then_the_real_queue_decides(ticks, pools, db, pg_url, queue, outcome):
    await queue(db, pg_url)
    pools.clear()
    before = (worker_app.app.connector, worker_app.app.job_manager.connector)
    cron = Cron(ticks, CLOSED_PORT, pg_url)
    assert await cron.tick() == outcome
    assert cron.spawns == (1 if outcome == "spawn_requested" else 0)
    assert len(pools) == 2 and pools[0] is not pools[1]  # a fresh pool for the second read
    assert all(pool.closed for pool in pools)
    assert (worker_app.app.connector, worker_app.app.job_manager.connector) == before
    tried = [(e["phase"], e["outcome"]) for e in cron.lines if e["kind"] == "phase"]
    assert tried[1:4] == [("pool_startup", "failed"), ("pool_startup", "ok"), ("queue_check", "ok")]


async def test_a_database_that_does_not_exist_is_named_and_not_tried_again(ticks, pools, pg_url):
    cron = Cron(ticks, pg_url.rsplit("/", 1)[0] + "/no_such_database", pg_url)
    with pytest.raises(ticks.CronFailed, match="^pool_startup: InvalidCatalogName$"):
        await cron.tick()
    assert len(cron.urls) == 1 and cron.spawns == 0


async def test_a_cancelled_opening_leaves_no_pool_and_no_task(monkeypatch):
    """The cron's deadline may fall while the pool opens."""
    opening = asyncio.Event()
    pools = []

    async def wait(self, timeout):
        pools.append(self)
        opening.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(psycopg_pool.AsyncConnectionPool, "wait", wait)
    before = asyncio.all_tasks()
    connector = worker_app.app.connector
    check = asyncio.create_task(queue_status(CLOSED_PORT, 60))
    await opening.wait()
    check.cancel()
    with pytest.raises(asyncio.CancelledError):
        await check
    assert pools[0].closed
    assert asyncio.all_tasks() == before
    assert worker_app.app.connector is connector


async def test_a_pool_that_fails_to_close_never_hides_the_first_error(monkeypatch, pg_url, db):
    async def close(self):
        await real(self)
        raise RuntimeError("close")

    real = worker_app.procrastinate.PsycopgConnector.close_async
    monkeypatch.setattr(worker_app.procrastinate.PsycopgConnector, "close_async", close)
    with pytest.raises(RuntimeError, match="close"):
        await queue_status(pg_url, 60)
    monkeypatch.setattr(worker_app, "_LIVE_WORKERS_SQL", "SELECT no_such_column")
    with pytest.raises(worker_app.procrastinate.exceptions.ConnectorException):
        await queue_status(pg_url, 60)


async def test_a_startup_timeout_names_its_cause_only_when_asked(pools):
    with pytest.raises(psycopg_pool.PoolTimeout) as caught:
        await queue_status(CLOSED_PORT, 60)
    assert caught.value.__cause__ is None
    with pytest.raises(psycopg_pool.PoolTimeout) as caught:
        await queue_status(CLOSED_PORT, 60, explain_timeout=True)
    assert isinstance(caught.value.__cause__, worker_app.psycopg.OperationalError)
