"""Rolling back a split (01.12, ai-battles T-1146): the owner rolled back the PO's split of T-1146 into slices A and B
with `team task move`. The task came back to `ready`, but its card kept `replaced_by: T-1175` and its prompt kept the
PO's answer «Split. T-1146 is closed and replaced by two slices» under «decided: act on them», so the developer refused
to work (Q-0420) after 29 s. `team task move --unsplit` clears `replaced_by`, marks the split answer revoked (the prompt
no longer shows it as a decision) and tells the executor in its own block that the slices are cancelled."""
from __future__ import annotations

from pathlib import Path

from team import prompts, unsplit
from team.cycle import Cycle
from team.store import Store

from test_pack2_task_checks import _cli
from test_parallel_lanes import LaneRunner, _product, _settings

SPLIT = ("Split. T-1146 is closed and replaced by two slices that continue its branch.\n(A) «Tower, slice A: specs one at a time». "
         "(B) «Tower, slice B: npm test as four shards».")


def _split(store: Store) -> tuple[str, str, str, str]:
    base = {"type_": "milestone", "problem": "p", "scope": "s", "acceptance": ["a"], "goal": "G1", "created_by": "po", "priority": "P0", "role": "developer"}
    t = store.create_task(title="Tower result screen", state="ready", **base)
    q = store.ask(from_="dispatcher", to="po", question=f"Task {t['id']} returned the same partial result twice. Re-scope it, split it, or close it.", task_id=t["id"])
    store.transition(t["id"], "blocked", "dispatcher", "stuck", blocked_by=q["id"], force=True)
    store.mark_question(q["id"], {"blocks": [t["id"]]})
    store.answer(q["id"], SPLIT, "po")
    a = store.create_task(title="Tower, slice A: specs one at a time", state="ready", **base)
    b = store.create_task(title="Tower, slice B: npm test as four shards", state="ready", **base)
    for s in (a, b):
        s["continues"] = [t["id"]]
        store.save_task(s)
    other = store.ask(from_="developer", to="po", question="Which port?", task_id=t["id"])
    store.answer(other["id"], "Use TEAM_PORT.", "po")
    back = store.ask(from_="developer", to="owner", question="Close it?", task_id=t["id"])
    store.answer(back["id"], "The split is rolled back: continue the branch.", "owner")      # the owner's answer stays
    t = store.task(t["id"])
    t["replaced_by"] = a["id"]
    store.save_task(t)
    store.transition(t["id"], "rejected", "po", "split into slices", force=True)
    for s in (a, b):
        store.transition(s["id"], "rejected", "owner", "split rolled back", force=True)
    store.transition(t["id"], "ready", "owner", "split rolled back", force=True)
    return t["id"], a["id"], b["id"], q["id"]


def test_unsplit_clears_replaced_by_and_revokes_the_split_answer_only(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    tid, a, b, qid = _split(s)
    rep = unsplit.rollback(s, tid, "owner", "the split did not help")
    t = s.task(tid)
    assert "replaced_by" not in t and rep["replaced_by"] == a
    assert rep["revoked"] == [qid] and sorted(rep["slices"]) == sorted([a, b]) and rep["open_slices"] == []
    assert t["unsplit"]["by"] == "owner" and sorted(t["unsplit"]["slices"]) == sorted([a, b])
    qs = {q["id"]: q for q in s.questions()}
    assert qs[qid]["revoked"]["by"] == "owner" and len([q for q in qs.values() if q.get("revoked")]) == 1
    assert [e for e in s.events() if e["kind"] == "task.unsplit" and e["subject"] == tid]
    assert unsplit.rollback(s, tid, "owner", "again")["revoked"] == []          # idempotent: nothing left to revoke
    s.close()


def test_the_prompt_drops_the_revoked_answer_and_says_the_slices_are_cancelled(tmp_path: Path):
    st = _settings(tmp_path, {"cycle": {"escalation": {"needs_context": True}}})
    p = _product(st)
    cyc = Cycle(st, p, LaneRunner(), "c1")
    tid, a, b, qid = _split(cyc.store)
    before = cyc.task_answers(cyc.store.task(tid))
    assert any("Split." in str(x.get("answer")) for x in before)                # the defect: the split shown as a decision
    unsplit.rollback(cyc.store, tid, "owner", "the split did not help")
    t = cyc.store.task(tid)
    answers = cyc.task_answers(t)
    assert [x["answer"] for x in answers] == ["Use TEAM_PORT.", "The split is rolled back: continue the branch."]
    block = prompts.unsplit_block(t)
    assert "SPLIT OF THIS TASK WAS ROLLED BACK" in block and a in block and b in block and "the split did not help" in block
    assert prompts.unsplit_block({"id": "T-1"}) == ""
    plain = cyc.store.create_task(title="Never split", type_="feature", problem="p", scope="s", acceptance=["a"], goal="G1", created_by="po",
                                  priority="P2", role="developer", state="ready")
    rep = unsplit.rollback(cyc.store, plain["id"], "owner", "by mistake")
    assert rep["slices"] == [] and "unsplit" not in cyc.store.task(plain["id"])      # a task never split stays as it was
    cyc.store.close()


def test_cli_move_with_unsplit(tmp_path: Path):
    (tmp_path / "team.yaml").write_text("paths:\n  products_dir: products\n  data_dir: data\n  repos_dir: data/repos\n", encoding="utf-8")
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    tid, a, b, qid = _split(s)
    s.transition(tid, "rejected", "owner", "back to rejected for the test", force=True)
    s.close()
    cp = _cli(tmp_path, "task", "fleets", "move", "--id", tid, "--to", "ready", "--force", "--unsplit", "--by", "owner", "--note", "rolled back")
    assert cp.returncode == 0, cp.stderr
    assert "replaced_by cleared" in cp.stdout and qid in cp.stdout
    s = Store(p.dir)
    t = s.task(tid)
    assert t["state"] == "ready" and "replaced_by" not in t and t["unsplit"]["why"] == "rolled back"
    s.close()
    cp = _cli(tmp_path, "task", "fleets", "move", "--id", tid, "--unsplit", "--by", "owner")      # without --to: only the rollback
    assert cp.returncode == 0, cp.stderr
