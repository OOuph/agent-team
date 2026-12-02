"""After `--unsplit` the goal's count of failed attempts starts again (02.12, ai-battles T-1146: the split was rolled back
at 22:09; at 23:07 the dispatcher counted the partial results of 08:35 and 11:05 with the one of 22:15 — «stuck: 3 failed
attempts on this goal» — and the PO replanned and closed the task again). `cycle.guards.stuck_progress_aware`."""
from __future__ import annotations

from team import replan

UNSPLIT = {"at": "2026-12-01T22:09:17+00:00", "by": "owner", "slices": ["T-1175"]}


def _t(**kw):
    t = {"id": "T-1146", "role": "developer", "state": "ready",
         "results": [{"run_id": "20261201T0835-exec-T-1146", "status": "partial"},
                     {"run_id": "20261201T1105-exec-T-1146", "status": "partial"},
                     {"run_id": "20261201T2120-exec-T-1146", "status": "needs_context"},
                     {"run_id": "20261201T2215-exec-T-1146", "status": "partial"}],
         "history": [{"ts": "2026-12-01T09:40:00+00:00", "note": "committed nothing"},
                     {"ts": "2026-12-01T22:09:17+00:00", "note": "split rolled back"}],
         "unsplit": dict(UNSPLIT)}
    t.update(kw)
    return t


class _Store:
    def __init__(self, *tasks):
        self.t = {x["id"]: x for x in tasks}

    def task(self, tid):
        return self.t.get(tid)


def test_without_the_switch_every_failure_counts():
    t = _t()
    assert replan.failures(t) == 4
    assert replan.needs_attention(_Store(t), t, 3) == "replan"


def test_with_the_switch_only_failures_after_the_unsplit_count():
    t = _t()
    assert replan.failures(t, since_unsplit=True) == 1
    assert replan.chain_failures(_Store(t), t, since_unsplit=True) == 1
    assert replan.needs_attention(_Store(t), t, 3, since_unsplit=True) is None
    t["history"].append({"ts": "2026-12-01T23:30:00+00:00", "note": "committed nothing"})
    t["results"].append({"run_id": "20261202T0010-exec-T-1146", "status": "partial"})
    assert replan.failures(t, since_unsplit=True) == 3
    assert replan.needs_attention(_Store(t), t, 3, since_unsplit=True) == "replan"


def test_a_task_never_split_counts_as_before():
    t = _t()
    t.pop("unsplit")
    assert replan.failures(t, since_unsplit=True) == replan.failures(t) == 4
