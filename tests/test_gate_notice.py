"""`after_accepted` (`team task sched --after-accepted`) and a gate that was closed under it (ai-battles 02.12).

T-1129 waited for T-1261 to be accepted. At 09:47 the PO closed T-1261 (rejected, replaced_by T-1279) and split it into
T-1277/T-1278/T-1279. Following `replaced_by` the gate moved, silently, to one task of three; had the PO named no
replacement the task would have waited for ever, and nothing said so. The operator found it by hand.

And: an answer given to a question that was already answered overwrote the first answer without a trace (Q-0431:
the PO's answer of 09:47, the owner's of 09:50)."""
from __future__ import annotations

import logging
from pathlib import Path

from team.cycle import Cycle
from team.store import Store

from test_dead_dependencies import _po, _rt
from test_parallel_lanes import _product, _settings, _task

ON = "cycle:\n  dependencies:\n    gate_notice: true\n"


def _gate(p, tid: str, gates: list[str]) -> None:
    s = Store(p.dir)
    t = s.task(tid); t["after_accepted"] = gates; s.save_task(t)
    s.close()


def _kinds(s: Store, kind: str) -> list[dict]:
    return [e for e in s.events() if e["kind"] == kind]


def test_a_gate_closed_by_the_po_is_said_aloud_with_its_replacement(tmp_path: Path, caplog):
    st = _settings(tmp_path)
    p = _product(st, extra=ON)
    gate, other, waiting = _task(p, "developer", "Smoke set"), _task(p, "developer", "Unrelated"), _task(p, "developer", "Turn e2e on")
    _gate(p, waiting, [gate, other])
    caplog.set_level(logging.WARNING)
    c = _po(st, p, close_tasks=[{"task_id": gate, "reason": "split", "replaced_by": "Smoke: tag the tests"}],
            ready_tasks=[_rt("Smoke: tag the tests"), _rt("Smoke: fix the red ones")])
    c.store.close()
    s = Store(p.dir)
    new = {t["title"]: t["id"] for t in s.tasks()}["Smoke: tag the tests"]
    moved = _kinds(s, "task.gate_moved")
    assert [(e["subject"], e["detail"]["gate"], e["detail"]["to"]) for e in moved] == [(waiting, gate, new)]
    obs = [o for o in s.observations() if o.get("fingerprint") == f"gate-{waiting}-{gate}"]
    assert len(obs) == 1 and "sched" in obs[0]["detail"] and new in obs[0]["detail"]
    assert any(waiting in r.getMessage() and gate in r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
    digest = (p.dir / "digests" / "c1.md").read_text(encoding="utf-8")
    assert waiting in digest and gate in digest
    assert s.task(waiting)["after_accepted"] == [gate, other]         # the operator's list is the operator's: never rewritten
    s.close()


def test_a_gate_closed_with_no_replacement_is_dead_said_once_and_the_task_does_not_start(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st, extra=ON)
    gate, waiting = _task(p, "developer", "Smoke set"), _task(p, "developer", "Turn e2e on")
    _gate(p, waiting, [gate])
    _po(st, p, close_tasks=[{"task_id": gate, "reason": "not needed"}]).store.close()
    s = Store(p.dir)
    assert len(_kinds(s, "task.gate_dead")) == 1 and [o for o in s.observations() if o.get("fingerprint") == f"gate-{waiting}-{gate}"]
    s.close()
    c = Cycle(st, p, None, "c2")
    assert c.only_waits(c.store.task(waiting)) is False                # not skipped in silence: `startable` looks at it
    assert c.startable(c.store.task(waiting)) is None
    assert c.startable(c.store.task(waiting)) is None
    assert len(_kinds(c.store, "task.gate_dead")) == 1                  # once per task and gate
    assert len([o for o in c.store.observations() if o.get("fingerprint") == f"gate-{waiting}-{gate}"]) == 1
    c.store.close()


def test_a_gate_rejected_outside_a_po_answer_is_found_when_the_task_is_looked_at(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st, extra=ON)
    gate, waiting = _task(p, "developer", "Smoke set"), _task(p, "developer", "Turn e2e on")
    _gate(p, waiting, [gate, "T-9999"])
    s = Store(p.dir)
    s.transition(gate, "rejected", "reviewer", "rejected", force=True)
    s.close()
    c = Cycle(st, p, None, "c1")
    assert c.only_waits(c.store.task(waiting)) is False
    assert c.startable(c.store.task(waiting)) is None
    dead = sorted(e["detail"]["gate"] for e in _kinds(c.store, "task.gate_dead"))
    assert dead == sorted([gate, "T-9999"])
    c.store.close()


def test_without_the_switch_nothing_changes(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    gate, waiting = _task(p, "developer", "Smoke set"), _task(p, "developer", "Turn e2e on")
    _gate(p, waiting, [gate])
    c = _po(st, p, close_tasks=[{"task_id": gate, "reason": "not needed"}])
    assert c.startable(c.store.task(waiting)) is None
    assert not _kinds(c.store, "task.gate_dead") and not _kinds(c.store, "task.gate_moved")
    assert not [o for o in c.store.observations() if str(o.get("fingerprint", "")).startswith("gate-")]
    c.store.close()


def test_a_second_answer_keeps_the_first_and_says_so(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    q = s.ask(from_="developer", to="po", question="Which range?", task_id=None)
    s.answer(q["id"], "the PO's answer", "po")
    s.answer(q["id"], "the owner's answer", "owner")
    import yaml
    cur = yaml.safe_load(s._path("Q", q["id"]).read_text(encoding="utf-8"))
    assert cur["answer"] == "the owner's answer" and cur["answered_by"] == "owner"
    assert [(x["answer"], x["by"]) for x in cur["previous_answers"]] == [("the PO's answer", "po")] and cur["previous_answers"][0]["answered"]
    re = _kinds(s, "question.reanswer")
    assert len(re) == 1 and re[0]["detail"]["was_by"] == "po"
    s.close()


def test_the_cli_warns_when_it_overwrites_an_answer(tmp_path: Path):
    from test_task_prio import _cli, _root
    st, p = _root(tmp_path)
    s = Store(p.dir)
    q = s.ask(from_="developer", to="po", question="Which range?", task_id=None)
    s.answer(q["id"], "the PO's answer", "po")
    s.close()
    cp = _cli(tmp_path, "answer", p.slug, q["id"], "--text", "the owner's answer", "--by", "owner")
    assert cp.returncode == 0, cp.stdout + cp.stderr
    assert "overwr" in (cp.stdout + cp.stderr).lower() and "po" in (cp.stdout + cp.stderr)
