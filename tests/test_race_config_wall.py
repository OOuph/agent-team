"""The second trial run of B (09.12): the writer task of the engine never started — team.yaml's seats have no `writer`, and
neither the race profile nor product.race.yaml added one. Ten checks missed it: the tests and the toybox set the seats
themselves, the race's real configuration (team.yaml + deploy/profiles/race.yaml + product.race.yaml after apply_product)
was never run as a whole. These tests run it as a whole."""
from __future__ import annotations

import importlib.util
import json
import shutil
import stat
from pathlib import Path

import pytest
import yaml

from team import config as C
from team import gitops
from team.cycle import EXEC_ROLES, Cycle, schema
from team.store import Store

from test_parallel_lanes import LaneRunner

from test_writer import _engine_after

pytestmark = pytest.mark.nv

ROOT = Path(__file__).resolve().parents[1]


def _race_settings(tmp_path: Path) -> C.Settings:
    raw = yaml.safe_load((ROOT / "team.yaml").read_text(encoding="utf-8")) or {}
    raw = C.apply_profile(raw, "race")
    st = C._merge(C.DEFAULTS, raw)
    return C.Settings(st, tmp_path, tmp_path / "products", tmp_path / "data", tmp_path / "data" / "repos")


def _race_product(tmp_path: Path, st: C.Settings, monkeypatch, engine: Path, day_file: Path) -> C.Product:
    """The race product the way INSTALL makes it: the onboarding's product.yaml, then apply_product.py; only the paths of
    the race server are pointed at this test (the engine, the day file, the site's repository)."""
    spec = importlib.util.spec_from_file_location("apply_product", ROOT / "deploy" / "race" / "apply_product.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    clone = tmp_path / "clone"
    (clone / "deploy" / "race").mkdir(parents=True)
    shutil.copy2(ROOT / "deploy" / "race" / "product.race.yaml", clone / "deploy" / "race" / "product.race.yaml")
    d = clone / "products" / "laliga"
    d.mkdir(parents=True)
    (d / "product.yaml").write_text("slug: laliga\nname: laliga\nprofile: site\nhost: 127.0.0.1:8080\nrepo: {url: '', branch: main}\n"
                                    "onboarding: {state: done}\n", encoding="utf-8")
    monkeypatch.setattr(mod, "ROOT", clone)
    assert mod.main(["laliga"]) == 0
    raw = yaml.safe_load((d / "product.yaml").read_text(encoding="utf-8"))
    raw["repo"]["url"] = ""                                   # a local repository for the test
    raw["writer"].update(engine_cmd=f"{engine} {{day}}", day_file=str(day_file), engine_stop_cmd="true", check_cmd="true")
    dst = st.products_dir / "laliga"
    dst.mkdir(parents=True)
    (dst / "product.yaml").write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    (dst / "VISION.md").write_text("# VISION\n\nGoals: G1.\n", encoding="utf-8")
    p = C.load_product(st, dst)
    repo = gitops.init_local(p.repo_dir)
    (repo / "README.md").write_text("the race site\n", encoding="utf-8")
    gitops.git(repo, "add", "-A"); gitops.git(repo, "commit", "-q", "-m", "init")
    return p


def _engine(tmp_path: Path) -> tuple[Path, Path]:
    seen = tmp_path / "seen.txt"
    eng = tmp_path / "engine.sh"
    eng.write_text(f"#!/bin/bash\necho $1 >> {seen}\nmkdir -p reviews\n"
                   "printf '<!-- race-review stem=b1 kind=preview day=%s engine=stub -->\\nThe preview of b1.\\n' \"$1\" > reviews/b1.md\nexit 0\n",
                   encoding="utf-8")
    eng.chmod(eng.stat().st_mode | stat.S_IEXEC)
    return eng, seen


def test_in_the_race_configuration_the_writer_task_takes_a_seat_and_reaches_the_engine(tmp_path: Path, monkeypatch):
    st = _race_settings(tmp_path)
    eng, seen = _engine(tmp_path)
    day_file = tmp_path / "CURRENT_DAY"
    day_file.write_text("2026-12-01\n", encoding="utf-8")
    p = _race_product(tmp_path, st, monkeypatch, eng, day_file)
    r = LaneRunner()
    r.answers["po"] = {"decisions": [], "answers": [], "owner_questions": [], "no_new_tasks": True, "digest_md": "d", "ready_tasks": []}
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["triage"])
    cyc.store.close()
    s = Store(p.dir)
    w = [t for t in s.tasks() if t.get("role") == "writer"]
    s.close()
    assert len(w) == 1 and w[0]["day"] == "2026-12-01", "the build's writer task is cut"
    cyc = Cycle(st, p, r, "c2")
    cyc.run(["execute"])
    cyc.store.close()
    _engine_after(cyc)
    assert seen.exists() and seen.read_text(encoding="utf-8").split()[0] == "2026-12-01", "the writer task took a seat and ran the engine"


def _roles_of(sch: dict, key: str) -> set[str]:
    return set(sch["properties"][key]["items"]["properties"]["role"]["enum"])


def test_every_role_that_can_get_a_task_in_the_race_has_a_seat(tmp_path: Path, monkeypatch):
    """The wall: the PO's schema (with the engine's `writer`), the onboarding's starting set, the split of a game day (writer
    and developer) — each of their roles has a seat in the race's final configuration and can be run."""
    from team import writer as writer_mod
    st = _race_settings(tmp_path)
    eng, _ = _engine(tmp_path)
    day_file = tmp_path / "CURRENT_DAY"
    day_file.write_text("2026-12-01\n", encoding="utf-8")
    p = _race_product(tmp_path, st, monkeypatch, eng, day_file)
    wcfg = writer_mod.settings(p)
    po = writer_mod.allow_writer(schema("po-decision"), "ready_tasks")
    onb = writer_mod.allow_writer(schema("onboarding-plan"), "backlog")
    roles = _roles_of(po, "ready_tasks") | _roles_of(onb, "backlog") | {"writer", "developer"}
    assert writer_mod.engine_on(wcfg) and "writer" in roles
    cyc = Cycle(st, p, LaneRunner(), "c1")
    slots = cyc.execute_slots()
    missing = sorted(r for r in roles if r not in EXEC_ROLES or cyc.seat_key(r, slots) is None)
    cyc.store.close()
    assert not missing, f"roles with no seat in the race: {missing} (seats: {slots})"
