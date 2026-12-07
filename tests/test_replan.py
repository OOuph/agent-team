"""Stuck goals (owner 11.11): failures counted over a chain of tasks → PO replans with 3 alternatives → probes →
a working probe goes back to the PO, none → the owner. Replays the Luz T-0117 → T-0130 shape without models."""
from __future__ import annotations

import pytest

from pathlib import Path

from team import replan
from team.cycle import Cycle
from team.runner import RunResult
from team.store import Store

from test_store_cycle import FakeRunner, _product, _settings


def _partial(n):
    return {"status": "partial", "summary": f"OMIE still 404 at 0{n}:11Z", "changes": [], "how_to_verify": [], "self_check": []}


def _alts(framing=True):
    return [{"title": f"alt {i}", "approach": f"approach {i}", "differs_from_tried": "another file",
             "changes_source_or_framing": framing and i == 0, "probe_check": f"fetch file {i} and compare the PT column"} for i in range(3)]


class ScriptRunner(FakeRunner):
    """Developer: partial with a timestamped summary (the repeated-partial guard does not see it as the same); probe 2 works."""

    def __init__(self, replans=None, reviewer_passes=True):
        super().__init__()
        self.replans = replans or []
        self.reviewer_passes = reviewer_passes

    def run(self, role, prompt, schema, *, cwd, **kw):
        self.calls.append(role)
        if role == "po":
            out = {"decisions": [], "answers": [], "owner_questions": [], "no_new_tasks": True, "digest_md": "ok", "ready_tasks": [],
                   "replans": self.replans}
        elif role == "developer" and "# PROBE" in prompt:
            works = "Probe 2/3" in prompt
            out = {"status": "done", "summary": "common file has the PT column" if works else "also 404", "changes": [], "how_to_verify": [],
                   "self_check": [{"criterion": "works", "met": works, "evidence": "curl output"}]}
        elif role == "developer":
            out = _partial(self.calls.count("developer"))
        elif role == "reviewer":            # L-02: the reviewer judges a probe that reports done
            ok = self.reviewer_passes
            out = {"verdict": "pass" if ok else "fail", "steps": [], "criteria": [{"criterion": "works", "met": ok, "evidence": "read"}],
                   "first_failure": "" if ok else "the common file has no PT column at all", "summary": "read. ok." if ok else "read. no."}
        else:
            out = {"summary_md": "n/a", "observations": [], "task_effects": []}
        return RunResult(True, out, {"total_cost_usd": 0.1}, 0.1, 3, None, session_id="s", duration_s=1.0)


def _mk(s, title, **kw):
    return s.create_task(title=title, type_="defect", problem=kw.pop("problem", "prices missing"), scope="s", acceptance=["prices on the site"],
                         goal="G1", created_by="po", state="ready", role="developer", **kw)


def test_chain_and_failures_over_recreated_tasks(tmp_path: Path):
    s = Store(tmp_path / "p")
    a = _mk(s, "OMIE 404")
    s.add_result(a["id"], {"status": "partial", "summary": "404"})
    b = _mk(s, f"OMIE still 404 (replaces {a['id']})")
    s.add_result(b["id"], {"status": "partial", "summary": "404 again"})
    c = _mk(s, "Find the real file")
    c["continues"] = [b["id"]]
    s.save_task(c)
    s.add_result(c["id"], {"status": "error", "summary": "run failed"})
    assert [x["id"] for x in replan.chain(s, s.task(c["id"]))] == [c["id"], b["id"], a["id"]]
    assert replan.chain_failures(s, s.task(c["id"])) == 3
    assert replan.needs_attention(s, s.task(c["id"]), 3) == "replan"
    assert replan.needs_attention(s, s.task(b["id"]), 3) is None          # b alone has 2
    assert len(replan.tried(s, s.task(c["id"]))) == 3


def test_validate_requires_three_and_a_source_change():
    assert replan.validate({"diagnosis": "d", "alternatives": _alts()}) == []
    assert any("source" in x for x in replan.validate({"diagnosis": "d", "alternatives": _alts(framing=False)}))
    assert any("2 alternatives" in x for x in replan.validate({"diagnosis": "d", "alternatives": _alts()[:2]}))


def test_full_replan_flow_working_probe(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    t = _mk(s, "OMIE 404 for tomorrow")
    r = ScriptRunner()
    for i in range(1, 6):
        Cycle(st, p, r, f"c{i}").phase_execute()
    # partials with different timestamps: the old repeated-partial guard does not fire; the chain counter stops at 3
    assert r.calls.count("developer") == 3
    t = s.task(t["id"])
    assert t["state"] == "blocked" and t["replan"]["state"] == "asked"
    # the PO sees the stuck goal with what was tried
    c = Cycle(st, p, r, "c6")
    block = replan.prompt_block(s, c.replan_cfg())
    assert t["id"] in block and "OMIE still 404 at 03:11Z" in block
    # an invalid replan (no source change) is refused and the task stays asked
    r.replans = [{"task_id": t["id"], "diagnosis": "the file moved", "alternatives": _alts(framing=False)}]
    c.phase_triage()
    assert s.task(t["id"])["replan"]["state"] == "asked"
    # a valid one creates 3 probes
    r.replans = [{"task_id": t["id"], "diagnosis": "the file moved", "alternatives": _alts()}]
    Cycle(st, p, r, "c7").phase_triage()
    rp = s.task(t["id"])["replan"]
    assert rp["state"] == "probing" and len(rp["probes"]) == 3
    assert all(s.task(x)["probe_of"] == t["id"] and s.task(x)["state"] == "ready" for x in rp["probes"])
    for i in range(8, 11):
        Cycle(st, p, r, f"c{i}").phase_execute()
    Cycle(st, p, r, "c11r").phase_review()              # L-02: the probe that reports done is judged by the reviewer
    assert [s.task(x)["state"] for x in rp["probes"]] == ["done"] * 3
    assert [bool(s.task(x).get("probe_works")) for x in rp["probes"]] == [False, True, False]
    r.replans = []
    Cycle(st, p, r, "c11").phase_triage()
    t = s.task(t["id"])
    assert t["state"] == "rejected" and t["replan"]["state"] == "done" and t["replan"]["winner"] == rp["probes"][1]
    q = [x for x in s.questions(["open"]) if x["to"] == "po" and t["id"] in x["question"]]
    assert q and "continues" in q[0]["question"]
    # the implementation task continuing the replanned one starts with a clean counter
    impl = _mk(s, "Use the common OMIE file")
    impl["continues"] = [t["id"]]
    s.save_task(impl)
    assert replan.chain_failures(s, impl) == 0
    s.add_result(impl["id"], {"status": "partial", "summary": "x"}); s.add_result(impl["id"], {"status": "partial", "summary": "y"})
    s.add_result(impl["id"], {"status": "partial", "summary": "z"})
    assert replan.needs_attention(s, s.task(impl["id"]), 3) == "owner"      # one replan per chain


class NoProbeWorks(ScriptRunner):
    def run(self, role, prompt, schema, *, cwd, **kw):
        if role == "developer" and "# PROBE" in prompt:
            self.calls.append(role)
            return RunResult(True, {"status": "done", "summary": "404 too", "changes": [], "how_to_verify": [],
                                    "self_check": [{"criterion": "works", "met": False, "evidence": "404"}]},
                             {"total_cost_usd": 0.1}, 0.1, 3, None, session_id="s", duration_s=1.0)
        return super().run(role, prompt, schema, cwd=cwd, **kw)


def test_no_probe_works_goes_to_owner_and_answer_restarts_once(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    t = _mk(s, "OMIE 404")
    r = NoProbeWorks()
    for i in range(1, 5):                     # 3 failed runs; the 4th start is stopped by the chain counter
        Cycle(st, p, r, f"c{i}").phase_execute()
    r.replans = [{"task_id": t["id"], "diagnosis": "d", "alternatives": _alts()}]
    Cycle(st, p, r, "c4").phase_triage()
    r.replans = []
    for i in range(5, 8):
        Cycle(st, p, r, f"c{i}").phase_execute()
    st.raw["deputy"] = {**dict(st.raw.get("deputy") or {}), "enabled": False}
    Cycle(st, p, r, "c8").phase_triage()
    t = s.task(t["id"])
    assert t["state"] == "waiting_owner" and t["replan"]["state"] == "exhausted"
    q = s.task(t["id"])["replan"]["question"]
    assert "none of the 3 probes" in [x for x in s.questions(["open"]) if x["id"] == q][0]["question"]
    s.answer(q, "drop tomorrow's prices, show today's only", "owner")
    n = r.calls.count("developer")
    Cycle(st, p, r, "c9").phase_execute()
    assert r.calls.count("developer") == n + 1                                 # the owner's direction runs
    t = s.task(t["id"])
    assert t["replan"]["state"] == "owner" and "drop tomorrow's prices" in t["scope"]


def test_retro_task_stuck_twice_one_owner_question_no_second_replan(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    a = _mk(s, "[retro] Fix the fetch tool")
    a["replan"] = {"state": "done"}                       # the first one went through a replan
    s.save_task(a)
    b = _mk(s, "[retro] Fix the fetch tool", problem="same again")
    b["results"] = [_partial(i) for i in range(1, 4)]
    s.save_task(b)
    cy = Cycle(st, p, NoProbeWorks(), "c1")
    assert cy.guard_replan(s.task(b["id"])) is True
    assert cy.guard_replan(s.task(b["id"])) is False      # not stopped or replanned a second time
    t = s.task(b["id"])
    assert t["replan"]["state"] == "exhausted"
    qs = [q for q in s.questions(["open"]) if b["id"] in (q.get("blocks") or [])]
    assert len(qs) == 1 and "hand-apply" in qs[0]["question"]


def test_a_task_with_no_failure_of_its_own_runs_once_before_the_chain_can_stop_it(tmp_path: Path):
    """The lifecycle table's F-15 (28.11, ai-battles T-0916 and T-0919): a task cut to carry out the owner's decision on a
    stuck chain inherited the chain's three failures and went to the owner before its first run — twice in three hours.
    New version: a predecessor whose goal went to the owner ends the chain; the task that continues it counts its own."""
    s = Store(tmp_path / "p")
    def task(title, **kw):
        return s.create_task(title=title, type_="defect", problem="p", scope="s", acceptance=["a"], goal="G1", created_by="po", state="ready", **kw)
    first = task("the stuck goal")
    for i in range(3):
        s.add_result(first["id"], {"run_id": f"r{i}", "status": "error", "summary": f"attempt {i}"})
    t = s.task(first["id"]); t["replan"] = {"state": "exhausted"}; s.save_task(t)
    s.transition(first["id"], "rejected", "po", "split by the owner's decision", force=True)
    half = task("the first half, as the owner decided")
    t = s.task(half["id"]); t["continues"] = [first["id"]]; s.save_task(t)
    assert replan.needs_attention(s, s.task(half["id"]), 3) is None                          # it runs
    # 29.11, ai-battles T-0926: one partial result with real progress, and the task went to the owner on the chain's count
    # («4 failed attempts») without a second run. The task that continues a chain the owner was asked about carries out a
    # decision: it counts its own failures, up to the threshold, and only then goes to the owner
    s.add_result(half["id"], {"run_id": "r9", "status": "partial", "summary": "the cause is found, the fix is committed"})
    assert replan.needs_attention(s, s.task(half["id"]), 3) is None                          # a second run
    s.add_result(half["id"], {"run_id": "r10", "status": "partial", "summary": "two of three confirming runs"})
    assert replan.needs_attention(s, s.task(half["id"]), 3) is None                          # and a third
    s.add_result(half["id"], {"run_id": "r11", "status": "error", "summary": "its third failure"})
    assert replan.needs_attention(s, s.task(half["id"]), 3) == "owner"                       # three of its own: the owner, not another replan
    assert replan.chain_failures(s, s.task(half["id"])) == 3
    # a chain that never went through a replan still counts as one goal: the switch changes nothing there
    plain = task("a goal nobody replanned")
    for i in range(2):
        s.add_result(plain["id"], {"run_id": f"p{i}", "status": "error", "summary": f"attempt {i}"})
    s.transition(plain["id"], "rejected", "po", "re-created", force=True)
    again = task("the same goal under a new id")
    t = s.task(again["id"]); t["continues"] = [plain["id"]]; s.save_task(t)
    s.add_result(again["id"], {"run_id": "p9", "status": "error", "summary": "the third failure of the goal"})
    assert replan.needs_attention(s, s.task(again["id"]), 3) == "replan"
    s.close()


@pytest.mark.nv
def test_l02_a_probe_that_reports_done_but_fails_its_review_does_not_reject_the_stuck_task(tmp_path: Path):
    """L-02 (new version): the probe's «done» was its author's self-check; the stuck task was rejected on it. Now the
    reviewer judges the probe: a failed review means the probe does not work, and the stuck goal goes on to the owner."""
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    t = _mk(s, "OMIE 404 for tomorrow")
    r = ScriptRunner(reviewer_passes=False)
    for i in range(1, 6):
        Cycle(st, p, r, f"c{i}").phase_execute()
    r.replans = [{"task_id": t["id"], "diagnosis": "the file moved", "alternatives": _alts()}]
    Cycle(st, p, r, "c7").phase_triage()
    rp = s.task(t["id"])["replan"]
    for i in range(8, 11):
        Cycle(st, p, r, f"c{i}").phase_execute()
    Cycle(st, p, r, "c11r").phase_review()
    assert [bool(s.task(x).get("probe_works")) for x in rp["probes"]] == [False, False, False]
    r.replans = []
    Cycle(st, p, r, "c12").phase_triage()
    after = s.task(t["id"])
    s.close()
    assert after["state"] != "rejected" and after["replan"]["state"] == "exhausted"
