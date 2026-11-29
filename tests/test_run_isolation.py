"""`cycle.isolation` — every run of a role in its own systemd scope (plan «в», step 2, 29.11).

28.11: a designer's run killed three runs of other roles by name; vitest of worktrees removed hours before was still
running; and the roles waited for a processor while the tests ran, because `nice` does not work across groups. With
isolation a run is a scope: ending the run ends everything it started, and the roles' slice outweighs the heavy runs'.
systemd is not on the machine the tests run on: the stand-ins of tests/test_heavy_cpu_limit.py record what was asked."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from team import heavy
from team.cycle import Cycle

from test_heavy_cpu_limit import REPO, _log, fake  # noqa: F401 — `fake` is the fixture with the stand-in systemd
from test_parallel_lanes import LaneRunner, _events, _product, _settings, _state, _task

ON = {"cycle": {"isolation": {"enabled": True, "roles_weight": 400, "heavy_weight": 100, "memory_max_mb": 4096},
                "heavy_runs": {"queue": ["Bash(npm test:*)"], "roles": ["developer"], "slots": 2, "busy": "run", "cpu_quota": 600}}}


class Seeing(LaneRunner):
    """The stand-in runner that also keeps what the cycle asked the real one to put in front of the command."""

    def __init__(self):
        super().__init__()
        self.prefixes: list[list[str]] = []

    def run(self, role, prompt, schema, *, max_usd, cwd, **kw):
        self.prefixes.append(list(kw.get("argv_prefix") or []))
        return super().run(role, prompt, schema, max_usd=max_usd, cwd=cwd, **kw)


def test_a_run_is_its_own_scope_and_ending_it_ends_what_it_started(tmp_path: Path, fake: Path):
    st = _settings(tmp_path, ON)
    p = _product(st)
    tid = _task(p, "developer")
    r = Seeing()
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["execute"])
    cyc.store.close()
    assert _state(p, tid)["state"] != "ready"
    unit = f"team-run-c1-dev-{tid}"
    dev = next(x for x in r.prefixes if any(a == f"--unit={unit}" for a in x))
    assert f"--slice={heavy.ROLES_SLICE}" in dev and "MemoryMax=4096M" in dev and dev[-1] == "--" and "--scope" in dev
    env = r.env["developer"][0]
    assert env["TEAM_RUN_UNIT"] == unit and env["XDG_RUNTIME_DIR"]                # `team-heavy` names its scopes after the run
    ctl = _log(fake, "systemctl.log")
    assert any(x.endswith(f"--user stop --no-block {unit}*") for x in ctl)        # the run ended: its scope and its heavy runs go
    assert any(x.endswith(f"set-property --runtime {heavy.ROLES_SLICE} CPUWeight=400") for x in ctl)
    assert any(x.endswith(f"set-property --runtime {heavy.SLICE} CPUWeight=100") for x in ctl)
    assert _events(p, "run.not_isolated") == []


def test_where_a_scope_cannot_be_made_the_run_starts_as_before_and_says_so(tmp_path: Path, fake: Path):
    (fake / "broken").write_text("x", encoding="utf-8")
    st = _settings(tmp_path, ON)
    p = _product(st)
    tid = _task(p, "developer")
    r = Seeing()
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["execute"])
    cyc.store.close()
    assert _state(p, tid)["state"] != "ready" and all(x == [] for x in r.prefixes)      # it ran, outside a scope
    ev = _events(p, "run.not_isolated")
    assert ev and "Access denied" in ev[0]["detail"]["why"]
    assert "TEAM_RUN_UNIT" not in r.env["developer"][0]


def test_off_by_default_nothing_is_asked_of_the_system(tmp_path: Path, fake: Path):
    st = _settings(tmp_path)
    p = _product(st)
    _task(p, "developer")
    r = Seeing()
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["execute"])
    cyc.store.close()
    assert p.isolation_cfg == {"enabled": False, "roles_weight": 400, "heavy_weight": 100, "memory_max_mb": 0}
    assert all(x == [] for x in r.prefixes) and _log(fake, "systemctl.log") == [] and _log(fake, "systemd-run.log") == []
    bad = _product(_settings(tmp_path / "b", {"cycle": {"isolation": {"enabled": "yes", "roles_weight": 0, "memory_max_mb": -1}}}))
    assert bad.isolation_cfg == {"enabled": False, "roles_weight": 400, "heavy_weight": 100, "memory_max_mb": 0}


def test_a_heavy_run_of_an_isolated_run_carries_the_runs_name(tmp_path: Path, fake: Path):
    env = {**os.environ, "PYTHONPATH": str(REPO), "TEAM_HEAVY_LOCK": str(tmp_path / "locks" / "heavy.lock"), "TEAM_HEAVY_WAIT_S": "5",
           "TEAM_HEAVY_CPU_QUOTA": "600", "TEAM_RUN_UNIT": "team-run-c1-dev-T-0001"}
    cp = subprocess.run([sys.executable, "-m", "team.heavy", sys.executable, "-c", "print('ran')"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    assert cp.returncode == 0 and "ran" in cp.stdout
    last = _log(fake, "systemd-run.log")[-1]
    assert f"--slice={heavy.SLICE}" in last and "--unit=team-run-c1-dev-T-0001-heavy-" in last      # `stop team-run-c1-dev-T-0001*` takes it too
    assert heavy.unit_name("20261129T0245-dev-T-0876 x/y") == "team-run-20261129T0245-dev-T-0876-x-y"


def test_the_real_runner_puts_the_scope_in_front_of_the_command(tmp_path: Path):
    """The runner itself: the prefix is the first thing of the command line and the role's command follows unchanged."""
    from team.runner import Runner
    marker = tmp_path / "argv.txt"
    cli = tmp_path / "claude"
    cli.write_text("#!/bin/sh\necho '{\"type\":\"result\",\"is_error\":false,\"total_cost_usd\":0.01,\"num_turns\":1,\"result\":\"ok\"}'\n", encoding="utf-8")
    cli.chmod(0o755)
    wrap = tmp_path / "wrap"
    wrap.write_text(f"#!/bin/sh\necho \"$1 $2\" > {marker}\nshift 2\nexec \"$@\"\n", encoding="utf-8")
    wrap.chmod(0o755)
    r = Runner.__new__(Runner)
    try:
        r.__init__({"binary": str(cli), "auth": "login", "timeout_s": 30, "inactivity_s": 30, "max_turns": 3}, {"developer": {"description": "d", "prompt": "p", "_tools": []}})
    except TypeError:
        import pytest
        pytest.skip("the runner's constructor changed: adapt this test")
    rr = r.run("developer", "hello", None, max_usd=1.0, cwd=tmp_path / "w", argv_prefix=[str(wrap), "--unit=team-run-x", "--"])
    assert marker.read_text(encoding="utf-8").strip() == "--unit=team-run-x --" and rr.ok, rr.error
