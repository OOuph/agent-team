"""R-1 (new version): the role cards of VISION «Роли и пути» are read into a list of roles with steps, in priority order."""
from __future__ import annotations

import pytest

from team import roles_vision

pytestmark = pytest.mark.nv

VISION = """# Сайт

## Что это
Разборы матчей.

## Роли и пути

### Болельщик перед матчем
- С чем приходит: хочет понять, на кого ставить в субботу
- Цель визита: прогноз и аргументы за 2 минуты
- Шаги: главная → матч → прогноз → аргументы
- Признак успеха: дочитал аргументы (событие `preview_read`)

### Журналист
- С чем приходит: ищет цифру для заметки
- Шаги: поиск -> таблица -> цитата
- Признак успеха: скопировал цифру

## Каналы и тон
Сухо.
"""


def test_the_roles_come_with_their_steps_and_success_in_priority_order():
    got = roles_vision.roles(VISION)
    assert [r.name for r in got] == ["Болельщик перед матчем", "Журналист"] and [r.order for r in got] == [1, 2]
    assert got[0].steps == ["главная", "матч", "прогноз", "аргументы"] and "preview_read" in got[0].success
    assert got[1].steps == ["поиск", "таблица", "цитата"] and got[1].goal == ""
    assert roles_vision.role_named(VISION, "журналист").order == 2


def test_a_vision_without_the_section_has_no_roles_and_no_error():
    assert roles_vision.roles("# Сайт\n\n## Для кого и зачем\nДля всех.\n") == []
    assert roles_vision.roles("") == []


def test_both_vision_templates_carry_the_roles_section():
    """R-1: the templates of a site and of a game have «Роли и пути» instead of the table «Для кого и зачем»."""
    from pathlib import Path
    tpl = Path(__file__).resolve().parent.parent / "team" / "templates"
    for name in ("VISION.template.md", "VISION.game.template.md"):
        text = (tpl / name).read_text(encoding="utf-8")
        assert "## Роли и пути" in text and "Для кого и зачем" not in text, name
        assert roles_vision.roles(text)[0].name == "<роль>"


def test_r5_29_starters_is_too_little_data_30_is_a_number_and_no_starters_is_not_compared():
    roles = roles_vision.roles(VISION)
    m = {x["role"]: x for x in roles_vision.path_metrics(roles, {"Болельщик перед матчем": {"главная": 29, "аргументы": 20}})}
    assert m["Болельщик перед матчем"]["state"] == "мало данных" and m["Журналист"]["state"] == "no starters"
    m = {x["role"]: x for x in roles_vision.path_metrics(roles, {"Болельщик перед матчем": {"главная": 30, "матч": 24, "прогноз": 9, "аргументы": 6}})}
    assert m["Болельщик перед матчем"]["state"] == "ok" and m["Болельщик перед матчем"]["share"] == 0.2 and m["Болельщик перед матчем"]["worst_step"] == "прогноз"   # 24 → 9 is the biggest loss
    block = roles_vision.po_metrics_block(roles, {"Болельщик перед матчем": {"главная": 29}})
    assert "мало данных" in block and "nobody started" in block


def test_r5_the_pos_prompt_carries_the_paths(tmp_path):
    import json
    import yaml
    from team import config as C, prompts
    from team.store import Store
    st = C.Settings(C._merge(C.DEFAULTS, {}), tmp_path, tmp_path / "products", tmp_path / "data", tmp_path / "data" / "repos")
    d = st.products_dir / "p1"
    (d / "metrics").mkdir(parents=True)
    (d / "product.yaml").write_text(yaml.safe_dump({"slug": "p1", "name": "p1", "host": ""}), encoding="utf-8")
    (d / "VISION.md").write_text(VISION, encoding="utf-8")
    (d / "metrics" / "paths.json").write_text(json.dumps({"Болельщик перед матчем": {"главная": 40, "аргументы": 10}}), encoding="utf-8")
    p = C.load_product(st, d)
    s = Store(d)
    txt = prompts.po_prompt(p, s, cycle_id="c", observations=[], questions=[], metrics_md="", spent_today=0, cap=5, max_ready=3, idle=False)
    s.close()
    assert "# PATHS OF THE ROLES" in txt and "40 started, 10 reached the end (25 %)" in txt
