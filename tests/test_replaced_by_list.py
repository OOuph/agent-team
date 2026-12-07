"""L-04 (new version): `replaced_by` is a list; a closed gate is a dead dependency with a question, not a silent wait.

ai-battles 02–04.12: T-1261 was split by the PO into three tasks and T-1129, which waited for it, followed one of them;
T-0450 (P0) waited from the morning of 04.12 for an `after_accepted` gate that had been closed. Now a dependency on a task
closed with several replacements is met only when all of them are; a gate closed with nothing in its place, or a rejected
replacement, is a dead dependency: a signal and a question to the PO."""
from __future__ import annotations

from pathlib import Path

import pytest

from team.cycle import Cycle, dead_dependencies, unmet_dependencies
from team.store import Store

from cycle_invariants import run_cycle
from test_parallel_lanes import LaneRunner, _events, _product, _settings, _task

pytestmark = pytest.mark.nv


def _closed_into(p, n: int, states: list[str]) -> tuple[str, list[str]]:
    s = Store(p.dir)
    x = s.create_task(title="the big one", type_="feature", problem="p", scope="s", acceptance=["a"], goal="G1", created_by="po", role="developer", state="ready")
    reps = []
    for i, st in enumerate(states[:n]):
        r = s.create_task(title=f"part {i}", type_="feature", problem="p", scope="s", acceptance=["a"], goal="G1", created_by="po", role="developer", state="ready")
        if st != "ready":
            s.transition(r["id"], st, "dispatcher", "set by the test", force=True, **({"accepted_at": "2026-12-07T10:00:00+00:00"} if st == "accepted" else {}))
        reps.append(r["id"])
    s.transition(x["id"], "rejected", "po", "closed by PO: split", force=True)
    t = s.task(x["id"])
    t["replaced_by"] = reps
    s.save_task(t)
    s.close()
    return x["id"], reps


def test_a_dependency_on_a_task_closed_into_three_waits_for_all_three(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    x, (a, b, c) = _closed_into(p, 3, ["in_progress", "ready", "accepted"])
    d = _task(p, "developer", "waits for the big one", depends_on=[x])
    s = Store(p.dir)
    assert unmet_dependencies(s, s.task(d)) == [x] and dead_dependencies(s, s.task(d)) == []
    for r in (a, b):
        s.transition(r, "accepted", "dispatcher", "done", force=True, accepted_at="2026-12-07T11:00:00+00:00")
        s.add_result(r, {"status": "done", "summary": "the part is in and reviewed, with its tests"})
    assert unmet_dependencies(s, s.task(d)) == []
    s.close()


def test_a_rejected_replacement_is_a_dead_dependency_with_a_question(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    x, (a, b) = _closed_into(p, 2, ["ready", "rejected"])
    d = _task(p, "developer", "waits for the big one", depends_on=[x])
    cyc = Cycle(st, p, LaneRunner(), "c1")
    run_cycle(cyc, ["execute"])
    cyc.store.close()
    dead = _events(p, "task.dependency_dead")
    assert [e["subject"] for e in dead] == [d]
    assert dead[0]["detail"]["states"][x] == "rejected"          # the replacement B is rejected — not «the dependency is missing»
    s = Store(p.dir)
    assert any(d in q["question"] and q["to"] == "po" for q in s.questions(["open"]))
    s.close()


def test_a_gate_closed_with_nothing_in_its_place_asks_the_po(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    gate = _task(p, "developer", "the gate")
    s = Store(p.dir)
    s.transition(gate, "rejected", "po", "closed by PO: not needed", force=True)
    s.close()
    g = _task(p, "developer", "after the gate")
    s = Store(p.dir)
    t = s.task(g)
    t["after_accepted"] = [gate]
    s.save_task(t)
    s.close()
    cyc = Cycle(st, p, LaneRunner(), "c1")
    run_cycle(cyc, ["execute"])
    cyc.store.close()
    assert [e["subject"] for e in _events(p, "task.gate_dead")] == [g]
    s = Store(p.dir)
    assert any(g in q["question"] and gate in q["question"] and q["to"] == "po" for q in s.questions(["open"]))
    s.close()
