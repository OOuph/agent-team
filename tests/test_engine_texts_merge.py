"""The eighth check of 08.12: the dispatcher writes, deletes or resolves nothing in the base itself. The probes of the
check against the write path of c847a5a (ensure_writer_texts, ENGINE_TEXT_SUFFIXES) — every one keeps main as it should be
now that the path is gone: a stale writer branch does not overwrite or bring back texts, a conflict goes to the author."""
from __future__ import annotations

from pathlib import Path

import pytest

from team import gitops
from team.cycle import Cycle

from test_parallel_lanes import _commit, _main_files, _state, _with_remote
from test_writer_engine import MARK1, V2, _branch, _dev, _show, _writer_task

from test_writer import _engine_after  # noqa: E402 — 09.12: the engine's pass after a cycle's execute

pytestmark = pytest.mark.nv

M2 = "<!-- race-review stem=m2 kind=preview day=2026-12-10 -->\nm2 text\n"
PREV = "<!-- race-review stem=m1 kind=preview day=2026-12-09 -->\npreview\n"
RETRO = "<!-- race-review stem=m1 kind=retro day=2026-12-09 -->\nretro\n"


def _base_has(repo: Path, f: str, txt: str, msg: str) -> None:
    gitops.git(repo, "checkout", "-q", "main")
    _commit(repo, f, txt, msg)


def _merge(st, p, r, wid: str, repo=None) -> bool:
    cyc = Cycle(st, p, r, "cw")
    try:
        return cyc.merge_task(cyc.store.task(wid), repo, "writer", "run-w")
    finally:
        cyc.store.close()


def test_p81_a_stale_writer_branch_keeps_a_newer_text(tmp_path: Path):
    st, p, tid, r = _dev(tmp_path)
    _base_has(p.repo_dir, "reviews/m1.md", MARK1, "writer X: m1 v1")
    wid = _writer_task(p)
    _branch(p.repo_dir, f"task/{wid}", {"reviews/m2.md": M2})
    _base_has(p.repo_dir, "reviews/m1.md", V2, "writer Y: m1 v2")
    assert _merge(st, p, r, wid)
    assert _show(p, "reviews/m2.md") == M2.strip() and _show(p, "reviews/m1.md") == V2.strip()


def test_p82_a_stale_writer_branch_does_not_bring_back_a_deleted_text(tmp_path: Path):
    st, p, tid, r = _dev(tmp_path)
    _base_has(p.repo_dir, "reviews/m1.md", MARK1, "writer X: m1")
    wid = _writer_task(p)
    _branch(p.repo_dir, f"task/{wid}", {"reviews/m2.md": M2})
    gitops.git(p.repo_dir, "rm", "-q", "reviews/m1.md"); gitops.git(p.repo_dir, "commit", "-q", "-m", "withdrawn on purpose")
    assert _merge(st, p, r, wid)
    assert _show(p, "reviews/m1.md") is None


def test_p83_a_conflict_on_a_json_goes_to_the_author(tmp_path: Path):
    st, p, tid, r = _dev(tmp_path)
    _base_has(p.repo_dir, "data/standings.json", '{"a": 1}\n', "data")
    wid = _writer_task(p)
    _branch(p.repo_dir, f"task/{wid}", {"reviews/m2.md": M2, "data/standings.json": '{"a": 2, "writer": true}\n'})
    _base_has(p.repo_dir, "data/standings.json", '{"a": 3, "developer": true}\n', "developer fixes data")
    assert not _merge(st, p, r, wid)
    assert "developer" in (_show(p, "data/standings.json") or "")


def test_p84_a_retro_is_not_put_back_to_its_preview(tmp_path: Path):
    st, p, tid, r = _dev(tmp_path)
    _base_has(p.repo_dir, "reviews/m1.md", PREV, "preview merged earlier")
    wid = _writer_task(p)
    _branch(p.repo_dir, f"task/{wid}", {"reviews/m2.md": M2})
    _base_has(p.repo_dir, "reviews/m1.md", RETRO, "retro replaces the preview")
    assert _merge(st, p, r, wid)
    assert _show(p, "reviews/m1.md") == RETRO.strip()


def test_p85_a_writer_merge_after_a_developer_leaves_nothing_unpushed(tmp_path: Path):
    st, p, tid, r = _dev(tmp_path)
    repo = p.repo_dir
    bare = _with_remote(p, tmp_path)
    wid = _writer_task(p)
    _branch(repo, f"task/{wid}", {"reviews/m1.md": MARK1})
    gitops.git(repo, "checkout", "-q", "main")
    gitops.git(repo, "merge", "-q", "--no-ff", "--no-edit", f"task/{wid}")
    gitops.git(repo, "push", "-q", "origin", "main")
    hook = bare / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8"); hook.chmod(0o755)
    _merge(st, p, r, wid)
    assert gitops.git(repo, "rev-list", "--count", "origin/main..main") == "0"


def test_p86_a_stale_worktree_of_a_writer_keeps_a_newer_text(tmp_path: Path):
    st, p, tid, r = _dev(tmp_path)
    repo = p.repo_dir
    _base_has(repo, "reviews/m1.md", MARK1, "writer X: m1 v1")
    wid = _writer_task(p)
    wt = p.worktree_dir(wid)
    gitops.start_task_worktree(repo, wt, wid, "main")
    (wt / "reviews" / "m2.md").write_text(M2, encoding="utf-8")
    _base_has(repo, "reviews/m1.md", V2, "writer Y: m1 v2")
    assert _merge(st, p, r, wid, wt)
    assert _show(p, "reviews/m2.md") == M2.strip() and _show(p, "reviews/m1.md") == V2.strip()


def test_p87_an_add_add_conflict_goes_to_the_author_and_the_newer_text_stays(tmp_path: Path):
    st, p, tid, r = _dev(tmp_path)
    wid = _writer_task(p)
    _branch(p.repo_dir, f"task/{wid}", {"reviews/m1.md": MARK1})
    _base_has(p.repo_dir, "reviews/m1.md", V2, "newer writer merged first")
    assert not _merge(st, p, r, wid)
    assert _show(p, "reviews/m1.md") == V2.strip()


def test_o6_the_preview_task_does_not_put_the_preview_back_over_the_retro(tmp_path: Path):
    """The developer took the unmerged preview task's branch (and waits for it); the retro task on the same stem merges;
    the preview task merges last — a conflict, back to its author; the retro stays."""
    st, p, tid, r = _dev(tmp_path)
    repo = p.repo_dir
    wp = _writer_task(p)
    _branch(repo, f"task/{wp}", {"reviews/m1.md": PREV})

    def dev(cwd: Path, n: int):
        gitops.git(cwd, "merge", "-q", "--no-edit", f"task/{wp}")
        _commit(cwd, "public/index.html", "<p>rebuild</p>\n", "rebuild")
    r.work["developer"] = dev
    cyc = Cycle(st, p, r, "c1"); cyc.run(["execute"]); cyc.store.close(); _engine_after(cyc)
    wr = _writer_task(p)
    _branch(repo, f"task/{wr}", {"reviews/m1.md": RETRO})
    assert _merge(st, p, r, wr)
    assert _show(p, "reviews/m1.md") == RETRO.strip()
    _merge(st, p, r, wp)
    assert _show(p, "reviews/m1.md") == RETRO.strip()


def test_h61_the_other_order_the_writer_merged_first_then_the_developer(tmp_path: Path):
    """Н6-1, the second order: the writer is merged while the developer works on a branch that merged it; the developer
    waits for nothing and its merge keeps the writer's text."""
    from team.cycle import Cycle
    st, p, tid, r = _dev(tmp_path)
    repo = p.repo_dir
    wid = _writer_task(p)
    _branch(repo, f"task/{wid}", {"reviews/m1.md": MARK1})

    def dev(cwd: Path, n: int):
        gitops.git(cwd, "merge", "-q", "--no-edit", f"task/{wid}")
        assert _merge(st, p, r, wid)                         # the writer is merged meanwhile
        _commit(cwd, "public/index.html", "<p>rebuild</p>\n", "rebuild")
    r.work["developer"] = dev
    cyc = Cycle(st, p, r, "c1"); cyc.run(["execute"]); cyc.store.close(); _engine_after(cyc)
    assert "public/index.html" in _main_files(p) and _show(p, "reviews/m1.md") == MARK1.strip()


def test_h8_a_conflicting_engine_branch_is_dropped_and_the_engine_runs_again_on_the_base(tmp_path: Path):
    """The plan session's decision of 08.12: for the engine's route «back to its author» on a merge conflict means the old
    branch is dropped and the engine runs again on a fresh branch from the current base — the base gets nothing from the
    dispatcher but merges. Day N wrote the preview and stayed unmerged; day N+1's review of the same match is in main; day N
    conflicts, runs again from main, has nothing due, and closes without a question to the PO; main keeps the review."""
    import stat as st_
    from team.store import Store
    stub = Path(__file__).resolve().parent.parent / "products" / "toybox" / "stub_engine.sh"
    texts = "writer:\n  texts: ['reviews/*.md']\n"
    from test_writer import _engine_after, _setup
    st, p, tid, r = _setup(tmp_path / "w", extra=texts + f"  engine_cmd: \"bash {stub} {{day}}\"\n  engine_text_mark: race-review\n  editor: false\n")
    s = Store(p.dir)
    t = s.task(tid); t["day"] = "2026-12-09"; s.save_task(t)
    s.close()
    run = lambda name: (lambda c: (c.run(["execute"]), c.store.close(), _engine_after(c)))(Cycle(st, p, r, name))
    run("c1")                                                           # the preview, exit 10: unmerged
    assert "reviews/m1.md" not in _main_files(p)
    _base_has(p.repo_dir, "reviews/m1.md", RETRO.replace("day=2026-12-09", "day=2026-12-10"), "day N+1's review merged first")
    head_before = gitops.head(p.repo_dir)
    for i in range(2, 6):
        run(f"c{i}")
    s = Store(p.dir)
    t = s.task(tid)
    qs = [q for q in s.questions(["open"]) if tid in (q.get("blocks") or []) or tid in str(q.get("question"))]
    s.close()
    assert t["state"] in ("review", "released", "accepted", "done"), t["state"]     # 09.12: the engine's pass leaves the review to the cycle
    assert qs == [] and "kind=retro" in (_show(p, "reviews/m1.md") or "")
    for c in gitops.git(p.repo_dir, "rev-list", "--first-parent", f"{head_before}..main").split():   # merges only
        assert len(gitops.git(p.repo_dir, "rev-list", "--parents", "-n", "1", c).split()) == 3


# ------------------------------------------------------------------ the ninth check of 08.12

OWN9 = "<!-- race-review stem=m9 kind=retro -->\nthe developer's own engine text\n"


def _run_cycle(st, p, r, name, phases=("execute",)):
    cyc = Cycle(st, p, r, name)
    cyc.run(list(phases))
    cyc.store.close()
    if "execute" in phases:
        _engine_after(cyc)


def _waiting_dev_with_own_text(tmp_path: Path):
    from test_writer_engine import _dev
    st, p, tid, r = _dev(tmp_path)
    wid = _writer_task(p)
    _branch(p.repo_dir, f"task/{wid}", {"reviews/m1.md": MARK1})

    def dev(cwd: Path, n: int):
        gitops.git(cwd, "merge", "-q", "--no-edit", f"task/{wid}")
        _commit(cwd, "reviews/m9.md", OWN9, "own engine text")
        _commit(cwd, "public/index.html", "<p>rebuild</p>\n", "rebuild")
    r.work["developer"] = dev
    _run_cycle(st, p, r, "c1")
    return st, p, tid, r, wid


def test_v1_the_sweep_keeps_a_waiting_tasks_checkout(tmp_path: Path):
    """В1: a task waiting for the writer stands in `review`, neither live nor parked — the sweep removed its checkout."""
    st, p, tid, r, wid = _waiting_dev_with_own_text(tmp_path)
    cyc = Cycle(st, p, r, "sweep")
    cyc.sweep_worktrees()
    cyc.store.close()
    assert p.worktree_dir(tid).exists()


def test_v1_the_guards_work_on_the_branch_when_the_checkout_is_gone(tmp_path: Path):
    """В1: merged with no checkout, the guards did nothing — the developer's own engine text reached main. They work on the
    task's branch: a checkout of it is made for them."""
    import shutil
    st, p, tid, r, wid = _waiting_dev_with_own_text(tmp_path)
    wt = p.worktree_dir(tid)
    gitops.git(p.repo_dir, "worktree", "remove", "--force", str(wt), check=False)
    shutil.rmtree(wt, ignore_errors=True)
    assert _merge(st, p, r, wid)
    _run_cycle(st, p, r, "c2", ("review",))
    main = _main_files(p)
    assert "public/index.html" in main and "reviews/m9.md" not in main


def test_v2_leftovers_of_the_clone_are_never_committed_to_the_base(tmp_path: Path):
    """В2: merge_and_push without a worktree committed the clone's leftovers — on the base — as a plain commit."""
    from test_writer_engine import _dev
    st, p, tid, r = _dev(tmp_path)
    repo = p.repo_dir
    wid = _writer_task(p)
    _branch(repo, f"task/{wid}", {"reviews/m2.md": M2})
    before = gitops.head(repo)
    (repo / "public").mkdir(exist_ok=True)
    (repo / "public" / "stray.html").write_text("left in the clone\n", encoding="utf-8")
    assert _merge(st, p, r, wid)
    for c in gitops.git(repo, "rev-list", "--first-parent", f"{before}..main").split():
        assert len(gitops.git(repo, "rev-list", "--parents", "-n", "1", c).split()) == 3, "a plain commit of the dispatcher on the base"
    assert "public/stray.html" not in _main_files(p)


def test_c3_the_days_texts_go_strictly_in_the_order_of_the_days(tmp_path: Path):
    """С3: after a partial run of day N's texts, day N+1's texts took the seat from main without day N's texts, wrote the same
    texts again and got a conflict — up to six reruns a week. Day N+1's texts do not start before day N's are merged or closed."""
    from team.store import Store
    from test_writer import _setup
    seen = tmp_path / "days.txt"
    eng = tmp_path / "eng.sh"
    eng.write_text(f"#!/bin/bash\necho $1 >> {seen}\nexit 10\n", encoding="utf-8")
    import stat as st_
    eng.chmod(eng.stat().st_mode | st_.S_IEXEC)
    st, p, tid, r = _setup(tmp_path / "w", extra="writer:\n  texts: ['reviews/*.md']\n" + f"  engine_cmd: \"{eng} {{day}}\"\n  editor: false\n")
    s = Store(p.dir)
    s.transition(tid, "rejected", "po", "not this one", force=True)
    ids = []
    for day, prio in (("2026-12-09", "P2"), ("2026-12-10", "P1")):
        w = s.create_task(title=f"Тексты дня: {day}", type_="content", problem="p", scope="s", acceptance=["x"], goal="G1",
                          created_by="dispatcher", priority=prio, role="writer", state="ready")
        t = s.task(w["id"]); t["day"] = day; t["day_of"] = "T-9999"; s.save_task(t)
        ids.append(w["id"])
    s.close()
    for i in range(2):
        _run_cycle(st, p, r, f"c{i}")
    assert set(seen.read_text(encoding="utf-8").split()) == {"2026-12-09"}, "day N+1 ran before day N was merged or closed"
    s = Store(p.dir)
    s.transition(ids[0], "rejected", "po", "closed", force=True)
    s.close()
    _run_cycle(st, p, r, "c3")
    assert "2026-12-10" in seen.read_text(encoding="utf-8").split()


def _waiting_dev(tmp_path: Path):
    from test_writer_engine import _dev
    st, p, tid, r = _dev(tmp_path)
    wid = _writer_task(p)
    _branch(p.repo_dir, f"task/{wid}", {"reviews/m1.md": MARK1})

    def dev(cwd: Path, n: int):
        gitops.git(cwd, "merge", "-q", "--no-edit", f"task/{wid}")
        _commit(cwd, "public/index.html", "<p>rebuild with m1</p>\n", "rebuild")
    r.work["developer"] = dev
    _run_cycle(st, p, r, "c1")
    return st, p, tid, r, wid


def test_c1_a_dropped_writer_branch_sends_the_developer_back_to_rebuild(tmp_path: Path):
    """С1 and the public/ built from dropped texts: the writer's branch was dropped (a conflict) while the developer waited
    — the wait ends, and the developer goes back to work to rebuild public/ from main's texts, never merged as it is."""
    st, p, tid, r, wid = _waiting_dev(tmp_path)
    gitops.drop_task_branch(p.repo_dir, wid, None)
    from team.store import Store
    s = Store(p.dir); s.transition(wid, "ready", "dispatcher", "rerun after a conflict", force=True); s.close()
    cyc = Cycle(st, p, r, "c2")
    cyc.settle_merge_waits()
    cyc.store.close()
    t = _state(p, tid)
    assert t["state"] == "in_progress" and "rebuild" in str(t.get("po_fix")) and not (t.get("merge_waits") or {}).get("on")
    assert "public/index.html" not in _main_files(p)


def test_c1_a_shared_unmerged_ancestor_is_no_reason_to_wait(tmp_path: Path):
    """С1: the developer and the writer both stand on another unmerged task's commits — the developer carries none of the
    writer's own (text) commits and does not wait."""
    from test_writer_engine import _dev
    st, p, tid, r = _dev(tmp_path)
    repo = p.repo_dir
    _branch(repo, "task/T-0700", {"src/shared.ts": "x\n"})
    wid = _writer_task(p)
    gitops.git(repo, "checkout", "-q", "-B", f"task/{wid}", "task/T-0700")
    _commit(repo, "reviews/m1.md", MARK1, "writer text")
    gitops.git(repo, "checkout", "-q", "main")

    def dev(cwd: Path, n: int):
        gitops.git(cwd, "merge", "-q", "--no-edit", "task/T-0700")
        _commit(cwd, "public/index.html", "<p>x</p>\n", "rebuild")
    r.work["developer"] = dev
    _run_cycle(st, p, r, "c1")
    assert not (_state(p, tid).get("merge_waits") or {}).get("on") and "public/index.html" in _main_files(p)


def test_c1_a_long_wait_tells_the_po_again_every_four_hours(tmp_path: Path):
    from datetime import datetime, timedelta, timezone
    from team.store import Store
    st, p, tid, r, wid = _waiting_dev(tmp_path)
    s = Store(p.dir)
    t = s.task(tid)
    t["merge_waits"]["told_at"] = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat(timespec="seconds")
    s.save_task(t)
    s.close()
    cyc = Cycle(st, p, r, "c2")
    cyc.settle_merge_waits()
    cyc.store.close()
    s = Store(p.dir)
    obs = [o for o in s.observations() if tid in str(o.get("title")) and wid in str(o.get("title"))]
    s.close()
    assert obs and int(obs[0].get("repeat_count") or 0) >= 1


def test_c2_a_waiting_task_is_no_work_of_the_developer(tmp_path: Path):
    """С2: the waiting task counted as the developer's work — the PO was not woken by the developer's idleness."""
    st, p, tid, r, wid = _waiting_dev(tmp_path)
    cyc = Cycle(st, p, r, "c2")
    q = cyc.ask_what_next()
    cyc.store.close()
    assert q is not None


def test_h9_after_a_dropped_branch_the_task_is_ready_and_a_second_conflict_says_so_to_the_po(tmp_path: Path):
    """The ninth check, small points: the state after the drop was not tested; the PO's question after two conflicts said the
    work lay on a branch that had been dropped."""
    from test_writer_engine import _dev
    from team.store import Store
    st, p, tid, r = _dev(tmp_path)
    repo = p.repo_dir
    wid = _writer_task(p)
    old_base = gitops.head(repo)
    _branch(repo, f"task/{wid}", {"reviews/m1.md": MARK1})
    _base_has(repo, "reviews/m1.md", V2, "a newer text merged first")
    assert not _merge(st, p, r, wid)
    assert _state(p, wid)["state"] == "ready" and not gitops.git(repo, "branch", "--list", f"task/{wid}").strip()
    gitops.git(repo, "checkout", "-q", "-B", f"task/{wid}", old_base)          # its run again added m1 on a base without it
    _commit(repo, "reviews/m1.md", MARK1.replace("writer", "writer again"), "again")
    gitops.git(repo, "checkout", "-q", "main")
    assert not _merge(st, p, r, wid)
    s = Store(p.dir)
    q = [x for x in s.questions(["open"]) if wid in (x.get("blocks") or [])]
    s.close()
    assert _state(p, wid)["state"] == "blocked" and q and "branch was dropped" in q[0]["question"] and "local branch" not in q[0]["question"]


def test_v2_merge_and_push_without_a_worktree_commits_nothing_of_the_clone_to_the_base(tmp_path: Path):
    """В2 at its root: gitops.merge_and_push with no worktree committed the clone's leftovers on the base it stood on."""
    from test_writer_engine import _dev
    st, p, tid, r = _dev(tmp_path)
    repo = p.repo_dir
    _branch(repo, "task/T-0901", {"reviews/m2.md": M2})
    before = gitops.head(repo)
    (repo / "public").mkdir(exist_ok=True)
    (repo / "public" / "stray.html").write_text("left in the clone\n", encoding="utf-8")
    gitops.merge_and_push(repo, "T-0901", "main")
    commits = gitops.git(repo, "rev-list", "--first-parent", f"{before}..main").split()
    assert commits and all(len(gitops.git(repo, "rev-list", "--parents", "-n", "1", c).split()) == 3 for c in commits)
    assert "public/stray.html" not in _main_files(p)


# ------------------------------------------------------------------ the tenth check of 08.12

def test_x1_the_developer_sent_back_to_rebuild_really_runs(tmp_path: Path):
    """The tenth check: `po_fix` was written as a string where the prompt reads a list of {at, what_to_fix} — the next run's
    prompt raised and the task stood in in_progress for good. The developer runs, and its prompt carries the instruction."""
    st, p, tid, r, wid = _waiting_dev(tmp_path)
    gitops.drop_task_branch(p.repo_dir, wid, None)
    from team.store import Store
    s = Store(p.dir); s.transition(wid, "ready", "dispatcher", "rerun after a conflict", force=True); s.close()
    cyc = Cycle(st, p, r, "c2")
    cyc.settle_merge_waits()
    cyc.store.close()
    t = _state(p, tid)
    assert isinstance(t.get("po_fix"), list) and "rebuild public/" in t["po_fix"][-1]["what_to_fix"]
    n = r.calls.count("developer")
    r.work["developer"] = lambda cwd, k: _commit(cwd, "public/index.html", f"<p>rebuilt {k}</p>\n", "rebuild from main")
    _run_cycle(st, p, r, "c3")
    assert r.calls.count("developer") == n + 1 and "rebuild public/" in r.prompts["developer"][-1]


def test_x2_a_day_standing_with_a_question_holds_no_later_day(tmp_path: Path):
    """The tenth check: a day held the next ones while blocked, waiting, deferred or proposed — one stuck day stopped every
    later day's texts and the PO did not know. Only a day in work (ready, or in_progress with no open question) holds them;
    a day's task with no date holds nobody."""
    import stat as st_
    from team.store import Store
    from test_writer import _setup
    seen = tmp_path / "days.txt"
    eng = tmp_path / "eng.sh"
    eng.write_text(f"#!/bin/bash\necho $1 >> {seen}\nexit 0\n", encoding="utf-8")
    eng.chmod(eng.stat().st_mode | st_.S_IEXEC)
    st, p, tid, r = _setup(tmp_path / "w", extra="writer:\n  texts: ['reviews/*.md']\n" + f"  engine_cmd: \"{eng} {{day}}\"\n  editor: false\n")
    s = Store(p.dir)
    s.transition(tid, "rejected", "po", "not this one", force=True)
    ids = []
    for day in ("2026-12-09", "2026-12-10", "2026-12-11", ""):
        w = s.create_task(title=f"Тексты дня: {day or 'no date'}", type_="content", problem="p", scope="s", acceptance=["x"], goal="G1",
                          created_by="dispatcher", role="writer", state="ready")
        t = s.task(w["id"]); t["day"] = day; t["day_of"] = "T-9999"; s.save_task(t)
        ids.append(w["id"])
    s.ask(from_="dispatcher", to="po", question="day 1: the data folder is missing — what now?", task_id=ids[0])
    assert s.task(ids[0])["state"] == "blocked"
    s.close()
    for i in range(4):
        _run_cycle(st, p, r, f"c{i}")
    ran = seen.read_text(encoding="utf-8").split()
    assert "2026-12-10" in ran and "2026-12-11" in ran and "2026-12-09" not in ran
    for wid in ids[1:3]:
        assert _state(p, wid)["state"] in ("review", "released", "accepted", "done")   # 09.12: the review is the cycle's


def test_x3_a_waiting_task_does_not_keep_the_po_from_an_idle_team(tmp_path: Path):
    """The tenth check: the filter «a waiting task is no work» in the triage had no test of its own."""
    from team.store import Store
    st, p, tid, r, wid = _waiting_dev(tmp_path)
    s = Store(p.dir)
    for o in s.observations("new"):                       # the line «waits for the merge» is read already: no other reason
        s.update_observation(o["id"], status="archived")
    s.close()
    n = r.calls.count("po")
    cyc = Cycle(st, p, r, "c2")
    cyc.dev_idle_due = lambda now=None: False            # only the idleness of the whole team may wake the PO here
    cyc.run(["triage"])
    cyc.store.close()
    assert r.calls.count("po") == n + 1
