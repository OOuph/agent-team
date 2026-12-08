"""Н-5 (the second independent check of 07.12): progress was «the head of the branch moved», so a role that made an empty
or a whitespace-only commit every run was never «without progress»: the rule of three failures never fired, and with
`still` reset by such an epoch the question to the owner never came. The dispatcher now records how many lines the run
changed, ignoring whitespace and blank lines (`head_lines`); a moved head with 0 such lines is not progress."""
import subprocess
from pathlib import Path

import pytest

from team import gitops, rules

from test_check_part1_findings import _make, _task, _state
from test_cycle_scenarios import _runs_over_cycles, _events

pytestmark = pytest.mark.nv


def _git(cwd: Path, *a: str) -> None:
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a], cwd=cwd, check=True, capture_output=True)


def test_empty_and_whitespace_commits_are_not_progress(tmp_path: Path):
    st, p = _make(tmp_path, "site")
    tid = _task(p, "developer", "commits nothing real")

    def dev(cwd: Path, n: int):
        if n % 2:
            _git(cwd, "commit", "-q", "--allow-empty", "-m", f"empty {n}")
        else:
            f = cwd / "README.md"
            f.write_text(f.read_text(encoding="utf-8") + "\n" * n + "   \n", encoding="utf-8")
            _git(cwd, "commit", "-qam", f"whitespace {n}")
        return {"status": "partial", "summary": "worked on it", "changes": [], "how_to_verify": [],
                "self_check": [{"criterion": "works", "met": False, "evidence": ""}]}
    _runs_over_cycles(st, p, dev, 4)
    t = _state(p, tid)
    res = [r for r in t.get("results") or [] if r.get("head_before")]
    assert res and all(r.get("head_before") != r.get("head_after") for r in res), "the role did move the head"
    assert all(r.get("head_lines") == 0 for r in res)
    assert _events(p, "task.replan_asked") or t["state"] == "blocked", "runs that changed no line were counted as progress"


def test_the_rule_reads_head_lines():
    r = {"status": "partial", "head_before": "a", "head_after": "b", "head_lines": 0}
    assert rules.progress(r) is False
    assert rules.progress({**r, "head_lines": 3}) is True
    assert rules.progress({k: v for k, v in r.items() if k != "head_lines"}) is True     # recorded before Н-5: as before


def test_substantive_lines(tmp_path: Path):
    repo = gitops.init_local(tmp_path / "r")
    (repo / "f").write_text("a\nb\n", encoding="utf-8")
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "i")
    a = gitops.head(repo)
    (repo / "f").write_text("a  \n\nb\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "ws")
    assert gitops.substantive_lines(repo, a, gitops.head(repo)) == 0
    (repo / "f").write_text("a\nc\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "real")
    assert gitops.substantive_lines(repo, a, gitops.head(repo)) == 2
