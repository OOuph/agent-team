"""L-15 (new version): the tester quotes the asserting line of the spec for a criterion it calls met by a test.

ai-battles T-1583, T-1643: «the test passed» while the button was off the screen — the spec never asserted what the
criterion asked. A criterion met by a test without its assertion quoted is not a pass (the task is not accepted)."""
from __future__ import annotations

from pathlib import Path

import pytest

from team.cycle import Cycle

from test_playtest import FakeRunner, _game, _released, _settings
from test_parallel_lanes import _state

pytestmark = pytest.mark.nv


class QuoteRunner(FakeRunner):
    def __init__(self, assertion: str):
        super().__init__()
        self.assertion = assertion

    def run(self, role, prompt, schema, **kw):
        res = super().run(role, prompt, schema, **kw)
        if role == "tester":
            crit = {"criterion": "the winner banner shows after the race", "met": True, "evidence": "tests/e2e/race.spec.ts passed (team-play test)"}
            if self.assertion:
                crit["assertion"] = self.assertion
            res.structured["criteria"] = [crit]
        return res


def test_a_criterion_met_by_a_test_without_its_assertion_is_not_a_pass(tmp_path: Path):
    st = _settings(tmp_path)
    p = _game(st)
    tid = _released(p)
    cyc = Cycle(st, p, QuoteRunner(""), "c1")
    cyc.run(["review"])
    cyc.store.close()
    assert _state(p, tid)["state"] != "accepted"


def test_with_the_asserting_line_quoted_it_passes(tmp_path: Path):
    st = _settings(tmp_path)
    p = _game(st)
    tid = _released(p)
    cyc = Cycle(st, p, QuoteRunner("expect(page.locator('#winner')).toBeVisible()"), "c1")
    cyc.run(["review"])
    cyc.store.close()
    assert _state(p, tid)["state"] == "accepted"
