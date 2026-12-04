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
    monkeypatch.setattr(site_publish, "_start", lambda cfg, log_path, fast=True: started.append({**cfg, "fast": fast}) or 4242)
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


def test_dev_max_wait_builds_despite_a_stream_of_commits(tmp_path: Path, monkeypatch):
    """Hit the Line 04.12: nine seats commit every few minutes; the debounce held the build ~1.5 h."""
    st, p, _ = _setup(tmp_path, extra="  max_wait_min: 30\n")
    live = _old_commit(p, "src/a.txt", "built", 120)
    _old_commit(p, "src/b.txt", "first release after the build", 40)
    _old_commit(p, "src/c.txt", "just released", 2)
    got, started = _tick(st, p, monkeypatch, live)
    assert got["action"] == "started" and got["waited_min"] == 40.0 and len(started) == 1
    st2, p2, _ = _setup(tmp_path / "b", extra="  max_wait_min: 30\n")
    live2 = _old_commit(p2, "src/a.txt", "built", 120)
    _old_commit(p2, "src/b.txt", "released", 20)
    _old_commit(p2, "src/c.txt", "just released", 2)
    got2, started2 = _tick(st2, p2, monkeypatch, live2)
    assert got2["action"] == "debounce" and not started2       # behind 20 min < 30: still the debounce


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


def _data_setup(tmp_path: Path, exit_code: int, requests: int = 11):
    check = tmp_path / "build" / "data-check.sh"
    st, p, build = _setup(tmp_path, mode="data", extra=f"  check: {check}\n  check_minute: 23\n  safety_utc: 6\n")
    check.write_text(f"#!/usr/bin/env bash\necho x >> \"$(dirname \"$0\")/checked\"\n"
                     f"echo '{{\"new\": {1 if exit_code == 0 else 0}, \"requests\": {requests}}}'\nexit {exit_code}\n",
                     encoding="utf-8")
    return st, p, build


def test_data_mode_without_check_is_off():
    assert site_publish.settings({"publish": {"mode": "data", "build": "/x/run-daily.sh"}})["mode"] == ""


def test_data_check_new_results_start_a_full_build_once_an_hour(tmp_path: Path, monkeypatch):
    st, p, build = _data_setup(tmp_path, exit_code=0)
    at = NOW.replace(minute=25)
    # the safety build of the day already ran: only the check can ask for a build
    site_publish._write_state(site_publish._state_path(st, p.slug), {"last_full_date": at.strftime("%Y-%m-%d")})
    got, started = _tick(st, p, monkeypatch, "", now=at)
    assert got["action"] == "started" and started[0]["fast"] is False and got["requests_today"] == 11
    got2, started2 = _tick(st, p, monkeypatch, "", now=at + timedelta(minutes=10))
    assert got2["action"] == "waiting" and not started2
    assert (build.parent / "checked").read_text().count("x") == 1      # one check an hour
    assert site_publish.requests_today(st, p, now=at) == 11


def test_data_check_waits_for_its_minute_and_counts_requests(tmp_path: Path, monkeypatch):
    st, p, build = _data_setup(tmp_path, exit_code=1, requests=2)
    site_publish._write_state(site_publish._state_path(st, p.slug), {"last_full_date": "2026-12-02"})
    got, _ = _tick(st, p, monkeypatch, "", now=NOW.replace(minute=5))
    assert got["action"] == "waiting" and not (build.parent / "checked").exists()
    got, started = _tick(st, p, monkeypatch, "", now=NOW.replace(minute=30))
    assert got["action"] == "waiting" and not started and got["check"]["exit"] == 1
    got, _ = _tick(st, p, monkeypatch, "", now=NOW.replace(hour=13, minute=24))
    assert got["requests_today"] == 4
    assert "запросов данных сегодня: 4" in site_publish.report_label(st, p, NOW)       # the test's day, not the real one


def test_data_safety_build_once_a_day(tmp_path: Path, monkeypatch):
    st, p, _ = _data_setup(tmp_path, exit_code=1)
    got, _ = _tick(st, p, monkeypatch, "", now=NOW.replace(hour=5, minute=0))
    assert got["action"] == "waiting"
    got, started = _tick(st, p, monkeypatch, "", now=NOW.replace(hour=6, minute=1))
    assert got["action"] == "started" and got["why"] == "daily safety build"
    got, started = _tick(st, p, monkeypatch, "", now=NOW.replace(hour=9, minute=1))
    assert got["action"] == "waiting" and not started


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
    st, p, _ = _setup(tmp_path)
    monkeypatch.setattr(cli.C, "load", lambda: st)
    monkeypatch.setattr(live_build, "live_commit", lambda *a, **k: "")
    assert cli.main(["publish-tick", "--product", "site", "--dry-run"]) == 0
    assert '"action":' in capsys.readouterr().out


def test_report_shows_the_mode():
    from team import report
    led = {"since": "2026-12-02T00:00:00", "until": "2026-12-02T12:00:00", "hours": 12.0,
           "products": [{"name": "Site", "publish": "dev", "spend_usd": {}}]}
    txt = report.narrative_text({"headline": "h", "roles": [], "po": "p"}, led)
    assert "Выкладка сайтов: Site — dev." in txt
