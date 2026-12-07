"""L-06 (new version): the outcome of a check is a field of its own; a dependency reads it; a failed review stops the whole
chain below it, and the PO is asked about a rollback when the task is blocked, not when it is closed."""
from __future__ import annotations

from pathlib import Path

import pytest

from team.cycle import Cycle, unmet_dependencies
from team.store import Store

from cycle_invariants import run_cycle
from test_parallel_lanes import FAIL, LaneRunner, _product, _settings, _state, _task

pytestmark = pytest.mark.nv


def test_a_load_task_with_a_failed_verdict_is_not_a_met_dependency(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    load = _task(p, "tester", "load: 50 clients")
    s = Store(p.dir)
    s.transition(load, "done", "tester", "load run finished", force=True, accepted_at="2026-12-07T10:00:00+00:00")
    t = s.task(load)
    t["check"] = {"verdict": "fail", "by": "tester", "sha": "abc"}
    t["results"] = [{"status": "done", "summary": "p95 is 2.4 s under 50 clients — over the limit, but the run itself finished"}]
    s.save_task(t)
    dep = _task(p, "developer", "the next step on the load", depends_on=[load])
    assert unmet_dependencies(s, s.task(dep)) == [load]
    s.close()


def test_a_failed_review_stops_the_chain_below_and_asks_the_po_about_a_rollback(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    t2 = s.create_task(title="T2", type_="defect", problem="p", scope="s", acceptance=["works"], goal="G1", created_by="po", role="developer", state="ready")["id"]
    t3 = s.create_task(title="T3", type_="defect", problem="p", scope="s", acceptance=["works"], goal="G1", created_by="po", role="developer", state="ready",
                       depends_on=[t2])["id"]
    for tid, sha in ((t2, "sha2"), (t3, "sha3")):
        s.transition(tid, "released", "dispatcher", "merged", force=True, released_sha=sha, released_at="2026-12-07T09:00:00+00:00")
        s.add_result(tid, {"status": "done", "summary": "done with the change and its tests, merged"})
    s.close()
    t4 = _task(p, "developer", "T4 on top of T3", depends_on=[t3])
    r = LaneRunner()
    r.answers["reviewer"] = dict(FAIL)
    cyc = Cycle(st, p, r, "c1")
    cyc.review_task(Store(p.dir).task(t2))
    cyc.store.close()
    s = Store(p.dir)
    assert (s.task(t2).get("check") or {}).get("verdict") == "fail"
    assert t3 in unmet_dependencies(s, s.task(t4))                       # T3 is merged, but it stands on the failed T2
    q = [x for x in s.questions(["open"]) if x.get("to") == "po" and t2 in x["question"] and "roll" in x["question"].lower()]
    s.close()
    assert len(q) == 1
