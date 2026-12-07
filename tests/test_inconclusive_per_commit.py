"""L-01 (new version): the count of «not checked» reviews belongs to the commit under review.

The live framework counted «inconclusive» across versions of the work and, after a return to work, set the count to
«the limit minus one» by hand: a task with a new commit got one review instead of three, and a task returned without a
new commit was counted with the old verdicts. Now `review_inconclusive` is `{sha, n}`: a new merge starts from zero."""
from __future__ import annotations

from pathlib import Path

import pytest

from team import gitops
from team.cycle import Cycle
from team.store import Store

from test_parallel_lanes import LaneRunner, _commit, _product, _released, _settings, _state

pytestmark = pytest.mark.nv

UNSEEN = {"verdict": "inconclusive", "inconclusive_reason": "no_access", "steps": [], "criteria": [{"criterion": "works", "met": False, "evidence": ""}],
          "limits": "the page needs a login", "summary": "could not see it."}


def _n(t: dict) -> int:
    """The count as the task file holds it, read without the dispatcher's helper (the old code wrote a plain number)."""
    v = t.get("review_inconclusive")
    return int(v.get("n") or 0) if isinstance(v, dict) else int(v or 0)


def _review(st, p, cid):
    r = LaneRunner()
    r.answers["reviewer"] = dict(UNSEEN)
    cyc = Cycle(st, p, r, cid)
    cyc.run(["review"])
    cyc.store.close()


def test_two_unseen_a_new_merge_one_unseen_counts_one(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    tid = _released(p)
    _review(st, p, "c1")
    _review(st, p, "c2")
    assert _n(_state(p, tid)) == 2
    _commit(p.repo_dir, "src/fix.ts", "the fix\n", "the fix after the failed review")      # a new version of the work is merged
    s = Store(p.dir)
    s.transition(tid, "released", "dispatcher", "merged again", force=True, released_sha=gitops.head(p.repo_dir))
    s.close()
    _review(st, p, "c3")
    t = _state(p, tid)
    assert _n(t) == 1 and t["review_inconclusive"]["sha"] == gitops.head(p.repo_dir)
    assert t["state"] == "released"                                     # one «not checked» of this commit: no give-up yet


def test_the_old_plain_number_is_read_as_it_was():
    from team.cycle import inconclusive_count
    assert inconclusive_count({"review_inconclusive": 2, "released_sha": "b"}) == 2
    assert inconclusive_count({"review_inconclusive": {"sha": "a", "n": 2}, "released_sha": "b"}) == 0
