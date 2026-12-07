"""The race profile (new version, 07.12): TEAM_PROFILE=race sets everything the race needs in one file, and
`claude.model_all` puts every role on one model."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from team import config as C

pytestmark = pytest.mark.nv

ROOT = Path(__file__).resolve().parent.parent


def test_the_race_profile_is_applied_over_team_yaml(tmp_path: Path, monkeypatch):
    team = yaml.safe_load((ROOT / "team.yaml").read_text(encoding="utf-8"))
    raw = C.apply_profile(team, "race")
    st = C._merge(C.DEFAULTS, raw)
    assert st["claude"]["model_all"] == "claude-opus-5-5"
    assert st["budget"]["max_usd_per_run"] == 10.0 and st["budget"]["run_caps"]["developer"] == 10
    assert st["publish"]["dry_run"] is True and st["cycle"]["measure_every_h"] == 4 and st["cycle"]["guards"]["cost"] is False
    assert st["cycle"]["max_ready"] == team["cycle"]["max_ready"]           # what the profile does not name stays as team.yaml has it


def test_an_unknown_profile_is_an_error(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        C.apply_profile({}, "no-such-profile")


def test_model_all_puts_every_role_on_one_model(tmp_path: Path):
    import json
    import stat
    from team.runner import Runner
    fake = tmp_path / "fakeclaude"
    fake.write_text("#!/usr/bin/env python3\nimport sys, json\nsys.stdin.read()\na = sys.argv\n"
                    "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': '',"
                    " 'structured_output': {'model': a[a.index('--model') + 1]}, 'total_cost_usd': 0.0, 'num_turns': 1}))\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    r = Runner({"binary": str(fake), "model_all": "claude-opus-5-5", "models": {"reviewer": "sonnet"}},
               {"reviewer": {"description": "d", "prompt": "p", "model": "haiku"}})
    res = r.run("reviewer", "hi", {"type": "object"}, model="sonnet", max_usd=0.1, cwd=tmp_path / "w")
    assert res.ok and res.structured == {"model": "claude-opus-5-5"}
