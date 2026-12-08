"""Н-1 (the second independent check of 07.12): the deputy's answer to a question to the owner did not open an epoch, so
`guard_runs` saw the same runs and blocked the task again before any run — an hourly circle of deputy runs on a task that
never ran. A deputy answer that returns a task to `ready` opens an epoch, at most `DEPUTY_EPOCHS_MAX` times per task; after
that the deputy is not asked about the task again and it waits for the owner."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from team.cycle import Cycle
from team.store import Store
from test_parallel_lanes import LaneRunner, _product, _settings

pytestmark = pytest.mark.nv

LATER = datetime.now(timezone.utc) + timedelta(days=1)


def _stuck(tmp_path: Path):
    st = _settings(tmp_path, {"deputy": {"enabled": True, "after_h": 1}})
    p = _product(st)
    s = Store(p.dir)
    t = s.create_task(title="t", type_="quality", problem="p", scope="s", acceptance=["a"], goal="G1",
                      created_by="po", role="developer", state="ready")
    for i in range(5):
        s.add_result(t["id"], {"run_id": f"r{i}", "status": "partial", "head_before": f"h{i}", "head_after": f"h{i + 1}"})
    s.close()
    cyc = Cycle(st, p, LaneRunner(), "c1")
    t = cyc.store.task(t["id"])
    t["epoch"] = {"n": 1, "at": "2026-01-01T00:00:00", "by": "po", "still": 1, "results": 0}
    cyc.store.save_task(t)
    return st, cyc, t["id"]


def _open_q(cyc, tid):
    return [x for x in cyc.store.questions(["open"]) if tid in (x.get("blocks") or [])]


def test_a_deputy_answer_to_the_owner_question_lets_the_task_run(tmp_path: Path):
    st, cyc, tid = _stuck(tmp_path)
    assert cyc.guard_runs(cyc.store.task(tid))
    q = _open_q(cyc, tid)[0]
    assert q["to"] == "owner"
    cyc.store.answer(q["id"], "[decided] Retry it once more, smaller.", "deputy")
    t = cyc.store.task(tid)
    assert t["state"] == "ready"
    assert (t.get("epoch") or {}).get("by") == "deputy"
    assert not cyc.guard_runs(t), "the task must get its runs after the deputy's answer, not a new question at once"
    assert not _open_q(cyc, tid)
    cyc.store.close()


def test_the_deputy_reopens_a_task_a_bounded_number_of_times(tmp_path: Path):
    from team import deputy, store as S
    st, cyc, tid = _stuck(tmp_path)
    answered, k = 0, 0
    while answered < getattr(S, "DEPUTY_EPOCHS_MAX", 2):
        k += 1
        assert k < 10
        assert cyc.guard_runs(cyc.store.task(tid))
        q = _open_q(cyc, tid)[0]
        if q["to"] == "po":                               # the epoch before moved the task: the PO decides
            cyc.store.answer(q["id"], "Retry.", "po")
        else:
            assert [x["id"] for x in deputy.due_questions(st, cyc.store, now=LATER)] == [q["id"]]
            cyc.store.answer(q["id"], "[decided] Retry.", "deputy")
            answered += 1
        assert not cyc.guard_runs(cyc.store.task(tid))
        for i in range(5):                                # five more runs, no new commit
            cyc.store.add_result(tid, {"run_id": f"e{k}r{i}", "status": "partial", "head_before": "x", "head_after": "x"})
    assert cyc.guard_runs(cyc.store.task(tid))
    q = _open_q(cyc, tid)[0]
    assert deputy.due_questions(st, cyc.store, now=LATER) == [], "the deputy is not asked again about this task"
    assert (cyc.store.questions(["open"]) and _open_q(cyc, tid)[0].get("deputy_left")), "the question stays open for the owner"
    assert cyc.store.task(tid)["state"] in ("blocked", "waiting_owner")
    cyc.store.close()
