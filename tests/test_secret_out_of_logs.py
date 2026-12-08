"""The race's login token (owner 08.12: a long-lived token in /home/ubuntu/.config/race/claude.env, appended to .env) reaches
the roles and the engine — they need it — but never a run's logs or the site's repository: a role that prints its
environment leaves `***` in events.jsonl and transcript.md, and a task branch carrying a secret's value is not merged."""
from __future__ import annotations

import stat
from pathlib import Path

import pytest

from team import gitops
from team.cycle import Cycle
from team.runner import Runner
from team.store import Store

from test_parallel_lanes import LaneRunner, _commit, _main_files, _product, _settings, _state

pytestmark = pytest.mark.nv

TOKEN = "sk-ant-oat01-" + "Q" * 40


def test_a_printed_token_is_cut_from_the_run_logs(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", TOKEN)
    fake = tmp_path / "fakeclaude"
    fake.write_text("#!/usr/bin/env python3\nimport sys, json, os\nsys.stdin.read()\n"
                    "print(json.dumps({'type': 'user', 'message': {'content': [{'type': 'tool_result', 'content': 'TOKEN=' + os.environ['CLAUDE_CODE_OAUTH_TOKEN']}]}}))\n"
                    "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': 'done ' + os.environ['CLAUDE_CODE_OAUTH_TOKEN'],"
                    " 'structured_output': {'ok': True}, 'total_cost_usd': 0.0, 'num_turns': 1}))\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    r = Runner({"binary": str(fake)}, {"developer": {"description": "d", "prompt": "p"}})
    rd = tmp_path / "run"
    res = r.run("developer", "hi", {"type": "object"}, max_usd=0.1, cwd=tmp_path / "w", run_dir=rd)
    assert res.ok
    for f in ("events.jsonl", "transcript.md"):
        text = (rd / f).read_text(encoding="utf-8")
        assert TOKEN not in text and "***" in text, f
    assert TOKEN not in res.transcript and TOKEN not in str(res.events)


def test_a_branch_carrying_a_secret_is_not_merged(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", TOKEN)
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    tid = s.create_task(title="debug page", type_="quality", problem="p", scope="s", acceptance=["works"], goal="G1",
                        created_by="po", role="developer", state="ready")["id"]
    s.close()
    r = LaneRunner()
    r.work["developer"] = lambda cwd, n: _commit(cwd, "public/env.txt", f"CLAUDE_CODE_OAUTH_TOKEN={TOKEN}\n", "debug")
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["execute"])
    cyc.store.close()
    assert "public/env.txt" not in _main_files(p)
    assert TOKEN not in gitops.git(p.repo_dir, "log", "-p", "main", check=False)
    t = _state(p, tid)
    assert t["state"] == "blocked" and "secret" in t["history"][-1]["note"] and TOKEN not in str(t)
