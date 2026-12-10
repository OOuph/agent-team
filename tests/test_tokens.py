"""Spare subscription tokens (team/tokens.py; owner 10.12: «если токен не работает, всё уходит на второй»)."""
from __future__ import annotations

import json
import stat
from pathlib import Path

from team import billing, flow, tokens
from team import config as C

NOW = 1_800_000_000.0
RESETS = NOW + 3 * 86400


def _env(n: int = 2) -> dict[str, str]:
    return {tokens.env_name(i): f"tok-{i}" for i in range(1, n + 1)}


def _info(util: float, status: str = "allowed", slot: int | None = None) -> dict:
    d = {"status": status, "resetsAt": RESETS, "rateLimitType": "seven_day", "overageStatus": "rejected",
         "overageDisabledReason": "org_level_disabled", "isUsingOverage": False,
         "unifiedWindows": {"seven_day": {"utilization": util, "status": status}}}
    if slot is not None:
        d["_token_slot"] = slot
    return d


def test_pick_prefers_the_main_token_and_skips_a_down_one(tmp_path: Path) -> None:
    env = _env()
    assert tokens.pick(tmp_path, env, NOW) == 1
    tokens.mark_down(tmp_path, 1, RESETS, "test", NOW)
    assert tokens.pick(tmp_path, env, NOW) == 2
    assert tokens.pick(tmp_path, env, RESETS + 1) == 1          # back after its window resets


def test_all_down_uses_the_one_back_soonest_and_one_token_never_changes(tmp_path: Path) -> None:
    env = _env()
    tokens.mark_down(tmp_path, 1, NOW + 500, "a", NOW)
    tokens.mark_down(tmp_path, 2, NOW + 100, "b", NOW)
    assert tokens.pick(tmp_path, env, NOW) == 2
    assert tokens.pick(tmp_path, _env(1), NOW) == 1
    assert tokens.pick(tmp_path, {}, NOW) is None


def test_judge_limit_auth_and_quiet(tmp_path: Path) -> None:
    assert tokens.judge(tmp_path, 1, _info(0.5), None, now=NOW) is None
    assert tokens.down_until(tmp_path, 1, NOW) is None
    assert "95%" in (tokens.judge(tmp_path, 1, _info(0.96), None, now=NOW) or "")
    assert tokens.down_until(tmp_path, 1, NOW) == RESETS
    assert tokens.judge(tmp_path, 2, None, "cli error (exit 1): API Error: 401 authentication_error", now=NOW) == "authentication failed"
    assert tokens.down_until(tmp_path, 2, NOW) == NOW + tokens.DEFAULT_RETRY_S
    assert tokens.judge(tmp_path, 3, _info(1.0, status="rejected"), None, now=NOW) == "weekly window rejected"
    assert tokens.judge(tmp_path, 4, None, "Claude AI usage limit reached|1800009999", now=NOW) == "usage limit reached"
    assert tokens.down_until(tmp_path, 4, NOW) == 1800009999.0


def _st(tmp_path: Path) -> C.Settings:
    return C.Settings(dict(C.DEFAULTS), tmp_path, tmp_path / "products", tmp_path / "data", tmp_path / "data" / "repos")


def test_billing_does_not_pause_while_a_spare_is_up(tmp_path: Path, monkeypatch) -> None:
    for k, v in _env().items():
        monkeypatch.setenv(k, v)
    st, sent = _st(tmp_path), []
    tokens.judge(st.data_dir, 1, _info(1.0, status="rejected", slot=1), None, now=NOW)
    out = billing.observe(st, _info(1.0, status="rejected", slot=1), "a", sent.append, now=NOW)
    assert out == ["token_switched"] and "запасном" in sent[-1]
    assert billing.paused(st, now=NOW + 10) is None
    assert "токены подписки" in billing.status_line(st)
    # the spare is exhausted too: the team stops as before
    tokens.judge(st.data_dir, 2, _info(1.0, status="rejected", slot=2), None, now=NOW + 20)
    billing.observe(st, _info(1.0, status="rejected", slot=2), "b", sent.append, now=NOW + 20)
    assert "exhausted" in (billing.paused(st, now=NOW + 30) or "")


def test_flow_ignores_the_limit_of_a_token_that_is_down(tmp_path: Path, monkeypatch) -> None:
    for k, v in _env().items():
        monkeypatch.setenv(k, v)
    st = _st(tmp_path)
    billing.observe(st, _info(0.97, slot=1), "a", None, now=NOW)
    cfg = flow.settings({"flow": {"max_utilization": 0.95}})
    assert flow.allowed(st, cfg)                                  # slot 1 not marked down yet: its 97 % stops extra work
    tokens.mark_down(st.data_dir, 1, RESETS, "test")
    assert flow.allowed(st, cfg) is None


def _fake_cli(tmp_path: Path) -> Path:
    """Prints a result whose rate_limit_info tells which token it saw; token «tok-1» is at 97 %, «bad» is refused."""
    fake = tmp_path / "fakeclaude"
    fake.write_text(
        "#!/usr/bin/env python3\nimport os, sys, json\nsys.stdin.read()\n"
        "t = os.environ.get('CLAUDE_CODE_OAUTH_TOKEN', '')\n"
        "leak = any(k.startswith('CLAUDE_CODE_OAUTH_TOKEN_') for k in os.environ)\n"
        "if t == 'bad':\n    print('API Error: 401 authentication_error', file=sys.stderr); sys.exit(1)\n"
        f"util = 0.97 if t == 'tok-1' else 0.1\n"
        f"print(json.dumps({{'type': 'rate_limit_event', 'rate_limit_info': {{'status': 'allowed', 'resetsAt': {RESETS}, "
        "'rateLimitType': 'seven_day', 'unifiedWindows': {'seven_day': {'utilization': util}}}}))\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': '',"
        " 'structured_output': {'tok': t, 'leak': leak}, 'total_cost_usd': 0.0, 'num_turns': 1}))\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    return fake


def test_runner_moves_to_the_spare_and_never_leaks_its_name(tmp_path: Path, monkeypatch) -> None:
    from team.runner import Runner
    for k, v in _env().items():
        monkeypatch.setenv(k, v)
    r = Runner({"binary": str(_fake_cli(tmp_path))}, {"dev": {"description": "d", "prompt": "p"}}, tmp_path / "data")
    a = r.run("dev", "x", {"type": "object"}, max_usd=0.1, cwd=tmp_path / "w")
    assert a.ok and a.structured == {"tok": "tok-1", "leak": False} and a.limit_info["_token_slot"] == 1
    b = r.run("dev", "x", {"type": "object"}, max_usd=0.1, cwd=tmp_path / "w")
    assert b.ok and b.structured["tok"] == "tok-2"                # slot 1 hit 97 %: the spare takes over
    state = json.loads((tmp_path / "data" / tokens.STATE_FILE).read_text())
    assert "tok-" not in json.dumps(state)                         # values never land in the state file


def test_runner_moves_on_after_an_auth_failure(tmp_path: Path, monkeypatch) -> None:
    from team.runner import Runner
    monkeypatch.setenv(tokens.env_name(1), "bad")
    monkeypatch.setenv(tokens.env_name(2), "tok-2")
    r = Runner({"binary": str(_fake_cli(tmp_path))}, {"dev": {"description": "d", "prompt": "p"}}, tmp_path / "data")
    a = r.run("dev", "x", {"type": "object"}, max_usd=0.1, cwd=tmp_path / "w")
    assert not a.ok
    b = r.run("dev", "x", {"type": "object"}, max_usd=0.1, cwd=tmp_path / "w")
    assert b.ok and b.structured["tok"] == "tok-2"


def test_one_token_runs_exactly_as_before(tmp_path: Path, monkeypatch) -> None:
    from team.runner import Runner
    monkeypatch.setenv(tokens.env_name(1), "tok-1")
    monkeypatch.delenv(tokens.env_name(2), raising=False)
    r = Runner({"binary": str(_fake_cli(tmp_path))}, {"dev": {"description": "d", "prompt": "p"}}, tmp_path / "data")
    for _ in range(2):
        rr = r.run("dev", "x", {"type": "object"}, max_usd=0.1, cwd=tmp_path / "w")
        assert rr.ok and rr.structured["tok"] == "tok-1" and "_token_slot" not in (rr.limit_info or {})
    assert not (tmp_path / "data" / tokens.STATE_FILE).exists()
