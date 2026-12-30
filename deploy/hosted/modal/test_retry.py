"""The one retry of the hosted cron's queue read (ticks.read_queue), on a fake clock."""

import asyncio
import functools
import json

import psycopg
import psycopg_pool
import pytest
from procrastinate.exceptions import ConnectorException
from psycopg import errors
from sqlalchemy.exc import OperationalError as SqlAlchemyError

from test_ticks import DEPENDENCIES, Status, VirtualLoop
from ticks import CronFailed, Tick, error_name, is_transient, run_tick

DUE, IDLE = Status(due=True), Status()


def pool_timeout(cause=None):
    e = psycopg_pool.PoolTimeout("pool initialization incomplete after 30.0 sec")
    e.__cause__ = cause
    return e


def wrapped(e):
    return SqlAlchemyError("SELECT 1", {}, e)


def raised_from(outer, cause):
    outer.__cause__ = cause
    return outer


class Queue:
    """A queue that answers each read in turn with a status, an error or a hang, 30 s into the
    phase it is given for. Every read opens a pool of its own, which it closes."""

    def __init__(self, *answers, phase="pool_startup", takes=30):
        self.answers = list(answers)
        self.phase, self.takes = phase, takes
        self.opened = self.closed = self.spawns = 0
        self.delays, self.lines, self.started = [], [], []
        self.spawn_error = None
        self.left = None

    async def check(self, *, phase):
        loop = asyncio.get_running_loop()
        self.started.append(loop.time())
        answer = self.answers.pop(0)
        self.opened += 1
        try:
            for name in ("pool_startup", "queue_check"):
                with phase(name):
                    if name == self.phase and not isinstance(answer, Status):
                        if answer == "hang":
                            await asyncio.Event().wait()
                        await asyncio.sleep(self.takes)
                        raise answer
            return answer
        finally:
            await asyncio.sleep(0.5)  # closing takes a moment, also once cancelled
            self.closed += 1

    def spawn(self):
        assert self.opened == self.closed, "a pool is still open"
        self.spawns += 1
        if self.spawn_error:
            raise self.spawn_error

    def jitter(self, low, high, delay=None):
        self.delays.append((low, high))
        return high if delay is None else delay

    def run(self, coroutine):
        async def main():
            before = asyncio.all_tasks()
            try:
                return await coroutine
            finally:
                self.left = asyncio.all_tasks() - before
                self.ended = asyncio.get_running_loop().time()

        return asyncio.run(main(), loop_factory=VirtualLoop)

    def tick(self, delay=None):
        run_tick(
            Tick("coglossa", DEPENDENCIES, emit=lambda line: self.lines.append(json.loads(line))),
            load=lambda: self.check,
            spawn=self.spawn,
            jitter=functools.partial(self.jitter, delay=delay),
            run=self.run,
        )

    def fails(self, message, delay=None):
        with pytest.raises(CronFailed) as caught:
            self.tick(delay)
        assert str(caught.value) == message

    @property
    def last(self):
        """The last line; and nothing outlives a tick."""
        assert self.opened == self.closed and not self.left
        assert self.lines[-1]["kind"] == "tick"
        return self.lines[-1]

    @property
    def tries(self):
        return [
            (e["phase"], e["attempt"], e["outcome"], e["error"])
            for e in self.lines
            if e["kind"] == "phase" and e["phase"] != "config_guard"
        ]


def test_a_timeout_then_due_work_spawns_one_worker():
    q = Queue(pool_timeout(), DUE)
    q.tick(delay=2.5)
    assert (q.opened, q.spawns, q.delays) == (2, 1, [(1.0, 4.0)])
    assert q.started[1] - q.started[0] == pytest.approx(30 + 0.5 + 2.5)
    assert q.tries == [
        ("pool_startup", 1, "failed", "PoolTimeout"),
        ("pool_startup", 2, "ok", None),
        ("queue_check", 1, "ok", None),
        ("spawn", 1, "ok", None),
    ]
    assert [e["kind"] for e in q.lines].count("tick") == 1
    assert (q.last["outcome"], q.last["attempt"], q.last["error"]) == ("spawn_requested", 2, None)


def test_a_timeout_then_an_idle_queue_spawns_nothing():
    q = Queue(pool_timeout(), IDLE)
    q.tick()
    assert (q.opened, q.spawns, q.last["outcome"]) == (2, 0, "idle")


def test_a_queue_that_answers_is_read_once():
    q = Queue(DUE, "unread")
    q.tick()
    assert (q.opened, q.spawns, q.delays) == (1, 1, [])


def test_two_failed_ticks_and_a_recovery():
    q = Queue(*[pool_timeout() for _ in range(4)], DUE)
    for _ in range(2):
        q.fails("pool_startup: PoolTimeout")
        assert (q.last["outcome"], q.last["decision"], q.spawns) == ("failed", "unknown", 0)
    q.tick()
    assert (q.opened, q.spawns, len(q.delays)) == (5, 1, 2)
    assert [e["outcome"] for e in q.lines if e["kind"] == "tick"] == [
        "failed", "failed", "spawn_requested",
    ]  # fmt: skip


@pytest.mark.parametrize("phase", ["pool_startup", "queue_check"])
@pytest.mark.parametrize(
    "timeout",
    [
        errors.ConnectionTimeout("connection timeout expired"),
        wrapped(errors.ConnectionTimeout()),
        raised_from(ConnectorException(), errors.ConnectionTimeout()),
        raised_from(ConnectorException(), wrapped(errors.ConnectionTimeout())),
    ],
    ids=["bare", "sqlalchemy", "procrastinate", "both"],
)
def test_a_connection_timeout_is_tried_again_in_either_phase(phase, timeout):
    q = Queue(timeout, DUE, phase=phase, takes=10)
    q.tick()
    assert (q.opened, q.spawns) == (2, 1)
    assert (phase, 1, "failed", "ConnectionTimeout") in q.tries


def test_a_startup_timeout_wrapped_by_sqlalchemy_is_tried_again():
    q = Queue(wrapped(pool_timeout()), IDLE)
    q.tick()
    assert q.opened == 2


REFUSED = {
    'connection failed: FATAL:  password authentication failed for user "u"': "InvalidPassword",
    'FATAL:  no pg_hba.conf entry for host "192.0.2.1", user "u"': (
        "InvalidAuthorizationSpecification"
    ),
    'FATAL:  role "u" does not exist': "InvalidAuthorizationSpecification",
    'FATAL:  role "u" is not permitted to log in': "InvalidAuthorizationSpecification",
    "FATAL:  Tenant or user not found": "InvalidAuthorizationSpecification",
    "FATAL:  (ENOTFOUND) tenant/user u.ref not found": "InvalidAuthorizationSpecification",
    'FATAL:  database "d" does not exist': "InvalidCatalogName",
    "connection failed: fe_sendauth: no password supplied": "InvalidPassword",
    'FATAL:  permission denied for database "d"\nDETAIL:  User does not have CONNECT privilege.': (
        "InsufficientPrivilege"
    ),
    'FATAL:  pg_hba.conf rejects connection for host "192.0.2.1", user "u"': (
        "InvalidAuthorizationSpecification"
    ),
    'FATAL:  certificate authentication failed for user "u"': "InvalidAuthorizationSpecification",
    'connection is bad: invalid sslmode value: "s"': "ProgrammingError",
}


@pytest.mark.parametrize(("text", "name"), REFUSED.items())
def test_a_refused_connection_behind_a_pool_timeout_is_named_and_not_tried_again(text, name):
    q = Queue(pool_timeout(psycopg.OperationalError(text)), DUE)
    q.fails(f"pool_startup: {name}")
    assert (q.opened, q.spawns, q.delays, q.last["error"]) == (1, 0, [], name)


@pytest.mark.parametrize(
    "text",
    [
        "FATAL:  (EAUTHQUERY) authentication query failed: connection to database not available",
        "connection to server at 192.0.2.1, port 5432 failed: Connection refused",
        "FATAL:  the database system is starting up",
        "server closed the connection unexpectedly",
    ],
)
def test_a_database_that_is_away_behind_a_pool_timeout_is_tried_again(text):
    q = Queue(pool_timeout(psycopg.OperationalError(text)), IDLE)
    q.tick()
    assert q.opened == 2


@pytest.mark.parametrize("phase", ["pool_startup", "queue_check"])
@pytest.mark.parametrize(
    "error",
    [
        psycopg.OperationalError("server closed the connection unexpectedly"),
        errors.InvalidPassword(),
        errors.InvalidCatalogName(),
        errors.InsufficientPrivilege(),
        errors.UndefinedTable(),
        errors.QueryCanceled(),
        errors.TooManyConnections(),
        wrapped(errors.InvalidPassword()),
        raised_from(ConnectorException(), errors.UndefinedFunction()),
        raised_from(errors.UndefinedTable(), errors.ConnectionTimeout()),
        pool_timeout(psycopg.ProgrammingError("invalid connection option")),
        type("ConfigError", (Exception,), {})(),
        KeyError("NAME"),
        TimeoutError(),
        ConnectionRefusedError(),
    ],
    ids=lambda e: type(e).__name__,
)
def test_nothing_else_is_tried_again(phase, error):
    q = Queue(error, DUE, phase=phase, takes=1)
    q.fails(f"{phase}: {error_name(error)}")
    assert (q.opened, q.spawns, q.delays) == (1, 0, [])
    assert q.last["outcome"] == "failed"


def test_a_wait_for_a_connection_that_ran_out_is_not_tried_again():
    q = Queue(psycopg_pool.PoolTimeout("couldn't get a connection"), DUE, phase="queue_check")
    q.fails("queue_check: PoolTimeout")
    assert (q.opened, q.spawns) == (1, 0)


def test_a_timeout_met_on_the_way_to_another_error_is_not_that_error():
    e = ValueError()
    e.__context__ = errors.ConnectionTimeout()
    assert not is_transient(e, "pool_startup")
    # nor is one that ends outside both phases: the pool failed to close
    assert not is_transient(errors.ConnectionTimeout(), None)


@pytest.mark.parametrize("phase", ["pool_startup", "queue_check"])
def test_a_read_that_hangs_ends_at_the_deadline(phase):
    q = Queue("hang", DUE, phase=phase)
    q.fails(f"{phase}: TimeoutError")
    assert q.ended - q.started[0] == pytest.approx(75 + 0.5)  # and then closes its pool
    assert (q.opened, q.spawns) == (1, 0)
    assert q.tries[-1] == (phase, 1, "cancelled", None)
    assert (q.last["outcome"], q.last["decision"]) == ("failed", "unknown")


def test_the_second_read_has_only_what_is_left_of_the_budget():
    q = Queue(pool_timeout(), "hang")
    q.fails("pool_startup: TimeoutError", delay=4)
    assert q.ended - q.started[0] == pytest.approx(75 + 0.5)
    assert (q.opened, q.last["attempt"]) == (2, 2)


def test_no_second_read_starts_without_budget():
    q = Queue(pool_timeout(), DUE, takes=71)
    q.fails("pool_startup: PoolTimeout", delay=3.5)  # 71 + 0.5 + 3.5: nothing would be left
    assert (q.opened, q.spawns) == (1, 0)
    assert q.ended - q.started[0] == pytest.approx(71.5)  # it doesn't wait either


def test_a_deadline_during_the_wait_ends_the_tick(monkeypatch):
    real = asyncio.sleep

    async def oversleeps(delay):
        await real(delay * 10 if delay == 4 else delay)

    q = Queue(pool_timeout(), DUE, takes=40)
    monkeypatch.setattr("ticks.asyncio.sleep", oversleeps)
    q.fails("pool_startup: TimeoutError", delay=4)
    assert (q.opened, q.spawns) == (1, 0)
    assert q.ended - q.started[0] == pytest.approx(75)


@pytest.mark.parametrize("when", [5, 32])  # in the first read, and in the wait after it
def test_a_cancelled_tick_is_not_tried_again(when):
    q = Queue(pool_timeout(), DUE)
    run = q.run

    def cancelled(coroutine):
        async def main():
            task = asyncio.ensure_future(coroutine)
            asyncio.get_running_loop().call_later(when, task.cancel)
            return await task

        return run(main())

    q.run = cancelled
    with pytest.raises(asyncio.CancelledError):
        q.tick()
    assert (q.opened, q.spawns, q.last["outcome"]) == (1, 0, "cancelled")


def test_a_failed_spawn_is_never_tried_again():
    q = Queue(pool_timeout(), DUE)
    q.spawn_error = errors.ConnectionTimeout()  # even one that a read would survive
    q.fails("spawn: ConnectionTimeout")
    assert (q.opened, q.spawns) == (2, 1)
    assert (q.last["phase"], q.last["decision"]) == ("spawn", "spawn")


def test_the_real_wait_is_between_one_and_four_seconds():
    waits = set()
    for _ in range(20):
        q = Queue(pool_timeout(), IDLE)
        run_tick(
            Tick("coglossa", DEPENDENCIES, emit=lambda line: None),
            load=lambda q=q: q.check, spawn=q.spawn, run=q.run,
        )  # fmt: skip
        waits.add(q.started[1] - q.started[0] - 30.5)
    assert len(waits) > 1 and all(1 <= round(w, 6) <= 4 for w in waits)
