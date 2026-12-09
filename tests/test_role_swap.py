"""The second trial run of B (09.12): the onboarding gave the analyst a starting task with files (T-0001 «the inventory of
the package … the hard limits of brief/ listed apart»); the PO rejected it for its role and re-cut it for the developer in
its own words, one criterion short (T-0009); L-11 held it for the owner and the whole developer chain waited an hour for
the deputy. The cause: the onboarding gives file work to the developer. The consequence: a change of role carries the lost
criteria word for word — nothing is narrowed, nobody is asked (L-11 and the hour of the deputy unchanged)."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from team import onboard
from team.cycle import Cycle
from team.store import Store

from test_parallel_lanes import LaneRunner, _product, _settings, _state

pytestmark = pytest.mark.nv

A = "the package's files are listed with what each holds"
B = "Жёсткие рамки brief/ выписаны отдельным списком"


def _bt(title: str, role: str, crit: list[str], scope: str = "") -> dict:
    return {"title": title, "type": "ops", "problem": "p", "scope": scope, "acceptance": crit, "goal": "M0", "priority": "P1", "size": "S",
            "role": role, "state": "ready"}


def test_the_onboarding_gives_a_starting_task_with_files_to_the_developer_not_the_analyst(tmp_path: Path):
    d = tmp_path / "products" / "laliga"
    d.mkdir(parents=True)
    raw = {"slug": "laliga", "name": "laliga", "profile": "site", "onboarding": {"state": "questions"}}
    (d / "product.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    plan = {"vision_md": "# V\n", "product": {"profile": "site", "stage": "M0"}, "decisions": [], "backlog": [
        _bt("Инвентаризация пакета данных", "analyst", [A, B], scope="race-pack/ и brief/"),
        _bt("Отчёт: что болельщики ищут перед матчем", "analyst", ["три самых частых вопроса с долей каждого"]),
    ]}
    onboard.apply_plan(d, raw, plan, {})
    s = Store(d)
    by = {t["title"]: t for t in s.tasks()}
    s.close()
    inv = by["Инвентаризация пакета данных"]
    assert inv["role"] == "developer" and inv["role_fixed"]["from"] == "analyst"
    assert by["Отчёт: что болельщики ищут перед матчем"]["role"] == "analyst"


def test_the_plan_prompt_says_who_gets_the_file_work():
    prompt = onboard.plan_prompt("laliga", "brief", {}, {"profile": "site"})
    assert "WHO GETS WHAT" in prompt and "The analyst has no shell and no files" in prompt


def _rejected(p, role: str) -> str:
    s = Store(p.dir)
    t = s.create_task(title="Инвентаризация пакета", type_="ops", problem="p", scope="s", acceptance=[A, B], goal="G1", created_by="onboarding",
                      role=role, state="ready")
    s.transition(t["id"], "rejected", "po", "the analyst has no shell and no files: the work goes to the developer", force=True)
    s.close()
    return t["id"]


def _successor(p, pred: str, role: str) -> dict:
    s = Store(p.dir)
    t = s.create_task(title="Инвентаризация пакета (разработчик)", type_="ops", problem="p", scope="s",
                      acceptance=["every file of the package is listed with what it holds"], goal="G1", created_by="po", role=role, state="ready")
    t["continues"] = [pred]
    s.save_task(t)
    s.close()
    return t


def test_a_change_of_role_carries_the_lost_criteria_and_nobody_is_asked(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    pred = _rejected(p, "analyst")
    t = _successor(p, pred, "developer")
    cyc = Cycle(st, p, LaneRunner(), "c1")
    notes = cyc.hold_narrower_successors([t])
    cyc.store.close()
    cur = _state(p, t["id"])
    s = Store(p.dir)
    owner_qs = [q for q in s.questions(["open"]) if q.get("to") == "owner"]
    kinds = [e["kind"] for e in s.events()]
    s.close()
    assert cur["state"] == "ready" and B in cur["acceptance"] and not owner_qs
    assert "task.narrower_carried" in kinds and "task.narrower_successor" not in kinds and notes


def test_the_same_role_narrower_still_waits_for_the_owner(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    pred = _rejected(p, "developer")
    t = _successor(p, pred, "developer")
    cyc = Cycle(st, p, LaneRunner(), "c1")
    cyc.hold_narrower_successors([t])
    cyc.store.close()
    assert _state(p, t["id"])["state"] == "proposed"
