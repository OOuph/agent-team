"""The review of a released task waits for the live build of its commit (02.12, hittheline T-0256/T-0317/T-0319, bateualinha
T-0009/T-0021/T-0022/T-0036: the site is rebuilt by a daily cron; the reviewer read the old build, failed the task twice,
the developer answered «already in main» and the task was blocked). team/live_build.py, `cycle.review_waits_deploy`."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from team import gitops, live_build
from team.cycle import Cycle
from team.store import Store

from test_parallel_lanes import _commit, _product, _released, _settings

BLOCK = "cycle:\n  review_waits_deploy:\n    marker: build.json\n    max_wait_h: 30\n"


def _two_commits(p) -> tuple[str, str]:
    old = gitops.head(p.repo_dir)
    _commit(p.repo_dir, "src/a.txt", "fix\n", "the fix")
    return old, gitops.head(p.repo_dir)


def _reviewed(st, p, monkeypatch, live: str) -> list[str]:
    monkeypatch.setattr(live_build, "live_commit", lambda *a, **k: live)
    cyc = Cycle(st, p, None, "c1")
    got: list[str] = []
    monkeypatch.setattr(cyc, "review_task", lambda t: got.append(t["id"]))
    cyc.phase_review()
    cyc.store.close()
    return got


def test_settings_off_by_default_and_wrong_values_keep_the_defaults():
    assert live_build.settings({}, {}) == live_build.DEFAULTS and live_build.DEFAULTS["marker"] == ""
    got = live_build.settings({}, {"review_waits_deploy": {"marker": "build.json", "key": 5, "max_wait_h": 0}})
    assert got == {**live_build.DEFAULTS, "marker": "/build.json"}


def test_state_reads_the_history(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    old, new = _two_commits(p)
    assert live_build.state(p.repo_dir, new, old) == live_build.WAIT
    assert live_build.state(p.repo_dir, old, new) == live_build.LIVE
    assert live_build.state(p.repo_dir, new, new) == live_build.LIVE
    assert live_build.state(p.repo_dir, new, "0" * 40) == live_build.UNKNOWN          # a commit the clone does not know
    assert live_build.state(p.repo_dir, new, "") == live_build.UNKNOWN


def test_the_review_waits_while_the_live_site_is_older_than_the_commit(tmp_path: Path, monkeypatch):
    st = _settings(tmp_path)
    p = _product(st, extra=BLOCK)
    old, new = _two_commits(p)
    tid = _released(p)                                      # released at the head (the fix)
    s = Store(p.dir)
    s.transition(tid, "released", "dispatcher", "merged", force=True, released_at=datetime.now(timezone.utc).isoformat())
    s.close()
    assert _reviewed(st, p, monkeypatch, old) == []        # the daily build has not run since the merge
    s = Store(p.dir)
    assert [e for e in s.events() if e["kind"] == "review.wait_deploy"] and s.task(tid)["state"] == "released"
    s.close()
    assert _reviewed(st, p, monkeypatch, new) == [tid]     # built from the merge: the review runs


def test_an_unreadable_marker_or_a_long_wait_never_holds_the_review(tmp_path: Path, monkeypatch):
    st = _settings(tmp_path)
    p = _product(st, extra=BLOCK)
    old, _ = _two_commits(p)
    tid = _released(p)                                      # released_at 2020: far beyond max_wait_h
    assert _reviewed(st, p, monkeypatch, old) == [tid]
    s = Store(p.dir)
    s.transition(tid, "released", "dispatcher", "merged", force=True, released_at=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat())
    s.close()
    assert _reviewed(st, p, monkeypatch, "") == [tid]       # no marker on the site


def test_without_the_setting_nothing_changes(tmp_path: Path, monkeypatch):
    st = _settings(tmp_path)
    p = _product(st)
    old, _ = _two_commits(p)
    tid = _released(p)
    s = Store(p.dir)
    s.transition(tid, "released", "dispatcher", "merged", force=True, released_at=datetime.now(timezone.utc).isoformat())
    s.close()
    calls: list[int] = []
    monkeypatch.setattr(live_build, "live_commit", lambda *a, **k: calls.append(1) or old)
    cyc = Cycle(st, p, None, "c1")
    got: list[str] = []
    monkeypatch.setattr(cyc, "review_task", lambda t: got.append(t["id"]))
    cyc.phase_review()
    cyc.store.close()
    assert got == [tid] and calls == []
