"""The alert rule for the hosted crons, run by hand over stored event lines (ticks.py). It reads
a file or stdin and prints a JSON report: no network, no database, no alert is sent. The rule and
an example are in deploy/hosted/README.md, "The cron's events and alert rule".

    python cron_rule.py --monitor coglossa=2026-12-22T22:00:00Z --now 2026-12-22T23:10:00Z FILE"""

import argparse
import json
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

EVENT = "hosted_cron"
VERSION = 1
SUCCEEDED = ("idle", "live_worker", "spawn_requested")
LEVELS = ("ok", "warning", "critical")

SILENCE = timedelta(minutes=12)  # critical this long after the last successful tick
FAILURES = 2  # failed ticks in a row: critical
CLEAN_TICKS = 2  # successful ticks in a row, with nothing due or stalled: cleared
BACKLOG_TICKS = 3  # ticks in a row with work due or stalled: a backlog
GROUP_WINDOW = timedelta(minutes=10)  # incidents that start this close are one


@dataclass(frozen=True)
class Ended:
    """The last line of one tick."""

    app: str
    tick: str
    at: datetime
    outcome: str
    dependency: str
    error: str | None
    due: bool | None
    stalled: bool | None

    @property
    def succeeded(self) -> bool:
        return self.outcome in SUCCEEDED

    @property
    def backlog(self) -> bool:
        return bool(self.due or self.stalled)


@dataclass
class Incident:
    app: str
    dependency: str
    started: datetime
    level: str = "warning"
    failed_ticks: int = 0
    errors: list[str] = field(default_factory=list)
    cleared: datetime | None = None


@dataclass
class _App:
    """One app's state as its ticks are replayed in order."""

    app: str
    last_success: datetime  # or the start of monitoring
    incidents: list[Incident] = field(default_factory=list)
    failures: int = 0
    clean: int = 0
    backlog: list[Ended] = field(default_factory=list)

    @property
    def open(self) -> Incident | None:
        last = self.incidents[-1] if self.incidents else None
        return last if last is not None and last.cleared is None else None

    def _raise(self, at: datetime, dependency: str, level: str) -> Incident:
        self.clean = 0
        incident = self.open
        if incident is None:
            incident = Incident(self.app, dependency, at)
            self.incidents.append(incident)
        if level == "critical":  # an open incident's level never drops
            incident.level = level
        return incident

    def silence(self, until: datetime) -> None:
        overdue = self.last_success + SILENCE
        if until >= overdue:
            # nothing says why: the schedule is Modal's
            self._raise(overdue, "modal", "critical")

    def tick(self, t: Ended) -> None:
        self.silence(t.at)
        if t.outcome == "cancelled":
            return  # neither a success nor a failure
        if t.succeeded:
            self.last_success = t.at
            self.failures = 0
            self.clean = 0 if t.backlog else self.clean + 1
            if (incident := self.open) and self.clean >= CLEAN_TICKS:
                incident.cleared = t.at
        else:
            self.failures += 1
            level = "critical" if self.failures >= FAILURES else "warning"
            incident = self._raise(t.at, t.dependency, level)
            incident.failed_ticks += 1
            if t.error and t.error not in incident.errors:
                incident.errors.append(t.error)
        if t.due is not None:  # a tick that never read the queue says nothing about it
            self.backlog = [*self.backlog, t] if t.backlog else []


def _time(value: object) -> datetime:
    at = datetime.fromisoformat(str(value))
    if at.tzinfo is None:
        raise ValueError("a time needs its offset, such as 2026-12-22T22:00:00Z")
    return at.astimezone(UTC)


def _text(at: datetime | None) -> str | None:
    return None if at is None else at.isoformat(timespec="seconds").replace("+00:00", "Z")


def _ended(e: Mapping[str, Any]) -> Ended:
    outcome = e["outcome"]
    if (
        e["kind"] != "tick"
        or e["v"] != VERSION
        or outcome not in (*SUCCEEDED, "failed", "cancelled")
    ):
        raise ValueError("not a line this rule knows")
    for name in ("due", "stalled"):
        if e[name] is not None and not isinstance(e[name], bool):
            raise ValueError(f"{name} must be true, false or null")
    app = str(e["app"])
    return Ended(
        app=app,
        tick=str(e["tick"]),
        at=_time(e["ts"]),
        outcome=outcome,
        # an error between two phases has no dependency: it groups with no other app
        dependency=str(e["dependency"] or app),
        error=None if e["error"] is None else str(e["error"]),
        due=e["due"],
        stalled=e["stalled"],
    )


def evaluate(
    events: Iterable[Mapping[str, Any]], *, now: datetime, monitoring: Mapping[str, datetime]
) -> dict[str, Any]:
    """The report at `now`. `monitoring` names every app the rule watches and since when: an app
    that has printed nothing can only be missed if someone says it should be there."""
    skipped = {"duplicate": 0, "unreadable": 0, "unmonitored": 0, "outside_window": 0}
    ticks: dict[tuple[str, str], Ended] = {}
    for e in events:
        if e.get("event") != EVENT or e.get("kind") == "phase":
            continue
        try:
            t = _ended(e)
        except (KeyError, TypeError, ValueError, OverflowError):
            skipped["unreadable"] += 1
            continue
        if t.app not in monitoring:
            skipped["unmonitored"] += 1
        elif not monitoring[t.app] <= t.at <= now:
            skipped["outside_window"] += 1
        elif (t.app, t.tick) in ticks:
            skipped["duplicate"] += 1
        else:
            ticks[t.app, t.tick] = t

    apps = {name: _App(name, since) for name, since in sorted(monitoring.items())}
    for t in sorted(ticks.values(), key=lambda t: t.at):
        apps[t.app].tick(t)
    for state in apps.values():
        state.silence(now)

    groups = _groups([i for state in apps.values() for i in state.incidents])
    backlogs = [
        {
            "app": s.app,
            "since": _text(s.backlog[0].at),
            "ticks": len(s.backlog),
            "due": bool(s.backlog[-1].due),
            "stalled": bool(s.backlog[-1].stalled),
        }
        for s in apps.values()
        if len(s.backlog) >= BACKLOG_TICKS
    ]
    levels = [g["level"] for g in groups if g["state"] == "open"] + ["warning"] * bool(backlogs)
    return {
        "now": _text(now),
        "level": max(levels, key=LEVELS.index, default="ok"),
        "incidents": groups,
        "backlogs": backlogs,
        "apps": {
            s.app: {
                "ticks": sum(t.app == s.app for t in ticks.values()),
                "last_success": _text(s.last_success)
                if any(t.app == s.app and t.succeeded for t in ticks.values())
                else None,
            }
            for s in apps.values()
        },
        "skipped": skipped,
    }


def _groups(incidents: list[Incident]) -> list[dict[str, Any]]:
    """Incidents on one dependency that overlap, or start within GROUP_WINDOW of each other, as
    one: two apps that lose the same database are one thing to look at."""
    by_dependency: dict[str, list[list[Incident]]] = defaultdict(list)
    for i in sorted(incidents, key=lambda i: i.started):
        groups = by_dependency[i.dependency]
        if groups and (
            any(g.cleared is None or i.started <= g.cleared for g in groups[-1])
            or i.started - groups[-1][-1].started <= GROUP_WINDOW
        ):
            groups[-1].append(i)
        else:
            groups.append([i])
    out = [_group(d, g) for d, groups in by_dependency.items() for g in groups]
    return sorted(out, key=lambda g: (g["started"], g["dependency"]))


def _group(dependency: str, incidents: list[Incident]) -> dict[str, Any]:
    ends = [i.cleared for i in incidents if i.cleared is not None]
    cleared = len(ends) == len(incidents)  # only when every app has recovered
    return {
        "dependency": dependency,
        "state": "cleared" if cleared else "open",
        # the worst any app's incident reached: it never drops while the group is open
        "level": max((i.level for i in incidents), key=LEVELS.index),
        "started": _text(incidents[0].started),
        "cleared": _text(max(ends)) if cleared else None,
        "apps": [
            {
                "app": i.app,
                "state": "open" if i.cleared is None else "cleared",
                "level": i.level,
                "started": _text(i.started),
                "cleared": _text(i.cleared),
                "failed_ticks": i.failed_ticks,
                "errors": i.errors,
            }
            for i in incidents
        ],
    }


def read_lines(lines: Iterable[str]) -> list[dict[str, Any]]:
    """The JSON objects among log lines. An event line that isn't whole JSON, cut or with a prefix
    from the log tool, stays as one the rule counts as unreadable; any other line is somebody
    else's."""
    events = []
    for line in lines:
        try:
            value = json.loads(line)
        except ValueError:
            value = {"event": EVENT} if f'"{EVENT}"' in line else None
        if isinstance(value, dict):
            events.append(value)
    return events


def _monitor(text: str) -> tuple[str, datetime]:
    app, _, since = text.partition("=")
    if not app or not since:
        raise ValueError("expected APP=TIME")
    return app, _time(since)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Apply the hosted crons' alert rule to event lines."
    )
    parser.add_argument("file", nargs="?", type=argparse.FileType(encoding="utf-8"), default="-")
    parser.add_argument(
        "--monitor",
        action="append",
        required=True,
        type=_monitor,
        metavar="APP=TIME",
        help="an app the rule watches and since when; repeat for each app",
    )
    parser.add_argument("--now", type=_time, help="evaluate at this time (default: the clock's)")
    args = parser.parse_args(argv)
    report = evaluate(
        read_lines(args.file), now=args.now or datetime.now(UTC), monitoring=dict(args.monitor)
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
