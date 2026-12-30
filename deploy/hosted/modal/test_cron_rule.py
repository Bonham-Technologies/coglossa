"""The alert rule over the hosted crons' event lines (cron_rule.py), with a fake UTC clock."""

import json
import re
import shlex
from datetime import UTC, datetime, timedelta

import pytest

from cron_rule import evaluate, main, read_lines
from settings import HERE

README = HERE.parent / "README.md"
START = datetime(2026, 12, 22, 22, 0, tzinfo=UTC)


def at(minutes, seconds=0):
    return START + timedelta(minutes=minutes, seconds=seconds)


def tick(when, outcome="idle", *, app="coglossa", id=None, dependency=None, error=None, **fields):
    if outcome == "failed":
        dependency = dependency or "shared-postgres"
        error = error or "PoolTimeout"
        queue = {"due": None, "stalled": None}
    elif outcome == "cancelled":
        queue = {"due": None, "stalled": None}
    else:
        queue = {"due": False, "stalled": False}
    return {
        "event": "hosted_cron", "v": 1, "kind": "tick", "tick": id or f"{app}-{when.isoformat()}",
        "ts": when.isoformat(), "app": app, "dependency": dependency, "phase": None, "attempt": 1,
        "elapsed_ms": 1, "outcome": outcome, "error": error, "decision": "none",
        **queue, **fields,
    }  # fmt: skip


def report(events, now, apps=("coglossa",), since=START):
    return evaluate(events, now=now, monitoring=dict.fromkeys(apps, since))


def only(report):
    assert len(report["incidents"]) == 1, report["incidents"]
    return report["incidents"][0]


def test_healthy_idle_ticks_raise_nothing():
    r = report([tick(at(m)) for m in range(0, 60, 5)], at(58))
    assert (r["level"], r["incidents"], r["backlogs"]) == ("ok", [], [])
    assert r["apps"]["coglossa"] == {"ticks": 12, "last_success": "2026-12-22T22:55:00Z"}


def test_the_first_failed_tick_is_a_warning_and_the_second_in_a_row_critical():
    events = [tick(at(0)), tick(at(5), "failed")]
    assert report(events, at(6))["level"] == "warning"
    events.append(tick(at(10), "failed"))
    r = report(events, at(11))
    assert r["level"] == "critical"
    assert only(r)["started"] == "2026-12-22T22:05:00Z"
    assert only(r)["apps"][0]["failed_ticks"] == 2


def test_a_success_between_two_failures_keeps_it_a_warning():
    events = [tick(at(0)), tick(at(5), "failed"), tick(at(10)), tick(at(15), "failed")]
    r = report(events, at(16))
    assert (r["level"], only(r)["apps"][0]["failed_ticks"]) == ("warning", 2)


def test_a_cancelled_tick_is_neither_a_success_nor_a_failure():
    events = [tick(at(0)), tick(at(5), "failed"), tick(at(7), "cancelled"), tick(at(10), "failed")]
    assert report(events, at(11))["level"] == "critical"
    events = [tick(at(0)), tick(at(5), "failed"), tick(at(10)), tick(at(12), "cancelled")]
    assert only(report(events, at(13)))["state"] == "open"
    assert report([tick(at(0)), tick(at(5), "cancelled")], at(6))["level"] == "ok"
    assert report([tick(at(5), "cancelled")], at(12))["level"] == "critical"  # no success yet


def test_one_lost_tick_is_no_alert_and_twelve_silent_minutes_are():
    events = [tick(at(0)), tick(at(5))]  # 22:10 is lost
    assert report(events, at(16, 59))["level"] == "ok"
    r = report(events, at(17))
    assert r["level"] == "critical"
    assert (only(r)["dependency"], only(r)["started"]) == ("modal", "2026-12-22T22:17:00Z")
    assert report([*events, tick(at(15))], at(16))["incidents"] == []


def test_silence_since_monitoring_began_counts():
    assert report([], at(11, 59))["level"] == "ok"
    r = report([], at(12))
    assert r["level"] == "critical"
    assert r["apps"]["coglossa"] == {"ticks": 0, "last_success": None}


def test_past_silence_is_an_incident_that_clears():
    events = [tick(at(0)), tick(at(20)), tick(at(25))]
    group = only(report(events, at(26)))
    assert (group["state"], group["started"], group["cleared"]) == (
        "cleared", "2026-12-22T22:12:00Z", "2026-12-22T22:25:00Z",
    )  # fmt: skip


def test_an_incident_clears_after_two_clean_ticks():
    events = [tick(at(0)), tick(at(5), "failed"), tick(at(10))]
    assert report(events, at(11))["level"] == "warning"
    r = report([*events, tick(at(15))], at(16))
    assert (r["level"], only(r)["cleared"]) == ("ok", "2026-12-22T22:15:00Z")


@pytest.mark.parametrize("signal", ["due", "stalled"])
def test_work_waiting_blocks_the_clear(signal):
    busy = tick(at(15), "live_worker", **{signal: True})
    events = [tick(at(0)), tick(at(5), "failed"), tick(at(10)), busy, tick(at(20))]
    assert only(report(events, at(21)))["state"] == "open"
    assert only(report([*events, tick(at(25))], at(26)))["state"] == "cleared"


def test_an_open_incident_never_drops_to_a_lower_level():
    events = [tick(at(0)), tick(at(5), "failed"), tick(at(10), "failed"), tick(at(15))]
    assert report(events, at(16))["level"] == "critical"
    assert report([*events, tick(at(20), "failed")], at(21))["level"] == "critical"


def test_the_level_is_the_worst_of_every_open_incident():
    events = [
        tick(at(0), "failed"), tick(at(5), "failed"),
        tick(at(8), "failed", app="corelata", dependency="corelata-config"),
    ]  # fmt: skip
    r = report(events, at(9), ("coglossa", "corelata"))
    assert [g["level"] for g in r["incidents"]] == ["critical", "warning"]
    assert r["level"] == "critical"


def test_a_retry_that_worked_is_a_success():
    first = {**tick(at(5), "failed", id="t"), "kind": "phase", "phase": "pool_startup"}
    r = report([tick(at(0)), first, tick(at(5, 40), id="t", attempt=2)], at(6))
    assert (r["level"], r["incidents"], r["apps"]["coglossa"]["ticks"]) == ("ok", [], 2)


def test_a_line_delivered_twice_counts_once():
    failed = tick(at(5), "failed")
    r = report([tick(at(0)), failed, dict(failed)], at(6))
    assert (r["level"], r["skipped"]["duplicate"]) == ("warning", 1)
    # the same id from another app is another tick
    both = [tick(at(1), app=a, id="same") for a in ("coglossa", "corelata")]
    assert report(both, at(2), ("coglossa", "corelata"))["skipped"]["duplicate"] == 0


def test_lines_out_of_order_are_put_in_order():
    events = [tick(at(15)), tick(at(5), "failed"), tick(at(10)), tick(at(0))]
    assert only(report(events, at(16)))["state"] == "cleared"


def test_a_backlog_is_found_apart_from_failures():
    events = [tick(at(m), "live_worker", due=True) for m in (0, 5)]
    assert report(events, at(6))["backlogs"] == []
    events.append(tick(at(10), "spawn_requested", stalled=True))
    r = report(events, at(11))
    assert (r["level"], r["incidents"]) == ("warning", [])
    assert r["backlogs"] == [
        {
            "app": "coglossa", "since": "2026-12-22T22:00:00Z", "ticks": 3,
            "due": False, "stalled": True,
        }
    ]  # fmt: skip
    # a tick that never read the queue neither counts nor ends it; an empty queue ends it
    assert report([*events, tick(at(15), "failed")], at(16))["backlogs"][0]["ticks"] == 3
    assert report([*events, tick(at(15))], at(16))["backlogs"] == []


APPS = ("coglossa", "corelata")


def december(*more):
    """The two windows of 2026-12-22: 22:37:58 and 22:38:50, then about five minutes on."""
    healthy = [tick(at(m), app=app) for app in APPS for m in range(2, 37, 5)]
    failed = [
        tick(at(37, 58), "failed"), tick(at(38, 50), "failed", app="corelata"),
        tick(at(42, 58), "failed"), tick(at(43, 50), "failed", app="corelata"),
    ]  # fmt: skip
    return [*healthy, *failed, *more]


def test_the_december_outage_is_one_incident():
    r = report(december(), at(44), APPS)
    group = only(r)
    assert (r["level"], group["dependency"], group["state"]) == (
        "critical", "shared-postgres", "open",
    )  # fmt: skip
    assert [(a["app"], a["started"], a["failed_ticks"]) for a in group["apps"]] == [
        ("coglossa", "2026-12-22T22:37:58Z", 2),
        ("corelata", "2026-12-22T22:38:50Z", 2),
    ]


def test_a_group_clears_only_when_every_app_has():
    recovery = [tick(at(48)), tick(at(53)), tick(at(48, 50), "failed", app="corelata")]
    group = only(report(december(*recovery), at(54), APPS))
    assert (group["state"], group["level"]) == ("open", "critical")
    assert [a["state"] for a in group["apps"]] == ["cleared", "open"]
    recovery += [tick(at(m), app="corelata") for m in (54, 59)] + [tick(at(58))]
    r = report(december(*recovery), at(60), APPS)
    assert (r["level"], only(r)["cleared"]) == ("ok", "2026-12-22T22:59:00Z")


def test_apps_that_fail_apart_or_on_their_own_are_not_grouped():
    apart = [
        tick(at(0), "failed"), tick(at(5)), tick(at(10)), tick(at(15)), tick(at(20)),
        tick(at(0), app="corelata"), tick(at(5), app="corelata"), tick(at(10), app="corelata"),
        tick(at(15), "failed", app="corelata"),
    ]  # fmt: skip
    assert len(report(apart, at(21), APPS)["incidents"]) == 2
    own = [tick(at(0), "failed", dependency=f"{app}-config", app=app) for app in APPS]
    assert len(report(own, at(1), APPS)["incidents"]) == 2


def test_incidents_that_start_within_ten_minutes_are_one():
    events = [
        tick(at(0), "failed"), tick(at(1)), tick(at(2)),
        tick(at(9), app="corelata"), tick(at(10), "failed", app="corelata"),
    ]  # fmt: skip
    assert len(only(report(events, at(11), APPS))["apps"]) == 2
    events[-1] = tick(at(10, 1), "failed", app="corelata")
    assert len(report(events, at(11), APPS)["incidents"]) == 2


def test_incidents_that_overlap_are_one_however_far_apart_they_start():
    failing = [tick(at(m), "failed") for m in (0, 5, 10, 15)]
    corelata = [tick(at(m), app="corelata") for m in (1, 6, 11)]
    late = tick(at(16), "failed", app="corelata")
    assert len(only(report([*failing, *corelata, late], at(17), APPS))["apps"]) == 2
    # the first has cleared since, but was still open when the second began
    recovered = [*failing, tick(at(20)), tick(at(25))]
    events = [*recovered, *corelata, late]
    assert [a["state"] for a in only(report(events, at(26), APPS))["apps"]] == ["cleared", "open"]
    corelata += [tick(at(m), app="corelata") for m in (16, 21)]
    after = tick(at(26), "failed", app="corelata")
    assert len(report([*recovered, *corelata, after], at(27), APPS)["incidents"]) == 2


def test_two_silent_apps_are_one_incident_on_modal():
    group = only(report([], at(13), APPS))
    assert group["dependency"] == "modal" and len(group["apps"]) == 2


def test_an_error_between_phases_groups_with_no_other_app():
    events = [{**tick(at(0), "failed", app=app), "dependency": None} for app in APPS]
    r = report(events, at(1), APPS)
    assert [g["dependency"] for g in r["incidents"]] == ["coglossa", "corelata"]


@pytest.mark.parametrize(
    "broken",
    [
        {"ts": "yesterday"}, {"ts": "2026-12-22T22:00:00"}, {"ts": None}, {"v": 2},
        {"ts": "0001-01-01T00:00:00+05:00"},  # before the first date there is, in UTC
        {"kind": "other"}, {"outcome": "fine"}, {"outcome": ["failed"]}, {"due": "yes"},
    ],
)  # fmt: skip
def test_a_line_it_cannot_read_is_counted(broken):
    r = report([tick(at(0)), {**tick(at(1)), **broken}], at(2))
    assert r["skipped"]["unreadable"] == 1 and r["apps"]["coglossa"]["ticks"] == 1


def test_a_line_with_a_field_missing_is_counted():
    short = tick(at(0))
    del short["due"]
    assert report([short], at(2))["skipped"]["unreadable"] == 1


def test_apps_and_times_it_does_not_watch_are_counted():
    events = [tick(at(0)), tick(at(1), app="other"), tick(at(-1)), tick(at(30))]
    skipped = report(events, at(2))["skipped"]
    assert skipped == {"duplicate": 0, "unreadable": 0, "unmonitored": 1, "outside_window": 2}


def test_other_log_lines_are_ignored():
    lines = ["Traceback (most recent call last):\n", "[1]\n", "\n", '{"event": "other"}\n']
    lines.append(json.dumps(tick(at(0))) + "\n")
    events = read_lines(lines)
    assert len(events) == 2
    r = report(events, at(1))
    assert r["apps"]["coglossa"]["ticks"] == 1 and sum(r["skipped"].values()) == 0


def test_an_event_line_that_is_cut_or_prefixed_is_counted():
    line = json.dumps(tick(at(0)))
    r = report(read_lines([f"2026-12-22 22:00:00 {line}\n", line[:-9] + "\n"]), at(1))
    assert r["skipped"]["unreadable"] == 2


def test_the_readme_example_is_what_the_rule_prints(capsys, monkeypatch):
    section = README.read_text(encoding="utf-8").split("## The cron's events and alert rule")[1]
    command, expected = re.search(
        r"```\n(python deploy/hosted/modal/cron_rule\.py .*?)\n```.*?```json\n(.*?)\n```",
        section,
        re.DOTALL,
    ).groups()
    monkeypatch.chdir(HERE.parents[2])
    assert main(shlex.split(command.replace("\\\n", " "))[2:]) == 0
    assert json.loads(capsys.readouterr().out) == json.loads(expected)


@pytest.mark.parametrize("wrong", ["coglossa", "=2026-12-22T22:00:00Z", "coglossa=22:00"])
def test_a_monitor_without_a_full_time_is_refused(wrong, capsys):
    with pytest.raises(SystemExit):
        main(["--monitor", wrong])
    assert "--monitor" in capsys.readouterr().err
