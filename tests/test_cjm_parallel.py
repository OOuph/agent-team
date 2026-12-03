"""`cycle.cjm.parallel` and `part_s` (03.12, ai-battles T-1466): a part of 4 journeys ran 680 s of e2e one after another and
the next part hit the tester's 1500 s limit (a live match lasts 3 minutes). The dispatcher runs the specs of a part itself,
N at once against the deployed host; the part is sized by the journeys' measured time."""
from __future__ import annotations

import os
import stat
import time
from pathlib import Path

from team import cjm


def _j(jid: str, spec: str | None = None, devices: list[str] | None = None) -> dict:
    return {"id": jid, "title": jid, "spec": spec, "devices": devices or [], "steps": []}


def test_settings_take_parallel_and_part_s_and_refuse_wrong_values():
    ok = cjm.settings(None, {"cjm": {"file": "x.json", "parallel": 2, "part_s": 1100}})
    assert ok["parallel"] == 2 and ok["part_s"] == 1100
    bad = cjm.settings(None, {"cjm": {"file": "x.json", "parallel": 9, "part_s": "long"}})
    assert bad["parallel"] == 0 and bad["part_s"] == 0


def test_a_part_is_sized_by_measured_time():
    todo = [_j("rooms"), _j("tower"), _j("garage"), _j("text-car")]
    dur = {"rooms": {"desktop": 600, "mobile": 600}, "tower": {"desktop": 500, "mobile": 500},
           "garage": {"desktop": 80, "mobile": 80}, "text-car": {"desktop": 300, "mobile": 300}}
    # two browsers at once, 1100 s for the part: rooms alone is 1200/2 = 600; with tower 2200/2 = 1100 fits; garage would not
    assert [j["id"] for j in cjm.part_by_time(todo, ["desktop", "mobile"], dur, 2, 1100, 4)] == ["rooms", "tower"]
    # never empty, never over `most`
    assert [j["id"] for j in cjm.part_by_time(todo, ["desktop", "mobile"], dur, 1, 10, 4)] == ["rooms"]
    assert len(cjm.part_by_time(todo, ["desktop"], {}, 4, 1400, 2)) == 2
    # unmeasured journeys cost PRERUN_DEFAULT_S per device
    assert len(cjm.part_by_time(todo, ["desktop"], {}, 1, cjm.PRERUN_DEFAULT_S * 3, 4)) == 3


def test_prerun_runs_the_specs_at_once_on_the_live_host_only(tmp_path: Path):
    checkout = tmp_path / "co"
    (checkout / "tests").mkdir(parents=True)
    for n in ("a", "b", "c"):
        (checkout / "tests" / f"{n}.spec.ts").write_text("x")
    play = tmp_path / "team-play"
    play.write_text("#!/usr/bin/env bash\nsleep 1\necho \"base=$TEAM_PLAY_BASE_URL fallback=$TEAM_PLAY_LOCAL_FALLBACK lock=$E2E_HOST_LOCK args=$*\"\n"
                    "if [[ \"$*\" == *c.spec* ]]; then echo 'team-play: result tests_failed'; exit 1; fi\necho 'team-play: result passed'\n")
    play.chmod(play.stat().st_mode | stat.S_IEXEC)
    out = tmp_path / "out"
    out.mkdir()
    js = [_j("a", "tests/a.spec.ts"), _j("b", "tests/b.spec.ts"), _j("c", "tests/c.spec.ts"), _j("nospec", "tests/none.spec.ts")]
    t0 = time.time()
    res = cjm.prerun(js, ["desktop", "mobile"], checkout=checkout, base_url="https://live.example", out_dir=out, parallel=3,
                     play_bin=str(play), env=dict(os.environ))
    wall = time.time() - t0
    assert sorted(res) == ["a", "b", "c"]                                   # no spec in the checkout: left to the tester
    assert all(len(v) == 2 for v in res.values())
    assert wall < 5                                                        # 6 runs of 1 s, 3 at once: about 2 s, not 6
    assert {r["reason"] for r in res["a"]} == {"passed"} and {r["reason"] for r in res["c"]} == {"tests_failed"}
    text = (out / "prerun-a-desktop.txt").read_text()
    assert "base=https://live.example" in text and "fallback=0" in text and "lock=off" in text and "--project desktop" in text
    block = cjm.prerun_block(res)
    assert "do not run them again" in block and "`c` desktop: tests_failed" in block
