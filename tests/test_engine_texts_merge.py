"""The eighth check of 08.12: the dispatcher writes, deletes or resolves nothing in the base itself. The probes of the
check against the write path of c847a5a (ensure_writer_texts, ENGINE_TEXT_SUFFIXES) — every one keeps main as it should be
now that the path is gone: a stale writer branch does not overwrite or bring back texts, a conflict goes to the author."""
from __future__ import annotations

from pathlib import Path

import pytest

from team import gitops
from team.cycle import Cycle

from test_parallel_lanes import _commit, _main_files, _with_remote
from test_writer_engine import MARK1, V2, _branch, _dev, _show, _writer_task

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
    cyc = Cycle(st, p, r, "c1"); cyc.run(["execute"]); cyc.store.close()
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
    cyc = Cycle(st, p, r, "c1"); cyc.run(["execute"]); cyc.store.close()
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
    from test_writer import _setup
    st, p, tid, r = _setup(tmp_path / "w", extra=texts + f"  engine_cmd: \"bash {stub} {{day}}\"\n  engine_text_mark: race-review\n  editor: false\n")
    s = Store(p.dir)
    t = s.task(tid); t["day"] = "2026-12-09"; s.save_task(t)
    s.close()
    run = lambda name: (lambda c: (c.run(["execute"]), c.store.close()))(Cycle(st, p, r, name))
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
    assert t["state"] in ("released", "accepted", "done"), t["state"]
    assert qs == [] and "kind=retro" in (_show(p, "reviews/m1.md") or "")
    for c in gitops.git(p.repo_dir, "rev-list", "--first-parent", f"{head_before}..main").split():   # merges only
        assert len(gitops.git(p.repo_dir, "rev-list", "--parents", "-n", "1", c).split()) == 3
