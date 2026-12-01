"""01.12, ai-battles T-1146 → T-1175 / T-1176 (owner: «важнее, чтобы работал фреймворк»): the PO answered the stuck
task's question by cutting it into two slices that «continue the branch». Each slice (1) started from main with nothing
ahead, and the PO wrote «git merge task/T-1146» into its scope by hand; (2) was sent to a replan with probes after ONE
partial of its own, because the parent's two failures were added to it. Both behind switches, off = as before."""
from __future__ import annotations

from pathlib import Path

from team import gitops, replan
from team.gitops import git
from team.store import Store


# ------------------------------------------------------------------ (2) the slices count their own failures

def _mk(s: Store, title: str) -> dict:
    return s.create_task(title=title, type_="milestone", problem="tower result screen", scope="s", acceptance=["one screen"],
                         goal="G1", created_by="po", state="ready", role="developer")


def _stuck_parent_with_slice(tmp_path: Path):
    s = Store(tmp_path / "p")
    parent = _mk(s, "Tower result screen §39.5-R")
    s.add_result(parent["id"], {"status": "partial", "summary": "npm test and 8 specs did not fit"})
    s.add_result(parent["id"], {"status": "partial", "summary": "npm test and 8 specs did not fit"})
    s.transition(parent["id"], "blocked", "dispatcher", "partial repeated with the same summary: stuck", force=True)
    s.transition(parent["id"], "ready", "po", "answered Q-0407", force=True)
    s.transition(parent["id"], "rejected", "po", "closed by PO: Q-0407: split into slices A and B", force=True)
    sl = _mk(s, "Tower result screen, slice A")
    sl["continues"] = [parent["id"]]
    s.save_task(sl)
    s.add_result(sl["id"], {"status": "partial", "summary": "host load 116, one spec used the window"})
    return s, s.task(parent["id"]), s.task(sl["id"])


def test_slice_after_the_po_split_counts_its_own_failures(tmp_path: Path):
    s, parent, sl = _stuck_parent_with_slice(tmp_path)
    assert replan.split_answered(parent)
    # as before: 1 + 2 = 3 → a replan after the slice's first partial
    assert replan.chain_failures(s, sl, own_first=True) == 3
    assert replan.needs_attention(s, sl, 3, own_first=True) == "replan"
    # with the switch: only its own
    assert replan.chain_failures(s, sl, own_first=True, split_ends=True) == 1
    assert replan.needs_attention(s, sl, 3, own_first=True, split_ends=True) is None
    for i in range(2):
        s.add_result(sl["id"], {"status": "partial", "summary": f"still {i}"})
    assert replan.needs_attention(s, s.task(sl["id"]), 3, own_first=True, split_ends=True) == "replan"   # three of its own


def test_a_recreated_task_without_a_stuck_answer_still_carries_the_chain(tmp_path: Path):
    """The Luz shape (owner 11.11): the PO re-creates the goal under a new id without the stuck question — still counted."""
    s = Store(tmp_path / "p")
    a = _mk(s, "OMIE 404")
    for _ in range(2):
        s.add_result(a["id"], {"status": "partial", "summary": "404"})
    s.transition(a["id"], "rejected", "po", "closed by PO: replaced", force=True)
    b = _mk(s, f"OMIE still 404 (replaces {a['id']})")
    s.add_result(b["id"], {"status": "partial", "summary": "404 again"})
    assert not replan.split_answered(s.task(a["id"]))
    assert replan.chain_failures(s, s.task(b["id"]), split_ends=True) == 3


# ------------------------------------------------------------------ (1) the slice starts from the parent's branch

def _repo(tmp_path: Path) -> Path:
    r = gitops.init_local(tmp_path / "r")
    (r / "a.txt").write_text("a\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "init")
    return r


def _parent_work(r: Path, wt: Path) -> None:
    gitops.start_task_worktree(r, wt, "T-1")
    (wt / "tower.ts").write_text("result screen\n")
    git(wt, "add", "-A")
    git(wt, "commit", "-qm", "T-1: result screen")
    gitops.remove_task_worktree(r, wt, "T-1")            # rejected: the worktree goes, the branch stays


def test_slice_inherits_the_unmerged_branch_of_the_task_it_continues(tmp_path: Path):
    r = _repo(tmp_path)
    _parent_work(r, tmp_path / "wt1")
    (r / "c.txt").write_text("base moved\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "base moved")
    got: list[str] = []
    wt2 = tmp_path / "wt2"
    gitops.start_task_worktree(r, wt2, "T-2", inherit=["task/T-1"], inherited=got)
    assert got == ["task/T-1"]
    assert (wt2 / "tower.ts").exists() and (wt2 / "c.txt").exists()
    assert gitops.current_branch(wt2) == "task/T-2"


def test_without_inherit_the_slice_starts_at_base_as_before(tmp_path: Path):
    r = _repo(tmp_path)
    _parent_work(r, tmp_path / "wt1")
    gitops.start_task_worktree(r, tmp_path / "wt2", "T-2")
    assert not (tmp_path / "wt2" / "tower.ts").exists()


def test_a_conflicting_parent_branch_is_left_out_and_the_tree_is_clean(tmp_path: Path):
    r = _repo(tmp_path)
    gitops.start_task_worktree(r, tmp_path / "wt1", "T-1")
    (tmp_path / "wt1" / "a.txt").write_text("parent\n")
    git(tmp_path / "wt1", "commit", "-qam", "T-1: a")
    gitops.remove_task_worktree(r, tmp_path / "wt1", "T-1")
    (r / "a.txt").write_text("base\n")
    git(r, "commit", "-qam", "base a")
    got: list[str] = []
    wt2 = tmp_path / "wt2"
    gitops.start_task_worktree(r, wt2, "T-2", inherit=["task/T-1", "task/T-9"], inherited=got)
    assert got == [] and (wt2 / "a.txt").read_text() == "base\n" and git(wt2, "status", "--porcelain") == ""
