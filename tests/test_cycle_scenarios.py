"""Whole cycles on the stand-in runner, each on two sets of settings — the defaults and «every switch on, the seats and
the run slots of ai-battles» — with the invariants И1–И5 checked after each (tests/cycle_invariants.py).

Why (audit of 27.11.2026): every switch had a test file of its own in which that switch alone was on. The defects of
26–27.11 were combinations — retake × a waiting dependency × a lane with nothing else to do — and no test ran a cycle
the way the game runs it. A defect of that kind must turn one of these red:
  №3  a ready task waits for a rejected task in silence           → scenario 2, И3
  №9  lanes with no work take a waiting task over and over        → scenario 1, И1 / И2
  №11 a cycle across midnight UTC reports a negative spend        → scenario 5, И5
  №14 a ready task that cannot start is taken again and again     → scenario 3, И1 / И2
  an exception in a lane leaves its task `in_progress` for ever   → scenario 4, И4
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

import team.store as store_mod
from team import config as C
from team.cycle import Cycle
from team.runner import RunResult
from team.store import Store

from cycle_invariants import SETTINGS, game_like, run_cycle, violations
from test_parallel_lanes import DONE, SLOTS, LaneRunner, _commit, _events, _killed, _product, _settings, _state, _task

PHASES = ["review", "execute", "measure"]
BOTH = pytest.mark.parametrize("name", sorted(SETTINGS))

pytestmark = pytest.mark.nv                                   # the decided behaviour of the new version (D-4a)


def _make(tmp_path: Path, name: str):
    st = _settings(tmp_path, SETTINGS[name])
    return st, _product(st)


def test_d4a_a_product_without_a_guards_block_has_every_protection(tmp_path: Path):
    """D-4a (new version, 07.12): the protections are the behaviour of every product, not a switch the game has on and a new
    product forgets (hittheline T-0443: 6 h 10 min `in_progress` for a lane that raised, because `crash_release` was off)."""
    st, p = _make(tmp_path, "site")
    assert "guards" not in (p.raw.get("cycle") or {})
    g = p.guards_cfg
    for key in ("crash_release", "reap_orphans", "stall_signal", "auth_stop", "end_run_tree", "no_name_kill", "budget_halt",
                "plan_stop_drains", "stop_drains", "drop_checkouts", "loop", "cost", "idle_reasons", "tester_load_only"):
        assert g[key] is True, key
    assert p.dependencies_cfg["at_merge"] is True                      # Р3-а: a dependency is met once merged
    assert p.flow.refill and p.flow.retake and p.escalation_cfg["needs_context"]
    gl = game_like()["cycle"]
    assert gl["parallel"]["max_runs"] == 6 and gl["parallel"]["review_reserve"] == 2 and gl["execute_slots"]["developer"] == 3


@BOTH
def test_1_six_tasks_three_roles_one_waits_for_a_dependency_in_work(tmp_path: Path, name: str):
    st, p = _make(tmp_path, name)
    dep = _task(p, "designer", "the dependency, in work in this cycle")
    waits = _task(p, "developer", "waits for the designer", depends_on=[dep])
    s0 = Store(p.dir)
    stuck = s0.create_task(title="blocked, nobody moves it in this cycle", type_="defect", problem="p", scope="src/", acceptance=["a"], goal="G1",
                           created_by="po", role="developer", state="ready")
    s0.transition(stuck["id"], "blocked", "dispatcher", "no way", force=True)
    s0.close()
    waits_long = _task(p, "developer", "waits for the whole cycle", depends_on=[stuck["id"]])
    others = [_task(p, "developer", "dev a"), _task(p, "developer", "dev b"), _task(p, "game-designer", "rules"), _task(p, "analyst", "numbers")]
    r = LaneRunner(sleep=0.2)                                         # the designer is still at work while the other lanes run dry
    r.answers["designer"] = {**DONE, "summary": "DESIGN.md §12 now describes the tower screen: the layout of the three zones, every state "
                                               "of the floor card, the copy of every label and what the screen shows while the list loads."}
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, PHASES)
    cyc.store.close()
    assert violations(cyc, p, res) == []
    # `cycle.dependencies.at_merge` is among the switches: the dependency was merged, so the task was taken in this cycle
    assert _state(p, waits)["state"] != "ready" and any(c.name == waits for c in r.cwds["developer"])
    assert _state(p, waits_long)["state"] == "ready" and cyc.picks.get(waits_long, 0) <= 4      # … and this one waits on both sets
    assert _state(p, dep)["state"] != "ready" and r.calls.count("designer") == 1
    if name == "game":
        assert all(_state(p, t)["state"] != "ready" for t in others)  # with the game's seats nothing startable is left behind
    assert cyc.picks.get(waits, 0) <= 4 + 1


@BOTH
def test_2_dependencies_that_cannot_be_met(tmp_path: Path, name: str):
    st, p = _make(tmp_path, name)
    s = Store(p.dir)
    rejected = s.create_task(title="closed by the PO", type_="defect", problem="p", scope="src/", acceptance=["a"], goal="G1", created_by="po", role="developer", state="ready")
    s.transition(rejected["id"], "rejected", "po", "closed", force=True)
    blocked = s.create_task(title="blocked one", type_="defect", problem="p", scope="src/", acceptance=["a"], goal="G1", created_by="po", role="developer", state="ready")
    s.transition(blocked["id"], "blocked", "dispatcher", "no way", force=True)
    done = s.create_task(title="done without a result", type_="defect", problem="p", scope="src/", acceptance=["a"], goal="G1", created_by="po", role="developer", state="ready")
    s.transition(done["id"], "done", "dispatcher", "closed", force=True)
    s.close()
    on_rejected = _task(p, "developer", "waits for a rejected task", depends_on=[rejected["id"]])
    on_missing = _task(p, "designer", "waits for a task that does not exist", depends_on=["T-9999"])
    on_blocked = _task(p, "developer", "waits for a blocked task", depends_on=[blocked["id"]])
    on_done = _task(p, "game-designer", "waits for a done task without a result", depends_on=[done["id"]])
    a = _task(p, "developer", "circle a")
    b = _task(p, "developer", "circle b", depends_on=[a])
    s = Store(p.dir)
    ta = s.task(a); ta["depends_on"] = [b]; s.save_task(ta)
    s.close()
    free = _task(p, "developer", "nothing in its way")
    r = LaneRunner()
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, PHASES)
    cyc.store.close()
    assert violations(cyc, p, res) == []
    for t in (on_rejected, on_missing, on_blocked, on_done, a, b):
        assert _state(p, t)["state"] == "ready"                       # none of them ran
    assert _state(p, free)["state"] != "ready"
    assert r.calls.count("developer") == 1 and "designer" not in r.calls and "game-designer" not in r.calls


@BOTH
def test_3_a_task_that_is_ready_again_but_still_cannot_start(tmp_path: Path, name: str):
    """№14: the role asked, the task was put back to `ready` with its question still open."""
    st, p = _make(tmp_path, name)
    asks, plain = _task(p, "developer", "asks first"), _task(p, "developer", "plain")
    r = LaneRunner()

    def dev(cwd: Path, n: int):
        if cwd.name == asks:
            return {"status": "blocked", "summary": "s", "changes": [], "how_to_verify": [], "self_check": [], "question": "where is the text of OBS-1?"}
        s = Store(p.dir)                                               # while the other task runs, the first is moved back by hand
        t = s.task(asks)
        if t and t.get("state") in ("blocked", "waiting_owner"):
            s.transition(asks, "ready", "operator", "moved back, the question stays open", force=True)
        s.close()
        _commit(cwd, f"src/part-{cwd.name}.ts", "part\n")
    r.work["developer"] = dev
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, PHASES)
    cyc.store.close()
    assert violations(cyc, p, res) == []
    # L-10: the operator's move back to `ready` is a decision — it closes the question it was waiting on, so the task may run
    # again (in this cycle or the next, as the seats fall); it is never ready with an open question
    assert [c.name for c in r.cwds["developer"]].count(asks) in (1, 2)
    s = Store(p.dir)
    t = s.task(asks)
    moved = any("moved back" in str(h.get("note")) for h in t.get("history") or [])
    if moved:
        assert any(q["state"] == "expired" and "decided by operator" in str(q.get("closed_because")) for q in s.questions())
    held = {b for q in s.questions(["open"]) for b in q.get("blocks") or []}
    assert not (t["state"] in ("ready", "in_progress") and asks in held), "a task in work with an open question holding it"
    s.close()


@BOTH
def test_4_runs_that_fail_each_in_its_own_way(tmp_path: Path, name: str):
    st, p = _make(tmp_path, name)
    cap, slow = _task(p, "developer", "hits its cap"), _task(p, "developer", "runs out of time")
    silent = _task(p, "game-designer", "no answer")
    broken = _task(p, "designer", "the dispatcher's code raises")
    fine = _task(p, "analyst", "goes through")
    r = LaneRunner()

    def dev(cwd: Path, n: int):
        if cwd.name == cap:
            return RunResult(False, None, None, 3.0, 40, "error_max_budget_usd: the run reached its cap", duration_s=60.0)
        return _killed()

    def gd(cwd: Path, n: int):
        return RunResult(False, None, None, 0.2, 3, "no structured answer", duration_s=30.0)

    def des(cwd: Path, n: int):
        raise RuntimeError("the designer lane broke")
    r.work.update({"developer": dev, "game-designer": gd, "designer": des})
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, PHASES)
    cyc.store.close()
    bad = violations(cyc, p, res)
    assert bad == []
    assert _state(p, broken)["state"] == "ready" and _state(p, broken)["crashes"] == 1 and _state(p, broken)["not_before"]
    assert _state(p, fine)["state"] not in ("ready", "in_progress")
    split = [e["subject"] for e in _events(p, "task.budget_split")]
    assert split == [cap] and [c.name for c in r.cwds["developer"]].count(cap) == 1      # И11: one run at the cap, then the PO splits it
    for t in (cap, slow, silent):
        assert _state(p, t)["state"] in ("ready", "in_progress", "blocked")      # each has a way on: the next run, or the PO


def test_4b_after_three_crashes_the_po_is_asked_and_his_answer_puts_the_task_back(tmp_path: Path, monkeypatch):
    import team.cycle as cycle_mod
    monkeypatch.setattr(cycle_mod, "CRASH_RETRY_MIN", 0)             # the pause between two tries is not what is tested here
    st, p = _make(tmp_path, "game")
    broken = _task(p, "designer", "the dispatcher's code raises every time")
    for i in range(3):
        r = LaneRunner()
        r.work["designer"] = lambda cwd, n: (_ for _ in ()).throw(RuntimeError("broke"))
        cyc = Cycle(st, p, r, f"c{i}")
        res = run_cycle(cyc, PHASES)
        cyc.store.close()
        assert violations(cyc, p, res) == []
    t = _state(p, broken)
    assert t["state"] == "blocked" and t["crashes"] == 3
    s = Store(p.dir)
    q = [x for x in s.questions(["open"]) if broken in (x.get("blocks") or [])]
    assert len(q) == 1 and q[0]["to"] == "po"
    s.answer(q[0]["id"], "retry", "po")
    assert s.task(broken)["state"] == "ready"
    s.close()


@BOTH
def test_5_a_cycle_across_midnight_utc(tmp_path: Path, name: str, monkeypatch):
    """№11: what the day had spent before the cycle must not be subtracted from the cycle that ends on the next day."""
    st, p = _make(tmp_path, name)
    _task(p, "developer", "runs over midnight")
    s = Store(p.dir)
    s.book_spend("earlier-today-run", "developer", 5.0, True)
    s.close()
    shift = {"days": 0}

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(days=shift["days"])
    monkeypatch.setattr(store_mod, "datetime", Clock)
    r = LaneRunner()

    def dev(cwd: Path, n: int):
        shift["days"] = 1                                              # the run ends after midnight
        _commit(cwd, "src/late.ts", "late\n")
    r.work["developer"] = dev
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, PHASES)
    cyc.store.close()
    assert violations(cyc, p, res) == []
    assert res["spent_usd"] > 0


# ------------------------------------------------------------------ batch 1 of the audit's defects (27.11): И6, И8, И9, И10

LONG = "The work is in the repository; the report names every file that changed and how each acceptance criterion can be checked by hand."


@BOTH
def test_6_a_role_without_a_seat_and_a_role_alias(tmp_path: Path, name: str):
    """№2 (26.11): a task for a role that has no seat lay three hours and nothing said why."""
    st, p = _make(tmp_path, name)
    alias = _task(p, "artist", "for the designer under its other name")
    lost = _task(p, "sound", "for a role nobody seats")
    r = LaneRunner()
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, PHASES)
    cyc.store.close()
    assert violations(cyc, p, res, r) == []
    assert _state(p, alias)["state"] != "ready" and r.calls.count("designer") == 1       # the alias is the designer's task
    assert _state(p, lost)["state"] == "ready"
    if name == "game":
        left = [x for e in _events(p, "execute.left") for x in e["detail"]["tasks"]]
        assert [x["task"] for x in left] == [lost] and "has no seat" in left[0]["why"]


@BOTH
def test_7_an_answer_in_mid_cycle_and_a_free_seat(tmp_path: Path, name: str):
    """№8 (27.11, T-0624): answered at 08:58, its seat free from 09:10, taken by the next cycle near 09:50."""
    st, p = _make(tmp_path, name)
    asks, other = _task(p, "developer", "asks first"), _task(p, "designer", "runs meanwhile")
    r = LaneRunner()

    def dev(cwd: Path, n: int):
        if r.cwds["developer"].count(cwd) == 1 and cwd.name == asks and not getattr(dev, "asked", False):
            dev.asked = True
            return {"status": "needs_context", "summary": "s", "changes": [], "how_to_verify": [], "self_check": [], "missing": ["the text of OBS-2063"],
                    "question": "what does OBS-2063 say?"}
        _commit(cwd, f"src/part-{cwd.name}.ts", "part\n")

    def des(cwd: Path, n: int):
        s = Store(p.dir)                                               # while the designer works, the question is answered
        for _ in range(100):
            qs = s.questions(["open"])
            if qs:
                for q in qs:
                    s.answer(q["id"], "OBS-2063: the label is cut on a narrow screen", "po")
                break
            import time as _t
            _t.sleep(0.05)
        s.close()
        _commit(cwd, "DESIGN.md", "design\n")
    r.work.update({"developer": dev, "designer": des})
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, PHASES)
    cyc.store.close()
    assert violations(cyc, p, res, r) == []
    runs = [c.name for c in r.cwds["developer"]].count(asks)
    assert runs == 2 and _state(p, asks)["state"] != "ready"       # taken again in the same cycle, with the answer
    assert "the label is cut on a narrow screen" in r.prompts["developer"][-1]


def _game_backlog(p, devs: int = 6, gds: int = 4) -> None:
    for i in range(devs):
        _task(p, "developer", f"dev {i}")
    for i in range(gds):
        _task(p, "game-designer", f"rules {i}")
    _task(p, "designer", "the one designer task")
    _task(p, "analyst", "the one analyst task")


def test_8_every_role_with_a_ready_task_runs_in_the_first_round(tmp_path: Path):
    """№10 (27.11): three developers and two game designers took the slots; the one designer waited for the whole cycle.
    The game's seats 3+2+1+1+1, six run slots, two kept for the reviews: four executors at once."""
    st, p = _make(tmp_path, "game")
    _game_backlog(p)
    r = LaneRunner(wait_peak=4)                                        # no run returns before four are going at once
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, ["execute"])
    cyc.store.close()
    assert violations(cyc, p, res, r) == [] and not r.waited_out
    first = [role for role, _, _ in sorted(r.spans, key=lambda x: x[1])][:4]
    assert sorted(first) == ["analyst", "designer", "developer", "game-designer"], first      # И9: one of each role before a second of any


@BOTH
def test_9_reviews_and_the_po_beside_busy_seats(tmp_path: Path, name: str):
    """№15, №16 (27.11): six seat lanes held all six slots — reviews waited 10–56 minutes, the PO 499–601 s."""
    st, p = _make(tmp_path, name)
    s = Store(p.dir)
    released = []
    for i in range(3):
        t = s.create_task(title=f"merged {i}", type_="defect", problem="p", scope="src/", acceptance=["works"], goal="G1", created_by="po",
                          role="developer", state="ready")
        s.transition(t["id"], "released", "dispatcher", "merged", force=True, released_at="2020-01-01T00:00:00+00:00",
                     released_sha=__import__("team.gitops", fromlist=["head"]).head(p.repo_dir), results=[{"status": "done", "summary": LONG}])
        released.append(t["id"])
    s.close()
    _game_backlog(p)
    r = LaneRunner(sleep=0.15)
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, ["review", "triage", "execute"])
    cyc.store.close()
    assert violations(cyc, p, res, r) == []                            # И10: executors within their share; the PO did not wait
    assert all(_state(p, t)["state"] == "accepted" for t in released)
    checks = [a for role, a, b in r.spans if role in ("reviewer", "tester")]
    last_exec_end = max(b for role, a, b in r.spans if role in ("developer", "game-designer", "designer", "analyst"))
    # the three tasks merged before the cycle were reviewed while the seats were still at work (with `review_in_cycle`
    # the tasks merged IN the cycle are reviewed in it as well: more than three reviews)
    assert len(checks) >= 3 and sorted(checks)[2] < last_exec_end



# ------------------------------------------------------------------ batch 2 (27.11): И7, И11–И14

@BOTH
def test_10_the_days_cap_is_used_up_with_ten_tasks_ready(tmp_path: Path, name: str):
    """№19 (24.11): with the cap of the day used up, every cycle walked all 26 ready tasks ready → in_progress → ready."""
    st = _settings(tmp_path, C._merge(SETTINGS[name], {"budget": {"max_usd_per_product_per_day": 1.0, "max_usd_per_run": 0.5, "min_usd_per_run": 0.3}}))
    p = _product(st)
    ids = [_task(p, "developer", f"task {i}") for i in range(10)]
    r = LaneRunner(cost=None)                                          # every run spends its whole cap of $0.5: two fill the day
    r.work["developer"] = lambda cwd, n: _commit(cwd, f"src/part-{cwd.name}.ts", "part\n")
    for i in range(2):
        if i:
            __import__("time").sleep(1.1)                              # the events carry whole seconds: the second cycle must not share one with the first
        cyc = Cycle(st, p, r, f"c{i}")
        res = run_cycle(cyc, ["execute"])
        cyc.store.close()
        assert violations(cyc, p, res, r) == []                        # И14 and И5 in both cycles
    assert len(r.calls) == 2
    untouched = [t for t in ids if not [h for h in _state(p, t)["history"] if h.get("to") == "in_progress"]]
    assert len(untouched) >= 5, untouched                              # half of the ten were never walked through in_progress; the rest once at most (И14)


@BOTH
def test_11_a_task_left_in_progress_by_a_cycle_that_is_gone(tmp_path: Path, name: str):
    """№24 (27.11, T-0572): the cycle that held the task was cut short; the task stayed `in_progress` for a run nobody runs."""
    st, p = _make(tmp_path, name)
    orphan = _task(p, "developer", "its cycle is gone")
    s = Store(p.dir)
    s.transition(orphan, "claimed", "dispatcher", "old-exec", assignee_run=f"c0-exec-{orphan}")
    s.transition(orphan, "in_progress", "dispatcher", "started", assignee_run=f"c0-exec-{orphan}")
    s.close()
    r = LaneRunner()
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, PHASES)
    cyc.store.close()
    bad = violations(cyc, p, res, r)
    assert bad == []
    assert [e["subject"] for e in _events(p, "task.run_orphaned")] == [orphan]
    assert r.calls.count("developer") == 1 and _state(p, orphan)["state"] in ("released", "accepted", "done")


@BOTH
def test_11b_a_dead_runs_lease_does_not_hold_the_task(tmp_path: Path, name: str):
    """04.12 (ai-battles): the cycle 1920 died on a full disk; five tasks kept the 2-hour leases of its runs and every later
    cycle said «a run holds it» (T-1595, the last task before the CrazyGames build)."""
    st, p = _make(tmp_path, name)
    orphan = _task(p, "developer", "its cycle died with the lease on")
    s = Store(p.dir)
    s.transition(orphan, "claimed", "dispatcher", "old-exec", assignee_run=f"c0-exec-{orphan}")
    s.transition(orphan, "in_progress", "dispatcher", "started", assignee_run=f"c0-exec-{orphan}")
    assert s.claim(orphan, "developer", f"c0-exec-{orphan}")
    s.cycle_start("c0")                                                # it started and died: no `finished`
    s.close()
    r = LaneRunner()
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, PHASES)
    cyc.store.close()
    assert [e["subject"] for e in _events(p, "task.lease_dead")] == [orphan]
    assert r.calls.count("developer") == 1 and _state(p, orphan)["state"] in ("released", "accepted", "done")


@BOTH
def test_12_the_review_gives_up_on_a_task(tmp_path: Path, name: str):
    """№21: failed twice — the PO's question was bound to nothing, his answer moved no task (T-0119, T-0201, T-0313)."""
    from test_parallel_lanes import FAIL, _released
    st, p = _make(tmp_path, name)
    tid = _released(p)
    s = Store(p.dir)
    t = s.task(tid); t["review_fails"] = 1; s.save_task(t)
    s.close()
    r = LaneRunner()
    r.answers["reviewer"] = dict(FAIL); r.answers["tester"] = dict(FAIL)
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, ["review", "execute"])
    cyc.store.close()
    assert violations(cyc, p, res, r) == []                            # И7 on the game's settings
    s = Store(p.dir)
    q = [x for x in s.questions(["open"]) if tid in (x.get("blocks") or [])]      # L-06: the rollback question is apart
    assert s.task(tid)["state"] == "blocked" and len(q) == 1
    assert q[0].get("blocks") == [tid]
    s.close()


@BOTH
def test_13_dependencies_that_are_finished_without_a_result_or_go_in_a_circle(tmp_path: Path, name: str):
    """№28: a dependency that is `done` with a one-word result never counts as met, and nothing said so."""
    st, p = _make(tmp_path, name)
    s = Store(p.dir)
    done = s.create_task(title="done with a stub", type_="defect", problem="p", scope="src/", acceptance=["a"], goal="G1", created_by="po", role="developer", state="ready")
    s.transition(done["id"], "done", "dispatcher", "closed", force=True, results=[{"status": "done", "summary": "done"}])
    s.close()
    on_stub = _task(p, "developer", "waits for a result that will never come", depends_on=[done["id"]])
    a = _task(p, "designer", "circle a")
    b = _task(p, "designer", "circle b", depends_on=[a])
    s = Store(p.dir)
    ta = s.task(a); ta["depends_on"] = [b]; s.save_task(ta)
    s.close()
    cyc = Cycle(st, p, LaneRunner(), "c1")
    res = run_cycle(cyc, PHASES)
    cyc.store.close()
    assert violations(cyc, p, res) == []
    told = sorted(e["subject"] for e in _events(p, "task.dependency_dead"))
    assert told == (sorted([on_stub, a, b]) )



# ------------------------------------------------------------------ load, pack 2 (27–28.11): the review inside the cycle

@BOTH
def test_14_a_task_merged_in_the_cycle_is_reviewed_in_the_same_cycle(tmp_path: Path, name: str):
    """27.11: 27 of the 60 minutes from «merged» to «accepted» were the wait for the review phase of the NEXT cycle.
    Two developer tasks; the first is merged while the second still runs — its review must not wait for the next cycle."""
    st, p = _make(tmp_path, name)
    first, second = _task(p, "developer", "merged early"), _task(p, "developer", "still running")
    r = LaneRunner()
    import time as _t

    def dev(cwd: Path, n: int):
        if cwd.name == second:
            _t.sleep(1.0)
        _commit(cwd, f"src/part-{cwd.name}.ts", "part\n")
    r.work["developer"] = dev
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, ["review", "execute"])
    cyc.store.close()
    assert violations(cyc, p, res, r) == []
    assert _state(p, first)["state"] == "accepted" and _state(p, second)["state"] == "accepted"      # both, in the cycle that merged them
    assert sum(e["detail"]["lanes"] for e in _events(p, "review.in_cycle")) == 2
    reviews = [a for role, a, b in r.spans if role in ("reviewer", "tester")]
    assert len(reviews) == 2                                       # one review per task and cycle


@BOTH
def test_15_a_task_that_answers_partial_every_time_with_new_words(tmp_path: Path, name: str):
    """28.11, pokerbr К4 (seven designer runs of one task in two hours) and К1 (three partial runs of T-0038): every
    partial said something new, so «the same partial twice» never fired. New version (L-03): every run adds a commit, so
    the task moves; what stops it is the limit of runs in the epoch (5): a question to the PO bound to it."""
    st, p = _make(tmp_path, name)
    tid = _task(p, "designer", "needs a browser the seat does not have")
    runs = 0
    for i in range(7):
        r = LaneRunner()

        def des(cwd: Path, n: int, i=i):
            _commit(cwd, f"DESIGN-part-{i}-{n}.md", "another part\n")      # every run adds something: only the COUNT stops it (scenario 20 is
            return {"status": "partial", "summary": f"cycle {i} run {n}: drew another part, could not look at it in a browser", "changes": [],  # the idle twin)
                    "how_to_verify": [], "self_check": [{"criterion": "works", "met": False, "evidence": ""}]}
        r.work["designer"] = des
        cyc = Cycle(st, p, r, f"c{i}")
        res = run_cycle(cyc, ["execute"])
        cyc.store.close()
        assert violations(cyc, p, res) == []
        runs += r.calls.count("designer")
    t = _state(p, tid)
    limited = _events(p, "task.run_limit")
    assert runs == 5 and t["state"] == "blocked" and "5 runs in this epoch" in t["history"][-2]["note"] + t["history"][-1]["note"]
    assert len(limited) == 1 and limited[0]["subject"] == tid and limited[0]["detail"]["runs"] == 5
    assert _events(p, "task.partial_limit") == []
    s = Store(p.dir)
    q = [x for x in s.questions(["open"]) if tid in (x.get("blocks") or [])]
    s.close()
    assert len(q) == 1 and q[0]["to"] == "po" and "used 5 runs" in q[0]["question"]


@BOTH
def test_16_a_question_to_the_owner_reaches_the_owners_channel_once(tmp_path: Path, name: str):
    """28.11, pokerbr К7: a question to the owner lay in the store and reached nobody until the digest was read. With
    `cycle.escalation.owner_ping` each one is a line in the owner's channel — once, at most five per look."""
    st, p = _make(tmp_path, name)
    s = Store(p.dir)
    first = s.ask(from_="po", to="owner", question="Which domain does the site get?")["id"]
    s.ask(from_="developer", to="po", question="Not for the owner: which file holds the copy?")
    s.close()
    for i in range(2):
        cyc = Cycle(st, p, LaneRunner(), f"c{i}")
        res = run_cycle(cyc, ["measure"])
        cyc.store.close()
        assert violations(cyc, p, res) == []
    told = [e["detail"]["text"] for e in _events(p, "owner.told") if "вопрос владельцу" in e["detail"]["text"]]
    assert len(told) == 1 and first in told[0] and "Which domain" in told[0] and f"team answer {p.slug} {first}" in told[0]
    s = Store(p.dir)
    assert [q for q in s.questions(["open"]) if q["id"] == first][0]["told"]
    more = [s.ask(from_="po", to="owner", question=f"Question number {k} of the night?")["id"] for k in range(7)]
    s.close()
    cyc = Cycle(st, p, LaneRunner(), "c2")
    run_cycle(cyc, ["measure"])                 # one look before the phases and one after `measure`: five, then the last two
    cyc.store.close()
    told = [e["detail"]["text"] for e in _events(p, "owner.told") if "Question number" in e["detail"]["text"]]
    assert len(told) == 7 and all(any(q in t for t in told) for q in more)
    assert sum("Ещё вопросов без ответа: 2." in t for t in told) == 1


@BOTH
def test_17_a_task_the_operator_took_is_left_alone(tmp_path: Path, name: str):
    """28.11, pokerbr К8: the operator moved a task by hand and the machine reviewed and replanned it all the same. With
    `cycle.escalation.operator_hold` a task taken with `team task <product> take` gets no seat, no review and no PO
    action until `give`, and the cycle says why it stands."""
    st, p = _make(tmp_path, name)
    held, free = _task(p, "developer", "the operator works on it by hand"), _task(p, "developer", "nobody holds it")
    merged = _task(p, "developer", "merged, then taken before its review")
    s = Store(p.dir)
    s.hold_task(held, "operator", "checking the deploy by hand")
    s.close()
    r = LaneRunner()

    def dev(cwd: Path, n: int):
        if cwd.name == merged:
            s2 = Store(p.dir)
            s2.hold_task(merged, "operator")
            s2.close()
        _commit(cwd, f"src/part-{cwd.name}.ts", "part\n")
    r.work["developer"] = dev
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, ["review", "execute"])
    cyc._apply_po({"close_tasks": [{"task_id": held, "reason": "looks stale"}], "reprioritize": [{"task_id": held, "priority": "P0", "reason": "x"}]}, [])
    cyc.store.close()
    assert violations(cyc, p, res, r) == []
    ran = [c.name for c in r.cwds.get("developer", [])]
    assert free in ran and _state(p, free)["state"] != "ready"
    t = _state(p, held)
    assert held not in ran and t["state"] == "ready" and t["priority"] == "P2" and t["held_by"] == "operator"
    left = [x for e in _events(p, "execute.left") for x in e["detail"]["tasks"] if x["task"] == held]
    assert left and "the operator holds it (operator)" in left[-1]["why"]
    assert _state(p, merged)["state"] == "released" and r.calls.count("reviewer") + r.calls.count("tester") == 1      # only the free one
    s = Store(p.dir)
    s.give_task(held, "operator", "done by hand")
    s.give_task(merged, "operator")
    s.close()
    assert sorted(e["subject"] for e in _events(p, "task.given")) == sorted([held, merged])
    r2 = LaneRunner()
    r2.work["developer"] = dev
    cyc = Cycle(st, p, r2, "c2")
    res = run_cycle(cyc, ["review", "execute"])
    cyc.store.close()
    assert violations(cyc, p, res, r2) == []
    assert held in [c.name for c in r2.cwds.get("developer", [])] and "held_by" not in _state(p, held)


@BOTH
def test_18_a_tester_task_that_is_not_a_load_task(tmp_path: Path, name: str):
    """28.11, found by the toy product's set (its S13): a «open the page and look at three elements» task of type `quality`
    for the tester went into the load run and was closed as done. With `cycle.guards.tester_load_only` it is blocked with
    a question to the PO; a `load` task goes its way as before."""
    import copy
    cfg = copy.deepcopy(SETTINGS[name])
    cfg.setdefault("cycle", {}).setdefault("execute_slots", dict(SLOTS))["tester"] = 1
    st = _settings(tmp_path, cfg)
    p = _product(st)
    look = _task(p, "tester", "open the page and look at three elements")
    s = Store(p.dir)
    t = s.task(look); t["type"] = "quality"; s.save_task(t)
    s.close()
    r = LaneRunner()
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, ["execute"])
    cyc.store.close()
    assert violations(cyc, p, res) == []
    assert _state(p, look)["state"] == "blocked" and "tester" not in r.calls
    assert [e["subject"] for e in _events(p, "task.tester_not_load")] == [look] and _events(p, "playtest.started") == []
    s = Store(p.dir)
    q = [x for x in s.questions(["open"]) if look in (x.get("blocks") or [])]
    s.close()
    assert len(q) == 1 and q[0]["to"] == "po" and "executes only `load` tasks" in q[0]["question"]


def test_19_a_task_that_failed_twice_in_a_cycle_is_not_missing_a_run(tmp_path: Path):
    """Found by the lifecycle table (28.11): the first run of a task returns no answer, the seat takes it again
    (`retake_max` 1), the second run is ended by a signal, the task is `ready` again and nobody takes it a third time —
    that is the limit of the cycle, not «a startable task and a free seat without a run» (И8)."""
    st, p = _make(tmp_path, "game")
    tid = _task(p, "developer", "fails twice")
    r = LaneRunner()

    def dev(cwd: Path, n: int):
        if n == 1:
            return RunResult(False, None, None, 0.2, 3, "no structured answer", duration_s=5.0)
        return RunResult(False, None, None, 0.2, 3, "no result event (exit 143): ", duration_s=5.0)
    r.work["developer"] = dev
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, PHASES)
    cyc.store.close()
    assert r.calls.count("developer") == 2 and _state(p, tid)["state"] == "ready" and cyc._handled[tid] == 2
    assert violations(cyc, p, res, r) == []


@BOTH
def test_20_a_partial_twice_with_the_same_criterion_unmet(tmp_path: Path, name: str):
    """29.11, ai-battles T-0962: a designer's task, five runs of 20 seconds in eight hours, each «partial» with the same
    criterion unmet («an observation is filed for the developer»: the role had no way to see it was) and a summary that
    differed by a commit hash — so «the same partial twice» never fired, and a task of the tower waited behind it.
    New version (L-03): the words are not compared; the first run met a criterion (progress), the next three moved
    nothing (no commit, no more criteria met) — three runs without progress block it with a question to the PO."""
    st, p = _make(tmp_path, name)
    tid = _task(p, "designer", "restate the panel for the 189-px card")
    runs = 0
    for i in range(5):
        r = LaneRunner()

        def des(cwd: Path, n: int, i=i):
            return {"status": "partial", "summary": f"DESIGN.md is restated and committed (HEAD {i}c1feb4{n}). One criterion is left.", "changes": [],
                    "how_to_verify": [], "proposals": ["PO, file as developer observation: the boxes that differ"],
                    "self_check": [{"criterion": "the table is at three sizes", "met": True, "evidence": "seen"},
                                   {"criterion": "differing boxes listed and " + ("developer " if i % 2 else "") + "observation filed", "met": False, "evidence": ""}]}
        r.work["designer"] = des
        cyc = Cycle(st, p, r, f"c{i}")
        res = run_cycle(cyc, ["execute"])
        cyc.store.close()
        assert violations(cyc, p, res) == []
        runs += r.calls.count("designer")
    t = _state(p, tid)
    assert runs == 4 and t["state"] == "blocked" and t["results"][-1]["no_new_commit"] is True
    ev = _events(p, "task.stuck")
    assert len(ev) == 1 and ev[0]["subject"] == tid and _events(p, "task.partial_same_unmet") == []
    s = Store(p.dir)
    q = [x for x in s.questions(["open"]) if tid in (x.get("blocks") or [])]
    s.close()
    assert len(q) == 1 and q[0]["to"] == "po" and "made no progress in 3 runs" in q[0]["question"]


def test_the_cards_say_that_proposals_are_filed_as_observations():
    """T-0962: the designer put the observation into `proposals` five times and five times marked «an observation is filed»
    unmet — nothing told it that the dispatcher files every entry."""
    roles = Path(__file__).resolve().parent.parent / "team" / "roles"
    for card in ("designer.md", "developer.md"):
        text = " ".join((roles / card).read_text(encoding="utf-8").split())
        assert "filed by the dispatcher as an observation for the PO" in text and "filed through `proposals`" in text, card


def test_20b_a_task_that_commits_on_every_partial_run_is_not_stuck_on_its_criterion(tmp_path: Path):
    """The other side of scenario 20 (T-0926, 29.11): the same criterion stays unmet, but every run adds a commit — the task
    moves on. New version (L-03): only the limit of 5 runs in the epoch stops it, not the criterion."""
    st, p = _make(tmp_path, "game")
    tid = _task(p, "developer", "three confirming runs left")
    runs = 0
    for i in range(2):
        r = LaneRunner()

        def dev(cwd: Path, n: int, i=i):
            _commit(cwd, f"src/step-{i}-{n}.ts", "step\n")
            return {"status": "partial", "summary": f"step {i}.{n} is committed; the confirming runs are left", "changes": ["src/"], "how_to_verify": [],
                    "self_check": [{"criterion": "three green runs in a row", "met": False, "evidence": ""}]}
        r.work["developer"] = dev
        cyc = Cycle(st, p, r, f"c{i}")
        res = run_cycle(cyc, ["execute"])
        cyc.store.close()
        assert violations(cyc, p, res) == []
        runs += r.calls.count("developer")
    assert runs == 2 and _state(p, tid)["state"] == "in_progress" and _events(p, "task.partial_same_unmet") == []


def _failed_three_times(p, tid: str) -> None:
    """Three failed runs of the developer on the task, an hour ago, and the dispatcher's «stuck» block after them."""
    s = Store(p.dir)
    t = s.task(tid)
    hour = (datetime.utcnow() - timedelta(hours=1)).strftime("%Y%m%dT%H%M")
    t["results"] = [{"status": "partial", "summary": f"step {i} not done", "run_id": f"{hour}-exec-{tid}"} for i in range(3)]
    s.save_task(t)
    s.transition(tid, "blocked", "dispatcher", "stuck: 3 failed attempts on this goal", force=True)
    s.close()


@BOTH
def test_l08_a_task_the_po_returned_after_three_failures_runs_again(tmp_path: Path, name: str):
    """L-08 (new version): the PO's answer opens a new epoch of the task; the failures of the old epoch do not stop it
    again before its role runs (hittheline T-0443: the operator's `--to ready` after three refused runs, re-blocked at once)."""
    st, p = _make(tmp_path, name)
    tid = _task(p, "developer", "failed three times, then the PO answered")
    _failed_three_times(p, tid)
    s = Store(p.dir)
    q = s.ask(from_="dispatcher", to="po", question=f"{tid} is stuck: retry, narrow or close?", task_id=tid)
    s.answer(q["id"], "retry: the source is fixed now", "po")
    t = s.task(tid)
    s.close()
    assert t["state"] == "ready" and (t.get("epoch") or {}).get("by") == "po"
    r = LaneRunner()
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, PHASES)
    cyc.store.close()
    assert violations(cyc, p, res, r) == []
    assert r.calls.count("developer") == 1 and _events(p, "task.replan_asked") == []


@BOTH
def test_l08_the_deputys_answer_opens_an_epoch_a_bounded_number_of_times(tmp_path: Path, name: str):
    """Н-1 (the second independent check of 07.12) replaced the plan's default «the deputy's answer is not a decision»: the
    deputy answers in the owner's place, so its answer opens an epoch — at most `store.DEPUTY_EPOCHS_MAX` times per task."""
    from team import store as S
    st, p = _make(tmp_path, name)
    tid = _task(p, "developer", "failed three times, the deputy answered")
    _failed_three_times(p, tid)
    s = Store(p.dir)
    q = s.ask(from_="dispatcher", to="owner", question=f"{tid} is stuck: what now?", task_id=tid)
    s.answer(q["id"], "try again", "deputy")
    assert (s.task(tid).get("epoch") or {}).get("by") == "deputy" and s.task(tid)["deputy_epochs"] == 1
    s.close()
    r = LaneRunner()
    cyc = Cycle(st, p, r, "c1")
    run_cycle(cyc, PHASES)
    cyc.store.close()
    assert r.calls.count("developer") == 1 and _events(p, "task.replan_asked") == []
    s = Store(p.dir)
    t = s.task(tid)
    t["deputy_epochs"] = S.DEPUTY_EPOCHS_MAX                 # the deputy has spent its epochs on this task
    if t["state"] != "blocked":
        s.save_task(t)
        s.transition(tid, "blocked", "dispatcher", "stuck again", force=True)
    else:
        s.save_task(t)
    n = (s.task(tid).get("epoch") or {}).get("n")
    q = s.ask(from_="dispatcher", to="owner", question=f"{tid} is stuck again: what now?", task_id=tid)
    s.answer(q["id"], "try again", "deputy")
    assert (s.task(tid).get("epoch") or {}).get("n") == n, "past the bound the deputy's answer opens no epoch"
    s.close()


def _waits_for_owner(p, title: str, hours: float) -> str:
    tid = _task(p, "designer", title)
    s = Store(p.dir)
    s.ask(from_="dispatcher", to="owner", question=f"{title}: which of the two?", task_id=tid)
    t = s.task(tid)
    assert t["state"] == "waiting_owner"
    then = (datetime.utcnow() - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    t["history"][-1]["ts"] = then
    s.save_task(t)
    s.close()
    return tid


@BOTH
def test_l08_a_task_waiting_for_the_owner_for_a_day_asks_the_po_about_each_dependent(tmp_path: Path, name: str):
    """L-08 (new version): a task that waits for the owner longer than a day does not hold its dependents in silence —
    the PO gets one question per dependent: rebuild its dependencies or wait. Before a day there is no such question."""
    st, p = _make(tmp_path, name)
    old = _waits_for_owner(p, "waits a day", 25)
    young = _waits_for_owner(p, "waits two hours", 2)
    a = _task(p, "developer", "dependent a", depends_on=[old])
    b = _task(p, "developer", "dependent b", depends_on=[old])
    c = _task(p, "developer", "dependent of the young one", depends_on=[young])
    for i in range(2):                                                  # a second cycle asks nothing new
        r = LaneRunner()
        cyc = Cycle(st, p, r, f"c{i}")
        res = run_cycle(cyc, PHASES)
        cyc.store.close()
        assert violations(cyc, p, res, r) == []
    s = Store(p.dir)
    qs = [q for q in s.questions(["open"]) if q.get("to") == "po" and old in str(q.get("question"))]
    s.close()
    about = sorted(t for q in qs for t in (a, b, c) if t in str(q.get("question")))
    assert about == sorted([a, b]) and len(qs) == 2
    assert [e["subject"] for e in _events(p, "task.dependency_waits_owner")] == sorted([a, b]) or \
        sorted(e["subject"] for e in _events(p, "task.dependency_waits_owner")) == sorted([a, b])
    for t in (a, b, c):
        assert _state(p, t)["state"] == "ready"                          # the question does not block the dependent


def _runs_over_cycles(st, p, work, cycles: int, phases=("execute",)) -> int:
    runs = 0
    for i in range(cycles):
        r = LaneRunner()
        r.work["developer"] = work
        cyc = Cycle(st, p, r, f"c{i}")
        res = run_cycle(cyc, list(phases))
        cyc.store.close()
        assert violations(cyc, p, res) == []
        runs += r.calls.count("developer")
    return runs


@BOTH
def test_l03a_three_partials_each_with_a_new_commit_are_not_stuck(tmp_path: Path, name: str):
    """L-03: a run that adds a commit moves the task. Three such partial runs are no failures — no replan, no block for
    «partial three times in a row» (the old `partial_limit`)."""
    st, p = _make(tmp_path, name)
    tid = _task(p, "developer", "a long task that moves every run")

    def dev(cwd: Path, n: int):
        _commit(cwd, f"src/part-{n}-{len(list(cwd.glob('src/*')))}.ts", "part\n")
        return {"status": "partial", "summary": "one more part is committed", "changes": ["src/"], "how_to_verify": [],
                "self_check": [{"criterion": "works", "met": False, "evidence": ""}]}
    runs = _runs_over_cycles(st, p, dev, 3)
    t = _state(p, tid)
    assert runs == 3 and t["state"] in ("ready", "in_progress")
    assert _events(p, "task.partial_limit") == [] and _events(p, "task.replan_asked") == []
    assert all(r.get("head_before") and r.get("head_after") and r["head_before"] != r["head_after"] for r in t["results"])


@BOTH
def test_l03b_three_stops_by_the_time_limit_with_only_a_wip_commit_go_to_a_replan(tmp_path: Path, name: str):
    """L-03: a run stopped by its time limit that left only the dispatcher's `wip:` commit did not move the task. Three of
    them are three failures: the PO replans; `cycle.max_continuations` is gone (each continuation is an ordinary run)."""
    st, p = _make(tmp_path, name)
    tid = _task(p, "developer", "never gets anywhere before the limit")

    def dev(cwd: Path, n: int):
        (cwd / f"scratch-{n}-{len(list(cwd.glob('scratch-*')))}.txt").write_text("half a thought\n", encoding="utf-8")
        return _killed()
    runs = _runs_over_cycles(st, p, dev, 5)
    t = _state(p, tid)
    assert runs == 3
    assert [e["subject"] for e in _events(p, "task.replan_asked")] == [tid]
    assert _events(p, "task.continuations_exhausted") == []
    assert all(r.get("wip") and r.get("stopped") == "timeout" for r in t["results"])


@BOTH
def test_l03c_three_git_fetch_aborts_in_a_row_ask_the_po_and_are_no_failure(tmp_path: Path, name: str, monkeypatch):
    """L-03 (hittheline 04.12, T-0443: «git fetch: Connection reset» three times — the task went to a replan as if its work
    had failed). An abort of the infrastructure is recorded and is not a failure; three of one kind in a row → the PO."""
    from team import gitops
    st, p = _make(tmp_path, name)
    tid = _task(p, "developer", "its checkout cannot be fetched")

    def broken(self, t):
        raise gitops.GitError("git fetch origin: fatal: unable to access 'https://github.com/x/y.git/': Connection reset by peer")
    monkeypatch.setattr(Cycle, "task_checkout", broken)
    for i in range(4):
        s = Store(p.dir)                                               # the retry pause (ABORT_RETRY_MIN) is over
        cur = s.task(tid)
        cur.pop("not_before", None)
        hour_ago = (datetime.utcnow() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        for h in cur.get("history") or []:                             # the earlier cycles were an hour ago, not this second
            h["ts"] = min(str(h.get("ts")), hour_ago)
        s.save_task(cur)
        s.close()
        r = LaneRunner()
        cyc = Cycle(st, p, r, f"c{i}")
        res = run_cycle(cyc, ["execute"])
        cyc.store.close()
        assert violations(cyc, p, res) == []
    t = _state(p, tid)
    assert [r.get("abort") for r in t["results"]] == ["git_fetch"] * 3
    assert _events(p, "task.replan_asked") == [] and [e["subject"] for e in _events(p, "task.aborts_in_a_row")] == [tid]
    s = Store(p.dir)
    q = [x for x in s.questions(["open"]) if tid in (x.get("blocks") or [])]
    s.close()
    assert t["state"] == "blocked" and len(q) == 1 and q[0]["to"] == "po" and "aborted by the infrastructure (git_fetch)" in q[0]["question"]


@BOTH
def test_l02_a_check_task_with_nothing_to_change_goes_to_the_review(tmp_path: Path, name: str):
    """L-02 (new version): a `check` task whose role reported «nothing to change» was accepted on its own self-check. Now
    it goes to the review like any other."""
    st, p = _make(tmp_path, name)
    tid = _task(p, "developer", "check: the footer link works")
    s = Store(p.dir)
    t = s.task(tid)
    t["type"] = "check"
    s.save_task(t)
    s.close()
    r = LaneRunner()
    r.work["developer"] = lambda cwd, n: {"status": "done", "summary": "checked: it works", "changes": [], "how_to_verify": [],
                                          "no_change_reason": "the link already answers 200",
                                          "self_check": [{"criterion": "the link answers 200", "met": True, "evidence": "curl: 200"}]}
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, ["execute"])
    cyc.store.close()
    assert violations(cyc, p, res) == []
    t = _state(p, tid)
    assert any(h["to"] == "review" for h in t["history"])                       # through the review …
    assert not any(h["to"] == "accepted" and h["actor"] == "dispatcher" for h in t["history"])    # … not accepted on its own word


@BOTH
def test_l17_a_p0_gets_the_seat_before_a_p3_that_came_back_from_its_review(tmp_path: Path, name: str):
    """L-17 (new version; T-1661, an urgent P0 waited behind started work): the order of execution is the priority first,
    and inside one priority the started task first — not «started first, whatever its priority»."""
    st, p = _make(tmp_path, name)
    low = _task(p, "developer", "P3 returned by its review", priority="P3")
    s = Store(p.dir)
    s.transition(low, "in_progress", "reviewer", "failed review: returned to work", force=True, assignee_run=None)
    s.close()
    urgent = _task(p, "developer", "P0 that came now", priority="P0")
    cyc = Cycle(st, p, LaneRunner(), "c1")
    order = [x["id"] for x in cyc.execute_candidates()]
    cyc.store.close()
    assert order.index(urgent) < order.index(low)


# ------------------------------------------------------------------ L-27: the queue is empty — the owner is asked

@BOTH
def test_l27_an_empty_queue_asks_the_owner_once_and_the_answer_wakes_the_po(tmp_path: Path, name: str):
    """Owner 06.12: «уточнять вопросом, если будет нечего делать». The developer has nothing ready and the PO cut nothing:
    one question to the owner «what next» (the deputy answers it after an hour, owner 08.12); a second triage with the
    question open asks nothing more; the answer goes to the PO's next prompt and wakes it."""
    st, p = _make(tmp_path, name)
    r = LaneRunner()
    for i in range(2):
        cyc = Cycle(st, p, r, f"c{i}")
        run_cycle(cyc, ["triage"])
        cyc.store.close()
    s = Store(p.dir)
    qs = [q for q in s.questions() if q.get("queue_empty")]
    assert len(qs) == 1 and qs[0]["to"] == "owner" and qs[0]["state"] == "open" and not s.tasks()
    s.answer(qs[0]["id"], "[decided] Next: the league table page from the list of functions.", "deputy")
    s.close()
    n = r.calls.count("po")
    cyc = Cycle(st, p, r, "c3")
    run_cycle(cyc, ["triage"])
    cyc.store.close()
    assert r.calls.count("po") == n + 1 and "the league table page from the list of functions" in r.prompts["po"][-1]
    s = Store(p.dir)
    assert next(q for q in s.questions() if q["id"] == qs[0]["id"]).get("handed")
    s.close()


@BOTH
def test_l27_every_empty_queue_after_an_answer_asks_again(tmp_path: Path, name: str):
    """С-1 (the third check of 08.12): the question «what next» had the same text every time, and `Store.ask` returned the
    answered one for 72 hours — one round for the whole race. Each round is a question of its own."""
    st, p = _make(tmp_path, name)
    r = LaneRunner()
    asked = []
    for rnd in range(3):
        cyc = Cycle(st, p, r, f"c{rnd}")
        run_cycle(cyc, ["triage"])
        cyc.store.close()
        s = Store(p.dir)
        open_q = [q for q in s.questions(["open"]) if q.get("queue_empty")]
        assert len(open_q) == 1, f"round {rnd}: no open question «what next»"
        asked.append(open_q[0]["id"])
        s.answer(open_q[0]["id"], f"[decided] Next: page {rnd}.", "deputy")
        s.close()
    assert len(set(asked)) == 3


@BOTH
def test_l27_while_the_question_is_open_an_idle_team_does_not_wake_the_po(tmp_path: Path, name: str):
    """The third check: an idle team woke the PO on Opus every cycle while «what next» waited for its answer."""
    st, p = _make(tmp_path, name)
    r = LaneRunner()
    for i in range(3):
        cyc = Cycle(st, p, r, f"c{i}")
        run_cycle(cyc, ["triage"])
        cyc.store.close()
    assert r.calls.count("po") == 1


@BOTH
def test_l27_the_answer_wakes_the_po_when_the_team_is_busy(tmp_path: Path, name: str):
    """The third check: the test only saw an idle team, where the PO is woken anyway."""
    st, p = _make(tmp_path, name)
    s = Store(p.dir)
    s.create_task(title="the designer is busy", type_="design", problem="p", scope="s", acceptance=["a"], goal="G1",
                  created_by="po", role="designer", state="in_progress")
    q = s.ask(from_="dispatcher", to="owner", blocks=[], question="what next? (test)")
    s.mark_question(q["id"], {"queue_empty": True})
    s.answer(q["id"], "[decided] Next: the cup page.", "deputy")
    s.close()
    r = LaneRunner()
    import team.cycle as cyc_mod
    cyc = Cycle(st, p, r, "c1")
    cyc.dev_idle_due = lambda now=None: False            # the developer's idle wake is not due: only the answer may wake the PO
    run_cycle(cyc, ["triage"])
    cyc.store.close()
    assert r.calls.count("po") == 1 and "the cup page" in r.prompts["po"][-1]
