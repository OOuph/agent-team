"""Site publish mode per product (owner 02.12, Hit the Line: «когда идет режим разработки - сайты выкладывать сразу, как
готовы правки. А обычно - как цифры меняются»). team/site_publish.py, product.yaml `publish:`."""
from __future__ import annotations

import fcntl
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from team import cli, gitops, live_build, site_publish

from test_parallel_lanes import _commit, _product, _settings

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)


def _setup(tmp_path: Path, mode: str = "dev", extra: str = ""):
    st = _settings(tmp_path)
    build = tmp_path / "build" / "run-daily.sh"
    build.parent.mkdir(parents=True)
    build.write_text("#!/usr/bin/env bash\necho \"FAST=$FAST\" > \"$(dirname \"$0\")/ran\"\n", encoding="utf-8")
    block = f"publish:\n  mode: {mode}\n  build: {build}\n  debounce_min: 10\n{extra}" if mode else ""
    p = _product(st, "site", block)
    return st, p, build


def _old_commit(p, rel: str, msg: str, minutes_ago: float = 60) -> str:
    ts = (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    os.environ["GIT_COMMITTER_DATE"] = ts
    try:
        _commit(p.repo_dir, rel, f"{msg}\n", msg)
    finally:
        del os.environ["GIT_COMMITTER_DATE"]
    return gitops.head(p.repo_dir)


def _tick(st, p, monkeypatch, live: str, now=NOW):
    monkeypatch.setattr(live_build, "live_commit", lambda *a, **k: live)
    started: list[dict] = []
    monkeypatch.setattr(site_publish, "_start", lambda cfg, log_path: started.append(cfg) or 4242)
    got = site_publish.tick(st, p, now=now)
    return got, started


def test_off_without_the_block_and_wrong_values_keep_defaults(tmp_path: Path):
    assert site_publish.settings({})["mode"] == ""
    got = site_publish.settings({"publish": {"mode": "fast", "debounce_min": -1, "build": 5}})
    assert got["mode"] == "" and got["debounce_min"] == site_publish.DEFAULTS["debounce_min"] and got["build"] == ""
    st, p, _ = _setup(tmp_path, mode="")
    assert site_publish.tick(st, p, now=NOW)["action"] == "off"


def test_dev_builds_when_main_has_code_the_live_site_lacks(tmp_path: Path, monkeypatch):
    st, p, build = _setup(tmp_path)
    live = _old_commit(p, "src/a.txt", "built", 120)
    _old_commit(p, "src/b.txt", "released fix", 30)
    got, started = _tick(st, p, monkeypatch, live)
    assert got["action"] == "started" and len(started) == 1
    # the same head right after: cooling, no second build while the host has not pulled the new public/ yet
    got2, started2 = _tick(st, p, monkeypatch, live, now=NOW + timedelta(minutes=5))
    assert got2["action"] == "cooling" and not started2


def test_dev_ignores_build_commits_of_public_only(tmp_path: Path, monkeypatch):
    st, p, _ = _setup(tmp_path)
    live = _old_commit(p, "src/a.txt", "built", 120)
    _old_commit(p, "public/index.html", "daily: rebuild public/", 100)
    got, started = _tick(st, p, monkeypatch, live)
    assert got["action"] == "live" and not started


def test_dev_debounces_a_burst_of_releases(tmp_path: Path, monkeypatch):
    st, p, _ = _setup(tmp_path)
    live = _old_commit(p, "src/a.txt", "built", 120)
    _old_commit(p, "src/b.txt", "just released", 3)
    got, started = _tick(st, p, monkeypatch, live)
    assert got["action"] == "debounce" and not started


def test_dev_waits_for_a_running_build(tmp_path: Path, monkeypatch):
    st, p, build = _setup(tmp_path)
    live = _old_commit(p, "src/a.txt", "built", 120)
    _old_commit(p, "src/b.txt", "released fix", 30)
    lock = build.parent / "daily.lock"
    with open(lock, "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        got, started = _tick(st, p, monkeypatch, live)
    assert got["action"] == "busy" and not started


def test_dev_unreadable_marker_builds_once_per_head(tmp_path: Path, monkeypatch):
    st, p, _ = _setup(tmp_path)
    _old_commit(p, "src/b.txt", "released fix", 30)
    got, started = _tick(st, p, monkeypatch, "")
    assert got["action"] == "started"
    got2, started2 = _tick(st, p, monkeypatch, "", now=NOW + timedelta(hours=3))
    assert got2["action"] == "built" and not started2


def test_data_mode_leaves_builds_to_cron(tmp_path: Path, monkeypatch):
    st, p, _ = _setup(tmp_path, mode="data")
    live = _old_commit(p, "src/a.txt", "built", 120)
    _old_commit(p, "src/b.txt", "released fix", 30)
    got, started = _tick(st, p, monkeypatch, live)
    assert got["action"] == "cron" and not started


def test_start_runs_the_build_with_fast_and_status_line(tmp_path: Path):
    st, p, build = _setup(tmp_path)
    cfg = site_publish.settings(p.raw)
    pid = site_publish._start(cfg, tmp_path / "publish.log")
    os.waitpid(pid, 0)
    assert (build.parent / "ran").read_text().strip() == "FAST=1"
    assert site_publish.status_line(p).startswith("publish: dev")


def test_cli_tick_respects_stop(tmp_path: Path, monkeypatch, capsys):
    st, p, _ = _setup(tmp_path)
    monkeypatch.setattr(cli.C, "load", lambda: st)
    p.stop_file.write_text("x")
    assert cli.main(["publish-tick", "--product", "site"]) == 0
    assert "stop" in capsys.readouterr().out


def test_cli_tick_prints_the_decision(tmp_path: Path, monkeypatch, capsys):
    st, p, _ = _setup(tmp_path, mode="data")
    monkeypatch.setattr(cli.C, "load", lambda: st)
    assert cli.main(["publish-tick", "--product", "site"]) == 0
    assert '"action": "cron"' in capsys.readouterr().out


def test_report_shows_the_mode():
    from team import report
    led = {"since": "2026-12-02T00:00:00", "until": "2026-12-02T12:00:00", "hours": 12.0,
           "products": [{"name": "Site", "publish": "dev", "spend_usd": {}}]}
    txt = report.narrative_text({"headline": "h", "roles": [], "po": "p"}, led)
    assert "Выкладка сайтов: Site — dev." in txt
