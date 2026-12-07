"""R-2 (new version): the onboarding researches the roles and stops for the owner exactly twice — the role cards (with the
clarifying questions) and the starting set of stories; after that no task waits for the owner because of the roles."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from team import config as C
from team import onboard, roles_vision
from team.store import Store

pytestmark = pytest.mark.nv


def _settings(tmp_path: Path) -> C.Settings:
    return C.Settings(C._merge(C.DEFAULTS, {}), tmp_path, tmp_path / "products", tmp_path / "data", tmp_path / "data" / "repos")


def test_two_owner_stops_and_then_the_stories_go_to_work(tmp_path: Path):
    st = _settings(tmp_path)
    brief = tmp_path / "brief.md"
    brief.write_text("Сайт разборов испанских матчей: прогнозы перед игрой и разборы после.\n", encoding="utf-8")
    onboard.start(st, "race", brief, host="", repo="", dry_run=True, profile="site")
    d = st.products_dir / "race"
    qmd = (d / "onboarding" / "questions.md").read_text(encoding="utf-8")
    assert "## Роли и пути" in qmd and "### R1 · Болельщик перед матчем" in qmd and "## Вопросы" in qmd    # stop 1: cards WITH the questions
    assert onboard.product_state(C.load_product(st, d)) == onboard.STATE_QUESTIONS
    onboard.apply_answers(st, "race", dry_run=True)
    p = C.load_product(st, d)
    assert onboard.product_state(p) == onboard.STATE_STORIES and onboard.not_finished(p)                   # stop 2: the stories
    roles = roles_vision.roles(p.vision())
    assert [r.name for r in roles] == ["Болельщик перед матчем", "Болельщик после матча"] and roles[0].steps[-1] == "аргументы"
    s = Store(d)
    tasks = s.tasks()
    s.close()
    assert tasks and all(t["state"] == "proposed" for t in tasks if t.get("onboarding_state") == "ready")
    assert any((t.get("story") or {}).get("role") == "Болельщик перед матчем" for t in tasks)
    res = onboard.approve(st, "race")
    p = C.load_product(st, d)
    s = Store(d)
    states = {t["id"]: t["state"] for t in s.tasks()}
    s.close()
    assert onboard.product_state(p) == onboard.STATE_DONE and not onboard.not_finished(p)
    assert res["tasks"] and all(states[t] == "ready" for t in res["tasks"])


def test_a_role_the_owner_removes_is_not_in_vision(tmp_path: Path):
    st = _settings(tmp_path)
    brief = tmp_path / "brief.md"
    brief.write_text("Сайт разборов испанских матчей.\n", encoding="utf-8")
    onboard.start(st, "race", brief, host="", repo="", dry_run=True, profile="site")
    qf = st.products_dir / "race" / "onboarding" / "questions.md"
    text = qf.read_text(encoding="utf-8")
    head = "### R2 · Болельщик после матча"
    i = text.index(head)
    j = text.index("Решение:", i)
    qf.write_text(text[:j] + "Решение: убрать" + text[j + len("Решение:"):], encoding="utf-8")
    onboard.apply_answers(st, "race", dry_run=True)
    answers = yaml.safe_load((st.products_dir / "race" / "onboarding" / "answers.yaml").read_text(encoding="utf-8"))
    assert [r["name"] for r in answers["roles"]] == ["Болельщик перед матчем"]
