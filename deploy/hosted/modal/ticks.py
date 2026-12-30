"""What one run of the hosted cron ("a tick") did, as JSON lines on stdout. The fields, the
outcomes and the alert rule that reads them (cron_rule.py) are in deploy/hosted/README.md, "The
cron's events and alert rule"; Corelata's hosted cron prints the same lines, so one rule reads
both. Standard library only.

No line and no error raised here carries a message, an address, a query or a job: an error is
named by a class from ERRORS, or "other"."""

import asyncio
import contextlib
import json
import logging
import random
import re
import time
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Iterator
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from typing import Any, Protocol

EVENT = "hosted_cron"
VERSION = 1

CONFIG_GUARD = "config_guard"
POOL_STARTUP = "pool_startup"
QUEUE_CHECK = "queue_check"
SPAWN = "spawn"

# The errors a line may name, the most telling first: the first of these found anywhere in an
# error's chain is its name. Names, not classes: this module imports no driver.
ERRORS = (
    "ConfigError",
    # PostgreSQL refused the connection or the query
    "InvalidPassword",
    "InvalidAuthorizationSpecification",
    "InvalidCatalogName",
    "InsufficientPrivilege",
    "UndefinedTable",
    "UndefinedFunction",
    "UndefinedColumn",
    "TooManyConnections",
    "CannotConnectNow",
    "AdminShutdown",
    "CrashShutdown",
    "QueryCanceled",
    "LockNotAvailable",
    "ProgrammingError",
    # psycopg and its pool. What comes before these two is never tried again (is_transient)
    "ConnectionTimeout",
    "PoolTimeout",
    "PoolClosed",
    "OperationalError",
    "InterfaceError",
    "InternalError",
    "DatabaseError",
    "ConnectorException",
    # Modal
    "NotFoundError",
    "AuthError",
    "ResourceExhaustedError",
    "ServiceError",
    # Python
    "ImportError",
    "KeyError",
    "TimeoutError",
    "ConnectionError",
    "OSError",
    "AttributeError",
    "TypeError",
    "ValueError",
    "RuntimeError",
)
OTHER = "other"

# A refused connection has no SQLSTATE, only text, which PostgreSQL and the connection pooler
# write in English. These say that trying again can't help. The text is matched, never printed.
_REFUSED = (
    (re.compile(r"password authentication failed|no password supplied"), "InvalidPassword"),
    (
        re.compile(
            r"no pg_hba\.conf entry|pg_hba\.conf rejects connection|authentication failed for user"
        ),
        "InvalidAuthorizationSpecification",
    ),
    (
        re.compile(r'role ".*" (does not exist|is not permitted)'),
        "InvalidAuthorizationSpecification",
    ),
    (
        re.compile(r"tenant( or |/)user\b.* not found", re.IGNORECASE),
        "InvalidAuthorizationSpecification",
    ),
    (re.compile(r'database ".*" does not exist'), "InvalidCatalogName"),
    (re.compile(r"permission denied for database"), "InsufficientPrivilege"),
    # libpq's own check of the address, before it connects; psycopg's own is a ProgrammingError
    (re.compile(r"connection is bad: invalid \w+ value"), "ProgrammingError"),
)

BUDGET_S = 75.0  # both reads of the queue and the wait between them
DELAY_S = (1.0, 4.0)  # the wait before the second read: random, so two apps don't return as one

# psycopg's pool logs each failed connection with the driver's text, which holds the host;
# asyncio logs errors nobody awaited, with their traceback
_NOISY_LOGGERS = ("psycopg", "asyncio")


class CronFailed(Exception):
    """The tick failed. Its text is "<phase>: <class>" and nothing else, and it is raised with
    no other error attached: Modal shows it, and the whole chain, in the logs."""


class QueueStatus(Protocol):
    """coglossa.worker.app.QueueStatus, as far as a tick reads it."""

    @property
    def due(self) -> bool: ...
    @property
    def stalled(self) -> bool: ...
    @property
    def needs_worker(self) -> bool: ...


PhaseFactory = Callable[[str], AbstractContextManager[None]]


class Check(Protocol):
    """Reads the queue once, entering `phase(name)` around each step. It closes what it opened
    before it ends, also when cancelled."""

    def __call__(self, *, phase: PhaseFactory) -> Awaitable[QueueStatus]: ...


def error_name(error: BaseException) -> str:
    """The class from ERRORS that says most about an error, looking through SQLAlchemy's `orig`,
    the errors it was raised from, every base class and the text of a refused connection;
    "other" when none is listed."""
    found: set[str] = set()
    for e in _chain(error, lambda e: (_orig(e), e.__cause__, e.__context__)):
        classes = _classes(e)
        found |= classes
        if "OperationalError" in classes and _orig(e) is None:
            text = str(e)
            found.update(name for pattern, name in _REFUSED if pattern.search(text))
    return next((name for name in ERRORS if name in found), OTHER)


def is_transient(error: BaseException, phase: str | None) -> bool:
    """Whether reading the queue once more may help: the pool gave up starting, or a connection
    timed out, itself or as the stated cause of `error`, and nothing says why it never could."""
    if error_name(error) not in ("PoolTimeout", "ConnectionTimeout"):
        return False
    # an error that only came up while another was handled is not that error
    found = set().union(*map(_classes, _chain(error, lambda e: (_orig(e), e.__cause__))))
    if "ConnectionTimeout" in found:
        return phase in (POOL_STARTUP, QUEUE_CHECK)
    return "PoolTimeout" in found and phase == POOL_STARTUP


def _chain(
    error: BaseException, behind: Callable[[BaseException], Iterable[object]]
) -> Iterator[BaseException]:
    """The error and those behind it, each once: a chain may hold a cycle."""
    seen: set[int] = set()
    waiting: list[object] = [error]
    while waiting:
        e = waiting.pop()
        if isinstance(e, BaseException) and id(e) not in seen:
            seen.add(id(e))
            yield e
            waiting += behind(e)


def _orig(error: BaseException) -> object:
    return getattr(error, "orig", None)


def _classes(error: BaseException) -> set[str]:
    return {c.__name__ for c in type(error).__mro__}


def is_cancellation(error: BaseException) -> bool:
    """Whether the tick was stopped from outside. Modal stops a call with its own
    InputCancellation, which is recognised by name: this module doesn't import modal."""
    return isinstance(error, asyncio.CancelledError | KeyboardInterrupt) or (
        type(error).__name__ == "InputCancellation"
    )


def _print(line: str) -> None:
    print(line, flush=True)  # flushed: a container may be stopped right after


class Tick:
    """The lines of one tick: one for each phase attempted, then one last line."""

    def __init__(
        self,
        app: str,
        dependencies: dict[str, str],
        *,
        emit: Callable[[str], None] = _print,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.app = app
        self.id = uuid.uuid4().hex
        self.decision = "unknown"
        self.failed_phase: str | None = None  # the phase the last error came from
        self._dependencies = dependencies
        self._emit, self._now, self._clock = emit, now, clock
        self._started = clock()
        self._attempts: Counter[str] = Counter()
        self._due: bool | None = None
        self._stalled: bool | None = None

    @contextlib.contextmanager
    def phase(self, name: str) -> Iterator[None]:
        """Prints the line of one attempt at a phase when it ends, and lets its error out."""
        self._attempts[name] += 1
        self.failed_phase = name  # until it ends well
        started = self._clock()
        outcome, error = "ok", None
        try:
            yield
        except BaseException as e:
            if is_cancellation(e):
                outcome = "cancelled"
            else:
                outcome, error = "failed", error_name(e)
            raise
        else:
            self.failed_phase = None
        finally:
            self._line("phase", name, self._attempts[name], started, outcome, error)

    def decide(self, status: QueueStatus) -> bool:
        """Records what the queue holds and whether it needs a worker."""
        self._due, self._stalled = status.due, status.stalled
        if status.needs_worker:
            self.decision = "spawn"
        else:
            self.decision = "live_worker" if status.due else "none"
        return status.needs_worker

    def finish(self, outcome: str, error: str | None = None) -> None:
        """Prints the last line. Its phase is the one that failed, if one did."""
        attempt = max(self._attempts.values(), default=0)
        self._line("tick", self.failed_phase, attempt, self._started, outcome, error)

    def _line(
        self,
        kind: str,
        phase: str | None,
        attempt: int,
        started: float,
        outcome: str,
        error: str | None,
    ) -> None:
        fields = {
            "event": EVENT,
            "v": VERSION,
            "kind": kind,
            "tick": self.id,
            "ts": self._now().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
            "app": self.app,
            "dependency": self._dependencies.get(phase) if phase else None,
            "phase": phase,
            "attempt": attempt,
            "elapsed_ms": round((self._clock() - started) * 1000),
            "outcome": outcome,
            "error": error,
            "decision": self.decision,
            "due": self._due,
            "stalled": self._stalled,
        }
        self._emit(json.dumps(fields))


@contextlib.contextmanager
def _quiet(*names: str) -> Iterator[None]:
    loggers = [logging.getLogger(name) for name in names]
    levels = [logger.level for logger in loggers]
    for logger in loggers:
        logger.setLevel(logging.CRITICAL + 1)
    try:
        yield
    finally:
        for logger, level in zip(loggers, levels, strict=True):
            logger.setLevel(level)


_DONE = {"spawn": "spawn_requested", "live_worker": "live_worker", "none": "idle"}


def run_tick(
    tick: Tick,
    *,
    load: Callable[[], Check],
    spawn: Callable[[], object],
    jitter: Callable[[float, float], float] = random.uniform,
    run: Callable[[Coroutine[Any, Any, QueueStatus]], QueueStatus] = asyncio.run,
) -> None:
    """One tick: load the config, read the queue (read_queue), and spawn a worker at most once if
    the queue needs one. A failure ends as CronFailed, a cancellation as itself, and either way
    the error that leaves carries nothing of the original's text."""
    stopped: BaseException | None = None
    try:
        with _quiet(*_NOISY_LOGGERS):
            with tick.phase(CONFIG_GUARD):
                check = load()
            if tick.decide(run(read_queue(check, tick, jitter=jitter))):
                with tick.phase(SPAWN):
                    spawn()
    except BaseException as e:
        if is_cancellation(e):
            tick.finish("cancelled")
            stopped = type(e)()
        else:
            name = error_name(e)
            tick.finish("failed", name)
            stopped = CronFailed(f"{tick.failed_phase or 'between phases'}: {name}")
    else:
        tick.finish(_DONE[tick.decision])
    if stopped is not None:
        raise stopped  # outside the except block, so the original isn't its context


async def read_queue(
    check: Check, tick: Tick, *, jitter: Callable[[float, float], float] = random.uniform
) -> QueueStatus:
    """Reads the queue, and once more after a short wait when the database didn't answer. Only
    this read is ever repeated: it changes nothing, and each one opens and closes its own pool.
    Both reads and the wait share BUDGET_S; past it, the read is cancelled and closes its pool,
    and the tick fails with TimeoutError."""
    async with asyncio.timeout(BUDGET_S) as budget:
        try:
            return await check(phase=tick.phase)
        except Exception as e:
            if not is_transient(e, tick.failed_phase):
                raise
            delay = jitter(*DELAY_S)
            if asyncio.get_running_loop().time() + delay >= budget.when():
                raise
        await asyncio.sleep(delay)
        return await check(phase=tick.phase)
