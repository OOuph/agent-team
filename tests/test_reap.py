"""What a role's run leaves behind (01.12, team server: load 117 on 8 cores, 77 MB of 16 GB free, ssh timing out; test
workers of runs that had ended, 3.5 GB each, parent 1). `cycle.guards.end_run_tree`, `cycle.heavy_runs.memory_*`,
`team reap`. No systemd and no real test runners here: processes are a list, the group test uses `sleep`."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from team import config as C
from team import heavy, reap
from team.runner import Runner, end_process_group

from test_parallel_lanes import _product, _settings

MIN = 60.0


def _p(pid, cmd, run="", ppid=100, age_min=30.0, argv0=None):
    return {"pid": pid, "ppid": ppid, "age_s": age_min * MIN, "cmd": cmd, "argv0": argv0 or cmd.split(" ")[0], "run": run, "product": "g", "cgroup": ""}


def test_the_plan_ends_what_an_ended_run_left_and_nothing_of_a_live_one():
    procs = [
        _p(1, "/home/u/node_modules/.bin/claude -p --agent developer", run="R-live"),
        _p(2, "node (vitest 1)", run="R-live", ppid=1),                     # the live run's own test: left alone
        _p(3, "node (vitest 2)", run="R-gone", ppid=1),                     # 01.12: dev-T-1163 had ended twenty minutes before
        _p(4, "/usr/bin/npx playwright test x.spec.ts", run="R-gone", ppid=55),
        _p(5, "node (vitest 3)", run="R-gone", ppid=1, age_min=5),          # too young: a run may be between two calls
        _p(6, "node (vitest 1)", ppid=1),                                   # no run id, parent 1: a test runner nobody owns
        _p(7, "/usr/bin/node dist/server/index.js", ppid=1),                # no run id and not a test runner: not ours to judge
        _p(8, "/home/u/node_modules/.bin/claude -p --agent po", run="R-gone2", age_min=200),   # never a claude process
    ]
    got = {p["pid"]: p["why"] for p in reap.plan(procs, orphan_min=15)}
    assert set(got) == {3, 4, 6}
    assert "R-gone" in got[3] and "parent 1" in got[6]
    assert reap.alive_runs(procs) == {"R-live", "R-gone2"}


def test_sweep_logs_one_line_per_process_and_a_dry_run_ends_nothing(tmp_path: Path, monkeypatch):
    ended: list[list[int]] = []
    monkeypatch.setattr(reap, "end", lambda pids, wait_s=0: ended.append(list(pids)) or [])
    procs = [_p(3, "node (vitest 2)", run="R-gone", ppid=1)]
    assert [p["pid"] for p in reap.sweep(tmp_path, dry_run=True, procs=procs)] == [3] and not ended
    assert reap.sweep(tmp_path, procs=procs) and ended == [[3]]
    lines = (tmp_path / "reap.log").read_text().splitlines()
    assert len(lines) == 2 and lines[0].split(" ")[1] == "DRY" and "run=R-gone" in lines[1]
    assert reap.sweep(tmp_path, procs=[_p(1, "node (vitest 1)", run="R", age_min=1)]) == []


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="process groups")
def test_a_run_with_end_group_leaves_no_child_behind(tmp_path: Path):
    """The fake CLI starts a child in the background and exits: without the group it lives on, with it it is ended."""
    import stat
    fake = tmp_path / "fakeclaude"
    pidfile = tmp_path / "child.pid"
    fake.write_text("#!/usr/bin/env python3\nimport sys, json, subprocess\nsys.stdin.read()\n"
                    f"c = subprocess.Popen(['sleep', '60'])\nopen({str(pidfile)!r}, 'w').write(str(c.pid))\n"
                    "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': '', 'structured_output': {'a': 1},"
                    " 'total_cost_usd': 0.0, 'num_turns': 1}))\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    r = Runner({"binary": str(fake)}, {"dev": {"description": "d", "prompt": "p"}})

    def child_alive() -> bool:
        pid = int(pidfile.read_text())
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return Path(f"/proc/{pid}/stat").exists() is False or "Z" not in Path(f"/proc/{pid}/stat").read_text().split(")")[1][:3]
    assert r.run("dev", "x", {"type": "object"}, max_usd=0.1, cwd=tmp_path / "w", end_group=False).ok
    assert child_alive()                                                     # as before: the child outlives the run
    os.kill(int(pidfile.read_text()), 9)
    assert r.run("dev", "x", {"type": "object"}, max_usd=0.1, cwd=tmp_path / "w2", end_group=True).ok
    time.sleep(0.3)
    assert not child_alive()
    assert end_process_group(999999) == 0                                    # no such group: nothing, no error


def test_heavy_runs_get_a_scope_named_after_the_run_and_a_memory_ceiling(tmp_path: Path, monkeypatch):
    seen: dict = {}
    monkeypatch.setattr(heavy, "scope_prefix", lambda quota, env=None, weight=0: (["systemd-run", "--user", "--scope", "--"], ""))
    monkeypatch.setattr(heavy.subprocess, "run", lambda cmd, **kw: seen.setdefault("cmd", cmd) and type("R", (), {"returncode": 0})())
    monkeypatch.setattr(heavy, "wait_for_memory", lambda mn, ws, **kw: seen.setdefault("mem", (mn, ws)) and 0.0)
    for k, v in {"TEAM_HEAVY_CPU_QUOTA": "600", "TEAM_RUN_ID": "20261201T1105-dev-T-1163", "TEAM_HEAVY_RUN_NAMED": "1",
                 "TEAM_HEAVY_MEMORY_MAX_MB": "4096", "TEAM_HEAVY_MEM_MIN_MB": "3072", "TEAM_HEAVY_MEM_WAIT_S": "240"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("TEAM_RUN_UNIT", raising=False)
    monkeypatch.delenv("TEAM_HEAVY_LOCK", raising=False)
    assert heavy.main(["npx", "vitest", "run"]) == 0
    cmd = seen["cmd"]
    unit = next(x for x in cmd if x.startswith("--unit="))
    assert unit.startswith("--unit=team-heavy-20261201T1105-dev-T-1163-")
    assert cmd[cmd.index("-p") + 1] == "MemoryMax=4096M" and cmd[-3:] == ["npx", "vitest", "run"]
    assert seen["mem"] == (3072, 240)


def test_waiting_for_memory_is_bounded():
    reads = iter([500.0, 900.0, 4000.0])
    said = []
    assert heavy.wait_for_memory(3000, 60, read=lambda: next(reads), sleep=lambda s: None, say=said.append) >= 0
    assert said == [500.0]
    t = heavy.wait_for_memory(3000, 0, read=lambda: 10.0, sleep=lambda s: None)          # no memory and no time: starts anyway
    assert t >= 0
    assert heavy.wait_for_memory(3000, 60, read=lambda: None, sleep=lambda s: None) >= 0  # no /proc/meminfo: no wait


@pytest.mark.nv
def test_settings_defaults_and_pass_through_the_environment(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    assert p.guards_cfg["end_run_tree"] is True
    h = p.heavy_runs_cfg
    assert (h["memory_max_mb"], h["slice_memory_max_mb"], h["mem_min_mb"], h["mem_wait_s"]) == (0, 0, 0, 240)
    from team.cycle import Cycle
    on = _product(_settings(tmp_path / "on"), extra="cycle:\n  guards:\n    end_run_tree: true\n  heavy_runs:\n    queue: ['npm test']\n"
                  "    memory_max_mb: 4096\n    mem_min_mb: 3072\n    slice_memory_max_mb: 10240\n")
    env = Cycle(on.st, on, None, "c1").heavy_env()
    assert env["TEAM_HEAVY_RUN_NAMED"] == "1" and env["TEAM_HEAVY_MEMORY_MAX_MB"] == "4096" and env["TEAM_HEAVY_MEM_MIN_MB"] == "3072"
    assert heavy.heavy_unit_prefix("20261201T1105-dev-T-1163") == "team-heavy-20261201T1105-dev-T-1163-"


def test_the_command(tmp_path: Path, monkeypatch, capsys):
    from team import cli
    st = _settings(tmp_path)
    monkeypatch.setattr(cli.C, "load", lambda *a, **k: st)
    monkeypatch.setattr(reap, "processes", lambda uid=None: [_p(3, "node (vitest 2)", run="R-gone", ppid=1)])
    assert cli.main(["reap", "--dry-run"]) == 0
    assert "would end 3" in capsys.readouterr().out and (st.data_dir / "logs" / "reap.log").exists()


def test_old_cycle_checkouts_are_removed_and_the_rest_stays(tmp_path: Path):
    from datetime import datetime, timezone
    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc).timestamp()
    work = tmp_path / "work"
    for cyc in ("20261129T1000", "20261201T1100"):
        for sub in ("suite-abc", "playtest-T-1", "po", "review-T-1"):
            (work / "game" / cyc / sub / "node_modules").mkdir(parents=True)
    (work / "game" / "wt" / "T-1" / "suite-x").mkdir(parents=True)            # worktrees are never touched
    assert len(reap.prune_work(work, keep_h=24, now=now, dry_run=True)) == 2 and (work / "game/20261129T1000/suite-abc").exists()
    gone = reap.prune_work(work, keep_h=24, now=now)
    assert sorted(g.name for g in gone) == ["playtest-T-1", "suite-abc"]
    assert not (work / "game/20261129T1000/suite-abc").exists() and (work / "game/20261129T1000/po").exists()
    assert (work / "game/20261201T1100/suite-abc").exists() and (work / "game/wt/T-1/suite-x").exists()
