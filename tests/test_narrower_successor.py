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


def test_a_successor_with_fewer_criteria_waits_for_the_owner_and_the_deputy_does_not_take_it(tmp_path: Path):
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
    assert len(q) == 1 and q[0].get("owner_only") is True
    st.raw.setdefault("deputy", {})["after_h"] = 0
    assert all(x["id"] != q[0]["id"] for x in deputy.due_questions(st, s))       # not the deputy's
    s.close()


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
