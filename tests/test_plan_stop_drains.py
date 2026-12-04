"""`cycle.guards.plan_stop_drains` (04.12, Hit the Line): the plan limit at 18:02 ended every seat lane; the cycle went on
with reviews one by one for 50 min after the 18:30 reset, and no new cycle could start. With the guard a run skipped for
the plan stop makes the cycle drain: nothing new starts, the cycle ends, the next one after the reset seats everybody."""
from __future__ import annotations

from pathlib import Path

from team import billing
from team.cycle import Cycle

from test_auth_stop import OK, CapRunner, _setup


def test_a_plan_stop_drains_the_cycle_when_on(tmp_path: Path, monkeypatch):
    st, p = _setup(tmp_path, {"plan_stop_drains": True})
    monkeypatch.setattr(billing, "paused", lambda st_, now=None: "plan limit and credits exhausted until 2026-12-04 18:30 UTC")
    c = Cycle(st, p, CapRunner(OK), "c1")
    assert c.draining() is None
    assert c.role_run("developer", "prompt", None, cwd=tmp_path / "w", label="dev-T-1") is None
    assert "plan paused" in (c.draining() or "")
    monkeypatch.setattr(billing, "paused", lambda st_, now=None: None)      # the reset: this cycle still ends
    assert c.draining()
    c.store.close()


def test_off_by_default_the_cycle_goes_on(tmp_path: Path, monkeypatch):
    st, p = _setup(tmp_path, None)
    monkeypatch.setattr(billing, "paused", lambda st_, now=None: "plan limit and credits exhausted until 2026-12-04 18:30 UTC")
    c = Cycle(st, p, CapRunner(OK), "c1")
    assert c.role_run("developer", "prompt", None, cwd=tmp_path / "w", label="dev-T-1") is None
    assert c.draining() is None
    c.store.close()
