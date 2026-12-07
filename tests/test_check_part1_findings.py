"""Findings of the independent check of part 1 (07.12, plan session): Б-1 (L-03 progress with a left-over file) and С-2
(L-08: `attempts` inside the epoch). The reviewer's probes, kept as regression tests."""
from pathlib import Path

import pytest

from team.runner import RunResult
from team.store import Store
from team.cycle import Cycle

from cycle_invariants import run_cycle
from test_cycle_scenarios import _make, _task, _state, PHASES
from test_parallel_lanes import LaneRunner

pytestmark = pytest.mark.nv


def test_attempts_after_a_po_decision(tmp_path: Path):
    st, p = _make(tmp_path, "site")
    tid = _task(p, "game-designer", "no answer")
    for i in range(3):
        r = LaneRunner()
        r.work["game-designer"] = lambda cwd, n: RunResult(False, None, None, 0.2, 3, "no structured answer", duration_s=30.0)
        cyc = Cycle(st, p, r, f"c{i}")
        run_cycle(cyc, ["execute"])
        cyc.store.close()
    t = _state(p, tid)
    s = Store(p.dir)
    q = [x for x in s.questions(["open"]) if tid in (x.get("blocks") or []) or x.get("task") == tid]
    if q:
        s.answer(q[0]["id"], "retry: fixed", "po")
    else:
        s.transition(tid, "ready", "po", "retry", force=True)
    s.close()
    t = _state(p, tid)
    r = LaneRunner()
    r.work["game-designer"] = lambda cwd, n: RunResult(False, None, None, 0.2, 3, "no structured answer", duration_s=30.0)
    cyc = Cycle(st, p, r, "c9")
    run_cycle(cyc, ["execute"])
    cyc.store.close()
    t = _state(p, tid)
    assert t["state"] != "blocked", "one failure in a new epoch blocked the task again: `attempts` is not counted by epoch"


def test_a_partial_with_its_own_commit_and_one_uncommitted_file(tmp_path: Path):
    """L-03 «progress»: the role commits real work every run but leaves one file uncommitted (the dispatcher adds a wip commit)."""
    from test_cycle_scenarios import _runs_over_cycles, _events
    from test_parallel_lanes import _commit
    st, p = _make(tmp_path, "site")
    tid = _task(p, "developer", "commits every run, one file left over")

    def dev(cwd: Path, n: int):
        k = len(list(cwd.glob('src/*')))
        _commit(cwd, f"src/part-{n}-{k}.ts", "part\n")
        (cwd / f"notes-{n}-{k}.txt").write_text("left over\n", encoding="utf-8")
        return {"status": "partial", "summary": "one more part is committed", "changes": ["src/"], "how_to_verify": [],
                "self_check": [{"criterion": "works", "met": False, "evidence": ""}]}
    runs = _runs_over_cycles(st, p, dev, 4)
    t = _state(p, tid)
    assert _events(p, "task.replan_asked") == [], "runs that committed work were counted as runs without progress"
