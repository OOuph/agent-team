"""`cycle.flow.refill_until_idle` — a freed seat takes the next startable task as long as there is one (29.11).

ai-battles, 28.11: the three developer seats stood idle 1352 of 4228 minutes; 1247 of them in the 17 cycles of 19 where,
when the refill window closed by the clock (60 minutes), 23–34 developer tasks could still have been started. Cycle
20261128T2330: 29 such tasks and three free seats. This switch is the cheapest form of «a queue instead of cycles»: the
cycle stays, its window does not close by the clock."""
from __future__ import annotations

import time
from pathlib import Path

from team.cycle import Cycle

from cycle_invariants import SETTINGS, all_switches_on
from test_parallel_lanes import LaneRunner, _events, _product, _settings

import copy


def _cycle(tmp_path: Path, until_idle: bool, **flow):
    cfg = copy.deepcopy(SETTINGS["game"])
    cfg["cycle"]["flow"].update({"refill_until_idle": until_idle, **flow})
    st = _settings(tmp_path, cfg)
    p = _product(st)
    cyc = Cycle(st, p, LaneRunner(), "c1")
    now = time.monotonic()
    cyc._refill_closed = None
    cyc._refill_deadline = now - 3600          # the phase is two hours old: both clocks of the window ran out long ago
    cyc._refill_last = now - 1800
    cyc._refill_hard = now + 3600
    return st, p, cyc


def test_the_clock_does_not_close_the_window_while_the_switch_is_on(tmp_path: Path):
    st, p, cyc = _cycle(tmp_path / "on", True)
    assert p.flow.refill_until_idle and cyc.refill_open() and cyc.refill_open()
    assert _events(p, "flow.refill_closed") == []
    cyc.store.close()
    st, p, cyc = _cycle(tmp_path / "off", False)
    assert not cyc.refill_open()                                       # as before: closed by refill_max_min
    assert "refill_max_min" in _events(p, "flow.refill_closed")[0]["detail"]["why"]
    cyc.store.close()


def test_what_still_closes_it_the_hard_length_and_a_stop(tmp_path: Path):
    st, p, cyc = _cycle(tmp_path / "hard", True)
    cyc._refill_hard = time.monotonic() - 1
    assert not cyc.refill_open()
    assert "refill_idle_max_min (240 min)" in _events(p, "flow.refill_closed")[0]["detail"]["why"]
    cyc.store.close()
    st, p, cyc = _cycle(tmp_path / "stop", True)
    (p.dir / "STOP").write_text("the operator stopped it", encoding="utf-8")
    assert not cyc.refill_open() and _events(p, "flow.refill_closed")
    cyc.store.close()


def test_the_setting_its_range_and_the_scenario_sets(tmp_path: Path):
    st, p, cyc = _cycle(tmp_path / "a", True, refill_idle_max_min=5)
    assert p.flow.refill_idle_max_min >= p.flow.refill_min            # never below the window it replaces
    cyc.store.close()
    plain = _product(_settings(tmp_path / "b"))
    assert plain.flow.refill_until_idle is False and plain.flow.refill_idle_max_min == 240
    assert "refill_until_idle" not in all_switches_on()["flow"]       # a trial, not how the game runs: the scenario sets leave it off
