"""L-13 (new version, audit А1; owner's Р9-б): the fate of a task's code is a field, `code: {state, sha}`. A task closed as
rejected whose code is merged and whose check did not pass does not leave that code in main silently: when no later commit
touched the same files, the dispatcher reverts the merge itself; otherwise the PO is asked «revert or keep» (a question that
blocks nothing). Real repositories, the cycle's own merge."""
from __future__ import annotations

from pathlib import Path

import pytest

from team import gitops
from team.cycle import Cycle
from team.store import Store

from test_parallel_lanes import LaneRunner, _commit, _events, _main_files, _product, _settings, _state

pytestmark = pytest.mark.nv


def _merged(tmp_path: Path, rel: str = "src/counter.ts"):
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    tid = s.create_task(title="the counter", type_="quality", problem="p", scope="s", acceptance=["works"], goal="G1",
                        created_by="po", role="developer", state="ready")["id"]
    s.close()
    r = LaneRunner()
    r.work["developer"] = lambda cwd, n: _commit(cwd, rel, "export const counter = 1;\n", "the counter")
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["execute"])
    cyc.store.close()
    t = _state(p, tid)
    assert t["state"] in ("released", "accepted") and rel in _main_files(p)
    return st, p, tid


def _reject_failed(p, tid: str) -> None:
    s = Store(p.dir)
    s.transition(tid, "rejected", "po", "closed by PO: the counter does not work", force=True,
                 check={"verdict": "fail", "by": "reviewer", "sha": "x", "why": "the counter shows 0"})
    s.close()


def _settle(st, p) -> list[str]:
    cyc = Cycle(st, p, LaneRunner(), f"c9-{len(_events(p, 'cycle.start'))}")
    try:
        cyc.run(["triage"])
    finally:
        cyc.store.close()
    return []


def test_the_merge_records_the_fate_of_the_code(tmp_path: Path):
    st, p, tid = _merged(tmp_path)
    t = _state(p, tid)
    assert (t.get("code") or {}).get("state") == "merged" and (t.get("code") or {}).get("sha") == t.get("released_sha")


def test_a_rejected_task_with_failed_merged_code_is_reverted_when_nobody_touched_its_files(tmp_path: Path):
    st, p, tid = _merged(tmp_path)
    _reject_failed(p, tid)
    _settle(st, p)
    assert "src/counter.ts" not in _main_files(p), "the failed code of a rejected task stayed in main"
    t = _state(p, tid)
    assert t["code"]["state"] == "reverted" and t["code"]["sha"] == gitops.head(p.repo_dir)
    assert len(_events(p, "task.code_reverted")) == 1
    _settle(st, p)
    assert len(_events(p, "task.code_reverted")) == 1                       # once


def test_when_a_later_commit_touched_the_same_files_the_po_decides(tmp_path: Path):
    st, p, tid = _merged(tmp_path)
    repo = p.repo_dir
    gitops.git(repo, "checkout", "-q", "main")
    (repo / "src" / "counter.ts").write_text("export const counter = 2;\n", encoding="utf-8")
    gitops.git(repo, "commit", "-qam", "another task changed the counter")
    _reject_failed(p, tid)
    _settle(st, p)
    assert "src/counter.ts" in _main_files(p)
    t = _state(p, tid)
    assert t["code"]["state"] == "decision"
    s = Store(p.dir)
    q = [x for x in s.questions(["open"]) if x.get("to") == "po" and tid in x["question"]]
    s.close()
    assert len(q) == 1 and not q[0].get("blocks"), "a question that blocks nothing: the task is closed"
    s = Store(p.dir)
    s.answer(q[0]["id"], "keep: the other task builds on it", "po")
    s.close()
    _settle(st, p)
    assert _state(p, tid)["code"]["state"] == "kept" and "src/counter.ts" in _main_files(p)


def test_a_rejected_task_whose_check_passed_keeps_its_code(tmp_path: Path):
    st, p, tid = _merged(tmp_path)
    s = Store(p.dir)
    s.transition(tid, "rejected", "po", "closed by PO: replaced by T-0009", force=True,
                 check={"verdict": "pass", "by": "reviewer", "sha": "x"})
    s.close()
    _settle(st, p)
    assert "src/counter.ts" in _main_files(p) and _state(p, tid)["code"]["state"] == "merged"
