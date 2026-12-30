"""The hosted cron's event lines (ticks.py), and app.py's cron() behind a fake Modal."""

import asyncio
import functools
import json
import logging
import selectors
import sys
import traceback
import types
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg_pool
import pytest
from procrastinate.exceptions import ConnectorException
from psycopg import errors
from sqlalchemy.exc import OperationalError as SqlAlchemyError

import ticks
from ticks import CronFailed, Tick, error_name, run_tick

FIELDS = [
    "event", "v", "kind", "tick", "ts", "app", "dependency", "phase", "attempt", "elapsed_ms",
    "outcome", "error", "decision", "due", "stalled",
]  # fmt: skip
DEPENDENCIES = {
    "config_guard": "coglossa-config",
    "pool_startup": "shared-postgres",
    "queue_check": "shared-postgres",
    "spawn": "modal",
}
SENTINELS = [
    "SENTINEL_PASSWORD", "SENTINEL_HOST", "SENTINEL_USER", "SENTINEL_JOB", "SELECT SENTINEL",
]  # fmt: skip
DRIVER_TEXT = (  # made up, shaped like a driver's message
    "connection to postgresql://SENTINEL_USER:SENTINEL_PASSWORD@SENTINEL_HOST/db failed for job "
    "SENTINEL_JOB in SELECT SENTINEL"
)


@dataclass(frozen=True)
class Status:
    due: bool = False
    stalled: bool = False
    live_worker: bool = False

    @property
    def needs_worker(self):
        return self.stalled or (self.due and not self.live_worker)


class Clock:
    """A monotonic clock in seconds, and a wall clock that jumps back an hour when read."""

    def __init__(self):
        self.t = 1000.0
        self.wall = datetime(2026, 12, 22, 22, 37, 28, tzinfo=UTC)

    def __call__(self):
        return self.t

    def now(self):
        self.wall -= timedelta(hours=1)
        return self.wall


class _Jump(selectors.DefaultSelector):
    """Instead of waiting for a timer, moves its loop's clock on to it."""

    now = 1000.0

    def select(self, timeout=None):
        assert timeout is not None, "nothing left to wait for"
        self.now += max(timeout, 0)
        return super().select(0)


class VirtualLoop(asyncio.SelectorEventLoop):
    """An event loop with a fake monotonic clock: a 30 s wait takes no time."""

    def __init__(self):
        self.jump = _Jump()
        super().__init__(self.jump)

    def time(self):
        return self.jump.now


virtual_run = functools.partial(asyncio.run, loop_factory=VirtualLoop)


class Run:
    """One tick with fakes at both ends: a queue check and a spawn."""

    def __init__(self, status=None, *, startup=None, inspection=None, closing=None, spawn=None):
        self.status = status or Status()
        self.errors = {"startup": startup, "inspection": inspection, "closing": closing}
        self.spawn_error = spawn
        self.clock = Clock()
        self.checks = self.spawns = 0
        self.lines = []

    async def check(self, *, phase):
        self.checks += 1
        with phase("pool_startup"):
            self.clock.t += 0.25
            self._fail("startup")
        with phase("queue_check"):
            self.clock.t += 0.5
            self._fail("inspection")
        self._fail("closing")
        return self.status

    def _fail(self, where):
        if self.errors[where] is not None:
            raise self.errors[where]

    def spawn(self):
        self.spawns += 1
        self.clock.t += 0.125
        if self.spawn_error is not None:
            raise self.spawn_error

    def tick(self):
        return Tick(
            "coglossa",
            DEPENDENCIES,
            emit=lambda line: self.lines.append(json.loads(line)),
            now=self.clock.now,
            clock=self.clock,
        )

    def __call__(self, load=None):
        run_tick(self.tick(), load=load or (lambda: self.check), spawn=self.spawn, run=virtual_run)
        return self.lines

    @property
    def phases(self):
        return [(e["phase"], e["outcome"]) for e in self.lines if e["kind"] == "phase"]

    @property
    def last(self):
        assert [e["kind"] for e in self.lines].count("tick") == 1, "one last line per tick"
        assert self.lines[-1]["kind"] == "tick"
        return self.lines[-1]


OK = [("config_guard", "ok"), ("pool_startup", "ok"), ("queue_check", "ok")]


@pytest.mark.parametrize(
    ("status", "outcome", "decision", "spawns"),
    [
        (Status(), "idle", "none", 0),
        (Status(live_worker=True), "idle", "none", 0),
        (Status(due=True), "spawn_requested", "spawn", 1),
        (Status(due=True, live_worker=True), "live_worker", "live_worker", 0),
        (Status(stalled=True), "spawn_requested", "spawn", 1),
        (Status(stalled=True, live_worker=True), "spawn_requested", "spawn", 1),
        (Status(due=True, stalled=True), "spawn_requested", "spawn", 1),
        (Status(due=True, stalled=True, live_worker=True), "spawn_requested", "spawn", 1),
    ],
)
def test_each_queue_state_has_its_outcome(status, outcome, decision, spawns):
    run = Run(status)
    run()
    assert run.phases == OK + [("spawn", "ok")] * spawns
    last = run.last
    assert (last["outcome"], last["decision"], last["error"]) == (outcome, decision, None)
    assert (last["due"], last["stalled"]) == (status.due, status.stalled)
    assert (run.checks, run.spawns) == (1, spawns)


def test_the_lines_hold_the_fields_of_the_contract_and_no_others():
    run = Run(Status(due=True))
    run()
    assert all(list(e) == FIELDS for e in run.lines)
    assert {(e["event"], e["v"], e["app"]) for e in run.lines} == {("hosted_cron", 1, "coglossa")}
    assert len({e["tick"] for e in run.lines}) == 1
    assert [e["dependency"] for e in run.lines] == [
        "coglossa-config", "shared-postgres", "shared-postgres", "modal", None,
    ]  # fmt: skip
    assert [e["attempt"] for e in run.lines] == [1, 1, 1, 1, 1]
    assert run.lines[0]["ts"] == "2026-12-22T21:37:28.000Z"
    # the queue isn't known until it has been read
    assert [e["decision"] for e in run.lines] == ["unknown"] * 3 + ["spawn"] * 2
    assert [e["due"] for e in run.lines] == [None] * 3 + [True] * 2


def test_two_ticks_have_two_ids():
    a, b = Run(), Run()
    assert a()[0]["tick"] != b()[0]["tick"]


def test_elapsed_time_is_monotonic_while_the_wall_clock_jumps():
    run = Run(Status(due=True))
    run()
    assert [e["elapsed_ms"] for e in run.lines] == [0, 250, 500, 125, 875]


def test_a_pool_that_never_opens_is_a_failure_and_not_an_idle_queue():
    """2026-12-22 22:37:58: 30 s in the pool's start, before any read. The second try fails too."""
    run = Run(startup=psycopg_pool.PoolTimeout("pool initialization incomplete after 30.0 sec"))
    with pytest.raises(CronFailed, match=r"^pool_startup: PoolTimeout$"):
        run()
    assert run.phases == [("config_guard", "ok"), *[("pool_startup", "failed")] * 2]
    last = run.last
    assert (last["outcome"], last["phase"], last["error"], last["dependency"]) == (
        "failed", "pool_startup", "PoolTimeout", "shared-postgres",
    )  # fmt: skip
    assert (last["decision"], last["due"], last["stalled"]) == ("unknown", None, None)
    assert run.spawns == 0


def test_a_query_that_fails_is_told_apart_from_a_pool_that_never_opens():
    run = Run(inspection=errors.QueryCanceled("canceling statement"))
    with pytest.raises(CronFailed, match=r"^queue_check: QueryCanceled$"):
        run()
    assert run.phases == [*OK[:2], ("queue_check", "failed")]
    assert run.last["decision"] == "unknown" and run.spawns == 0


def test_a_spawn_that_fails_is_tried_once_and_told_apart():
    run = Run(Status(due=True), spawn=ConnectionError("SENTINEL_HOST"))
    with pytest.raises(CronFailed, match=r"^spawn: ConnectionError$"):
        run()
    assert run.phases == [*OK, ("spawn", "failed")]
    last = run.last
    assert (last["outcome"], last["decision"], last["dependency"]) == ("failed", "spawn", "modal")
    assert (last["due"], run.checks, run.spawns) == (True, 1, 1)


def test_a_config_that_does_not_load_stops_the_tick():
    def load():
        raise KeyError("COGLOSSA_S3_ENDPOINT")

    run = Run()
    with pytest.raises(CronFailed, match=r"^config_guard: KeyError$"):
        run(load)
    assert run.last["dependency"] == "coglossa-config"
    assert (run.checks, run.spawns) == (0, 0)


def test_a_pool_that_fails_to_close_fails_the_tick_between_phases():
    run = Run(Status(due=True), closing=errors.AdminShutdown("terminating"))
    with pytest.raises(CronFailed, match=r"^between phases: AdminShutdown$"):
        run()
    assert run.phases == OK
    last = run.last
    assert (last["outcome"], last["phase"], last["dependency"]) == ("failed", None, None)
    assert run.spawns == 0


class InputCancellation(BaseException):  # modal.exception.InputCancellation, by name
    pass


@pytest.mark.parametrize("kind", [asyncio.CancelledError, KeyboardInterrupt, InputCancellation])
def test_a_cancelled_tick_stays_cancelled(kind):
    cause = RuntimeError(DRIVER_TEXT)
    stop = kind("SENTINEL_HOST")
    stop.__context__ = cause
    run = Run(Status(due=True), inspection=stop)
    with pytest.raises(kind) as caught:
        run()
    assert run.phases == [*OK[:2], ("queue_check", "cancelled")]
    last = run.last
    assert (last["outcome"], last["error"], last["decision"]) == ("cancelled", None, "unknown")
    assert run.spawns == 0
    _assert_clean("".join(traceback.format_exception(caught.value)))


def _assert_clean(text):
    assert [s for s in SENTINELS if s in text] == []


def _nested(inner):
    """The driver's error as SQLAlchemy and procrastinate wrap it, each repeating the text."""
    try:
        try:
            raise inner
        except Exception as e:
            raise SqlAlchemyError("SELECT SENTINEL", {"job": "SENTINEL_JOB"}, e) from None
    except Exception as wrapped:
        outer = ConnectorException(DRIVER_TEXT)
        outer.__cause__ = wrapped
        return outer


@pytest.mark.parametrize("where", ["startup", "inspection", "closing"])
def test_no_text_of_a_nested_error_reaches_the_logs(where, capfd, caplog):
    """What a container's logs would hold: stdout, stderr, log records and the traceback."""

    async def check(*, phase):
        logging.getLogger("psycopg.pool").warning("error connecting in %r: %s", "p", DRIVER_TEXT)
        asyncio.get_running_loop().call_exception_handler({"message": DRIVER_TEXT})
        return await run.check(phase=phase)

    run = Run(**{where: _nested(errors.ConnectionTimeout(DRIVER_TEXT))})
    tick = Tick("coglossa", DEPENDENCIES)  # its real output
    with caplog.at_level(logging.DEBUG), pytest.raises(CronFailed) as caught:
        run_tick(tick, load=lambda: check, spawn=run.spawn, run=virtual_run)
    assert (caught.value.__cause__, caught.value.__context__) == (None, None)
    out, err = capfd.readouterr()
    assert "ConnectionTimeout" in out  # the most telling class of the chain
    trace = "".join(traceback.format_exception(caught.value))
    _assert_clean(out + err + caplog.text + trace)


def test_the_loggers_are_put_back(caplog):
    loggers = [logging.getLogger(name) for name in ("psycopg", "asyncio")]
    # levels of their own: one an earlier tick failed to put back would pass for the usual one
    with caplog.at_level(logging.INFO, "psycopg"), caplog.at_level(logging.ERROR, "asyncio"):
        with pytest.raises(CronFailed):
            Run(startup=RuntimeError())()
        assert [logger.level for logger in loggers] == [logging.INFO, logging.ERROR]


def test_an_error_outside_the_list_is_not_named():
    class CustomerSentinelError(Exception):
        pass

    assert error_name(CustomerSentinelError()) == "other"


def test_an_unlisted_class_is_named_by_its_base():
    class Special(errors.InvalidPassword):
        pass

    assert error_name(Special()) == "InvalidPassword"
    assert error_name(ModuleNotFoundError()) == "ImportError"


@pytest.mark.parametrize("link", ["orig", "__cause__", "__context__"])
def test_an_error_is_named_through_each_link_of_its_chain(link):
    outer = Exception()
    setattr(outer, link, errors.InvalidPassword())
    assert error_name(outer) == "InvalidPassword"


def test_a_cycle_of_errors_ends():
    a, b = ValueError(), RuntimeError()
    a.__cause__, b.__cause__ = b, a
    assert error_name(a) == "ValueError"


class FakeFunction:
    def __init__(self, function, options):
        self.function, self.options, self.spawned = function, options, []

    def __call__(self, *args):
        return self.function(*args)

    def spawn(self, *args):
        self.spawned.append(args)


class FakeImage:
    """Records each build step; every step returns an image that knows the ones before it."""

    def __init__(self, steps=()):
        self.steps = steps

    @classmethod
    def debian_slim(cls, **options):
        return cls()

    def __getattr__(self, name):
        return lambda *args, **kwargs: FakeImage((*self.steps, (name, args)))


@pytest.fixture
def hosted(monkeypatch):
    """app.py imported with a fake `modal`: no account, no network, no container."""

    class App:
        def __init__(self, name):
            self.name = name

        def function(self, **options):
            return lambda f: FakeFunction(f, options)

    def plain(*args, **kwargs):
        return lambda f: f

    modal = types.ModuleType("modal")
    modal.App, modal.Image, modal.Period = App, FakeImage, timedelta
    modal.is_local = lambda: True
    modal.Secret = types.SimpleNamespace(from_name=lambda name: name)
    modal.Volume = types.SimpleNamespace(from_name=lambda name, **kwargs: name)
    modal.concurrent = modal.asgi_app = modal.fastapi_endpoint = plain
    monkeypatch.setitem(sys.modules, "modal", modal)
    monkeypatch.delitem(sys.modules, "app", raising=False)
    import app

    yield app
    sys.modules.pop("app", None)


def _fake_config(monkeypatch, app):
    config = types.SimpleNamespace(
        database=types.SimpleNamespace(
            url=lambda: "postgresql://SENTINEL_USER:SENTINEL_PASSWORD@SENTINEL_HOST/db"
        ),
        worker=types.SimpleNamespace(stalled_after_s=90),
    )
    monkeypatch.setattr(app, "_config", lambda: config)


@pytest.mark.parametrize(
    ("status", "outcome", "spawned"),
    [
        (Status(), "idle", 0),
        (Status(due=True), "spawn_requested", 1),
        (Status(due=True, live_worker=True), "live_worker", 0),
    ],
)
def test_the_cron_reads_the_queue_once(hosted, monkeypatch, capsys, status, outcome, spawned):
    from coglossa.worker import app as worker_app

    calls = []

    async def queue_status(url, stalled_after_s, *, phase, explain_timeout):
        calls.append((stalled_after_s, explain_timeout))
        with phase("pool_startup"):
            pass
        with phase("queue_check"):
            pass
        return status

    monkeypatch.setattr(worker_app, "queue_status", queue_status)
    _fake_config(monkeypatch, hosted)
    hosted.cron()
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[-1]["outcome"] == outcome and lines[-1]["app"] == "coglossa"
    # every phase that ran has its dependency
    assert all(e["dependency"] for e in lines if e["kind"] == "phase")
    assert calls == [(90, True)]
    assert hosted.worker.spawned == [()] * spawned
    assert hosted.scorer.spawned == []


def test_the_cron_reports_an_unreachable_database(hosted, monkeypatch, capfd, caplog):
    """The real queue check against a port nobody listens on."""
    monkeypatch.setattr(ticks, "DELAY_S", (0, 0))
    real = psycopg_pool.AsyncConnectionPool.wait
    monkeypatch.setattr(
        psycopg_pool.AsyncConnectionPool, "wait", lambda self, timeout: real(self, 0.3)
    )
    config = types.SimpleNamespace(
        database=types.SimpleNamespace(
            url=lambda: "postgresql://SENTINEL_USER:SENTINEL_PASSWORD@127.0.0.1:9/SENTINEL_HOST"
        ),
        worker=types.SimpleNamespace(stalled_after_s=90),
    )
    monkeypatch.setattr(hosted, "_config", lambda: config)
    with caplog.at_level(logging.DEBUG), pytest.raises(CronFailed) as caught:
        hosted.cron()
    out, err = capfd.readouterr()
    last = json.loads(out.splitlines()[-1])
    assert (last["phase"], last["error"], last["decision"]) == (
        "pool_startup", "PoolTimeout", "unknown",
    )  # fmt: skip
    assert hosted.worker.spawned == []
    trace = "".join(traceback.format_exception(caught.value))
    _assert_clean(out + err + caplog.text + trace)


def test_the_cron_keeps_its_schedule_and_carries_its_module(hosted):
    assert hosted.cron.options["schedule"] == timedelta(minutes=5)
    assert "retries" not in hosted.cron.options
    sources = [a for name, a in hosted.app_image.steps if name == "add_local_python_source"]
    assert sources == [("settings", "ticks")]
    assert hosted.app_image.steps[-1][0] == "add_local_python_source"  # not copied: must stay last


def test_ticks_needs_only_the_standard_library():
    lines = Path(ticks.__file__).read_text(encoding="utf-8").splitlines()
    imports = [line.split()[1] for line in lines if line.startswith(("import ", "from "))]
    assert {name.split(".")[0] for name in imports} <= sys.stdlib_module_names
