"""R-4 (new version, part 4): the persona of a role. Its card is built from the role's card in VISION; it runs after a
release on what the release built, one batch per release, only for the roles the released tasks name; the release does not
wait for it. It walks only the built steps of the path. A failure gives one open story per pair «role, step»; a repeat
while it is open is an event on it, and after three events the PO gets a line; over `open_max` open stories a failure is
an event only. A persona stopped by time or by the infrastructure did not fail."""
from __future__ import annotations

from pathlib import Path

import pytest

from team.cycle import Cycle
from team.runner import RunResult
from team.store import Store

from test_parallel_lanes import LaneRunner, _commit, _events, _product, _settings

pytestmark = pytest.mark.nv

ROLES = ["Болельщик перед матчем", "Болельщик после матча", "Аналитик", "Журналист"]
STEPS = ["главная", "матч", "прогноз", "аргументы"]
VISION = "# V\n\n## Роли и пути\n\n" + "".join(
    f"### {r}\n- С чем приходит: дело\n- Цель визита: понять матч\n- Шаги: {' → '.join(STEPS)}\n- Признак успеха: дочитал\n\n" for r in ROLES)


def _site(tmp_path: Path, over: dict | None = None):
    st = _settings(tmp_path, over)
    p = _product(st, extra="site_base: http://127.0.0.1:8080\n")
    (p.dir / "VISION.md").write_text(VISION, encoding="utf-8")
    return st, p


_SEQ = [0]


def _released(p, role: str, step: str, title: str = "") -> str:
    _SEQ[0] += 1
    s = Store(p.dir)
    t = s.create_task(title=title or f"{role}: {step}", type_="quality", problem="p", scope="s", acceptance=["works"], goal="G1",
                      created_by="po", role="developer", state="ready")
    s.transition(t["id"], "released", "dispatcher", "merged", force=True, released_at=f"2099-01-01T00:{_SEQ[0] // 60:02d}:{_SEQ[0] % 60:02d}+00:00", released_sha="abc",
                 story={"role": role, "step": step, "text": f"как {role} хочу {step}"})
    s.close()
    return t["id"]


def _walk(fail: str | None = None, reached: list[str] | None = None) -> dict:
    """The persona's answer: every step it was shown is reached, except `fail`."""
    steps = [{"step": s, "reached": s != fail, "url": f"http://127.0.0.1:8080/{i}", "why": "no link to it" if s == fail else "ok"}
             for i, s in enumerate(reached or STEPS)]
    return {"steps": steps, "summary": "walked", "success_seen": fail is None}


def _batch(st, p, r: LaneRunner, name: str = "c1"):
    cyc = Cycle(st, p, r, name)
    n = cyc.run_role_personas()
    cyc.store.close()
    return n


def _stories(p) -> list[dict]:
    s = Store(p.dir)
    try:
        return [t for t in s.tasks() if t.get("persona_story")]
    finally:
        s.close()


def test_one_role_named_of_four_gives_one_persona(tmp_path: Path):
    st, p = _site(tmp_path)
    _released(p, ROLES[2], "главная")
    r = LaneRunner()
    r.answers["role-persona"] = _walk(reached=["главная"])
    _batch(st, p, r)
    assert r.calls.count("role-persona") == 1
    assert "Аналитик" in r.prompts["role-persona"][0]


def test_three_tasks_of_one_release_give_one_batch(tmp_path: Path):
    st, p = _site(tmp_path)
    _released(p, ROLES[0], "главная", "a")
    _released(p, ROLES[0], "матч", "b")
    _released(p, ROLES[1], "главная", "c")
    r = LaneRunner()
    r.answers["role-persona"] = _walk(reached=["главная", "матч"])
    _batch(st, p, r)
    assert r.calls.count("role-persona") == 2                       # one persona per named role, not one per task
    _batch(st, p, r, "c2")
    assert r.calls.count("role-persona") == 2                       # nothing new released: no second batch


def test_the_persona_walks_only_the_built_steps(tmp_path: Path):
    st, p = _site(tmp_path)
    _released(p, ROLES[0], "главная")
    _released(p, ROLES[0], "матч")
    r = LaneRunner()
    r.answers["role-persona"] = _walk(reached=["главная", "матч"])
    _batch(st, p, r)
    prompt = r.prompts["role-persona"][0]
    assert "главная" in prompt and "матч" in prompt and "аргументы" not in prompt.split("BUILT STEPS")[1].split("#")[0]


def test_five_failures_on_one_step_give_one_story_and_four_events(tmp_path: Path):
    st, p = _site(tmp_path)
    for i in range(5):
        _released(p, ROLES[0], "матч", f"release {i}")
        r = LaneRunner()
        r.answers["role-persona"] = _walk(fail="матч", reached=["матч"])
        _batch(st, p, r, f"c{i}")
    stories = _stories(p)
    assert len(stories) == 1 and stories[0]["persona_story"] == {"role": ROLES[0], "step": "матч"}
    assert stories[0]["state"] == "ready" and stories[0]["priority"] == "P1"        # the first role of VISION
    assert len(_events(p, "persona.repeat")) == 4
    assert len(_events(p, "persona.repeat_po")) == 1                                   # the third repeat: a line for the PO
    cyc = Cycle(st, p, LaneRunner(), "cx")
    assert stories[0]["id"] in cyc.role_persona_block()
    cyc.store.close()


def test_a_failure_on_an_unbuilt_step_gives_no_story(tmp_path: Path):
    st, p = _site(tmp_path)
    _released(p, ROLES[0], "главная")
    r = LaneRunner()
    r.answers["role-persona"] = _walk(fail="прогноз", reached=["главная", "прогноз"])
    _batch(st, p, r)
    assert _stories(p) == [] and len(_events(p, "persona.unbuilt_step")) == 1


def test_over_the_limit_of_open_stories_a_failure_is_an_event(tmp_path: Path):
    st, p = _site(tmp_path, {"cycle": {"role_personas": {"open_max": 2}}})
    for i, step in enumerate(["главная", "матч"]):
        _released(p, ROLES[i], step)
    r = LaneRunner()
    r.work["role-persona"] = lambda cwd, n: _walk(fail="главная" if cwd.name.endswith("-1") else "матч",
                                                  reached=["главная"] if cwd.name.endswith("-1") else ["матч"])
    _batch(st, p, r)
    assert len(_stories(p)) == 2
    _released(p, ROLES[2], "прогноз")
    r = LaneRunner()
    r.answers["role-persona"] = _walk(fail="прогноз", reached=["прогноз"])
    _batch(st, p, r, "c2")
    assert len(_stories(p)) == 2 and len(_events(p, "persona.over_limit")) == 1


def test_a_persona_stopped_by_time_did_not_fail(tmp_path: Path):
    st, p = _site(tmp_path)
    _released(p, ROLES[0], "главная")
    r = LaneRunner()
    r.work["role-persona"] = lambda cwd, n: RunResult(False, None, None, 0.1, 3, "timeout after 900s", duration_s=900.0, killed="timeout")
    _batch(st, p, r)
    assert _stories(p) == [] and len(_events(p, "persona.aborted")) == 1


def test_at_most_two_personas_at_once(tmp_path: Path):
    st, p = _site(tmp_path)
    for i, role in enumerate(ROLES):
        _released(p, role, "главная", f"t{i}")
    r = LaneRunner(sleep=0.3)
    r.answers["role-persona"] = _walk(reached=["главная"])
    _batch(st, p, r)
    assert r.calls.count("role-persona") == 4 and r.peak == 2


def test_the_release_does_not_wait_for_the_persona(tmp_path: Path):
    """The merge of a story task happens in the execute phase without any persona run; the batch comes after it."""
    st, p = _site(tmp_path)
    s = Store(p.dir)
    t = s.create_task(title="the match page", type_="quality", problem="p", scope="public/", acceptance=["works"], goal="G1",
                      created_by="po", role="developer", state="ready")
    t["story"] = {"role": ROLES[0], "step": "матч", "text": "как болельщик хочу матч"}
    s.save_task(t)
    s.close()
    r = LaneRunner()
    r.work["developer"] = lambda cwd, n: _commit(cwd, "public/match.html", "<p>m</p>\n", "the page")
    r.answers["role-persona"] = _walk(reached=["матч"])
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["execute"])
    cyc.store.close()
    s = Store(p.dir)
    state = s.task(t["id"])["state"]
    s.close()
    assert state in ("released", "accepted", "done") and "role-persona" not in r.calls
    cyc = Cycle(st, p, r, "c2")
    cyc.run(["collect"])
    cyc.store.close()
    assert r.calls.count("role-persona") == 1
