"""L-09 (new version): the PO changes the text of a task without a new id — the task keeps its branch, a new epoch opens."""
from __future__ import annotations

from pathlib import Path

import pytest

from team import gitops
from team.cycle import Cycle
from team.store import Store

from test_parallel_lanes import LaneRunner, _commit, _product, _settings, _state, _task

pytestmark = pytest.mark.nv


def test_the_same_id_a_new_text_the_branch_intact(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    tid = _task(p, "developer", "the forecast block")
    r = LaneRunner()
    r.work["developer"] = lambda cwd, n: (_commit(cwd, "src/forecast.ts", "half\n", "half of it"),
                                          {"status": "partial", "summary": "half done", "changes": ["src/forecast.ts"], "how_to_verify": [],
                                           "self_check": []})[1]
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["execute"])
    cyc.store.close()
    head = gitops.git(p.repo_dir, "rev-parse", f"task/{tid}")
    before = _state(p, tid)
    cyc = Cycle(st, p, LaneRunner(), "c2")
    notes = cyc.apply_task_edits([{"task_id": tid, "scope": "src/forecast.ts only; the odds come from data/odds.json, not from the API",
                                   "reason": "the API is closed"}])
    cyc.store.close()
    t = _state(p, tid)
    assert notes and t["id"] == tid and "data/odds.json" in t["scope"] and t["acceptance"] == before["acceptance"]
    assert (t.get("epoch") or {}).get("by") == "po" and gitops.git(p.repo_dir, "rev-parse", f"task/{tid}") == head
    s = Store(p.dir)
    assert not [x for x in s.tasks() if x["id"] != tid]                         # no new task, no new id
    s.close()
