"""01.12, ai-battles: `team stop ai-battles` at 20:22 placed the STOP file; at 20:37 the running cycle started a new run,
review-T-1202. A STOP stopped the phases and the refill, but the reviews queued inside the cycle checked only a drain
request. `cycle.guards.stop_drains`: a STOP that comes mid-cycle acts as a drain request. Off = as before."""
from __future__ import annotations

import threading
from pathlib import Path

import pytest

from team import drain
from team.cycle import Cycle

from cycle_invariants import SETTINGS, run_cycle, violations
from test_parallel_lanes import LaneRunner, _commit, _events, _product, _settings, _state, _task

PHASES = ["review", "triage", "execute", "measure"]


@pytest.fixture(autouse=True)
def _look_every_time(monkeypatch):
    monkeypatch.setattr(drain, "CACHE_S", 0.0)


def _stop_mid_cycle(tmp_path: Path, name: str, on: bool):
    st = _settings(tmp_path, SETTINGS[name])
    p = _product(st)
    if on:
        p.raw.setdefault("cycle", {}).setdefault("guards", {})["stop_drains"] = True
    devs = [_task(p, "developer", f"dev {i}") for i in range(8)]
    r = LaneRunner(sleep=0.3)
    stopped = threading.Event()

    def dev(cwd: Path, n: int):
        if not stopped.is_set():
            stopped.set()
            p.stop_file.write_text("owner\n")                          # `team stop` while the first developer run is going
        _commit(cwd, f"src/part-{cwd.name}.ts", "part\n")
    r.work["developer"] = dev
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, PHASES)
    cyc.store.close()
    return st, p, r, cyc, res, devs


@pytest.mark.parametrize("name", sorted(SETTINGS))
def test_a_stop_in_the_middle_of_a_cycle_starts_nothing_new(tmp_path: Path, name: str):
    st, p, r, cyc, res, devs = _stop_mid_cycle(tmp_path, name, on=True)
    assert violations(cyc, p, res) == []
    started = len(r.cwds.get("developer", []))
    seats = 4 if name == "game" else 2
    assert 1 <= started <= seats, (started, r.calls)
    assert "reviewer" not in r.calls and "tester" not in r.calls          # no review run after the STOP
    assert "measure" not in res["phases"]
    assert len([t for t in devs if _state(p, t)["state"] == "ready"]) == len(devs) - started
    ev = _events(p, "cycle.drain")
    assert len(ev) == 1 and "stopped" in str(ev[0])


def test_off_a_stop_does_not_count_as_a_drain(tmp_path: Path):
    st = _settings(tmp_path, SETTINGS[sorted(SETTINGS)[0]])
    p = _product(st)
    p.stop_file.write_text("owner\n")
    cyc = Cycle(st, p, LaneRunner(), "c1")
    assert cyc.draining() is None
    p.raw.setdefault("cycle", {}).setdefault("guards", {})["stop_drains"] = True
    assert "stopped" in (cyc.draining() or "")
    cyc.store.close()
