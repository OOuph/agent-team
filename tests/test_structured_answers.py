"""С-5 (the third check of 08.12): the deputy answers every question to the owner, and its answers to the questions that
decide something (a narrower successor, a dispute of roles, the fate of a failed merged code) were read by searching the
text for words — «Allow… keep every item» read as keep, «Do not allow it» as allow, «Accept» as nothing, a dispute answer
naming both roles settled nothing. Such a question carries `options`; the deputy picks one in the field `decision`; an
owner's text counts only when it STARTS with an option; an answer that picks none is asked again, never left hanging."""
from __future__ import annotations

from pathlib import Path

import pytest

from team import deputy
from team.cycle import Cycle
from team.store import Store

from test_narrower_successor import _held
from test_parallel_lanes import LaneRunner, _state

pytestmark = pytest.mark.nv


def _triage(st, p, name="c2"):
    cyc = Cycle(st, p, LaneRunner(), name)
    cyc.run(["triage"])
    cyc.store.close()


def test_the_narrower_question_carries_options(tmp_path: Path):
    st, p, tid, qid = _held(tmp_path)
    s = Store(p.dir)
    q = next(x for x in s.questions() if x["id"] == qid)
    s.close()
    assert q.get("options") == ["allow", "keep"]


def test_the_deputys_decision_is_read_from_its_field_not_its_words(tmp_path: Path):
    st, p, tid, qid = _held(tmp_path)
    s = Store(p.dir)
    q = next(x for x in s.questions() if x["id"] == qid)
    n = deputy.apply(s, {"answers": [{"question_id": qid, "kind": "decided", "decision": "allow",
                                      "answer": "Allow the narrower task: the checklist stays, keep every item of it."}]}, [q])
    s.close()
    assert n == 1
    _triage(st, p)
    assert _state(p, tid)["state"] == "ready"


@pytest.mark.parametrize("text", ["Do not allow it", "Accept the narrower successor"])
def test_an_answer_that_picks_no_option_is_asked_again(tmp_path: Path, text: str):
    st, p, tid, qid = _held(tmp_path)
    s = Store(p.dir)
    s.answer(qid, text, "owner")
    s.close()
    _triage(st, p)
    t = _state(p, tid)
    assert t["state"] == "proposed" and t["narrower"]["waiting"] and t["narrower"]["question"] != qid
    s = Store(p.dir)
    again = next(x for x in s.questions(["open"]) if x["id"] == t["narrower"]["question"])
    s.close()
    assert again.get("options") == ["allow", "keep"] and text in again["question"]


def test_an_owners_text_that_starts_with_an_option_decides(tmp_path: Path):
    st, p, tid, qid = _held(tmp_path)
    s = Store(p.dir)
    s.answer(qid, "keep: the table must show every league", "owner")
    s.close()
    _triage(st, p)
    assert _state(p, tid)["state"] == "ready" and _state(p, tid).get("narrower_carried")   # 09.12: «keep» returns the criteria


def test_a_dispute_answer_naming_both_roles_is_settled_by_the_decision(tmp_path: Path):
    from test_role_personas import ROLES, _apply, _released, _site
    from team import role_personas as rp, roles_vision
    st, p = _site(tmp_path)
    _released(p, ROLES[0], "матч", "A builds the match page")
    _released(p, "Букмекер", "матч", "a role outside VISION changes it")
    assert _apply(p, ROLES[0], ["матч"], "матч") == "dispute_asked"
    s = Store(p.dir)
    q = next(x for x in s.questions(["open"]) if "матч" in x["question"])
    assert set(q.get("options") or []) == {ROLES[0], "Букмекер"}
    deputy.apply(s, {"answers": [{"question_id": q["id"], "kind": "decided", "decision": ROLES[0],
                                  "answer": f"Главнее «{ROLES[0]}»: роль «Букмекер» не названа в вижне."}]}, [q])
    rp.settle_disputes(s, roles_vision.roles(p.vision()))
    s.close()
    assert rp.disputes(p.dir)["матч"]["winner"] == ROLES[0]
