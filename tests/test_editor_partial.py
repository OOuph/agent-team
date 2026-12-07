"""L-26 (new version): the editor's «reject» of one text does not hold the others.

Hit the Line 04–05.12, T-0455 and T-0454: one write-up of eight was rejected, and the whole task went to the PO — seven
finished texts waited for it; seven previews had not gone out by 05.12. Now the rejected text is left out (merged without
the approval mark, so the site does not show it, as a text the fact-check left dirty) and goes back to the writer as a
task of its own; the other texts are approved and merged."""
from __future__ import annotations

from pathlib import Path

import pytest

from team import gitops, writer
from team.store import Store

from test_parallel_lanes import DONE, _commit, _main_files, _state
from test_writer import _run, _setup

pytestmark = pytest.mark.nv

NAMES = [f"content/matches/{i}.md" for i in range(1, 9)]


def _eight(cwd: Path, n: int):
    for i, name in enumerate(NAMES, 1):
        (cwd / name).parent.mkdir(parents=True, exist_ok=True)
        (cwd / name).write_text(f"---\ntitle: Match {i}\n---\nCarlos won 6-{i % 5} 6-4.\n", encoding="utf-8")
    gitops.git(cwd, "add", "-A")
    gitops.git(cwd, "commit", "-q", "-m", "T: eight write-ups")


def _review_all(bad: str) -> dict:
    return {"summary": "read", "reviews": [
        {"draft": n, "verdict": "reject" if n == bad else "approve", "issues": ["the score is invented"] if n == bad else [], "lessons": [],
         "scores": {"hook": 4, "clarity": 4, "specificity": 4, "tone": 4, "honesty": 5 if n != bad else 1}} for n in NAMES]}


def test_one_rejected_text_of_eight_the_seven_are_merged_and_the_eighth_goes_back_to_the_writer(tmp_path: Path):
    st, p, tid, r = _setup(tmp_path)
    r.work["writer"] = _eight
    r.answers["editor"] = _review_all(NAMES[7])
    _run(st, p, r)
    t = _state(p, tid)
    assert t["state"] in ("released", "accepted"), t["state"]
    main = _main_files(p)
    for name in NAMES[:7]:
        assert name in main and writer.is_approved(gitops.git(p.repo_dir, "show", f"main:{name}")), name
    assert NAMES[7] not in main or not writer.is_approved(gitops.git(p.repo_dir, "show", f"main:{NAMES[7]}"))
    s = Store(p.dir)
    back = [x for x in s.tasks() if x["id"] != tid and NAMES[7] in str(x.get("scope"))]
    s.close()
    assert len(back) == 1 and back[0]["role"] == "writer" and back[0]["state"] not in ("blocked", "rejected", "proposed") and tid in (back[0].get("continues") or [])
    assert "the score is invented" in str(back[0].get("problem"))
