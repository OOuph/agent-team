"""L-25 (new version): the owner's decisions reach the PO whatever their age.

Hit the Line 04–05.12, Q-0148 and Q-0149: the owner had decided «keep the numbers»; three days later the PO answered
two questions «cut the numbers» — the owner's answers lived in its prompt for 72 hours, the last eight only — and eleven
articles were redone by four tasks. Now every answer of the owner is a line of the product's decisions.md, and the file
goes into the prompts of the PO and of the deputy."""
from __future__ import annotations

import pytest
import yaml

from team import config as C
from team import deputy, prompts
from team.store import Store

pytestmark = pytest.mark.nv


def _product(tmp_path):
    st = C.Settings({**C.DEFAULTS}, tmp_path, tmp_path / "products", tmp_path / "data", tmp_path / "data" / "repos")
    d = st.products_dir / "p1"
    d.mkdir(parents=True)
    (d / "product.yaml").write_text(yaml.safe_dump({"slug": "p1", "name": "p1", "host": "p1.example"}), encoding="utf-8")
    (d / "VISION.md").write_text("# p1\n\nVISION-MARKER\n", encoding="utf-8")
    (d / "decisions.md").write_text("# p1 — решения\n\n", encoding="utf-8")
    return C.Product("p1", d, {**C.PRODUCT_DEFAULTS, "slug": "p1", "name": "p1", "host": "p1.example"}, st)


def _kw() -> dict:
    return dict(cycle_id="20261207T1200", observations=[], questions=[], metrics_md="", spent_today=1.0, cap=50.0, max_ready=3, idle=False)


def test_an_owner_answer_older_than_72_hours_is_in_the_pos_prompt(tmp_path):
    p = _product(tmp_path)
    s = Store(p.dir)
    q = s.ask(from_="po", to="owner", question="Cut the numbers out of the retro articles?")
    s.answer(q["id"], "No: KEEP-THE-NUMBERS, they are the point of the site", "owner")
    path = s.dir / "questions" / f"{q['id']}.yaml"
    card = yaml.safe_load(path.read_text(encoding="utf-8"))
    card["answered"] = "2026-12-01T09:00:00+00:00"                     # six days ago: out of the old 72-hour window
    path.write_text(yaml.safe_dump(card, allow_unicode=True), encoding="utf-8")
    for i in range(9):                                                 # and nine later answers: out of the old «last eight»
        qi = s.ask(from_="po", to="owner", question=f"later question {i}?")
        s.answer(qi["id"], f"later answer {i}", "owner")
    txt = prompts.po_prompt(p, s, **_kw())
    s.close()
    assert "KEEP-THE-NUMBERS" in txt and q["id"] in txt
    assert "KEEP-THE-NUMBERS" in deputy.decisions_tail(p)              # the deputy reads the same file


def test_answers_of_the_po_and_of_the_deputy_are_not_owner_decisions(tmp_path):
    p = _product(tmp_path)
    s = Store(p.dir)
    for by in ("po", "deputy"):
        q = s.ask(from_="dispatcher", to="owner" if by == "deputy" else "po", question=f"asked, answered by the {by}?")
        s.answer(q["id"], f"ANSWER-OF-THE-{by.upper()}", by)
    s.close()
    text = (p.dir / "decisions.md").read_text(encoding="utf-8")
    assert "ANSWER-OF-THE-PO" not in text and "ANSWER-OF-THE-DEPUTY" not in text


def test_an_old_decision_stays_after_many_long_ones(tmp_path):
    """С-5 of the independent check (07.12): the file goes whole — the oldest decision is still there after 40 long ones."""
    p = _product(tmp_path)
    s = Store(p.dir)
    q = s.ask(from_="po", to="owner", question="The very first decision?")
    s.answer(q["id"], "THE-FIRST-DECISION", "owner")
    for i in range(40):
        qi = s.ask(from_="po", to="owner", question=f"long question {i}? " + "x" * 300)
        s.answer(qi["id"], f"long answer {i}: " + "y" * 1100, "owner")
    txt = prompts.po_prompt(p, s, **_kw())
    s.close()
    assert "THE-FIRST-DECISION" in txt
