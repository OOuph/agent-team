"""The CJM check in parts (ai-battles 03.12, T-1390): one tester run had to play 19 journeys on two devices in 1500 s;
four runs ended by the time limit, nothing they played was kept, the PO's «desktop only» never reached the tester, and
after the third failure the task was blocked with no question. `cycle.cjm.per_run`: at most N journeys a run, the
played ones kept on the task, half as many after a timeout, the PO's note in the prompt, a question after three failures."""
from __future__ import annotations

import re
from pathlib import Path

from team import cjm
from team.cycle import Cycle
from team.runner import RunResult
from team.store import Store

from test_cjm import DAY, _tasks, _with_cjm
from test_game_metrics import _settings

THREE = {"journeys": [
    {"id": "first-entry", "title": "First entry", "steps": [{"do": "open /", "expect": "the garage"}], "spec": "tests/e2e/cjm-first-entry.spec.ts"},
    {"id": "tower", "title": "Tower", "steps": [{"do": "open the tower", "expect": "floor 1"}], "spec": "tests/e2e/cjm-tower.spec.ts"},
    {"id": "duel", "title": "Duel", "steps": [{"do": "start a duel", "expect": "a battle"}], "spec": "tests/e2e/cjm-duel.spec.ts"},
]}
BLOCK = {"file": "tests/e2e/cjm.json", "hours_utc": [6, 10], "per_run": 2}


class PartRunner:
    """Answers for the journeys named in the prompt; `timeouts` first calls end by the time limit."""

    def __init__(self, fail: tuple[str, ...] = (), timeouts: int = 0, play_only: int = 0):
        self.fail, self.timeouts, self.prompts, self.play_only = set(fail), timeouts, [], play_only

    def run(self, role, prompt, schema, *, max_usd, cwd, allowed_tools=None, env_extra=None, run_dir=None, run_id="", max_turns=None, **kw):
        self.prompts.append(prompt)
        if self.timeouts:
            self.timeouts -= 1
            return RunResult(False, None, {}, 0.5, 0, "timeout after 1500s", session_id="s", duration_s=1500.0)
        ids = re.findall(r"(?m)^- `([a-z0-9._-]+)` — ", prompt)
        skipped = ids[self.play_only:] if self.play_only else []
        ids = ids[:self.play_only] if self.play_only else ids
        crit = [{"criterion": f"{j}: desktop", "met": False, "evidence": "Not run: the session budget was spent"} for j in skipped] + [{"criterion": f"{j}: desktop", "met": j not in self.fail, "evidence": "team-play: passed" if j not in self.fail else "broken"}
                for j in ids]
        out = {"verdict": "fail" if self.fail & set(ids) else "pass", "steps": [], "scenarios": [], "criteria": crit, "summary": "part."}
        return RunResult(True, out, {"total_cost_usd": 0.1}, 0.1, 2, None, session_id="s", duration_s=1.0)


def _check(st, block=BLOCK):
    p = _with_cjm(st, block=block, journeys=THREE, specs=("first-entry", "tower", "duel"))
    s = Store(p.dir)
    check = cjm.tick(p, s, DAY)[0]
    s.close()
    return p, check


def _cycle(st, p, runner, cid):
    c = Cycle(st, p, runner, cid)
    c.run(["execute"])
    c.store.close()


def test_the_check_goes_in_parts_and_ends_with_all_the_journeys(tmp_path: Path):
    st = _settings(tmp_path)
    p, check = _check(st)
    r = PartRunner(fail=("duel",))
    _cycle(st, p, r, "c1")
    assert re.findall(r"(?m)^- `([a-z0-9._-]+)` — ", r.prompts[0]) == ["first-entry", "tower"]
    t = {x["id"]: x for x in _tasks(p)}[check]
    assert t["state"] == "ready" and sorted(t["cjm_progress"]["played"]) == ["first-entry", "tower"]
    assert not [x for x in _tasks(p) if x["title"].startswith("CJM `")]
    _cycle(st, p, r, "c2")
    assert re.findall(r"(?m)^- `([a-z0-9._-]+)` — ", r.prompts[1]) == ["duel"] and "2 of 3 already played" in r.prompts[1]
    ts = {x["id"]: x for x in _tasks(p)}
    assert ts[check]["state"] == "done" and "2/3 journeys passed" in ts[check]["history"][-1]["note"]
    assert [x["title"] for x in ts.values() if x["title"].startswith("CJM `")] == ["CJM `duel` fails on the live site: Duel"]


def test_a_timeout_halves_the_part_and_three_failures_ask_the_po(tmp_path: Path):
    st = _settings(tmp_path)
    p, check = _check(st)
    r = PartRunner(timeouts=3)
    _cycle(st, p, r, "c1")
    t = {x["id"]: x for x in _tasks(p)}[check]
    assert t["state"] == "ready" and t["cjm_progress"]["batch"] == 1
    _cycle(st, p, r, "c2")
    assert re.findall(r"(?m)^- `([a-z0-9._-]+)` — ", r.prompts[1]) == ["first-entry"]
    _cycle(st, p, r, "c3")
    s = Store(p.dir)
    t = s.task(check)
    qs = [q for q in s.questions() if check in (q.get("blocks") or [])]
    assert t["state"] == "blocked" and len(qs) == 1 and "1500" in qs[0]["question"] and qs[0]["to"] == "po"
    s.close()


def test_the_po_note_reaches_the_tester(tmp_path: Path):
    st = _settings(tmp_path)
    p, check = _check(st)
    s = Store(p.dir)
    s.transition(check, "blocked", "dispatcher", "run failed: timeout after 1500s", force=True)
    s.transition(check, "ready", "po", "returned to work by the PO: Use the desktop frame only; skip phone and crazygames.", force=True)
    s.close()
    r = PartRunner()
    _cycle(st, p, r, "c1")
    assert "Use the desktop frame only; skip phone and crazygames." in r.prompts[0]


def test_without_per_run_one_run_plays_everything_as_before(tmp_path: Path):
    st = _settings(tmp_path)
    p, check = _check(st, block={"file": "tests/e2e/cjm.json", "hours_utc": [6, 10]})
    r = PartRunner(timeouts=3)
    for i in range(3):
        _cycle(st, p, r, f"c{i}")
    s = Store(p.dir)
    assert s.task(check)["state"] == "blocked" and "cjm_progress" not in s.task(check)
    s.close()
    assert all(re.findall(r"(?m)^- `([a-z0-9._-]+)` — ", pr) == ["first-entry", "tower", "duel"] for pr in r.prompts)


def test_a_journey_not_played_waits_for_the_next_part_and_is_not_a_failure(tmp_path: Path):
    st = _settings(tmp_path)
    p, check = _check(st)
    r = PartRunner(play_only=1)
    _cycle(st, p, r, "c1")
    t = {x["id"]: x for x in _tasks(p)}[check]
    assert t["state"] == "ready" and sorted(t["cjm_progress"]["played"]) == ["first-entry"]
    assert not [x for x in _tasks(p) if x["title"].startswith("CJM `")]                     # «not run» filed nothing
    _cycle(st, p, r, "c2")
    assert re.findall(r"(?m)^- `([a-z0-9._-]+)` — ", r.prompts[1]) == ["tower", "duel"]
    _cycle(st, p, r, "c3")
    ts = {x["id"]: x for x in _tasks(p)}
    assert ts[check]["state"] == "done" and "3/3 journeys passed" in ts[check]["history"][-1]["note"]


def test_a_part_that_plays_nothing_is_a_failed_attempt(tmp_path: Path):
    st = _settings(tmp_path)
    p, check = _check(st)

    class Nothing(PartRunner):
        def run(self, role, prompt, schema, **kw):
            self.prompts.append(prompt)
            out = {"verdict": "inconclusive", "steps": [], "scenarios": [], "summary": "one passed elsewhere", "limits": "budget spent",
                   "criteria": [{"criterion": "first-entry: desktop", "met": False, "evidence": "not run"},
                                {"criterion": "tower: desktop", "met": False, "evidence": "not run"},
                                {"criterion": "smoke: ok", "met": True, "evidence": "x"}]}
            return RunResult(True, out, {"total_cost_usd": 0.1}, 0.1, 2, None, session_id="s", duration_s=1.0)
    _cycle(st, p, Nothing(), "c1")
    t = {x["id"]: x for x in _tasks(p)}[check]
    assert t["state"] == "ready" and t["attempts"] == 1 and t["cjm_progress"]["batch"] == 1 and not t["cjm_progress"]["played"]
    assert not [x for x in _tasks(p) if x["title"].startswith("CJM `")]


class LocalRunner(PartRunner):
    """ai-battles 03.12, T-1466: the deployed host has no @live test — the tester ran the spec on a local server, met=true."""

    def __init__(self, local: tuple[str, ...]):
        super().__init__()
        self.local = set(local)

    def run(self, role, prompt, schema, **kw):
        rr = super().run(role, prompt, schema, **kw)
        for c in rr.structured["criteria"]:
            if c["criterion"].split(":")[0] in self.local:
                c["evidence"] = "The deployed host has no @live test for this spec. Local server of the same checkout: passed 4"
        return rr


def test_a_pass_on_a_local_server_is_not_a_pass_of_the_live_site(tmp_path: Path):
    st = _settings(tmp_path)
    p, check = _check(st)
    r = LocalRunner(local=("tower",))
    for i in range(1, 7):
        t = {x["id"]: x for x in _tasks(p)}[check]
        if t["state"] == "done":
            break
        _cycle(st, p, r, f"c{i}")
    t = {x["id"]: x for x in _tasks(p)}[check]
    assert t["state"] == "done"
    played = t["cjm_progress"]["played"]
    assert played["tower"]["met"] is False and played["tower"]["local"] is True
    assert played["first-entry"]["met"] is True
    last = t["results"][-1]
    assert last["verdict"] == "fail" and "only on a local server" in last["summary"]
    titles = [x["title"] for x in _tasks(p)]
    assert any(x.startswith("CJM `tower`: its spec needs a @live") for x in titles)
    assert not any(x.startswith("CJM `tower` fails") for x in titles)        # not a defect of the site


def test_a_spec_with_no_live_test_does_not_hold_the_check(tmp_path: Path, monkeypatch):
    """ai-battles 03.12, T-1469: garage-fast's spec has no @live test — prerun «no_tests_live» in 3 s, the tester «cannot click
    by screenshots», «played none» three parts in a row while 16 journeys waited. Now: the «local only» path — a later try
    at the end of the queue, then reported not-on-the-live-site with a @live spec task; the other journeys go on."""
    from team import playtest
    from team.cycle import cjm_mod
    st = _settings(tmp_path)
    p, check = _check(st, block={**BLOCK, "per_run": 1, "parallel": 2})
    real_start = playtest.start

    def live_start(*a, **kw):
        srv = real_start(*a, **kw)
        srv.local = False                                    # as on the server: the deployed host
        return srv
    monkeypatch.setattr(playtest, "start", live_start)
    monkeypatch.setattr(playtest, "live_base_url", lambda product: "https://live.example")
    monkeypatch.setattr(cjm_mod, "prerun", lambda journeys, *a, **kw: {
        j["id"]: [{"device": "desktop", "rc": 2, "reason": "no_tests_live" if j["id"] == "first-entry" else "passed",
                   "seconds": 3.0, "file": "f", "tail": ""}] for j in journeys})
    class NoClickRunner(PartRunner):
        def run(self, role, prompt, schema, **kw):
            rr = super().run(role, prompt, schema, **kw)
            for c in rr.structured["criteria"]:
                if c["criterion"].startswith("first-entry"):
                    c["met"], c["evidence"] = False, "Not run: interactive steps need a @live test; screenshots can't click"
            return rr
    r = NoClickRunner()
    first_part = []
    for i in range(1, 8):
        t = {x["id"]: x for x in _tasks(p)}[check]
        if t["state"] == "done":
            break
        _cycle(st, p, r, f"c{i}")
        first_part.append(re.findall(r"(?m)^- `([a-z0-9._-]+)` — ", r.prompts[-1]))
    assert first_part[:3] == [["first-entry"], ["tower"], ["duel"]]          # the waiting journey went last, the others went on
    t = {x["id"]: x for x in _tasks(p)}[check]
    assert t["state"] == "done"
    assert t["cjm_progress"]["played"]["first-entry"]["local"] is True
    titles = [x["title"] for x in _tasks(p)]
    assert any(x.startswith("CJM `first-entry`: its spec needs a @live") for x in titles)


def test_an_inconclusive_part_of_a_journey_with_no_live_test_is_not_blocked(tmp_path: Path, monkeypatch):
    """ai-battles 04.12, T-1469: on garage-fast (no @live test) the tester answered «inconclusive: only step 1 observed by
    screenshot»; the dispatcher blocked the check with a PO question twice (Q-0475, Q-0477). Now the «local only» way."""
    from team import playtest
    from team.cycle import cjm_mod
    st = _settings(tmp_path)
    p, check = _check(st, block={**BLOCK, "per_run": 1, "parallel": 2})
    real_start = playtest.start

    def live_start(*a, **kw):
        srv = real_start(*a, **kw)
        srv.local = False
        return srv
    monkeypatch.setattr(playtest, "start", live_start)
    monkeypatch.setattr(playtest, "live_base_url", lambda product: "https://live.example")
    monkeypatch.setattr(cjm_mod, "prerun", lambda journeys, *a, **kw: {
        j["id"]: [{"device": "desktop", "rc": 2, "reason": "no_tests_live" if j["id"] == "first-entry" else "passed",
                   "seconds": 3.0, "file": "f", "tail": ""}] for j in journeys})

    class Inconclusive(PartRunner):
        def run(self, role, prompt, schema, **kw):
            rr = super().run(role, prompt, schema, **kw)
            if "- `first-entry` — " in prompt:
                rr.structured.update({"verdict": "inconclusive", "summary": "Only step 1 of first-entry was observed, by screenshot",
                                      "criteria": [{"criterion": "first-entry: desktop", "met": False,
                                                    "evidence": "Only step 1 observed by screenshot of the live home page"}]})
            return rr
    r = Inconclusive()
    _cycle(st, p, r, "c1")
    t = {x["id"]: x for x in _tasks(p)}[check]
    assert t["state"] == "ready" and "first-entry" in t["cjm_progress"]["local"]     # not blocked, marked
    s = Store(p.dir)
    assert not [q for q in s.questions(["open"]) if check in (q.get("blocks") or [])]
    s.close()
    _cycle(st, p, r, "c2")
    assert re.findall(r"(?m)^- `([a-z0-9._-]+)` — ", r.prompts[-1]) == ["tower"]   # the others go on


def test_parts_run_one_after_another_in_one_seat(tmp_path: Path):
    """ai-battles 04.12, T-1469: an hour between two parts while the next cycle came; `chain_parts` runs them at once."""
    st = _settings(tmp_path)
    p, check = _check(st, block={**BLOCK, "per_run": 1, "chain_parts": 5})
    r = PartRunner()
    _cycle(st, p, r, "c1")
    assert [re.findall(r"(?m)^- `([a-z0-9._-]+)` — ", x) for x in r.prompts] == [["first-entry"], ["tower"], ["duel"]]
    t = {x["id"]: x for x in _tasks(p)}[check]
    assert t["state"] == "done"


def test_a_failed_part_ends_the_chain_and_a_part_that_fits_lets_the_size_grow_back(tmp_path: Path):
    st = _settings(tmp_path)
    p, check = _check(st, block={**BLOCK, "per_run": 2, "chain_parts": 5})
    r = PartRunner(timeouts=1)
    _cycle(st, p, r, "c1")
    assert len(r.prompts) == 1                                              # the timeout: no next part at once
    t = {x["id"]: x for x in _tasks(p)}[check]
    assert t["cjm_progress"]["batch"] == 1
    s = Store(p.dir)
    s.transition(check, "ready", "operator", "again", force=True, attempts=0)
    s.close()
    _cycle(st, p, r, "c2")
    parts = [re.findall(r"(?m)^- `([a-z0-9._-]+)` — ", x) for x in r.prompts[1:]]
    assert parts[0] == ["first-entry"] and parts[1] == ["tower", "duel"]    # 1 fitted → the next part is 2 again


def test_a_journey_with_no_spec_at_all_goes_the_local_way_without_a_second_task(tmp_path: Path, monkeypatch):
    """ai-battles 04.12, T-1539: new journeys with no spec yet (their spec tasks open) — «inconclusive: only URL screenshots,
    no spec», the check blocked with a question. Now the «local only» way, and no @live task beside the open spec task."""
    from team import playtest
    from team.cycle import cjm_mod
    from test_cjm import _with_cjm
    st = _settings(tmp_path)
    p = _with_cjm(st, block={**BLOCK, "per_run": 1, "parallel": 2}, journeys=THREE, specs=("tower", "duel"))   # no first-entry spec
    s = Store(p.dir)
    check = cjm.tick(p, s, DAY)[0]
    s.close()
    real_start = playtest.start

    def live_start(*a, **kw):
        srv = real_start(*a, **kw)
        srv.local = False
        return srv
    monkeypatch.setattr(playtest, "start", live_start)
    monkeypatch.setattr(playtest, "live_base_url", lambda product: "https://live.example")
    monkeypatch.setattr(cjm_mod, "prerun", lambda journeys, *a, checkout, **kw: {     # as the real prerun: no spec, no run
        j["id"]: [{"device": "desktop", "rc": 0, "reason": "passed", "seconds": 3.0, "file": "f", "tail": ""}]
        for j in journeys if j["spec"] and (Path(checkout) / j["spec"]).is_file()})

    class NoSpec(PartRunner):
        def run(self, role, prompt, schema, **kw):
            rr = super().run(role, prompt, schema, **kw)
            if "- `first-entry` — " in prompt:
                rr.structured.update({"verdict": "inconclusive", "summary": "only URL screenshots and no spec",
                                      "criteria": [{"criterion": "first-entry: desktop", "met": False, "evidence": "no spec; URL screenshots only"}]})
            return rr
    r = NoSpec()
    for i in range(1, 8):
        t = {x["id"]: x for x in _tasks(p)}[check]
        if t["state"] == "done":
            break
        assert t["state"] in ("ready", "in_progress"), t["state"]
        _cycle(st, p, r, f"c{i}")
    t = {x["id"]: x for x in _tasks(p)}[check]
    assert t["state"] == "done"
    assert t["cjm_progress"]["played"]["first-entry"]["no_spec"] is True
    titles = [x["title"] for x in _tasks(p)]
    assert not any(x.startswith("CJM `first-entry`: its spec needs a @live") for x in titles)
    assert not any(x.startswith("CJM `first-entry` fails") for x in titles)
