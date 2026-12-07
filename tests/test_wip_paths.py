"""S-5 (new version): the dispatcher's wip commit takes only the task's work, not everything the role left in the checkout."""
from __future__ import annotations

from pathlib import Path

import pytest

from team import gitops

pytestmark = pytest.mark.nv


def test_the_wip_commit_leaves_junk_and_big_files_out(tmp_path: Path):
    repo = gitops.init_local(tmp_path / "r")
    (repo / "src").mkdir()
    (repo / "src" / "a.ts").write_text("a\n", encoding="utf-8")
    gitops.git(repo, "add", "-A"); gitops.git(repo, "commit", "-qm", "init")
    gitops.git(repo, "checkout", "-qb", "task/T-1")
    (repo / "src" / "a.ts").write_text("a, changed\n", encoding="utf-8")              # the task's work: kept
    (repo / "src" / "b.ts").write_text("b\n", encoding="utf-8")                        # a new file in a known folder: kept
    (repo / "src" / "debug.log").write_text("noise\n", encoding="utf-8")               # junk
    (repo / "node_modules" / "x").mkdir(parents=True)
    (repo / "node_modules" / "x" / "i.js").write_text("x\n", encoding="utf-8")         # junk
    (repo / "docs").mkdir()
    (repo / "docs" / "notes.md").write_text("mine\n", encoding="utf-8")               # a new folder of the work: kept
    (repo / "src" / "dump.bin").write_bytes(b"0" * (gitops.WIP_MAX_BYTES + 1))           # too big
    res = gitops.save_wip(repo, "T-1", "timeout")
    committed = set(gitops.git(repo, "show", "--name-only", "--format=", "HEAD").split())
    assert res and committed == {"src/a.ts", "src/b.ts", "docs/notes.md"}
    left = set(l[3:] for l in gitops.git(repo, "status", "--porcelain", "-uall").splitlines())
    assert {"src/debug.log", "node_modules/x/i.js", "src/dump.bin"} <= left
