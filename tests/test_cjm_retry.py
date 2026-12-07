"""L-21 (new version): a defect of the site only after a repeated failure of its live test.

ai-battles 03–05.12: the check of player journeys filed 63 defects, 57 were rejected — a live test that failed once (a
time limit, the test guest's limit, a slow host) became a defect of the site at once, and the repeat waited for the next
daily check. Now the first failure by the test's assertion replays the journey at the head of the very next part of the
same check; a second failure in a row is the defect. A failure of the infrastructure neither starts nor continues the
series."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from team.runner import RunResult
from team.store import Store

from test_cjm import _tasks
from test_cjm_batches import _check, _cycle
from test_game_metrics import _settings

pytestmark = pytest.mark.nv


class DuelRunner:
    """Every journey passes; «duel» answers from `duel` in turn (evidence of a failure, or None = passes)."""

    def __init__(self, duel: list[str | None]):
        self.duel, self.prompts = list(duel), []

    def run(self, role, prompt, schema, *, max_usd, cwd, **kw):
        self.prompts.append(prompt)
        ids = re.findall(r"(?m)^- `([a-z0-9._-]+)` — ", prompt)
        crit = []
        for j in ids:
            ev = self.duel.pop(0) if j == "duel" and self.duel else None
            crit.append({"criterion": f"{j}: desktop", "met": ev is None, "evidence": ev or "team-play: passed"})
        out = {"verdict": "fail" if any(not c["met"] for c in crit) else "pass", "steps": [], "scenarios": [], "criteria": crit, "summary": "part."}
        return RunResult(True, out, {"total_cost_usd": 0.1}, 0.1, 2, None, session_id="s", duration_s=1.0)


def _defects(p):
    return [x["title"] for x in _tasks(p) if x["title"].startswith("CJM `duel` fails")]


def _run_until_done(st, p, check, r, n=6):
    for i in range(n):
        t = {x["id"]: x for x in _tasks(p)}[check]
        if t["state"] == "done":
            return t
        _cycle(st, p, r, f"c{i}")
    return {x["id"]: x for x in _tasks(p)}[check]


def test_a_live_test_that_failed_once_by_its_time_limit_is_no_defect(tmp_path: Path):
    st = _settings(tmp_path)
    p, check = _check(st)
    r = DuelRunner(["Timeout 30000ms exceeded while waiting for the battle to start", None])
    t = _run_until_done(st, p, check, r)
    assert t["state"] == "done" and _defects(p) == []
    s = Store(p.dir)
    kinds = [e["kind"] for e in s.events() if e["subject"] == check]
    s.close()
    assert "cjm.infra_fail" in kinds and "cjm.retry" not in kinds


def test_a_failure_by_the_assertion_is_replayed_in_the_next_part_and_a_pass_files_nothing(tmp_path: Path):
    st = _settings(tmp_path)
    p, check = _check(st)
    r = DuelRunner(["expect(locator('#winner')).toBeVisible() failed", None])
    t = _run_until_done(st, p, check, r)
    assert t["state"] == "done" and _defects(p) == []
    duel_parts = [i for i, pr in enumerate(r.prompts) if re.search(r"(?m)^- `duel` — ", pr)]
    assert len(duel_parts) == 2 and duel_parts[1] == duel_parts[0] + 1             # replayed in the very next part
    assert re.findall(r"(?m)^- `([a-z0-9._-]+)` — ", r.prompts[duel_parts[1]])[0] == "duel"    # … at its head


def test_a_second_failure_by_the_assertion_in_a_row_is_the_defect(tmp_path: Path):
    st = _settings(tmp_path)
    p, check = _check(st)
    r = DuelRunner(["expect(locator('#winner')).toBeVisible() failed", "expect(locator('#winner')).toBeVisible() failed again"])
    t = _run_until_done(st, p, check, r)
    assert t["state"] == "done" and _defects(p) == ["CJM `duel` fails on the live site: Duel"]
