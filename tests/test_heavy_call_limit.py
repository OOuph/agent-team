"""`cycle.heavy_runs.call_limit_s` (01.12, point Д of the test review): a test waits inside the call, not in the background.

30.11–01.12, ai-battles: a role's shell call lives at most 600 s, while `team-heavy` may wait up to 30 min for a place and a
whole suite runs 15. So the developers started their tests in the background and polled them: 42.8 hours of polling in two
days, 141 calls at the 600 s limit, orphans left behind. With `call_limit_s` > 0 `team-heavy` runs the command as a job of
its own and waits for it at most that long inside the call: done in time — its output and exit code, as before; not done —
the output so far, exit 124 and a job id, and `team-heavy --wait <job>` waits for the rest. Off (0) = the old behaviour."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

from team import config as C
from team.cycle import Cycle

from test_run_guards import CapRunner, OK

REPO = Path(__file__).resolve().parent.parent
SLOW = "import sys,time; print('first', flush=True); time.sleep(4); print('second', flush=True); sys.exit(3)"


def _heavy(tmp_path: Path, *argv: str, limit: int = 2) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": str(REPO), "TEAM_HEAVY_LOCK": str(tmp_path / "locks" / "heavy.lock"), "TEAM_HEAVY_WAIT_S": "20",
           "TEAM_HEAVY_CALL_LIMIT_S": str(limit), "TEAM_HEAVY_JOBS_DIR": str(tmp_path / "jobs")}
    return subprocess.run([sys.executable, "-m", "team.heavy", *argv], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=60)


def test_a_quick_command_answers_in_one_call_as_before(tmp_path: Path):
    cp = _heavy(tmp_path, sys.executable, "-c", "print('hi'); import sys; sys.exit(4)", limit=30)
    assert cp.returncode == 4 and "hi" in cp.stdout and "--wait" not in cp.stderr


def test_a_long_command_returns_at_the_limit_with_a_job_and_wait_gives_the_rest(tmp_path: Path):
    t0 = time.monotonic()
    cp = _heavy(tmp_path, sys.executable, "-c", SLOW)
    assert time.monotonic() - t0 < 4                                  # back at the limit, not after the whole command
    lines = cp.stdout.splitlines()
    assert cp.returncode == 124 and "first" in lines and "second" not in lines
    job = re.search(r"team-heavy --wait (\S+)`", cp.stderr).group(1)
    rest = _heavy(tmp_path, "--wait", job, limit=30)
    assert rest.returncode == 3 and rest.stdout.splitlines() == ["second"]     # only what was not shown yet
    again = _heavy(tmp_path, "--wait", job, limit=30)
    assert again.returncode == 3 and again.stdout.strip() == ""                                  # a finished job keeps its exit code


def test_wait_for_an_unknown_job(tmp_path: Path):
    cp = _heavy(tmp_path, "--wait", "no-such-job")
    assert cp.returncode == 2 and "no such job" in cp.stderr


def _setup(tmp_path: Path, heavy: dict) -> tuple[C.Settings, C.Product]:
    raw = C._merge(C.DEFAULTS, {"cycle": {"heavy_runs": heavy}})
    st = C.Settings(raw, tmp_path, tmp_path / "products", tmp_path / "data", tmp_path / "data" / "repos")
    d = st.products_dir / "p1"
    d.mkdir(parents=True)
    (d / "product.yaml").write_text("slug: p1\nname: p1\nhost: ''\nbudget_usd_per_day: 500\n")
    (d / "VISION.md").write_text("# p1\n")
    return st, C.load_product(st, d)


def test_the_switch_reaches_the_tool_and_the_prompt(tmp_path: Path):
    st, p = _setup(tmp_path / "off", {"queue": ["Bash(npm test*)"]})
    assert p.heavy_runs_cfg["call_limit_s"] == 0
    c = Cycle(st, p, CapRunner(OK), "c1")
    assert "TEAM_HEAVY_CALL_LIMIT_S" not in c.heavy_env() and "or in the background" in c.heavy_prompt("developer")
    c.store.close()
    st, p = _setup(tmp_path / "on", {"queue": ["Bash(npm test*)"], "call_limit_s": 540})
    c = Cycle(st, p, CapRunner(OK), "c1")
    assert c.heavy_env()["TEAM_HEAVY_CALL_LIMIT_S"] == "540"
    pr = c.heavy_prompt("developer")
    assert "team-heavy --wait" in pr and "or in the background" not in pr and "9 minutes" in pr
    c.store.close()
    st, p = _setup(tmp_path / "bad", {"queue": ["Bash(npm test*)"], "call_limit_s": 900})     # over the shell's 600 s: ignored
    assert p.heavy_runs_cfg["call_limit_s"] == 0
