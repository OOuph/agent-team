"""`cycle.guards.auth_stop` (03.12): a run refused by the login costs $0, is not the task's attempt, and stops all runs.

From 17:55 UTC on 03.12 every run on the server failed with «401 OAuth access token is invalid»; each was booked at the
$0.50 reserve and hittheline T-0443 / T-0444 were blocked after three such runs."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from team import authstop
from team import config as C
from team.cycle import Cycle
from team.runner import RunResult
from team.store import Store


class CapRunner:
    def __init__(self, result: RunResult):
        self.result, self.kw = result, []

    def run(self, role, prompt, schema, **kw):
        self.kw.append(kw)
        return self.result


def _setup(tmp_path: Path, guards: dict | None) -> tuple[C.Settings, C.Product]:
    raw = C._merge(C.DEFAULTS, {"cycle": {"guards": guards}} if guards is not None else {})
    st = C.Settings(raw, tmp_path, tmp_path / "products", tmp_path / "data", tmp_path / "data" / "repos")
    d = st.products_dir / "p1"
    d.mkdir(parents=True)
    (d / "product.yaml").write_text("slug: p1\nname: p1\nhost: ''\nbudget_usd_per_day: 500\n")
    (d / "VISION.md").write_text("# p1\n")
    return st, C.load_product(st, d)

REFUSED = RunResult(False, None, {"is_error": True, "result": "Failed to authenticate. API Error: 401 OAuth access token is invalid."},
                    None, 1, "Failed to authenticate. API Error: 401 OAuth access token is invalid.", duration_s=4.2)
OK = RunResult(True, {"x": 1}, {"total_cost_usd": 0.1}, 0.1, 3, None, session_id="s", duration_s=1.0)
NOW = datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc)


def _spent(p) -> float:
    s = Store(p.dir)
    try:
        return s.spent_today()
    finally:
        s.close()


def test_the_error_of_a_refused_login_is_told_apart():
    assert authstop.is_auth_error("Failed to authenticate. API Error: 401 OAuth access token is invalid.")
    assert authstop.is_auth_error("Invalid API key · Please run /login")
    for other in ("no structured_output in the result", "error_max_budget_usd", "API Error: 529 overloaded",
                  "no result event (exit 143): 401", "", None):
        assert not authstop.is_auth_error(other), other


def test_off_by_default_a_refused_run_is_booked_and_returned_as_before(tmp_path: Path):
    st, p = _setup(tmp_path, None)
    c = Cycle(st, p, CapRunner(REFUSED), "c1")
    rr = c.role_run("developer", "prompt", None, cwd=tmp_path / "w", label="dev-T-1")
    assert rr is REFUSED
    assert _spent(p) > 0 and authstop.down(st.data_dir) is None
    c.store.close()


def test_a_refused_run_costs_nothing_returns_no_run_and_stops_the_next(tmp_path: Path, monkeypatch):
    st, p = _setup(tmp_path, {"auth_stop": True, "auth_probe_min": 10})
    told: list[str] = []
    monkeypatch.setattr(Cycle, "tell_owner", lambda self, text: told.append(text))
    r = CapRunner(REFUSED)
    c = Cycle(st, p, r, "c1")
    assert c.role_run("developer", "prompt", None, cwd=tmp_path / "w", label="dev-T-1") is None   # the caller: back to ready, no attempt
    assert _spent(p) == 0.0
    assert authstop.down(st.data_dir)["first_run"] == "c1-dev-T-1"
    assert c.role_run("po", "prompt", None, cwd=tmp_path / "w", label="po") is None
    assert len(r.kw) == 1                                   # the second run did not start: the probe is 10 min away
    assert len(told) == 1 and "401" in told[0]
    c.store.close()


def test_the_probe_that_gets_through_clears_the_flag_and_tells_the_owner(tmp_path: Path, monkeypatch):
    st, p = _setup(tmp_path, {"auth_stop": True, "auth_probe_min": 10})
    authstop.mark_down(st.data_dir, "c0-po", "401 OAuth access token is invalid", now=datetime.now(timezone.utc) - timedelta(minutes=11))
    told: list[str] = []
    monkeypatch.setattr(Cycle, "tell_owner", lambda self, text: told.append(text))
    r = CapRunner(OK)
    c = Cycle(st, p, r, "c1")
    assert c.role_run("po", "prompt", None, cwd=tmp_path / "w", label="po") is OK
    assert authstop.down(st.data_dir) is None
    assert len(told) == 1 and "снова работает" in told[0]
    c.store.close()


def test_one_probe_per_interval_across_callers(tmp_path: Path):
    d = tmp_path / "data"
    authstop.mark_down(d, "r0", "401", now=NOW)
    assert authstop.gate(d, 10, "r1", now=NOW + timedelta(minutes=5))           # too soon: a reason
    assert authstop.gate(d, 10, "r2", now=NOW + timedelta(minutes=10)) is None  # the probe
    assert authstop.gate(d, 10, "r3", now=NOW + timedelta(minutes=11))          # the next waits again
    assert authstop.gate(tmp_path / "other", 10, "r4") is None                  # no flag: every run starts


def test_a_refused_login_stops_the_seats_of_the_cycle(tmp_path: Path, monkeypatch):
    """03.12 18:35, ai-battles: each seat went through its whole list — 12 picks, every task ready → in_progress → ready."""
    st, p = _setup(tmp_path, {"auth_stop": True})
    monkeypatch.setattr(Cycle, "tell_owner", lambda self, text: None)
    c = Cycle(st, p, CapRunner(REFUSED), "c1")
    assert c.role_run("developer", "prompt", None, cwd=tmp_path / "w", label="dev-T-1") is None
    assert "login" in c._budget_out
    assert c.start_seat_lanes(0) == 0
    c2 = Cycle(st, p, CapRunner(OK), "c2")                  # the next cycle: the flag stands, its first run is skipped
    assert c2.role_run("developer", "prompt", None, cwd=tmp_path / "w", label="dev-T-2") is None
    assert "login" in c2._budget_out
    c.store.close(); c2.store.close()


def test_a_refused_login_is_not_a_failure_of_the_goal():
    """03.12 18:50, hittheline T-0445: three runs refused at the login (written before auth_stop) sent it to a replan."""
    from team import replan
    refused = "run failed: Failed to authenticate. API Error: 401 OAuth access token is invalid."
    t = {"id": "T-1", "results": [{"run_id": f"20261203T18{i}0-exec-T-1", "status": "error", "summary": refused} for i in range(3)]}
    assert replan.failures(t) == 0
    t["results"].append({"run_id": "20261203T1707-exec-T-1", "status": "error", "summary": "run failed: no structured_output in the result"})
    assert replan.failures(t) == 1


def test_a_replan_the_po_has_not_answered_can_be_dropped(tmp_path: Path):
    """03.12, hittheline T-0443…T-0445: replans asked on runs refused at the login; the operator drops them."""
    import pytest
    from team import replan
    s = Store(tmp_path / "p")
    t = s.create_task(title="t", type_="feature", problem="p", scope="s", acceptance=["a"], goal="g", created_by="po", state="ready")
    s.transition(t["id"], "blocked", "dispatcher", "stuck", force=True, replan={"state": "asked", "at": "x", "failures": 3})
    rp = replan.rollback_asked(s, t["id"], "operator", "401")
    assert rp["failures"] == 3
    after = s.task(t["id"])
    assert "replan" not in after and after["replan_dropped"][0]["why"] == "401"
    assert replan.rollback_asked(s, t["id"], "operator") is None              # nothing more to drop
    probes = [s.create_task(title=f"probe {i}", type_="feature", problem="p", scope="s", acceptance=["a"], goal="g", created_by="po",
                            state="ready") for i in range(3)]
    for pr in probes:
        pr["probe_of"] = t["id"]; s.save_task(pr)
    ids = [pr["id"] for pr in probes]
    s.transition(t["id"], "blocked", "dispatcher", "stuck", force=True, replan={"state": "probing", "probes": ids})
    rp = replan.rollback_asked(s, t["id"], "operator", "401")                  # no probe has run: the probes are rejected
    assert rp["probes_rejected"] == ids and all(s.task(i)["state"] == "rejected" for i in ids)
    s.transition(t["id"], "blocked", "dispatcher", "stuck", force=True, replan={"state": "probing", "probes": ids})
    s.add_result(ids[0], {"run_id": "r", "status": "partial", "summary": "half"})
    with pytest.raises(ValueError):
        replan.rollback_asked(s, t["id"], "operator")                         # a probe ran: its result is evidence, kept
    s.transition(t["id"], "blocked", "dispatcher", "stuck", force=True, replan={"state": "exhausted"})
    with pytest.raises(ValueError):
        replan.rollback_asked(s, t["id"], "operator")
    assert [e for e in s.events() if e["kind"] == "task.unreplan"]
    s.close()


def test_after_a_dropped_replan_the_goal_counts_from_zero():
    """04.12, hittheline T-0443: the replan was dropped at 05:04 and the next pick saw the same 3 failures again."""
    from team import replan
    t = {"id": "T-1", "results": [{"run_id": f"20261204T0{h}00-exec-T-1", "status": "partial", "summary": "half"} for h in (2, 3, 4)],
         "replan_dropped": [{"state": "asked", "failures": 3, "dropped_at": "2026-12-04T05:04:56+00:00", "by": "operator"}],
         "epoch": {"n": 1, "at": "2026-12-04T05:04:56+00:00", "by": "operator", "why": "replan dropped"}}     # L-08: what the drop writes
    assert replan.failures(t) == 0
    t["results"].append({"run_id": "20261204T0600-exec-T-1", "status": "partial", "summary": "half"})
    assert replan.failures(t) == 1
