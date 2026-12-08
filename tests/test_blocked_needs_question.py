"""L-10 (new version, audit А5): a task waits only on an open question with an addressee. `blocked` / `waiting_owner`
without one opens a general question to the PO (not an exception); a repeat of an open question by another task joins it;
an answer frees a task only when no other open question holds it; closing a task closes its questions; a suppressed
restart leaves the task with an open question. The findings F-03, F-04, F-05, F-09, F-14 of the lifecycle table."""
from __future__ import annotations

from pathlib import Path

import pytest

from team.store import Store

pytestmark = pytest.mark.nv


def _store(tmp_path: Path) -> Store:
    d = tmp_path / "p"
    d.mkdir()
    return Store(d)


def _task(s: Store, title: str = "t") -> str:
    return s.create_task(title=title, type_="quality", problem="p", scope="s", acceptance=["a"], goal="G1", created_by="po", state="ready")["id"]


def _q(s: Store, qid: str) -> dict:
    return next(q for q in s.questions() if q["id"] == qid)


def _open_for(s: Store, tid: str) -> list[dict]:
    return [q for q in s.questions(["open"]) if tid in (q.get("blocks") or [])]


def test_f05_blocked_without_a_question_opens_one_to_the_po(tmp_path: Path):
    s = _store(tmp_path)
    tid = _task(s)
    s.transition(tid, "blocked", "dispatcher", "merge/push failed: the remote refused", force=True)
    qs = _open_for(s, tid)
    assert s.task(tid)["state"] == "blocked"
    assert len(qs) == 1 and qs[0]["to"] == "po" and "merge/push failed" in qs[0]["question"]
    s.answer(qs[0]["id"], "retry", "po")
    assert s.task(tid)["state"] == "ready"
    s.close()


def test_f03_the_same_open_question_of_another_task_holds_both(tmp_path: Path):
    s = _store(tmp_path)
    a, b = _task(s, "a"), _task(s, "b")
    q = s.ask(from_="developer", to="po", question="Where is the text of OBS-1?", task_id=a)
    s.ask(from_="developer", to="po", question="Where is the text of OBS-1?", task_id=b)
    assert b in (_q(s, q["id"]) or {}).get("blocks", [])
    s.answer(q["id"], "in the scope", "po")
    assert s.task(a)["state"] == s.task(b)["state"] == "ready"
    s.close()


def test_f04_an_answer_frees_the_task_only_when_nothing_else_holds_it(tmp_path: Path):
    s = _store(tmp_path)
    tid = _task(s)
    qo = s.ask(from_="dispatcher", to="owner", question="Which of the two designs?", task_id=tid)
    qp = s.ask(from_="developer", to="po", question="Which file holds the table?", task_id=None, blocks=[tid])
    s.answer(qp["id"], "data/table.json", "po")
    t = s.task(tid)
    assert t["state"] == "waiting_owner" and [q["id"] for q in _open_for(s, tid)] == [qo["id"]]
    s.answer(qo["id"], "the first", "owner")
    assert s.task(tid)["state"] == "ready"
    s.close()


def test_f09_closing_a_task_closes_its_questions(tmp_path: Path):
    s = _store(tmp_path)
    tid = _task(s)
    q = s.ask(from_="dispatcher", to="owner", question="Keep it?", task_id=tid)
    s.transition(tid, "rejected", "po", "closed by PO: not needed", force=True)
    q2 = _q(s, q["id"])
    assert q2["state"] == "expired" and "closed" in str(q2.get("closed_because") or "")
    s.close()


def test_f14_a_suppressed_restart_leaves_an_open_question(tmp_path: Path):
    s = _store(tmp_path)
    tid = _task(s)
    for i in range(2):
        q = s.ask(from_="developer", to="po", question="Which endpoint gives the odds?", task_id=tid)
        if i == 0:
            s.answer(q["id"], "/api/odds", "po")
            s.transition(tid, "in_progress", "dispatcher", "runs", force=True)
            q0 = _q(s, q["id"])
            q0["created"] = "2000-01-01T00:00:00+00:00"          # older than the dedupe window: the second ask is a new question
            from team.store import _write
            _write(s._path("Q", q["id"]), q0)
    s.answer(q["id"], "/api/odds, again", "po")
    t = s.task(tid)
    assert t["state"] == "ready" or _open_for(s, tid), "the task stands with no open question"
    s.close()
