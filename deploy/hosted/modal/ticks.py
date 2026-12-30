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
import time
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from typing import Any, Protocol

EVENT = "hosted_cron"
VERSION = 1

CONFIG_GUARD = "config_guard"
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
    # psycopg and its pool
    "ConnectionTimeout",
    "PoolTimeout",
    "PoolClosed",
    "OperationalError",
    "InterfaceError",
    "ProgrammingError",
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
    """Reads the queue once, entering `phase(name)` around each step."""

    def __call__(self, *, phase: PhaseFactory) -> Awaitable[QueueStatus]: ...


def error_name(error: BaseException) -> str:
    """The class from ERRORS that says most about an error, looking through SQLAlchemy's `orig`,
    the errors it was raised from and every base class; "other" when none is listed."""
    found: set[str] = set()
    seen: set[int] = set()
    waiting: list[Any] = [error]
    while waiting:
        e = waiting.pop()
        if not isinstance(e, BaseException) or id(e) in seen:
            continue
        seen.add(id(e))
        found.update(c.__name__ for c in type(e).__mro__)
        waiting += [getattr(e, "orig", None), e.__cause__, e.__context__]
    return next((name for name in ERRORS if name in found), OTHER)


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


def run_tick(tick: Tick, *, load: Callable[[], Check], spawn: Callable[[], object]) -> None:
    """One tick: load the config, read the queue once, and spawn a worker at most once if the
    queue needs one. A failure ends as CronFailed, a cancellation as itself, and either way the
    error that leaves carries nothing of the original's text."""
    stopped: BaseException | None = None
    try:
        with _quiet(*_NOISY_LOGGERS):
            with tick.phase(CONFIG_GUARD):
                check = load()
            if tick.decide(asyncio.run(_read(check, tick))):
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


async def _read(check: Check, tick: Tick) -> QueueStatus:
    return await check(phase=tick.phase)
