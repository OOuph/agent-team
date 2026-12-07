"""The life cycle of a task, enumerated: every «situation × event» of tests/task_lifecycle.yaml against the code, the
invariants L1–L11 on every pair, and random sequences of events on two tasks and on whole cycles.

Why (owner 28.11): in one night the live team met a run of defects of one kind — holes in the life cycle of a task
(accepted → done read as a dead dependency, a seat taking a task its review lane held, «ready → ready is not allowed»,
refill closed by a run another process killed). Two audits and ~970 tests had not found them: the tests were written
for known cases. Here nothing is picked by hand: every situation × every event, as tests/lifecycle_model.py lists them.

What turns red and what it means:
  test_pair                the code no longer does what the table says for this pair. Meant? Run
                           `python3 tests/lifecycle_model.py --write`, read the diff of the table, commit it with the
                           change. Not meant? That is the defect.
  test_finding (xfail)     a known hole (tests/task_lifecycle_rules.yaml `findings`, docs/task-lifecycle.md). Strict: the
                           fix makes it pass, which fails the run until the finding is taken out of the rules.
  test_every_broken_…      a pair breaks an invariant and no finding names it: somebody has to look at it.
  test_random_*            a sequence of events led to a broken invariant that no known finding explains.

Proved to catch the defects of the night when they are put back (docs/task-lifecycle.md «Проверка на ночных дефектах»).
No network, no real runs: the stand-in runner of tests/test_parallel_lanes.py.
"""
from __future__ import annotations

import argparse
import logging
import random
import re
import time
from pathlib import Path
from typing import Any

import pytest

from team import cli
from team import cycle as cycle_mod
from team.store import TASK_TYPES

import lifecycle_model as M
from cycle_invariants import SETTINGS, run_cycle, violations
from test_parallel_lanes import LaneRunner

log = logging.getLogger("tests.lifecycle")

# ------------------------------------------------------------------ parameters
WALK_SEEDS = range(12)             # random sequences of store-level events per set of settings
CYCLE_SEEDS = range(3)             # random whole cycles per set of settings
CYCLES_PER_SEED = 3
RUN_OUTCOMES = ("done", "done", "no_commit", "question", "partial", "failed", "signalled", "killed", "over_budget")   # what a developer run may return
WIDE_EVENTS = ("orphan_sweep", "measure_close", "measure_analyst", "lease_expired")     # steps of the whole product, not of one task
OWN_FAILURE_RE = re.compile(r"^T-\d+: ")           # `flow.refill_closed` blamed on one task's run
REFILL_TASKS = 5                                   # developer tasks beside the one that breaks: more than the seat's three places
BOTH = pytest.mark.parametrize("name", sorted(SETTINGS))

RULES = M.load_rules()
TABLE = M.load_table()
SITUATIONS_SEEN = M.load_situations()
FINDINGS = M.findings_of_table(RULES, TABLE)
_seen: dict[str, dict[str, Any]] = {}              # pair → the cell observed in this test run

pytestmark = pytest.mark.nv                                   # the decided behaviour of the new version (D-4a)


def _observed(key: str, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    if key not in _seen:
        sit, event = key.split(" × ")
        _seen[key] = M.observe_pair(tmp_path_factory.mktemp("pair"), sit, event)
    return _seen[key]


# ------------------------------------------------------------------ 1. the table and the code agree, pair by pair

def test_the_table_lists_every_pair_and_nothing_else():
    want = {f"{s} × {e}" for s, e in M.pairs()}
    assert set(TABLE) == want, f"missing: {sorted(want - set(TABLE))[:5]}, extra: {sorted(set(TABLE) - want)[:5]} — run `python3 tests/lifecycle_model.py --write`"
    assert len(TABLE) >= 1300 and len(M.SITUATIONS) == 20


def test_the_document_is_the_table_and_the_rules_as_they_are_now():
    assert M.DOC_PATH.read_text(encoding="utf-8") == M.render_doc(RULES, TABLE, SITUATIONS_SEEN), \
        "docs/task-lifecycle.md is stale: run `python3 tests/lifecycle_model.py --doc`"


def test_every_state_of_the_store_is_a_situation_and_every_transition_of_the_table_is_tried():
    assert {s.state for s in M.SITUATIONS.values()} == set(M.TASK_STATES)
    moves = {e.name.split(":")[1] for e in M.EVENTS.values() if e.name.startswith("cli_move:")}
    assert moves == set(M.TASK_STATES)
    for frm, tos in M.TRANSITIONS.items():          # the operator's move without --force is exactly the transition table
        for sit, s in M.SITUATIONS.items():
            if s.state != frm:
                continue
            for to in M.TASK_STATES:
                cell = TABLE[f"{sit} × cli_move:{to}"]
                moved = cell["to"] == to and not cell["error"]
                if to == "review" and cell["error"] == "exit 2":
                    continue                        # pack 2: a move to review of a task with no merged commit is refused with a line
                assert moved == (to in tos), (sit, to, cell)


@pytest.mark.parametrize("key", sorted(TABLE))
def test_pair(key: str, tmp_path_factory: pytest.TempPathFactory):
    """The code does to a task in this situation what the table says this event does."""
    got = _observed(key, tmp_path_factory)
    assert got == TABLE[key], (f"{key}: the code and tests/task_lifecycle.yaml part.\n  table: {TABLE[key]}\n  code:  {got}\n"
                               "Meant → `python3 tests/lifecycle_model.py --write` and commit the diff; not meant → a defect.")


# ------------------------------------------------------------------ 2. the invariants on every pair

def test_every_broken_invariant_belongs_to_a_finding():
    loose = FINDINGS.get("", [])
    assert not loose, f"{len(loose)} broken invariant(s) no finding of tests/task_lifecycle_rules.yaml names: {loose[:8]}"
    known = set(RULES["findings"]) | set(RULES["other_findings"])
    assert set(FINDINGS) <= known


def test_every_finding_of_the_rules_is_still_in_the_table():
    """A finding the core has fixed must leave the rules: an entry nobody breaks any more hides the next one."""
    for fid in RULES["findings"]:
        assert FINDINGS.get(fid), f"{fid} matches no broken invariant of the table any more: take it out of tests/task_lifecycle_rules.yaml"


def _finding_params() -> list[Any]:
    out = []
    for fid, f in RULES["findings"].items():
        out.append(pytest.param(fid, marks=pytest.mark.xfail(strict=True, reason=f"{fid} ({f['severity']}): {f['title']}"), id=fid))
    return out


@pytest.mark.parametrize("fid", _finding_params())
def test_finding(fid: str, tmp_path_factory: pytest.TempPathFactory):
    """A known hole, written as the rule it breaks: no pair of this finding breaks its invariant. Red until the core is fixed."""
    still = []
    for key, inv in FINDINGS[fid]:
        if inv in _observed(key, tmp_path_factory)["breaks"]:
            still.append(f"{key}: {inv} ({M.INVARIANTS[inv]})")
    assert not still, f"{fid}: {len(still)} pair(s) still break an invariant, e.g. {still[:3]}"


def _situation_params() -> list[Any]:
    out = []
    for sit, seen in SITUATIONS_SEEN.items():
        marks = [pytest.mark.xfail(strict=True, reason="F-07: measured has no way out" if sit == "measured" else "F-05: blocked with no question and no addressee")] \
            if seen["breaks"] else []
        out.append(pytest.param(sit, marks=marks, id=sit))
    return out


@pytest.mark.parametrize("sit", _situation_params())
def test_no_situation_is_a_dead_end_by_itself(sit: str, tmp_path: Path):
    """L1, L2, L3, L7 for a task that simply stands in the situation: something will move it on."""
    w = M.World(tmp_path)
    try:
        tid = M.put(w, sit)
        seen = {"state": w.store.task(tid)["state"], "question": M.bound_questions(w, tid), "blocked_by": M.blocked_by_kind(w, w.store.task(tid)),
                "lease": M.has_lease(w, tid), "dependent": M.dependency_view(w, tid), "breaks": [b for b in M.broken(w, tid) if b in M.STATIC]}
        assert {k: v for k, v in seen.items() if k != "breaks"} == {k: v for k, v in SITUATIONS_SEEN[sit].items() if k != "breaks"}
        assert seen["breaks"] == [], f"{sit}: {M.exit_exists(w, w.store.task(tid))}"
    finally:
        w.close()


@BOTH
def test_a_task_accepted_or_merged_is_a_met_dependency_however_it_was_closed(name: str, tmp_path: Path):
    """L1 on both sets of settings, with a result that reads like a stub (28.11, T-0766: «F-0000 placeholder»)."""
    w = M.World(tmp_path, name)
    try:
        for sit in ("accepted", "measured", "done"):
            tid = M.put(w, sit)
            w.store.add_result(tid, {"run_id": "r", "status": "done", "summary": "placeholder"})
            assert M.dependency_view(w, tid) == "met", sit
            w.store.transition(tid, "done", "dispatcher", "no user metric of its own: closed without a measurement", force=True)
            assert M.dependency_view(w, tid) == "met" and M.broken(w, tid) == [], sit
        never = M.put(w, "ready")                   # closed with nothing behind it: this one is not a result
        w.store.transition(never, "done", "dispatcher", "closed", force=True)
        assert M.dependency_view(w, never) != "met"
    finally:
        w.close()


# ------------------------------------------------------------------ 3. the operator's command line (L4)

def _answer(w: M.World, qid: str) -> int:
    return int(cli.cmd_answer(w.st, argparse.Namespace(product=w.p.slug, id=qid, text="yes", by="owner", not_before=None)) or 0)


@pytest.mark.xfail(strict=True, reason="F-13 (low): an unknown id ends `team task move` and `team answer` with a traceback")
def test_an_unknown_id_is_refused_without_a_traceback(tmp_path: Path):
    w = M.World(tmp_path)
    try:
        problems = []
        try:
            rc = M.cli_task(w, "move", id="T-9999", to="ready")["rc"]
            if rc not in (2, 75):
                problems.append(f"move of an unknown task: exit {rc}")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"move of an unknown task: {type(exc).__name__}")
        try:
            if _answer(w, "Q-9999") not in (2, 75):
                problems.append("answer to an unknown question: exit 0")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"answer to an unknown question: {type(exc).__name__}")
        assert not problems, problems
    finally:
        w.close()


def test_what_the_commands_that_do_refuse_say(tmp_path: Path):
    """The refusals that are already right: an exit code, a line, the task untouched (`take` without the switch, `prio`
    of an unknown task, a move of a task a lane works on)."""
    w = M.World(tmp_path)
    try:
        tid = M.put(w, "ready")
        busy = M._cli_move_busy(w, tid)
        assert busy["rc"] == 75 and "not moved" in busy["msg"] and w.store.task(tid)["state"] == "ready"
        assert M.cli_task(w, "prio", id="T-9999", priority="P1")["rc"] == 2
        assert M.cli_task(w, "take", id="T-9999")["rc"] == 2 and M.cli_task(w, "give", id="T-9999")["rc"] == 2
    finally:
        w.close()


# ------------------------------------------------------------------ 4. role and type (L6)

def _dispatch(w: M.World, role: str, type_: str) -> str:
    """Which of the cycle's ways of executing a task `execute_task` takes for this role and type."""
    tid = M.put(w, "ready", role=role, type_=type_, title=f"{role} {type_}")
    cyc = w.cycle()
    took: list[str] = []
    try:
        for way in ("exec_developer", "exec_game_designer", "exec_tester", "exec_marketer", "exec_analyst_task"):
            setattr(cyc, way, lambda t, run_id, way=way, **kw: took.append(way + (":" + kw["role"] if kw.get("role") else "")) or True)
        cyc.execute_task(w.store.task(tid))
        return took[0] if took else w.store.task(tid)["state"]
    finally:
        cyc.store.close()


def test_the_role_alone_decides_how_a_task_is_executed(tmp_path: Path):
    """What is: the type of a task does not change the way it runs — with one exception since #599: on the set with every
    switch on (`cycle.guards.tester_load_only`), a `tester` task that is not a load task is blocked with a question to the
    PO instead of being sent into a load run; and since 02.12 a `tester` task of type `cjm` goes to the journeys check
    (`exec_cjm`), which on a product with `cycle.cjm` off rejects it: no journeys to play."""
    w = M.World(tmp_path)
    try:
        ways = {"developer": "exec_developer", "designer": "exec_developer:designer", "game-designer": "exec_game_designer",
                "tester": "exec_tester", "marketer": "exec_marketer", "analyst": "exec_analyst_task",
                "writer": "blocked"}                  # 30.11: the world's product has no `writer:` block — the task waits for the PO
        assert set(ways) == set(cycle_mod.EXEC_ROLES)
        for role, way in ways.items():
            for type_ in TASK_TYPES:
                want = "blocked" if role == "tester" and type_ not in cycle_mod.LOAD_TASK_TYPES else way
                if role == "tester" and type_ == "cjm":
                    want = "rejected"
                assert _dispatch(w, role, type_) == want, (role, type_)
        assert _dispatch(w, "reviewer", "defect") == "blocked"          # «unknown role»: found at the start of the run, not at creation
        t = w.store.create_task(title="a check", type_="check", problem="p", scope="s", acceptance=["a"], goal="G1", created_by="po")
        assert t["type"] == "feature"               # `check` is a type the code tests for (`exec_developer`) and the store cannot create
    finally:
        w.close()


@BOTH
def test_a_tester_task_that_is_not_a_load_task_waits_for_the_po_where_the_switch_is_on(name: str, tmp_path: Path):
    """The part of F-12 that #599 closed, behind `cycle.guards.tester_load_only`: with the switch the task is blocked with a
    question bound to it and breaks no invariant; without it (the defaults) it still goes into a load run."""
    w = M.World(tmp_path, name)
    try:
        assert _dispatch(w, "tester", "feature") == ("blocked" if w.p.guards_cfg["tester_load_only"] else "exec_tester")
        tid = w.store.tasks()[-1]["id"]
        if w.p.guards_cfg["tester_load_only"]:
            assert M.bound_questions(w, tid) == ["po"] and M.broken(w, tid) == []
    finally:
        w.close()


@pytest.mark.xfail(strict=True, reason="F-12 (low): a role nobody can run and a type that does not exist are accepted when a task is created")
def test_a_role_and_type_that_cannot_be_executed_are_refused_at_creation(tmp_path: Path):
    """What is left of F-12 after #599: nothing looks at the role and the type when a task is CREATED."""
    w = M.World(tmp_path)
    try:
        problems = []
        made = M.cli_task(w, "new", title="bogus type", type="bogus", role="developer")
        if made["rc"] == 0:
            problems.append(f"CLI: type `bogus` accepted and stored as `{w.store.task(made['msg'])['type']}`")
        cyc = w.cycle()
        try:
            for role, type_ in (("reviewer", "defect"), ("developer", "bogus")):
                before = len(w.store.tasks())
                cyc.apply_po({"decisions": [], "answers": [], "owner_questions": [], "digest_md": "ok", "ready_tasks": [
                    {"title": f"PO {role} {type_}", "type": type_, "problem": "p", "scope": "s", "acceptance": ["a"], "goal": "G1", "priority": "P2",
                     "size": "S", "role": role}]}, [])
                if len(w.store.tasks()) != before:
                    problems.append(f"PO: {role} + {type_} created ready as type `{w.store.tasks()[-1]['type']}`")
        finally:
            cyc.store.close()
        made = w.store.create_task(title="a check", type_="check", problem="p", scope="s", acceptance=["a"], goal="G1", created_by="po")
        if made["type"] != "check":
            problems.append(f"type `check`, which `exec_developer` tests for, cannot be created: stored as `{made['type']}`")
        assert not problems, problems
    finally:
        w.close()


@BOTH
def test_a_partial_result_that_goes_round_without_progress_ends_in_a_question_where_the_switch_is_on(name: str, tmp_path: Path):
    """ai-battles 29.11, T-0962: five partial results in eight hours, each with the same criterion unmet, no new commit and
    new words. L13: with `cycle.guards.partial_limit` the second such result blocks the task with a question to the PO;
    without it (the defaults) the task stays in work — known, and named in `defaults_known`."""
    w = M.World(tmp_path, name, git=True, over=M.EXECUTE_OVER)
    try:
        tid = M.put(w, "in_progress.partial")
        cell = M.observe(w, tid, M.EVENTS["execute_partial_no_progress"])
        assert cell["runs"] == 1
        if int(w.p.guards_cfg["partial_limit"]):
            assert cell["to"] == "blocked" and cell["question"] == ["po"] and "task.partial_same_unmet" in cell["events"] and cell["breaks"] == []
        else:
            assert cell["to"] == "in_progress" and cell["breaks"] == ["L13"]
            assert any(d["breaks"] == "L13" for d in RULES["defaults_known"])
    finally:
        w.close()


# ------------------------------------------------------------------ 5. one task's failure and the other seats (L5)

def _refill_after(w: M.World, designer_outcome: str) -> tuple[list[str], list[dict[str, Any]]]:
    """A designer task whose run ends as `designer_outcome`, beside more developer tasks than the developer seat has
    places. Returns the developer tasks still ready after the cycle and the `flow.refill_closed` events."""
    M.put(w, "ready", role="designer", type_="design", title="the designer's task")
    devs = [M.put(w, "ready", title=f"developer task {i}") for i in range(REFILL_TASKS)]
    r = LaneRunner(sleep=0.2)
    r.work["designer"] = M._dev(designer_outcome)
    cyc = w.cycle(r)
    try:
        try:
            run_cycle(cyc, ["execute"])
        except RuntimeError:
            pass
    finally:
        cyc.store.close()
    left = [t for t in devs if w.store.task(t)["state"] == "ready"]
    return left, [e for e in w.store.events(limit=10000) if e["kind"] == "flow.refill_closed"]


def test_a_run_another_process_killed_does_not_close_refill_for_the_other_seats(tmp_path: Path):
    """The night of 27.11 23:52: three runs died with exit 143, refill closed, three seats stood idle with forty tasks ready."""
    w = M.World(tmp_path, git=True, over=M.EXECUTE_OVER)
    try:
        left, closed = _refill_after(w, "signalled")
        assert left == [] and not [e for e in closed if OWN_FAILURE_RE.match(str((e["detail"] or {}).get("why")))], (left, closed)
    finally:
        w.close()


def test_one_task_that_raises_does_not_close_refill_for_the_other_seats(tmp_path: Path):
    w = M.World(tmp_path, git=True, over=M.EXECUTE_OVER)
    try:
        left, closed = _refill_after(w, "raises")
        assert left == [] and not [e for e in closed if OWN_FAILURE_RE.match(str((e["detail"] or {}).get("why")))], (left, closed)
    finally:
        w.close()


# ------------------------------------------------------------------ 6. random sequences of events, two tasks in a dependency

def _known(v: dict[str, Any], name: str = M.TABLE_SET) -> bool:
    """Is this broken invariant one of the findings (the same invariant, the same event, a situation of the same state)
    — or, on the default settings, one of the holes a switch of the game closes (`defaults_known`)?"""
    event = str(v["event"]).replace("(other task after) ", "")
    if name == "defaults":
        for d in RULES.get("defaults_known") or []:
            if d["breaks"] == v["inv"] and M.fnmatch.fnmatch(event, d["event"]) and d.get("from", v["to"]) in (v["from"], v["to"]):
                return True
    for sit, s in M.SITUATIONS.items():
        if s.state == v["from"] and M.finding_for(RULES, sit, event, v["inv"]):
            return True
    return False


@BOTH
@pytest.mark.parametrize("seed", WALK_SEEDS)
def test_random_sequences_of_events_break_nothing_new(name: str, seed: int, tmp_path: Path):
    """Two tasks, the second depends on the first; a random sequence of every store-level event on either. Every broken
    invariant on the way must be one of the known findings, and an event on one task must not move the other."""
    w = M.World(tmp_path, name)
    try:
        rng = random.Random(f"{name}-{seed}")
        found = M.random_walk(w, rng, M.FAST_EVENTS)
        new = [v for v in found if not _known(v, name) and not (v["inv"] == "L5" and v["event"] in WIDE_EVENTS)]
        assert not new, f"seed {seed} on `{name}`: {new[0]['inv']} ({M.INVARIANTS[new[0]['inv']]}) after {' → '.join(new[0]['path'])}; {len(new)} in all: {new[:3]}"
    finally:
        w.close()


@BOTH
@pytest.mark.parametrize("seed", WALK_SEEDS)
def test_without_the_operators_hand_only_the_known_holes_are_met(name: str, seed: int, tmp_path: Path):
    """The same walk with the machine's own events only (roles, PO, reviewer, dispatcher): what it meets is what the
    team can meet at night with nobody at the keyboard."""
    w = M.World(tmp_path, name)
    try:
        found = M.random_walk(w, random.Random(f"machine-{name}-{seed}"), M.MACHINE_EVENTS)
        new = [v for v in found if not _known(v, name) and not (v["inv"] == "L5" and v["event"] in WIDE_EVENTS)]
        assert not new, f"seed {seed} on `{name}`: {new[:3]}"
    finally:
        w.close()


# ------------------------------------------------------------------ 7. random whole cycles: three seats, a dependency, runs that end every way

@BOTH
@pytest.mark.parametrize("seed", CYCLE_SEEDS)
def test_random_cycles_keep_the_rules(name: str, seed: int, tmp_path: Path):
    """Three cycles of review, execute and measure on four tasks — two developer tasks in a dependency, a designer's, a
    game designer's — where every developer and designer run ends in a way drawn at random. After every cycle: the
    cycle's own rules (tests/cycle_invariants.py), no phase error, nobody's failure closed refill, the dependent task
    never ran before its support was merged or accepted, and no task is left where nothing will move it — except in
    the ways the findings already name."""
    w = M.World(tmp_path, name, git=True, over=M.EXECUTE_OVER)
    rng = random.Random(f"cycles-{name}-{seed}")
    try:
        a = M.put(w, "ready", title="the support")
        b = M.put(w, "ready", title="built on the support", depends_on=[a])
        others = [M.put(w, "ready", role="designer", type_="design", title="the screen"),
                  M.put(w, "ready", role="game-designer", type_="design", title="the rules")]
        drawn: list[str] = []

        def work(cwd: Path, n: int) -> Any:
            outcome = rng.choice(RUN_OUTCOMES)
            drawn.append(f"{cwd.name}:{outcome}")
            return M._dev(outcome)(cwd, n)

        for i in range(CYCLES_PER_SEED):
            r = LaneRunner()
            r.work["developer"] = r.work["designer"] = work
            cyc = w.cycle(r)
            try:
                res = run_cycle(cyc, ["review", "execute", "measure"])
            finally:
                cyc.store.close()
            where = f"seed {seed} on `{name}`, cycle {i + 1}, runs {drawn}"
            # И8 («a free seat and a startable task give a run») does not know `retake_max`: a task that ran and failed its
            # allowed number of times in this cycle is ready again and is rightly left for the next one
            bad = [v for v in violations(cyc, w.p, res, r) if not (v.startswith("И8: ") and v.split()[1] in cyc._handled)]
            assert bad == [], f"{where}: {bad}"
            events = w.store.events(limit=100000)
            assert not [e for e in events if e["kind"] == "phase.error"], where
            blamed = [e for e in events if e["kind"] == "flow.refill_closed" and OWN_FAILURE_RE.match(str((e["detail"] or {}).get("why")))]
            assert not blamed, f"{where}: refill closed for one task's own failure: {blamed}"
            ta, tb = w.store.task(a), w.store.task(b)
            if not cycle_mod.proven(ta):
                assert not tb.get("results") and tb["state"] == "ready", f"{where}: {b} ran before {a} was merged or accepted"
            for tid in (a, b, *others):
                t = w.store.task(tid)
                new = [inv for inv in M.broken(w, tid) if not _known({"inv": inv, "event": "execute_failed_3rd", "from": t["state"], "to": t["state"]}, name)]
                assert not new, f"{where}: {tid} ({t['state']}) breaks {new}: {M.exit_exists(w, t)}"
            time.sleep(1.05)                        # the next cycle is another moment: `violations` tells the cycles apart by whole seconds
    finally:
        w.close()
