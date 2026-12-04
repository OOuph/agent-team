"""`cycle.guards.drop_checkouts` (04.12: the server's disk at 100 % — ~60 GB of play-test and suite checkouts of one day,
kept 24 h by `team reap`): the play-test checkout goes as soon as its review is over; server.log stays."""
from __future__ import annotations

from pathlib import Path

from team.cycle import Cycle

from test_auth_stop import OK, CapRunner, _setup


def _playtest(c: Cycle, tid: str) -> Path:
    work = c.p.work_dir / c.cycle_id / f"playtest-{tid}"
    (work / "checkout" / "node_modules" / "x").mkdir(parents=True)
    (work / "checkout" / "src").mkdir(parents=True)
    (work / "checkout" / "src" / "a.ts").write_text("x")
    (work / "server.log").write_text("started\n")
    return work


def test_on_the_play_test_checkout_goes_with_the_review(tmp_path: Path):
    st, p = _setup(tmp_path, {"drop_checkouts": True})
    c = Cycle(st, p, CapRunner(OK), "c1")
    work = _playtest(c, "T-1")
    c.drop_review_dirs("T-1")
    assert not (work / "checkout").exists() and (work / "server.log").is_file()
    c.store.close()


def test_off_the_play_test_checkout_stays_without_node_modules(tmp_path: Path):
    st, p = _setup(tmp_path, None)
    c = Cycle(st, p, CapRunner(OK), "c1")
    work = _playtest(c, "T-1")
    c.drop_review_dirs("T-1")
    assert (work / "checkout" / "src" / "a.ts").is_file() and not (work / "checkout" / "node_modules").exists()
    c.store.close()
