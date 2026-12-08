"""After the race (the race's unified thread asked about geo on the trial run, 08.12): `cycle.geo_every_h: 0` is «off», as
`voice_every_h: 0` is — the check «N hours since the last report» with N = 0 let geo run every cycle once its gate opened."""
from pathlib import Path

import pytest

from team.cycle import Cycle

from test_parallel_lanes import LaneRunner, _product, _settings

pytestmark = pytest.mark.nv


def test_geo_every_h_zero_never_runs_geo(tmp_path: Path):
    st = _settings(tmp_path, {"cycle": {"geo_every_h": 0}})
    p = _product(st, extra="geo_queries: ['best football stats site in spanish']\nsite_base: http://127.0.0.1:8080\n")
    r = LaneRunner()
    cyc = Cycle(st, p, r, "c1")
    cyc.phase_geo()
    cyc.store.close()
    assert "geo-probe" not in r.calls
