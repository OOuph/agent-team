"""L-11 (new version): criteria do not change after `ready`; a successor that drops criteria waits for the owner."""
from __future__ import annotations

from pathlib import Path

import pytest

from team import deputy
from team.cycle import Cycle
from team.store import Store

from test_parallel_lanes import LaneRunner, _product, _settings, _state

pytestmark = pytest.mark.nv

A = "the table shows every league of the season"
B = "the table loads in under one second on a phone"


def _rejected(p) -> str:
    s = Store(p.dir)
    t = s.create_task(title="the league table", type_="feature", problem="p", scope="s", acceptance=[A, B], goal="G1", created_by="po",
                      role="developer", state="ready")
    s.transition(t["id"], "rejected", "po", "closed by PO: too big", force=True)
    s.close()
    return t["id"]


def _new(p, title: str, crit: list[str], pred: str) -> dict:
    s = Store(p.dir)
    t = s.create_task(title=title, type_="feature", problem="p", scope="s", acceptance=crit, goal="G1", created_by="po", role="developer", state="ready")
    t["continues"] = [pred]
    s.save_task(t)
    s.close()
    return t


def test_a_successor_with_fewer_criteria_waits_for_the_owner_and_the_deputy_takes_it_after_an_hour(tmp_path: Path):
    """Owner 08.12, «заместитель на все»: the question of a narrower successor is the deputy's too once the owner is silent."""
    st = _settings(tmp_path)
    p = _product(st)
    pred = _rejected(p)
    t = _new(p, "the league table, lighter", [A], pred)
    cyc = Cycle(st, p, LaneRunner(), "c1")
    notes = cyc.hold_narrower_successors([t])
    cyc.store.close()
    assert notes and _state(p, t["id"])["state"] == "proposed"
    s = Store(p.dir)
    q = [x for x in s.questions(["open"]) if x.get("to") == "owner" and t["id"] in x["question"]]
    assert len(q) == 1 and not q[0].get("owner_only")
    st.raw.setdefault("deputy", {})["after_h"] = 0
    assert any(x["id"] == q[0]["id"] for x in deputy.due_questions(st, s))       # the deputy's after the hour
    s.close()


def test_the_deputys_allow_lets_the_held_successor_go(tmp_path: Path):
    st, p, tid, qid = _held(tmp_path)
    s = Store(p.dir)
    s.answer(qid, "[decided] allow: the list of functions does not suffer", "deputy")
    s.close()
    cyc = Cycle(st, p, LaneRunner(), "c2")
    cyc.run(["triage"])
    cyc.store.close()
    t = _state(p, tid)
    assert t["state"] == "ready" and t["narrower"]["by"] == "deputy"


def test_a_split_that_keeps_every_criterion_stays_ready(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    pred = _rejected(p)
    a = _new(p, "the table, part A", ["The table shows every league of the season (all of them)"], pred)
    b = _new(p, "the table, part B", [B], pred)
    cyc = Cycle(st, p, LaneRunner(), "c1")
    assert cyc.hold_narrower_successors([a, b]) == []
    cyc.store.close()
    assert _state(p, a["id"])["state"] == _state(p, b["id"])["state"] == "ready"


def test_a_reworded_criterion_counts_as_kept():
    from team.cycle import criterion_kept
    assert criterion_kept(A, ["Every league of the season is in the table"])
    assert not criterion_kept(B, [A])


def test_through_the_pos_answer_the_narrower_successor_is_not_ready(tmp_path: Path):
    from test_parallel_lanes import PO_NOTHING
    st = _settings(tmp_path)
    p = _product(st)
    pred = _rejected(p)
    r = LaneRunner()
    r.answers["po"] = {**PO_NOTHING, "no_new_tasks": False, "ready_tasks": [
        {"title": "the league table, lighter", "type": "quality", "problem": "p", "scope": "s", "acceptance": [A], "goal": "G1",
         "priority": "P2", "size": "S", "role": "developer", "continues": [pred]}]}
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["triage"])
    cyc.store.close()
    s = Store(p.dir)
    new = [t for t in s.tasks() if t["id"] != pred]
    s.close()
    assert len(new) == 1 and new[0]["state"] == "proposed" and any("narrower than" in str(h.get("note")) for h in new[0]["history"])


# Н-6 (the second independent check of 07.12): the PO could `promote_tasks` the held successor to `ready` while the
# question to the owner still hung; the owner's «allow» and «keep» were not read by anything.

def _held(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    pred = _rejected(p)
    t = _new(p, "the league table, lighter", [A], pred)
    s = Store(p.dir)
    tt = s.task(t["id"]); tt["type"] = "quality"; s.save_task(tt)     # outside the hypothesis rule: only L-11 holds it
    s.close()
    cyc = Cycle(st, p, LaneRunner(), "c1")
    cyc.hold_narrower_successors([t])
    cyc.store.close()
    s = Store(p.dir)
    q = [x for x in s.questions(["open"]) if x.get("to") == "owner" and t["id"] in x["question"]][0]
    s.close()
    return st, p, t["id"], q["id"]


def test_the_po_cannot_promote_a_held_successor(tmp_path: Path):
    from test_parallel_lanes import PO_NOTHING
    st, p, tid, qid = _held(tmp_path)
    r = LaneRunner()
    r.answers["po"] = {**PO_NOTHING, "promote_tasks": [{"task_id": tid, "hypothesis": "If we ship the lighter table, G1 grows."}]}
    cyc = Cycle(st, p, r, "c2")
    cyc.run(["triage"])
    cyc.store.close()
    assert _state(p, tid)["state"] == "proposed", "the PO promoted a successor the owner has to allow"


@pytest.mark.parametrize("answer,state", [("allow", "ready"), ("Разрешаю", "ready"), ("keep", "ready"), ("оставить критерии", "ready")])
def test_the_owners_answer_decides_the_held_successor(tmp_path: Path, answer: str, state: str):
    st, p, tid, qid = _held(tmp_path)
    s = Store(p.dir)
    s.answer(qid, answer, "owner")
    s.close()
    cyc = Cycle(st, p, LaneRunner(), "c2")
    cyc.run(["triage"])
    cyc.store.close()
    t = _state(p, tid)
    assert t["state"] == state
    assert not (t.get("narrower") or {}).get("waiting")


# the plan session 09.12 (after the second trial run of B: «keep» rejected the successor and the developer's chain hung on it
# until the PO re-cut it): «keep» means «the criteria stay» — they go back into the successor, which goes on


def test_keep_returns_the_criteria_into_the_successor_and_its_dependents_wait_for_it_not_for_the_po(tmp_path: Path):
    st, p, tid, qid = _held(tmp_path)
    s = Store(p.dir)
    dep = s.create_task(title="the next step", type_="quality", problem="p", scope="s", acceptance=["works"], goal="G1", created_by="po",
                        role="developer", state="ready", depends_on=[tid])["id"]
    s.answer(qid, "[decided] keep: the criterion stays", "deputy")
    s.close()
    cyc = Cycle(st, p, LaneRunner(), "c2")
    cyc.run(["triage"])
    cyc.store.close()
    t = _state(p, tid)
    s = Store(p.dir)
    kinds = [e["kind"] for e in s.events()]
    po_qs = [q for q in s.questions(["open"]) if q.get("to") == "po"]
    obs = [o for o in s.observations() if tid in str(o.get("title"))]
    s.close()
    assert t["state"] == "ready" and B in t["acceptance"] and A in t["acceptance"]
    assert "task.narrower_carried" in kinds and obs and not po_qs
    from team.cycle import unmet_dependencies
    s = Store(p.dir)
    held_by = unmet_dependencies(s, s.task(dep))
    s.close()
    assert held_by == [tid], "the dependent waits for the successor at work, not for a dead dependency"


def test_keep_with_a_contradiction_goes_back_to_the_po(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    fast = "the table loads in under 1 second on a phone over mobile networks in Spain"
    s = Store(p.dir)
    pred = s.create_task(title="the league table", type_="quality", problem="p", scope="s", acceptance=[A, fast], goal="G1", created_by="po",
                         role="developer", state="ready")["id"]
    s.transition(pred, "rejected", "po", "closed by PO: too big", force=True)
    s.close()
    t = _new(p, "the league table, lighter", [A, "the table loads in under 3 seconds"], pred)
    s = Store(p.dir)
    tt = s.task(t["id"]); tt["type"] = "quality"; s.save_task(tt)
    s.close()
    cyc = Cycle(st, p, LaneRunner(), "c1")
    cyc.hold_narrower_successors([tt])
    cyc.store.close()
    s = Store(p.dir)
    q = [x for x in s.questions(["open"]) if x.get("to") == "owner" and t["id"] in x["question"]]
    assert q, "«under 1 second» was lost — the owner is asked"
    s.answer(q[0]["id"], "keep", "owner")
    s.close()
    cyc = Cycle(st, p, LaneRunner(), "c2")
    cyc.run(["triage"])
    cyc.store.close()
    cur = _state(p, t["id"])
    s = Store(p.dir)
    po_qs = [x for x in s.questions(["open"]) if x.get("to") == "po" and t["id"] in x["question"]]
    s.close()
    assert cur["state"] == "proposed" and po_qs and fast not in cur["acceptance"]


def test_criteria_conflict():
    from team.cycle import criteria_conflict
    assert criteria_conflict("the table loads in under 1 second on a phone", "the table loads in under 3 seconds on a phone")
    assert criteria_conflict("the page shows the odds", "the page does not show the odds")
    assert not criteria_conflict("the page shows the odds", "the table loads in under 1 second")

