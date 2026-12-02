"""`team task <product> sched` (02.12, ai-battles T-1129): when a task may start, changed by a command. The task carried
`not_before 07.12` from an answer of 30.11 (Q-0395); the owner wanted it to start once T-1261 and T-1269 are accepted —
there was no way but editing its file. `--not-before none|<ISO>` and `--after-accepted T-a,T-b|none`."""
from __future__ import annotations

from pathlib import Path

from team.cycle import unmet_dependencies
from team.store import Store

from test_parallel_lanes import _events, _state, _task
from test_task_prio import _cli, _root


def _set(p, tid: str, **fields) -> None:
    s = Store(p.dir)
    t = s.task(tid)
    t.update(fields)
    s.save_task(t)
    s.close()


def test_the_pause_is_lifted_and_set_with_a_trace(tmp_path: Path):
    st, p = _root(tmp_path)
    tid = _task(p, "developer", "CrazyGames build")
    _set(p, tid, not_before="2026-12-07T00:00:00Z")
    cp = _cli(tmp_path, "task", "fleets", "sched", "--id", tid, "--not-before", "none", "--by", "operator", "--note", "owner: after green")
    assert cp.returncode == 0, cp.stdout + cp.stderr
    t = _state(p, tid)
    assert t.get("not_before") is None and t["state"] == "ready"
    assert t["history"][-1]["actor"] == "operator" and "not_before 2026-12-07T00:00:00Z → none: owner: after green" in t["history"][-1]["note"]
    ev = _events(p, "task.schedule")
    assert len(ev) == 1 and ev[0]["subject"] == tid
    again = _cli(tmp_path, "task", "fleets", "sched", "--id", tid, "--not-before", "none")
    assert again.returncode == 0 and "nothing to change" in again.stdout and len(_events(p, "task.schedule")) == 1
    cp = _cli(tmp_path, "task", "fleets", "sched", "--id", tid, "--not-before", "2026-12-09T10:00:00Z")
    assert cp.returncode == 0 and _state(p, tid)["not_before"].startswith("2026-12-09T10:00:00")


def test_after_accepted_waits_for_acceptance_not_for_the_merge(tmp_path: Path):
    st, p = _root(tmp_path)
    a, b = _task(p, "developer", "screen map"), _task(p, "developer", "smoke specs")
    tid = _task(p, "developer", "CrazyGames build")
    cp = _cli(tmp_path, "task", "fleets", "sched", "--id", tid, "--after-accepted", f"{a},{b}")
    assert cp.returncode == 0 and _state(p, tid)["after_accepted"] == [a, b], cp.stdout + cp.stderr
    s = Store(p.dir)
    merged_ok = lambda d: d.get("state") == "released"          # `cycle.dependencies.at_merge`: merged counts for depends_on
    s.transition(a, "released", "dispatcher", "merged", force=True)
    s.transition(b, "accepted", "reviewer", "ok", force=True)
    assert unmet_dependencies(s, s.task(tid), merged_ok) == [f"{a} (accepted)"]
    s.transition(a, "accepted", "reviewer", "ok", force=True)
    assert unmet_dependencies(s, s.task(tid), merged_ok) == []
    s.close()
    cp = _cli(tmp_path, "task", "fleets", "sched", "--id", tid, "--after-accepted", "none")
    assert cp.returncode == 0 and "after_accepted" not in _state(p, tid)


def test_wrong_arguments_change_nothing(tmp_path: Path):
    st, p = _root(tmp_path)
    tid = _task(p, "developer")
    assert _cli(tmp_path, "task", "fleets", "sched", "--id", tid).returncode == 2
    assert _cli(tmp_path, "task", "fleets", "sched", "--id", tid, "--not-before", "next week").returncode == 2
    assert _cli(tmp_path, "task", "fleets", "sched", "--id", tid, "--after-accepted", "T-9999").returncode == 2
    assert _cli(tmp_path, "task", "fleets", "sched", "--id", tid, "--after-accepted", tid).returncode == 2
    assert _cli(tmp_path, "task", "fleets", "sched", "--id", "T-9999", "--not-before", "none").returncode == 2
    assert not _events(p, "task.schedule")
