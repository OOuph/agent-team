"""After the race (the plan session 09.12, the third trial run of B, Q-0003): the deputy left a question to the owner
although its prompt did not offer that (`deputy.owner_words: false`) — the card and the schema allowed it. With the owner
away nothing may wait for him: `owner_only` is offered only with the owner's words; with `deputy.owner_away` a question
left to him holds no task, and Н-1 and С-5 send the question back to the deputy with «choose yourself»."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from team import deputy
from team.cycle import Cycle
from team.store import Store

from test_deputy_owner_words import OneAnswer, _setup

pytestmark = pytest.mark.nv


class Capture(OneAnswer):
    def __init__(self, kind: str):
        super().__init__(kind)
        self.schemas = []

    def run(self, role, prompt, schema, **kw):
        self.schemas.append(schema)
        return super().run(role, prompt, schema, **kw)


def _kinds(schema: dict) -> list[str]:
    return list(schema["properties"]["answers"]["items"]["properties"]["kind"]["enum"])


@pytest.mark.parametrize("words", [False, True])
def test_owner_only_is_offered_only_with_the_owners_words(tmp_path: Path, words: bool):
    st, p, tid, qid = _setup(tmp_path, on=words)
    r = Capture("decided")
    cyc = Cycle(st, p, r, "c1")
    deputy.run_for_product(cyc)
    cyc.store.close()
    assert ("owner_only" in _kinds(r.schemas[0])) is words


def test_owner_only_not_offered_is_no_answer_and_the_question_is_asked_again(tmp_path: Path):
    st, p, tid, qid = _setup(tmp_path, on=False)
    r = OneAnswer("owner_only")
    cyc = Cycle(st, p, r, "c1")
    assert deputy.run_for_product(cyc) == 0
    q = next(x for x in cyc.store.questions() if x["id"] == qid)
    assert q["state"] == "open" and not q.get("deputy_left") and q.get("choose_yourself")
    deputy.run_for_product(cyc)
    assert len(r.calls) == 2 and '"choose_yourself"' in r.prompts[1], "asked again, told to decide itself"
    cyc.store.close()


def test_with_the_owner_away_a_question_left_to_him_holds_no_task(tmp_path: Path):
    st, p, tid, qid = _setup(tmp_path, on=True)
    st.raw["deputy"]["owner_away"] = True
    s = Store(p.dir)
    q = next(x for x in s.questions() if x["id"] == qid)
    s.mark_question(qid, {"blocks": [tid]})
    s.transition(tid, "waiting_owner", "dispatcher", "waits for the owner", force=True)
    s.close()
    cyc = Cycle(st, p, OneAnswer("owner_only"), "c1")
    deputy.run_for_product(cyc)
    q = next(x for x in cyc.store.questions() if x["id"] == qid)
    t = cyc.store.task(tid)
    obs = [o for o in cyc.store.observations() if qid in str(o.get("title"))]
    cyc.store.close()
    assert q["state"] == "open" and q.get("deputy_left") and q.get("blocks") == []
    assert t["state"] == "ready" and obs, "the task goes on, the PO is told"


def test_without_the_owner_away_a_question_left_to_him_still_holds_its_task(tmp_path: Path):
    st, p, tid, qid = _setup(tmp_path, on=True)
    cyc = Cycle(st, p, OneAnswer("owner_only"), "c1")
    deputy.run_for_product(cyc)
    assert cyc.store.task(tid)["state"] == "waiting_owner"
    cyc.store.close()


def test_with_the_owner_away_spent_epochs_send_the_question_back_to_the_deputy(tmp_path: Path):
    from test_deputy_epoch import LATER, _open_q, _stuck
    from team import store as S
    st, cyc, tid = _stuck(tmp_path)
    st.raw["deputy"]["owner_away"] = True
    answered, k = 0, 0
    while answered < S.DEPUTY_EPOCHS_MAX:
        k += 1
        assert k < 10
        assert cyc.guard_runs(cyc.store.task(tid))
        q = _open_q(cyc, tid)[0]
        if q["to"] == "po":
            cyc.store.answer(q["id"], "Retry.", "po")
        else:
            cyc.store.answer(q["id"], "[decided] Retry.", "deputy")
            answered += 1
        for i in range(5):
            cyc.store.add_result(tid, {"run_id": f"e{k}r{i}", "status": "partial", "head_before": "x", "head_after": "x"})
    assert cyc.guard_runs(cyc.store.task(tid))
    q = _open_q(cyc, tid)[0]
    due = deputy.due_questions(st, cyc.store, now=LATER)
    cur = next(x for x in cyc.store.questions() if x["id"] == q["id"])
    cyc.store.close()
    assert [x["id"] for x in due] == [q["id"]] and cur.get("choose_yourself") and not cur.get("deputy_left")


@pytest.mark.parametrize("away", [False, True])
def test_two_answers_without_an_option(tmp_path: Path, away: bool):
    st, p, tid, qid = _setup(tmp_path, on=False)
    if away:
        st.raw["deputy"]["owner_away"] = True
    cyc = Cycle(st, p, None, "c1")
    s = cyc.store
    q = s.ask(from_="dispatcher", to="owner", task_id=None, options=["allow", "keep"], question="allow or keep?")
    s.mark_question(q["id"], {"asked_again_n": 1})
    s.answer(q["id"], "maybe", "deputy")
    new = cyc.ask_again(next(x for x in s.questions() if x["id"] == q["id"]))
    cur = next(x for x in s.questions() if x["id"] == new["id"])
    s.close()
    if away:
        assert cur.get("choose_yourself") and not cur.get("deputy_left")
    else:
        assert cur.get("deputy_left") and not cur.get("choose_yourself")


def test_a_disputes_two_answers_without_a_role_go_back_to_the_deputy_with_the_owner_away(tmp_path: Path):
    from team import role_personas as rp
    st, p, tid, qid = _setup(tmp_path, on=False)
    s = Store(p.dir)
    q = s.ask(from_="dispatcher", to="owner", task_id=None, options=["Болельщик", "Букмекер"], question="whose step?")
    s.mark_question(q["id"], {"asked_again_n": 1, "about_step": "матч"})
    new = rp.ask_again(s, next(x for x in s.questions() if x["id"] == q["id"]), away=True)
    cur = next(x for x in s.questions() if x["id"] == new["id"])
    s.close()
    assert cur.get("choose_yourself") and not cur.get("deputy_left")
