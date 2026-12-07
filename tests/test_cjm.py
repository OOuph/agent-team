"""Player journeys (owner 02.12: «нужно максимальное тестирование - составить все логичные CJM и потом проверить их»):
a role writes the journeys file from VISION, the PO gives the developer a spec per journey, the tester plays every journey
on the live site once a day, every failed journey becomes a task (team/cjm.py, `cycle.cjm`)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from team import cjm, config as C, gitops, prompts
from team.cycle import Cycle
from team.runner import RunResult
from team.store import Store

from test_game_metrics import _game, _settings

DAY = datetime(2026, 12, 2, 8, 0, tzinfo=timezone.utc)
JOURNEYS = {"journeys": [
    {"id": "first-entry", "title": "First entry", "steps": [{"do": "open /", "expect": "the garage with a car"}],
     "spec": "tests/e2e/cjm-first-entry.spec.ts", "devices": ["desktop", "mobile"]},
    {"id": "tower", "title": "Tower", "steps": [{"do": "open the tower tab", "expect": "floor 1"}], "spec": "tests/e2e/cjm-tower.spec.ts"},
]}


def _with_cjm(st: C.Settings, block: dict | None = None, journeys: dict | None = JOURNEYS, specs: tuple[str, ...] = ("first-entry",)) -> C.Product:
    p = _game(st, load_script=False)
    y = yaml.safe_load((p.dir / "product.yaml").read_text())
    y["cycle"] = {"cjm": block if block is not None else {"file": "tests/e2e/cjm.json", "hours_utc": [6, 10]}}
    (p.dir / "product.yaml").write_text(yaml.safe_dump(y, sort_keys=False))
    r = p.repo_dir
    if journeys is not None:
        (r / "tests" / "e2e").mkdir(parents=True, exist_ok=True)
        (r / "tests" / "e2e" / "cjm.json").write_text(json.dumps(journeys))
    for s in specs:
        (r / "tests" / "e2e" / f"cjm-{s}.spec.ts").write_text("// spec\n")
    gitops.git(r, "add", "-A"); gitops.git(r, "commit", "-q", "--allow-empty", "-m", "cjm")
    return C.load_product(st, p.dir)


def _tasks(p: C.Product) -> list[dict]:
    s = Store(p.dir)
    try:
        return s.tasks()
    finally:
        s.close()


def test_off_by_default(tmp_path: Path):
    st = _settings(tmp_path)
    p = _game(st, load_script=False)
    assert p.cjm_cfg["file"] == ""
    s = Store(p.dir)
    assert cjm.tick(p, s, DAY) == [] and s.tasks() == []
    assert cjm.po_block(p) == ""
    s.close()
    assert not (p.dir / cjm.MARK_FILE).exists()


def test_wrong_values_keep_the_defaults(tmp_path: Path):
    got = cjm.settings({}, {"cjm": {"file": "x.json", "every_h": 0, "author": "nobody", "devices": ["tv"], "fail_state": "done",
                                    "hours_utc": [5, 5], "budget_usd": -1}}, "g")
    assert got == {**cjm.CJM_DEFAULTS, "file": "x.json"}


def test_a_missing_file_gives_the_author_one_task(tmp_path: Path):
    st = _settings(tmp_path)
    p = _with_cjm(st, journeys=None, specs=())
    s = Store(p.dir)
    made = cjm.tick(p, s, DAY)
    assert len(made) == 1
    t = s.task(made[0])
    assert t["title"] == cjm.AUTHOR_TITLE and t["role"] == "game-designer" and t["state"] == "ready" and t["type"] == "design"
    assert "the file is missing" in t["problem"] and "losing the car" in t["scope"]
    assert cjm.tick(p, s, DAY + timedelta(hours=1)) == []          # one open task, never two
    s.close()


def test_vision_change_asks_the_author_again(tmp_path: Path):
    st = _settings(tmp_path)
    p = _with_cjm(st)
    s = Store(p.dir)
    first = cjm.tick(p, s, DAY)
    assert [s.task(x)["type"] for x in first] == ["cjm"]          # a good file on first sight: no author task, the check
    (p.dir / "VISION.md").write_text("# Fleets\n- garage with three cars\n")
    made = cjm.tick(p, s, DAY + timedelta(hours=1))
    assert [s.task(x)["title"] for x in made] == [cjm.AUTHOR_TITLE] and "VISION changed" in s.task(made[0])["problem"]
    s.close()


def test_the_check_is_daily_inside_the_hours(tmp_path: Path):
    st = _settings(tmp_path)
    p = _with_cjm(st)
    s = Store(p.dir)
    assert cjm.tick(p, s, DAY.replace(hour=3)) == []               # outside [6, 10)
    made = cjm.tick(p, s, DAY)
    t = s.task(made[0])
    assert t["type"] == "cjm" and t["role"] == "tester" and t["state"] == "ready"
    assert t["acceptance"] == ["first-entry: First entry", "tower: Tower"]
    s.transition(t["id"], "done", "tester", "x", force=True)
    assert cjm.tick(p, s, DAY + timedelta(hours=1)) == []          # not due again the same day
    assert len(cjm.tick(p, s, DAY + timedelta(hours=24))) == 1
    s.close()


def test_failed_journeys_read_from_the_criteria():
    rep = {"criteria": [{"criterion": "first-entry: desktop and mobile", "met": True, "evidence": "ok"},
                        {"criterion": "`tower` — floor 1", "met": False, "evidence": "mobile: floor 0"}]}
    journeys = [{"id": "first-entry", "title": "First entry", "steps": [], "spec": "", "devices": []},
                {"id": "tower", "title": "Tower", "steps": [], "spec": "", "devices": []},
                {"id": "cups", "title": "Cups", "steps": [], "spec": "", "devices": []}]
    got = {x["id"]: ev for x, ev in cjm.failed_journeys(rep, journeys)}
    assert got == {"tower": "mobile: floor 0", "cups": "no criterion for this journey in the report: it was not played"}


def test_po_sees_journeys_without_a_spec(tmp_path: Path):
    st = _settings(tmp_path)
    p = _with_cjm(st)
    b = cjm.po_block(p)
    assert "2 journeys" in b and "`tower` Tower → tests/e2e/cjm-tower.spec.ts" in b and "first-entry" not in b.split("spec in the repository")[1]
    s = Store(p.dir)
    assert "# PLAYER JOURNEYS (CJM)" in prompts.po_prompt(p, s, cycle_id="c1", observations=[], questions=[], metrics_md="", spent_today=0,
                                                         cap=10, max_ready=3, idle=False)
    s.close()


class CjmRunner:
    def __init__(self, tower_ok: bool):
        self.tower_ok = tower_ok
        self.prompts: list[str] = []

    def run(self, role, prompt, schema, *, max_usd, cwd, allowed_tools=None, env_extra=None, run_dir=None, run_id="", max_turns=None, **kw):
        assert role == "tester" and schema["title"] == "test-report"
        self.prompts.append(prompt)
        out = {"verdict": "pass" if self.tower_ok else "fail", "steps": [], "scenarios": [],
               "criteria": [{"criterion": "first-entry: both devices", "met": True, "evidence": "team-play: result passed; first-entry-mobile.png"},
                            {"criterion": "tower: both devices", "met": self.tower_ok, "evidence": "mobile: floor 0 instead of floor 1"}],
               "summary": "cjm."}
        return RunResult(True, out, {"total_cost_usd": 0.1}, 0.1, 2, None, session_id="s", duration_s=1.0)


def test_the_tester_plays_every_journey_and_a_failure_becomes_one_task(tmp_path: Path):
    st = _settings(tmp_path)
    p = _with_cjm(st)
    s = Store(p.dir)
    check = cjm.tick(p, s, DAY)[0]
    s.close()
    r = CjmRunner(tower_ok=False)
    for cid in ("c1", "c1b"):                    # L-21: the failed journey is replayed in the next part before it is a defect
        cyc = Cycle(st, p, r, cid)
        cyc.run(["execute"])
        cyc.store.close()
    assert len(r.prompts) == 2
    pr = r.prompts[0]
    assert pr.startswith(f"# CJM CHECK {check}") and "`first-entry` — First entry — devices: desktop, mobile" in pr
    assert "none in the checkout (tests/e2e/cjm-tower.spec.ts)" in pr and "--width 1280 --height 720" in pr
    ts = {t["id"]: t for t in _tasks(p)}
    assert ts[check]["state"] == "done" and "1/2 journeys passed" in ts[check]["history"][-1]["note"]
    fails = [t for t in ts.values() if t["title"].startswith("CJM `tower` fails")]
    assert len(fails) == 1 and fails[0]["state"] == "proposed" and fails[0]["role"] == "developer" and fails[0]["links"] == [check]
    assert "floor 0 instead of floor 1" in fails[0]["problem"]
    assert json.loads((p.dir / cjm.MARK_FILE).read_text())["last_failed"] == ["tower"]
    # the next day the same journey fails again: no second task
    s = Store(p.dir)
    check2 = cjm.tick(p, s, DAY + timedelta(hours=24))[0]
    s.close()
    r2 = CjmRunner(tower_ok=False)
    for cid in ("c2", "c2b"):
        cyc = Cycle(st, p, r2, cid)
        cyc.run(["execute"])
        cyc.store.close()
    assert len([t for t in _tasks(p) if t["title"].startswith("CJM `tower` fails")]) == 1
    s = Store(p.dir)
    assert any(e["kind"] == "cjm.fail_repeat" for e in s.events()) and s.task(check2)["state"] == "done"
    s.close()


def test_cycle_collect_puts_the_check_in(tmp_path: Path):
    st = _settings(tmp_path)
    p = _with_cjm(st, block={"file": "tests/e2e/cjm.json"})
    cyc = Cycle(st, p, None, "c1")
    made = cyc.cjm_tick()
    cyc.store.close()
    assert len(made) == 1 and _tasks(p)[0]["type"] == "cjm"
