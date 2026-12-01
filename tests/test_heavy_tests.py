"""Tests of the game, first step (01.12, owner «Да, делаем»): the agent runs only the tests of what it touched, the whole
suite is the dispatcher's (`cycle.test_budget.related_only`); the heavy tests (balance, simulations) run only when the
engine or the tables changed, or once a day (`cycle.heavy_tests`). 30.11–01.12, ai-battles: 79 % of a developer run in
tests and in polling them; balance and simulations 46 % of the suite's time, 3 % of the week's merges touched them."""
from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from team import config as C
from team import gitops, prompts
from team import cycle as cycle_mod
from team.cycle import Cycle, run_tests_for_review, _now

from test_parallel_lanes import _commit, _product, _settings, _task

HEAVY = "cycle:\n  heavy_tests:\n    cmd: npm run test:heavy\n    paths: ['src/engine/**', 'design/balance/**']\n    every_h: 24\n"
PKG = json.dumps({"scripts": {"test": "echo unit", "test:heavy": "echo heavy"}})


def _cyc(tmp_path: Path, extra: str = HEAVY):
    st = _settings(tmp_path)
    p = _product(st, extra=extra)
    _commit(p.repo_dir, "package.json", PKG, "pkg")
    return st, p, Cycle(st, p, None, "c1")


def test_defaults_are_off(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    assert p.test_budget_cfg["related_only"] is False and p.heavy_tests_cfg == {"cmd": "", "paths": [], "every_h": 24.0}
    assert Cycle(st, p, None, "c1").heavy_tests_for(gitops.head(p.repo_dir)) == ("", "off")


def test_heavy_tests_run_when_the_engine_changed_or_a_day_passed_and_not_otherwise(tmp_path: Path):
    st, p, cyc = _cyc(tmp_path)
    head = gitops.head(p.repo_dir)
    cmd, why = cyc.heavy_tests_for(head)
    assert cmd == "npm run test:heavy" and "no green heavy run" in why               # the first time: run
    cyc.heavy_tests_mark(head)
    _commit(p.repo_dir, "src/client/ui.ts", "x\n", "ui")
    cmd, why = cyc.heavy_tests_for(gitops.head(p.repo_dir))
    assert cmd == "" and "nothing of heavy_tests.paths changed" in why               # a screen change: no heavy tests
    _commit(p.repo_dir, "design/balance/balance.json", "{}\n", "tables")
    cmd, why = cyc.heavy_tests_for(gitops.head(p.repo_dir))
    assert cmd and "design/balance/balance.json" in why                              # the tables changed: heavy tests
    f = cyc.heavy_tests_file()
    f.write_text(json.dumps({"sha": head, "at": (_now() - timedelta(hours=25)).isoformat()}), encoding="utf-8")
    _commit(p.repo_dir, "README.md", "y\n", "readme")
    cmd, why = cyc.heavy_tests_for(gitops.head(p.repo_dir))
    assert cmd and "older than 24 h" in why                                          # the nightly run


def test_no_script_in_package_json_means_no_heavy_tests(tmp_path: Path):
    st, p, cyc = _cyc(tmp_path)
    _commit(p.repo_dir, "package.json", json.dumps({"scripts": {"test": "echo"}}), "no heavy yet")
    cmd, why = cyc.heavy_tests_for(gitops.head(p.repo_dir))
    assert cmd == "" and "no script test:heavy" in why


def test_the_heavy_command_runs_after_the_suite_with_its_own_exit_code(tmp_path: Path):
    st, p, cyc = _cyc(tmp_path)
    head = gitops.head(p.repo_dir)
    rep = run_tests_for_review(p.repo_dir, head, tmp_path / "suite", "echo unit-ok", extra_cmds=["echo heavy-ok"])
    assert "$ echo unit-ok" in rep and "$ echo heavy-ok" in rep and cycle_mod.tests_passed(rep)
    rep = run_tests_for_review(p.repo_dir, head, tmp_path / "suite2", "echo unit-ok", extra_cmds=["exit 3"])
    assert not cycle_mod.tests_passed(rep)


def test_related_only_replaces_the_whole_suite_rule_in_the_prompt(tmp_path: Path):
    for name, extra, want in (("off", "", False), ("on", "cycle:\n  test_budget:\n    related_only: true\n    full_runs: 1\n", True)):
        st = _settings(tmp_path / name)
        p = _product(st, extra=extra )
        p.raw.setdefault("repo", {})["test_cmd"] = "npm ci && npm test"
        cyc = Cycle(st, p, None, "c1")
        block = cyc.test_budget_prompt("developer")
        tid = _task(p)
        from team.store import Store
        s = Store(p.dir)
        txt = prompts.developer_prompt(p, s.task(tid), p.repo_dir, "task/x", [], None)
        s.close()
        assert ("NEVER THE WHOLE SUITE" in block) is want, name
        assert ("the whole suite (`npm ci && npm test`) is run by the dispatcher" in txt) is want, name
        assert ("A task is not done while that command fails" in txt) is (not want), name
        assert cyc.test_budget_prompt("tester") == ("" if want else cyc.test_budget_prompt("tester"))
