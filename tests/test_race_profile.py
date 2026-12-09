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


def test_nothing_pings_the_owner_and_the_deputy_reads_the_race_mandate(tmp_path: Path):
    """The second independent check of 07.12: `cycle.escalation.owner_ping` stayed on in the race (condition 9: nothing goes
    out), `budget.min_usd_per_run` was not A's; and the live DEPUTY.md lies in the repository — had the `cp` of INSTALL been
    skipped, the deputy would answer by the live mandate. The race names its mandate by path."""
    from team import deputy
    team = yaml.safe_load((ROOT / "team.yaml").read_text(encoding="utf-8"))
    raw = C._merge(C.DEFAULTS, C.apply_profile(team, "race"))
    assert raw["cycle"]["escalation"]["owner_ping"] is False
    assert raw["budget"]["min_usd_per_run"] == 1.0
    assert raw["deputy"]["mandate_path"] == "/home/ubuntu/race-deputy/DEPUTY.md"
    race = tmp_path / "race-deputy" / "DEPUTY.md"
    race.parent.mkdir()
    race.write_text("# Мандат заместителя на время гонки\n", encoding="utf-8")
    (tmp_path / "DEPUTY.md").write_text("# Mandate of the deputy owner — standing\n", encoding="utf-8")
    st = C.Settings(C._merge(raw, {"deputy": {"mandate_path": str(race)}}), tmp_path, tmp_path / "products", tmp_path / "data", tmp_path / "data" / "repos")
    assert deputy.enabled(st) and deputy.mandate(st).startswith("# Мандат заместителя на время гонки")
    race.unlink()
    assert not deputy.enabled(st), "without the race mandate the deputy does not fall back to the live one"


def test_an_empty_mapping_of_the_race_product_replaces_the_onboardings(tmp_path: Path):
    """`channels: {}` of product.race.yaml merged key by key changed nothing (harmless only because the onboarding writes {})."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("apply_product", ROOT / "deploy" / "race" / "apply_product.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.merge({"channels": {"telegram": {"chat": "x"}}, "a": {"b": 1}}, {"channels": {}, "a": {"c": 2}}) == \
        {"channels": {}, "a": {"b": 1, "c": 2}}


def test_the_race_day_is_1000_dollars_and_a_run_reserves_its_own_cap_only(tmp_path: Path):
    """The owner's decision for the race (08.12): $1000 a day for each participant as a whole, $10 a run. A run reserves its
    own cap ($10), never the rest of the day: N lanes starting together cannot take the whole day between them."""
    import yaml as y
    team = y.safe_load((ROOT / "team.yaml").read_text(encoding="utf-8"))
    raw = C._merge(C.DEFAULTS, C.apply_profile(team, "race"))
    race = y.safe_load((ROOT / "deploy" / "race" / "product.race.yaml").read_text(encoding="utf-8"))
    assert raw["budget"]["max_usd_per_product_per_day"] == 1000 and race["budget_usd_per_day"] == 1000
    assert raw["billing"]["daily_cap_usd_all"] == 1000
    assert raw["budget"]["max_usd_per_run"] == 10.0 and all(float(v) <= 10.0 for v in raw["budget"]["run_caps"].values())
    from team.cycle import Cycle
    from test_parallel_lanes import LaneRunner, _product, _settings
    st = _settings(tmp_path, {"budget": raw["budget"]})
    p = _product(st, extra="budget_usd_per_day: 1000\n")
    r = LaneRunner(cost=None)                                  # every run spends its whole cap
    cyc = Cycle(st, p, r, "c1")
    for i in range(3):
        cyc.role_run("reviewer", "x", None, cwd=tmp_path / f"w{i}", label=f"l{i}")
    cyc.store.close()
    assert r.caps and max(r.caps) <= 10.0 + 1e-9, r.caps


def test_apply_product_stops_every_other_product_of_the_clone(tmp_path: Path, monkeypatch):
    """The trial run of B (08.12): the clone carries the team's other products, and the hourly cycle would have run them on
    the race server — the harness stopped `agent-team` by hand. apply_product.py, a step INSTALL has anyway, puts STOP into
    every other folder of products/ and never into the race's."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("apply_product", ROOT / "deploy" / "race" / "apply_product.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    root = tmp_path / "clone"
    (root / "deploy" / "race").mkdir(parents=True)
    (root / "deploy" / "race" / "product.race.yaml").write_text((ROOT / "deploy" / "race" / "product.race.yaml").read_text(encoding="utf-8"),
                                                              encoding="utf-8")
    for slug in ("laliga", "agent-team", "toybox"):
        (root / "products" / slug).mkdir(parents=True)
    (root / "products" / "laliga" / "product.yaml").write_text("slug: laliga\nname: laliga\n", encoding="utf-8")
    (root / "products" / "agent-team" / "product.yaml").write_text("slug: agent-team\n", encoding="utf-8")
    monkeypatch.setattr(mod, "ROOT", root)
    assert mod.main(["laliga"]) == 0
    assert (root / "products" / "agent-team" / "STOP").exists() and (root / "products" / "toybox" / "STOP").exists()
    assert not (root / "products" / "laliga" / "STOP").exists()


@pytest.mark.parametrize("role", ["reviewer", "role-persona", "persona", "tester"])
def test_the_race_product_lets_team_fetch_read_its_site(tmp_path: Path, monkeypatch, role):
    """The trial run of B (08.12, Q-0005): the race's host is 127.0.0.1:8080, and team-fetch compares the URL's hostname with
    no port — the reviewer could not open the site. The same holds in the old framework, so the fix is a setting for both,
    not code: the race product names the bare host in `extra_hosts`. After apply_product, a role's team-fetch reads
    http://127.0.0.1:8080/ (any port of 127.0.0.1) and still refuses a foreign host."""
    import http.server
    import importlib.util
    import socket
    import threading
    from team import config as C, fetch
    from team.cycle import Cycle
    from test_parallel_lanes import LaneRunner, _settings
    spec = importlib.util.spec_from_file_location("apply_product", ROOT / "deploy" / "race" / "apply_product.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    st = _settings(tmp_path)
    clone = tmp_path / "clone"
    (clone / "deploy" / "race").mkdir(parents=True)
    (clone / "deploy" / "race" / "product.race.yaml").write_text((ROOT / "deploy" / "race" / "product.race.yaml").read_text(encoding="utf-8"),
                                                               encoding="utf-8")
    d = clone / "products" / "laliga"
    d.mkdir(parents=True)
    (d / "product.yaml").write_text("slug: laliga\nname: laliga\nhost: 127.0.0.1:8080\n", encoding="utf-8")
    monkeypatch.setattr(mod, "ROOT", clone)
    assert mod.main(["laliga"]) == 0
    st.products_dir.mkdir(parents=True, exist_ok=True)
    import shutil
    shutil.copytree(d, st.products_dir / "laliga")
    (st.products_dir / "laliga" / "VISION.md").write_text("# V\n", encoding="utf-8")
    p = C.load_product(st, st.products_dir / "laliga")
    cyc = Cycle(st, p, LaneRunner(), "c1")
    allowed = cyc._allowed_hosts(role)
    cyc.store.close()
    monkeypatch.setenv("TEAM_ALLOWED_HOSTS", allowed)
    monkeypatch.setenv("TEAM_PAUSE", "0")
    monkeypatch.chdir(tmp_path)
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    httpd = http.server.HTTPServer(("127.0.0.1", port), http.server.SimpleHTTPRequestHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        assert fetch.main([f"http://127.0.0.1:{port}/"]) == 0          # the site's host (the stand serves 8080; any port of 127.0.0.1)
    finally:
        httpd.shutdown()
    assert fetch.main(["http://evil.example/"]) == 3


def test_apply_product_runs_twice_and_keeps_the_onboardings_own_file(tmp_path: Path, monkeypatch):
    """09.12: INSTALL runs apply_product before the plan step (the plan must know the article engine) and after the
    approval; the second run keeps the onboarding's own product.yaml as the backup, and the plan's stage is set back to M0."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("apply_product", ROOT / "deploy" / "race" / "apply_product.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    clone = tmp_path / "clone"
    (clone / "deploy" / "race").mkdir(parents=True)
    (clone / "deploy" / "race" / "product.race.yaml").write_text((ROOT / "deploy" / "race" / "product.race.yaml").read_text(encoding="utf-8"),
                                                               encoding="utf-8")
    d = clone / "products" / "laliga"
    d.mkdir(parents=True)
    own = "slug: laliga\nname: laliga\nhost: 127.0.0.1:8080\nonboarding: {state: questions}\n"
    (d / "product.yaml").write_text(own, encoding="utf-8")
    monkeypatch.setattr(mod, "ROOT", clone)
    assert mod.main(["laliga"]) == 0
    raw = yaml.safe_load((d / "product.yaml").read_text(encoding="utf-8"))
    assert str(raw["writer"]["engine_cmd"]).strip() and raw["onboarding"] == {"state": "questions"}   # the plan step sees the engine
    raw.update(stage="M2", onboarding={"state": "done"})                                              # what the plan step writes
    (d / "product.yaml").write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    assert mod.main(["laliga"]) == 0
    assert (d / "product.yaml.before-race").read_text(encoding="utf-8") == own
    raw = yaml.safe_load((d / "product.yaml").read_text(encoding="utf-8"))
    assert raw["stage"] == "M0" and raw["onboarding"] == {"state": "done"}
