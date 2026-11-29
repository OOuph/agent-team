"""`cycle.flow.fast_store` and `cycle.flow.skip_waiting` (29.11).

ai-battles, cycle 20261128T2330: 933 task files; ONE listing of the tasks took 15 seconds with the Python parser of the
YAML library (1.4 s with the C one), a seat lists the tasks for every task it looks at, and a pick that ended in «not
started: waits for T-…» cost 40 seconds. Eleven such picks: the second and the third developer seat began 8–9 minutes
after the first."""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from team.cycle import Cycle
from team.store import Store

from cycle_invariants import SETTINGS, run_cycle, violations
from test_parallel_lanes import LaneRunner, _commit, _product, _settings, _state, _task

BOTH = pytest.mark.parametrize("name", sorted(SETTINGS))


def _fill(s: Store, n: int = 12) -> list[str]:
    ids = []
    for i in range(n):
        t = s.create_task(title=f"task {i}: «кавычки», тире — и: двоеточие", type_="defect", problem="p\nsecond line", scope="src/", acceptance=["a", "b: c"],
                          goal="G1", created_by="po", state="ready" if i % 3 else "proposed")
        s.add_result(t["id"], {"run_id": f"r{i}", "status": "done", "summary": "done: 100 %", "numbers": [1, 2.5, None, True]})
        ids.append(t["id"])
    return ids


def test_the_fast_store_reads_the_same_records(tmp_path: Path):
    slow, fast = Store(tmp_path / "p"), Store(tmp_path / "p")
    fast.fast = True
    ids = _fill(slow)
    assert fast.tasks() == slow.tasks() and fast.tasks(["ready"]) == slow.tasks(["ready"]) and len(fast.tasks(["ready"])) == 8
    assert fast.task(ids[0]) == slow.task(ids[0]) and fast.task("T-9999") is None
    assert fast.questions() == slow.questions() and fast.observations() == slow.observations()
    slow.close(); fast.close()


def test_what_the_fast_store_hands_out_is_a_copy_and_a_changed_file_is_read_again(tmp_path: Path):
    s = Store(tmp_path / "p")
    s.fast = True
    tid = _fill(s, 3)[1]
    a = s.task(tid)
    a["title"] = "changed in memory only"
    a["results"][0]["summary"] = "changed in memory only"
    assert s.task(tid)["title"] != "changed in memory only" and s.task(tid)["results"][0]["summary"] == "done: 100 %"
    listed = s.tasks(["ready"])[0]
    listed["acceptance"].append("x")
    assert "x" not in s.tasks(["ready"])[0]["acceptance"]
    other = Store(tmp_path / "p")                                      # another process writes: `team task prio`, a lane of another cycle
    t = other.task(tid); t["priority"] = "P0"; other.save_task(t)
    other.transition(tid, "in_progress", "dispatcher", "started", force=True)
    assert s.task(tid)["priority"] == "P0" and s.task(tid)["state"] == "in_progress"
    assert tid not in [x["id"] for x in s.tasks(["ready"])] and tid in [x["id"] for x in s.tasks(["in_progress"])]
    (tmp_path / "p" / "backlog" / f"{tid}.yaml").unlink()
    assert s.task(tid) is None and tid not in [x["id"] for x in s.tasks()]
    s.close(); other.close()


def test_a_listing_by_state_does_not_parse_the_files_again(tmp_path: Path, monkeypatch):
    import team.store as store_mod
    s = Store(tmp_path / "p")
    s.fast = True
    _fill(s, 30)
    s.tasks()
    calls = []
    real = store_mod._parse
    monkeypatch.setattr(store_mod, "_parse", lambda text, fast: calls.append(1) or real(text, fast))
    for _ in range(20):
        assert len(s.tasks(["ready"])) == 20
    assert calls == []                                                 # 20 listings, 600 files looked at, none parsed again
    s.close()


@BOTH
def test_a_seat_does_not_pick_a_task_that_only_waits_for_its_dependency(tmp_path: Path, name: str):
    """Scenario of 28.11 23:31: the head of the queue is a chain — tasks that wait for a task in work — and behind it a
    task that can start. With `skip_waiting` the seats go straight to it and the waiting ones are never picked."""
    st = _settings(tmp_path, SETTINGS[name])
    p = _product(st)
    base = _task(p, "developer", "the first link, in work for the whole cycle")
    chain = [_task(p, "developer", f"link {i}: waits", depends_on=[base]) for i in range(4)]
    free = _task(p, "developer", "nothing holds it")
    r = LaneRunner()

    def dev(cwd: Path, n: int):
        if cwd.name == base:
            time.sleep(0.6)
        _commit(cwd, f"src/part-{cwd.name}.ts", "part\n")
    r.work["developer"] = dev
    cyc = Cycle(st, p, r, "c1")
    res = run_cycle(cyc, ["execute"])
    cyc.store.close()
    assert violations(cyc, p, res, r) == []
    ran = [c.name for c in r.cwds.get("developer", [])]
    assert base in ran
    refused = [x["task"] for x in cyc._not_started if x["task"] in chain]
    if name == "game":
        assert p.flow.skip_waiting and p.flow.fast_store and cyc.store.fast
        assert free in ran and _state(p, free)["state"] != "ready"
        assert not [c for c in chain if cyc.picks.get(c)] or all(_state(p, c)["state"] != "ready" for c in chain if cyc.picks.get(c))
        assert refused == []                                           # no «not started: waits for …» at all
    else:
        assert not p.flow.skip_waiting and not cyc.store.fast          # the defaults: as before
