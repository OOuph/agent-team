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


def _merged(tmp_path: Path, rel: str = "src/counter.ts", auto: bool = True, mode: str | None = None):
    st = _settings(tmp_path, {"cycle": {"code_fate": {"mode": mode or ("auto" if auto else "ask")}}})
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



# ------------------------------------------------------------------ the fourth check of 08.12 (Ч-1…Ч-3, the switch)

def _po_code_questions(p, tid):
    s = Store(p.dir)
    try:
        return [x for x in s.questions(["open"]) if x.get("to") == "po" and tid in x["question"]]
    finally:
        s.close()


def test_without_the_auto_revert_the_po_is_asked_and_main_is_untouched(tmp_path: Path):
    """The race: the auto revert is off — a rejected task's failed merged code becomes a question «revert or keep» to the PO
    (the deputy answers after an hour), nothing in main changes by itself."""
    st, p, tid = _merged(tmp_path, auto=False)
    _reject_failed(p, tid)
    _settle(st, p)
    assert "src/counter.ts" in _main_files(p) and _state(p, tid)["code"]["state"] == "decision"
    qs = _po_code_questions(p, tid)
    assert len(qs) == 1 and qs[0].get("options") == ["revert", "keep"]


def test_the_race_profile_never_reverts_and_the_default_asks(tmp_path: Path):
    import yaml
    from team import config as C
    root = Path(__file__).resolve().parent.parent
    raw = C._merge(C.DEFAULTS, C.apply_profile(yaml.safe_load((root / "team.yaml").read_text(encoding="utf-8")), "race"))
    assert raw["cycle"]["code_fate"]["mode"] == "keep"
    st = _settings(tmp_path)                                    # the fifth check: the default of the switch had no test
    p = _product(st)
    cyc = Cycle(st, p, LaneRunner(), "c0")
    assert cyc.code_fate_cfg()["mode"] == "ask"
    cyc.store.close()


def test_ch1_code_nobody_checked_is_never_reverted_by_itself(tmp_path: Path):
    """Ч-1: `check: None` (the review never ran) is no failed check — the PO is asked, nothing is reverted."""
    st, p, tid = _merged(tmp_path)
    s = Store(p.dir)
    s.transition(tid, "rejected", "po", "closed by PO: superseded", force=True, check=None)
    s.close()
    _settle(st, p)
    assert "src/counter.ts" in _main_files(p) and len(_po_code_questions(p, tid)) == 1


def test_ch2_a_task_that_stands_on_the_code_keeps_it_from_the_auto_revert(tmp_path: Path):
    """Ч-2: a merged or started task that `depends_on` the rejected one stands on its code — the PO decides."""
    st, p, tid = _merged(tmp_path)
    s = Store(p.dir)
    s.create_task(title="the page that imports the counter", type_="quality", problem="p", scope="s", acceptance=["a"], goal="G1",
                  created_by="po", role="developer", state="in_progress", depends_on=[tid])
    s.close()
    _reject_failed(p, tid)
    _settle(st, p)
    assert "src/counter.ts" in _main_files(p) and len(_po_code_questions(p, tid)) == 1


def test_ch3_every_merge_of_the_task_is_reverted(tmp_path: Path):
    """Ч-3: merged, failed, reworked and merged again, failed and rejected — both merges go, not only the last."""
    st, p, tid = _merged(tmp_path)
    s = Store(p.dir)
    s.transition(tid, "ready", "po", "rework", force=True)
    s.close()
    r = LaneRunner()
    r.work["developer"] = lambda cwd, n: _commit(cwd, "src/fix.ts", "export const fix = 1;\n", "the fix")
    cyc = Cycle(st, p, r, "c2")
    cyc.run(["execute"])
    cyc.store.close()
    assert "src/fix.ts" in _main_files(p) and len(_state(p, tid)["code"]["merges"]) == 2
    _reject_failed(p, tid)
    _settle(st, p)
    files = _main_files(p)
    assert "src/counter.ts" not in files and "src/fix.ts" not in files


def test_a_revert_that_fails_asks_the_po(tmp_path: Path, monkeypatch):
    st, p, tid = _merged(tmp_path)
    _reject_failed(p, tid)

    def boom(*a, **k):
        raise gitops.GitError("git push: rejected")
    monkeypatch.setattr(gitops, "revert_merge", boom)
    _settle(st, p)
    t = _state(p, tid)
    assert t["code"]["state"] == "revert_failed" and any("failed" in q["question"] for q in _po_code_questions(p, tid))



# ------------------------------------------------------------------ the fifth check of 08.12 (П5-1)

def test_p51_the_race_keeps_the_code_and_tells_the_po_without_a_question(tmp_path: Path):
    """П5-1: in the race nothing changes main — no revert at all, not even on an answer. The code stays, an event, and a line
    for the PO «the code stayed: fix it with a task»; no question «revert or keep»."""
    st, p, tid = _merged(tmp_path, mode="keep")
    _reject_failed(p, tid)
    _settle(st, p)
    _settle(st, p)
    assert "src/counter.ts" in _main_files(p) and _state(p, tid)["code"]["state"] == "kept"
    assert _po_code_questions(p, tid) == [] and len(_events(p, "task.code_left")) == 1
    s = Store(p.dir)
    obs = [o for o in s.observations() if tid in str(o.get("title"))]
    s.close()
    assert len(obs) == 1 and "fix" in obs[0]["title"].lower()


def test_p51_an_answer_revert_meets_the_same_checks_as_the_auto_revert(tmp_path: Path):
    """П5-1: one word «revert» reverted every merge without a check — the code of a dependent task went, a rebuild's pages
    left the site. A «revert» that a dependent or a later change forbids is refused with the reason."""
    st, p, tid = _merged(tmp_path, auto=False)
    s = Store(p.dir)
    s.create_task(title="the page that imports the counter", type_="quality", problem="p", scope="s", acceptance=["a"], goal="G1",
                  created_by="po", role="developer", state="released", depends_on=[tid])
    s.close()
    _reject_failed(p, tid)
    _settle(st, p)
    q = _po_code_questions(p, tid)[0]
    s = Store(p.dir)
    s.answer(q["id"], "revert", "po")
    s.close()
    _settle(st, p)
    t = _state(p, tid)
    assert "src/counter.ts" in _main_files(p) and t["code"]["state"] == "kept" and "stand on its code" in t["code"]["why"]
    assert len(_events(p, "task.code_revert_refused")) == 1


def test_p51_an_answer_revert_without_obstacles_reverts(tmp_path: Path):
    st, p, tid = _merged(tmp_path, auto=False)
    _reject_failed(p, tid)
    _settle(st, p)
    q = _po_code_questions(p, tid)[0]
    s = Store(p.dir)
    s.answer(q["id"], "revert: nothing uses it", "po")
    s.close()
    _settle(st, p)
    assert "src/counter.ts" not in _main_files(p) and _state(p, tid)["code"]["state"] == "reverted"


def test_p5_revert_merge_pulls_first_and_undoes_itself_on_a_refused_push(tmp_path: Path):
    """The fifth check: `pull` and `reset` of revert_merge had no test. A refused push leaves no local revert behind."""
    import subprocess
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(bare), str(clone)], check=True, capture_output=True)
    g = lambda *a: gitops.git(clone, "-c", "user.email=t@t", "-c", "user.name=t", *a)
    (clone / "a.txt").write_text("a\n"); g("add", "-A"); g("commit", "-qm", "a"); g("push", "-q", "origin", "HEAD:main")
    (clone / "b.txt").write_text("b\n"); g("add", "-A"); g("commit", "-qm", "b"); g("push", "-q", "origin", "HEAD:main")
    sha_b = gitops.head(clone)
    other = tmp_path / "other"                                    # someone else moves origin ahead
    subprocess.run(["git", "clone", "-q", str(bare), str(other)], check=True, capture_output=True)
    go = lambda *a: gitops.git(other, "-c", "user.email=t@t", "-c", "user.name=t", *a)
    (other / "c.txt").write_text("c\n"); go("add", "-A"); go("commit", "-qm", "c"); go("push", "-q", "origin", "HEAD:main")
    hook = bare / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n"); hook.chmod(0o755)
    with pytest.raises(gitops.GitError):
        gitops.revert_merge(clone, sha_b, "main")
    assert (clone / "c.txt").exists(), "the revert did not start from what origin has"
    assert gitops.head(clone) == gitops.git(clone, "rev-parse", "origin/main"), "the local revert outlived the refused push"


# ------------------------------------------------------------------ the sixth check of 08.12

def test_h6_keep_asks_no_rollback_when_a_review_fails(tmp_path: Path):
    """The race (mode keep): the PO still got «Roll its commit back or fix forward» at the review's failure (L-06)."""
    st, p, tid = _merged(tmp_path, mode="keep")
    cyc = Cycle(st, p, LaneRunner(), "c5")
    cyc.record_failed_check(_state(p, tid), "the counter shows 0")
    cyc.store.close()
    s = Store(p.dir)
    qs = [q for q in s.questions(["open"]) if "Roll its commit back" in q["question"]]
    s.close()
    assert qs == [] and _state(p, tid)["check"]["verdict"] == "fail"


def test_h6_keep_refuses_a_revert_answered_on_an_old_question(tmp_path: Path):
    """The sixth check: «revert» under keep on a question asked before the switch had no test."""
    st, p, tid = _merged(tmp_path, auto=False)
    _reject_failed(p, tid)
    _settle(st, p)
    q = _po_code_questions(p, tid)[0]
    st.raw.setdefault("cycle", {}).setdefault("code_fate", {})["mode"] = "keep"
    s = Store(p.dir)
    s.answer(q["id"], "revert", "po")
    s.close()
    _settle(st, p)
    assert "src/counter.ts" in _main_files(p) and _state(p, tid)["code"]["state"] == "kept"


def test_h6_the_old_key_auto_revert_true_reads_as_auto(tmp_path: Path):
    st = _settings(tmp_path, {"cycle": {"code_fate": {"auto_revert": True}}})
    p = _product(st)
    cyc = Cycle(st, p, LaneRunner(), "c0")
    assert cyc.code_fate_cfg()["mode"] == "auto"
    cyc.store.close()
