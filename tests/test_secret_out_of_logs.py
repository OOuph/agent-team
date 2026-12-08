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


def test_c3_a_secret_added_and_removed_in_the_branch_is_not_merged(tmp_path: Path, monkeypatch):
    """С-3 (the third check of 08.12): the guard read only the branch's final diff — a commit that added the token and the
    next that removed it were merged, and `merge --no-ff` carried both into main's history. Every commit is read."""
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", TOKEN)
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    tid = s.create_task(title="debug page", type_="quality", problem="p", scope="s", acceptance=["works"], goal="G1",
                        created_by="po", role="developer", state="ready")["id"]
    s.close()

    def dev(cwd: Path, n: int):
        _commit(cwd, "public/env.txt", f"CLAUDE_CODE_OAUTH_TOKEN={TOKEN}\n", "debug")
        _commit(cwd, "public/env.txt", "nothing here\n", "clean it")
    r = LaneRunner()
    r.work["developer"] = dev
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["execute"])
    cyc.store.close()
    assert TOKEN not in gitops.git(p.repo_dir, "log", "-p", "main", check=False)
    assert _state(p, tid)["state"] == "blocked"


def test_a_token_on_the_clis_stderr_stays_out_of_the_runs_error(tmp_path: Path, monkeypatch):
    """The third check: a token the CLI printed on stderr reached `rr.error`, then run.json and the task's result."""
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", TOKEN)
    fake = tmp_path / "fakeclaude"
    fake.write_text("#!/usr/bin/env python3\nimport sys, os\nsys.stdin.read()\nsys.stderr.write('auth failed for ' + os.environ['CLAUDE_CODE_OAUTH_TOKEN'] + '\\n')\nsys.exit(1)\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    r = Runner({"binary": str(fake)}, {"developer": {"description": "d", "prompt": "p"}})
    res = r.run("developer", "hi", {"type": "object"}, max_usd=0.1, cwd=tmp_path / "w", run_dir=tmp_path / "run")
    assert not res.ok and TOKEN not in str(res.error)


def _task_with(tmp_path: Path, monkeypatch, dev):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", TOKEN)
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    tid = s.create_task(title="page", type_="quality", problem="p", scope="s", acceptance=["works"], goal="G1",
                        created_by="po", role="developer", state="ready")["id"]
    s.close()
    r = LaneRunner()
    r.work["developer"] = dev
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["execute"])
    cyc.store.close()
    return p, tid


def test_ch4_a_secret_inside_a_merge_commit_of_the_branch_is_not_merged(tmp_path: Path, monkeypatch):
    """Ч-4 (the fourth check of 08.12): `git log -p` shows no content of a merge commit, and the conflict prompt tells the role
    to merge origin/main and commit the resolution — a token put into the resolution reached main."""
    def dev(cwd: Path, n: int):
        gitops.git(cwd, "checkout", "-q", "-b", "side")
        _commit(cwd, "src/side.ts", "side\n", "side")
        gitops.git(cwd, "checkout", "-q", "-")
        _commit(cwd, "src/main.ts", "main\n", "main part")
        gitops.git(cwd, "merge", "--no-ff", "--no-commit", "side")
        (cwd / "src" / "resolved.ts").write_text(f"const t = '{TOKEN}';\n", encoding="utf-8")
        gitops.git(cwd, "add", "-A"); gitops.git(cwd, "commit", "-q", "-m", "resolve")
    p, tid = _task_with(tmp_path, monkeypatch, dev)
    assert "src/resolved.ts" not in _main_files(p) and _state(p, tid)["state"] == "blocked"


def test_ch4_a_secret_in_a_binary_file_is_not_merged(tmp_path: Path, monkeypatch):
    def dev(cwd: Path, n: int):
        f = cwd / "public" / "blob.bin"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"\x00\x01binary\x00" + TOKEN.encode() + b"\x00\xff")
        gitops.git(cwd, "add", "-A"); gitops.git(cwd, "commit", "-q", "-m", "a blob")
    p, tid = _task_with(tmp_path, monkeypatch, dev)
    assert "public/blob.bin" not in _main_files(p) and _state(p, tid)["state"] == "blocked"


@pytest.mark.parametrize("kind", ["gzip", "utf16"])
def test_p5_a_secret_in_a_gzip_or_utf16_file_is_not_merged(tmp_path: Path, monkeypatch, kind: str):
    """The fifth check of 08.12: a token in a .gz file or in UTF-16 text passed the guard."""
    import gzip

    def dev(cwd: Path, n: int):
        f = cwd / "public" / ("data.json.gz" if kind == "gzip" else "notes.txt")
        f.parent.mkdir(parents=True, exist_ok=True)
        payload = f"token={TOKEN}\n"
        f.write_bytes(gzip.compress(payload.encode()) if kind == "gzip" else payload.encode("utf-16"))
        gitops.git(cwd, "add", "-A"); gitops.git(cwd, "commit", "-q", "-m", "data")
    p, tid = _task_with(tmp_path, monkeypatch, dev)
    assert _state(p, tid)["state"] == "blocked" and not any(f.startswith("public/") for f in _main_files(p))


def test_p5_each_layer_of_the_guard_holds_alone(tmp_path: Path):
    """The fifth check: the layers of Ч-4 were tested only together. Each source of the scan finds the token by itself."""
    from team import secretscan
    env = {"CLAUDE_CODE_OAUTH_TOKEN": TOKEN}
    assert secretscan.found_in(f"x {TOKEN} y", env) == ["CLAUDE_CODE_OAUTH_TOKEN"]
    assert secretscan.found_in_bytes(f"x {TOKEN}".encode("utf-16-le"), env) == ["CLAUDE_CODE_OAUTH_TOKEN"]
    assert secretscan.found_in_bytes(f"x {TOKEN}".encode("utf-16-be"), env) == ["CLAUDE_CODE_OAUTH_TOKEN"]      # the sixth check
    import gzip
    assert secretscan.found_in_bytes(gzip.compress(TOKEN.encode()), env) == ["CLAUDE_CODE_OAUTH_TOKEN"]
