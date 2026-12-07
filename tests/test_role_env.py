"""S-1 (new version, audit R01): a role with a shell sees an explicit list of variables, not the dispatcher's environment."""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.nv


def test_the_role_sees_the_allowed_variables_and_no_secret_of_the_dispatcher():
    from team.runner import role_env
    env = {"PATH": "/usr/bin", "HOME": "/home/u", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TEAM_ROOT": "/srv/team", "TEAM_PORT": "4100",
           "CLAUDE_CODE_OAUTH_TOKEN": "the cli needs it", "PLAYWRIGHT_BROWSERS_PATH": "/ms",
           "TELEGRAM_BOT_TOKEN": "x", "GITHUB_TOKEN": "x", "BLUESKY_APP_PASSWORD": "x", "DATAFORSEO_PASSWORD": "x",
           "A_NEW_PRODUCTS_API_SECRET": "x", "AWS_SECRET_ACCESS_KEY": "x", "CLAUDECODE": "1"}
    got = role_env(env)
    for k in ("PATH", "HOME", "LANG", "LC_ALL", "TEAM_ROOT", "TEAM_PORT", "CLAUDE_CODE_OAUTH_TOKEN", "PLAYWRIGHT_BROWSERS_PATH"):
        assert k in got, k
    for k in ("TELEGRAM_BOT_TOKEN", "GITHUB_TOKEN", "BLUESKY_APP_PASSWORD", "DATAFORSEO_PASSWORD", "A_NEW_PRODUCTS_API_SECRET",
              "AWS_SECRET_ACCESS_KEY", "CLAUDECODE"):
        assert k not in got, k


def test_a_product_names_a_variable_its_roles_need():
    from team.runner import role_env
    got = role_env({"PATH": "/usr/bin", "MAP_TILES_KEY": "public-key"}, ["MAP_TILES_KEY"])
    assert got["MAP_TILES_KEY"] == "public-key"


def test_the_role_process_started_by_the_runner_does_not_get_the_github_token(tmp_path, monkeypatch):
    """The runner itself: a fake CLI reports the names of its environment."""
    import stat
    from team.runner import Runner
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret_of_the_dispatcher")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    fake = tmp_path / "fakeclaude"
    fake.write_text("#!/usr/bin/env python3\nimport sys, json, os\nsys.stdin.read()\n"
                    "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': '',"
                    " 'structured_output': {'names': sorted(os.environ)}, 'total_cost_usd': 0.0, 'num_turns': 1}))\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    r = Runner({"binary": str(fake)}, {"dev": {"description": "d", "prompt": "p"}})
    res = r.run("dev", "hi", {"type": "object"}, max_usd=0.1, cwd=tmp_path / "w")
    assert res.ok, res.error
    names = set(res.structured["names"])
    assert "PATH" in names and "GITHUB_TOKEN" not in names and "TELEGRAM_BOT_TOKEN" not in names
