"""Browser tests apart from the suite (01.12, point Г of the test review): the developer runs only the specs of the screen
it changed (`cycle.test_budget.related_only`), the dispatcher adds a smoke set of browser specs to its suite run on the
head when the merges touched the client, and the whole browser suite once a night (`cycle.e2e_tests`). ai-battles,
30.11–01.12: 442 browser runs inside developer runs, 14.3 h; after related_only (21:14 01.12) 54 s per run instead of
249 s, and nobody runs the whole browser suite any more."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from team import gitops
from team import cycle as cycle_mod
from team.cycle import Cycle, run_tests_for_review, _now

from test_parallel_lanes import _commit, _product, _settings

E2E = ("cycle:\n  e2e_tests:\n    smoke_cmd: npm run e2e:smoke\n    smoke_paths: ['src/client/**', 'tests/e2e/**']\n"
       "    full_cmd: npm run e2e\n    every_h: 24\n    hours_utc: [0, 6]\n    map: tests/e2e/screens.json\n")
PKG = json.dumps({"scripts": {"test": "echo unit", "e2e": "echo full", "e2e:smoke": "echo smoke"}})
NIGHT = datetime(2026, 12, 2, 2, 0, tzinfo=timezone.utc)
DAY = datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc)


def _cyc(tmp_path: Path, extra: str = E2E):
    st = _settings(tmp_path)
    p = _product(st, extra=extra)
    _commit(p.repo_dir, "package.json", PKG, "pkg")
    return st, p, Cycle(st, p, None, "c1")


def _cmds(entries):
    return {k: c for k, c, _ in entries if c}


def test_defaults_are_off(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    assert p.e2e_tests_cfg == {"smoke_cmd": "", "smoke_paths": [], "full_cmd": "", "every_h": 24.0, "hours_utc": [], "map": ""}
    cyc = Cycle(st, p, None, "c1")
    assert _cmds(cyc.e2e_tests_for(gitops.head(p.repo_dir))) == {}
    assert "screens.json" not in cyc.test_budget_prompt("developer")


def test_smoke_runs_when_the_client_changed_and_not_otherwise(tmp_path: Path):
    st, p, cyc = _cyc(tmp_path)
    head = gitops.head(p.repo_dir)
    assert _cmds(cyc.e2e_tests_for(head, now=DAY)) == {"e2e_smoke": "npm run e2e:smoke"}          # the first time: smoke
    cyc.extra_tests_mark("e2e_smoke", head)
    _commit(p.repo_dir, "src/server/rooms.ts", "x\n", "server")
    assert "e2e_smoke" not in _cmds(cyc.e2e_tests_for(gitops.head(p.repo_dir), now=DAY))         # no client change: no smoke
    _commit(p.repo_dir, "src/client/garage.ts", "y\n", "garage")
    got = cyc.e2e_tests_for(gitops.head(p.repo_dir), now=DAY)
    assert _cmds(got).get("e2e_smoke") and "src/client/garage.ts" in dict((k, w) for k, _, w in got)["e2e_smoke"]


def test_the_whole_browser_suite_runs_once_a_night_inside_the_hours(tmp_path: Path):
    st, p, cyc = _cyc(tmp_path)
    head = gitops.head(p.repo_dir)
    assert "e2e_full" not in _cmds(cyc.e2e_tests_for(head, now=DAY))                              # by day: never
    assert _cmds(cyc.e2e_tests_for(head, now=NIGHT)).get("e2e_full") == "npm run e2e"            # at night, none on record
    cyc.extra_tests_mark("e2e_full", head, at=NIGHT - timedelta(hours=1))
    assert "e2e_full" not in _cmds(cyc.e2e_tests_for(head, now=NIGHT))                            # done this night
    assert _cmds(cyc.e2e_tests_for(head, now=NIGHT + timedelta(hours=24))).get("e2e_full")       # the next night


def test_hours_wrap_past_midnight_and_empty_hours_mean_any_time(tmp_path: Path):
    st, p, cyc = _cyc(tmp_path, E2E.replace("[0, 6]", "[22, 4]"))
    head = gitops.head(p.repo_dir)
    assert _cmds(cyc.e2e_tests_for(head, now=NIGHT.replace(hour=23))).get("e2e_full")
    assert "e2e_full" not in _cmds(cyc.e2e_tests_for(head, now=DAY))
    st, p, cyc = _cyc(tmp_path / "any", E2E.replace("    hours_utc: [0, 6]\n", ""))
    assert _cmds(cyc.e2e_tests_for(gitops.head(p.repo_dir), now=DAY)).get("e2e_full")


def test_no_script_in_package_json_means_no_browser_command(tmp_path: Path):
    st, p, cyc = _cyc(tmp_path)
    _commit(p.repo_dir, "package.json", json.dumps({"scripts": {"test": "echo"}}), "no e2e scripts")
    got = cyc.e2e_tests_for(gitops.head(p.repo_dir), now=NIGHT)
    assert _cmds(got) == {} and all("no script" in w for _, _, w in got)


def test_a_wrong_value_keeps_the_default(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st, extra="cycle:\n  e2e_tests:\n    smoke_cmd: npm run e2e:smoke\n    hours_utc: [3]\n    every_h: 0\n    smoke_paths: src\n")
    cfg = p.e2e_tests_cfg
    assert cfg["smoke_cmd"] == "npm run e2e:smoke" and cfg["hours_utc"] == [] and cfg["every_h"] == 24.0 and cfg["smoke_paths"] == []


def test_each_command_is_marked_green_on_its_own(tmp_path: Path):
    st, p, cyc = _cyc(tmp_path)
    head = gitops.head(p.repo_dir)
    rep = run_tests_for_review(p.repo_dir, head, tmp_path / "suite", "echo unit-ok", extra_cmds=["echo smoke-ok", "exit 3"])
    assert cycle_mod.command_passed(rep, "echo smoke-ok") and not cycle_mod.command_passed(rep, "exit 3")
    assert not cycle_mod.command_passed(rep, "echo never-ran")
    cyc.extra_tests_record([("e2e_smoke", "echo smoke-ok", "why"), ("e2e_full", "exit 3", "why")], rep, head)
    assert json.loads(cyc.extra_tests_file("e2e_smoke").read_text())["sha"] == head
    assert not cyc.extra_tests_file("e2e_full").exists()


def test_the_heavy_tests_keep_their_record(tmp_path: Path):
    st, p, cyc = _cyc(tmp_path, "cycle:\n  heavy_tests:\n    cmd: npm run test:heavy\n")
    assert cyc.extra_tests_file("heavy") == cyc.heavy_tests_file() and cyc.heavy_tests_file().name == "heavy.json"


def test_the_map_is_named_in_the_developer_prompt_with_related_only(tmp_path: Path):
    st, p, cyc = _cyc(tmp_path, E2E + "  test_budget:\n    related_only: true\n")
    p.raw.setdefault("repo", {})["test_cmd"] = "npm test"
    block = cyc.test_budget_prompt("developer")
    assert "tests/e2e/screens.json" in block and "smoke" in block
    st, p, cyc = _cyc(tmp_path / "off", E2E)                       # without related_only the old rule stays as it was
    p.raw.setdefault("repo", {})["test_cmd"] = "npm test"
    assert "screens.json" not in cyc.test_budget_prompt("developer")
