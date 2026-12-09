"""After the race (the plan session 09.12; the second and third trial runs of B): the onboarding wrote into VISION what the
brief forbids (the AI byline against the brief's §3), the PO held to VISION and the owner was asked. The rule, in the
prompt only: where the brief and VISION differ, the brief wins — in the onboarding's plan step and in the PO's card, and
the PO's prompt carries the brief above VISION."""
from __future__ import annotations

from pathlib import Path

import pytest

from team import onboard, prompts
from team.store import Store

from test_parallel_lanes import _product, _settings

pytestmark = pytest.mark.nv

ROOT = Path(__file__).resolve().parents[1]
BRIEF = "Сайт разборов Ла Лиги. §3 Запрещено: подпись «сделано ИИ-агентами», JSON-выгрузки.\n"
VISION = "# VISION\n\nGoals: G1.\n\n## Обещания\n- Внизу каждой страницы подпись «Hecho por agentes de IA».\n"


def test_the_plan_step_says_the_brief_is_above_vision():
    prompt = onboard.plan_prompt("laliga", BRIEF, {}, {"profile": "site"})
    assert "THE BRIEF IS ABOVE VISION" in prompt and "VISION never promises what the brief forbids" in prompt


def test_the_po_card_says_the_brief_wins():
    card = (ROOT / "team" / "roles" / "po.md").read_text(encoding="utf-8")
    assert "When the brief and VISION differ, the brief wins" in card


def test_the_po_prompt_carries_the_brief_above_vision(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    (p.dir / "VISION.md").write_text(VISION, encoding="utf-8")
    (p.dir / "onboarding").mkdir(exist_ok=True)
    (p.dir / "onboarding" / "brief.md").write_text(BRIEF, encoding="utf-8")
    s = Store(p.dir)
    txt = prompts.po_prompt(p, s, cycle_id="c1", observations=[], questions=[], metrics_md="", spent_today=0.0, cap=20.0, max_ready=3, idle=False)
    s.close()
    assert "# BRIEF (the owner's external frame — where it and VISION differ, the brief wins)" in txt
    assert txt.index("§3 Запрещено") < txt.index("Hecho por agentes de IA"), "the brief comes before VISION"


def test_no_brief_no_block(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    txt = prompts.po_prompt(p, s, cycle_id="c1", observations=[], questions=[], metrics_md="", spent_today=0.0, cap=20.0, max_ready=3, idle=False)
    s.close()
    assert "# BRIEF" not in txt
