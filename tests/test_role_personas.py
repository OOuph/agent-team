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
    assert stories[0]["state"] == "ready" and stories[0]["priority"] == "P2"        # the first role of VISION: P2 at most (С-2)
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


# ------------------------------------------------------------------ R-6: a dispute of two roles on one step

def _apply(p, role_name: str, built: list[str], fail: str) -> str:
    from team import role_personas as rp, roles_vision
    s = Store(p.dir)
    try:
        roles_ = roles_vision.roles(p.vision())
        role = next(r for r in roles_ if r.name == role_name)
        return rp.apply(s, role, built, _walk(fail=fail, reached=built), rp.settings({}), "run-x", roles_)
    finally:
        s.close()


def test_r6_the_order_of_vision_settles_a_dispute_and_the_loser_files_no_story(tmp_path: Path):
    """(б) B's story built the step, then A's story changed it; B's persona fails there: A is higher in VISION, so the
    dispute is A's — recorded on the step, B's failure there is an event, not a story (and so on every later failure)."""
    from team import role_personas as rp
    st, p = _site(tmp_path)
    _released(p, ROLES[1], "матч", "B builds the match page")
    _released(p, ROLES[0], "матч", "A changes the match page")
    assert _apply(p, ROLES[1], ["матч"], "матч") == "lost_dispute"
    assert _apply(p, ROLES[1], ["матч"], "матч") == "lost_dispute"
    assert _stories(p) == [] and len(_events(p, "persona.lost_dispute")) == 2
    d = rp.disputes(p.dir)["матч"]
    assert d["winner"] == ROLES[0] and d["loser"] == ROLES[1] and d["by"] == "order"
    assert _apply(p, ROLES[0], ["матч"], "матч") == "story"                 # the winner's failure is a story as before


def test_r6_without_an_order_the_owner_decides_or_the_deputy_after_an_hour(tmp_path: Path):
    """(а) The other role of the step is not in VISION: there is no order — a question to the owner; owner 08.12 «заместитель
    на все»: after an hour the deputy takes it. No story waits, other work goes on; an answer naming a role settles it."""
    from datetime import datetime, timedelta, timezone
    from team import deputy, role_personas as rp, roles_vision
    st, p = _site(tmp_path)
    _released(p, ROLES[0], "матч", "A builds the match page")
    _released(p, "Букмекер", "матч", "a role outside VISION changes it")
    s = Store(p.dir)
    other = s.create_task(title="unrelated", type_="quality", problem="p", scope="s", acceptance=["a"], goal="G1", created_by="po", state="ready")
    s.close()
    assert _apply(p, ROLES[0], ["матч"], "матч") == "dispute_asked"
    s = Store(p.dir)
    qs = [q for q in s.questions(["open"]) if q.get("to") == "owner" and "матч" in q["question"]]
    assert len(qs) == 1 and not qs[0].get("owner_only")
    st.raw.setdefault("deputy", {})["after_h"] = 0
    assert any(x["id"] == qs[0]["id"] for x in deputy.due_questions(st, s, now=datetime.now(timezone.utc) + timedelta(days=1)))
    assert s.task(other["id"])["state"] == "ready"
    s.close()
    assert _apply(p, ROLES[0], ["матч"], "матч") == "dispute_waiting" and _stories(p) == []
    s = Store(p.dir)
    s.answer(qs[0]["id"], f"[decided] Главнее {ROLES[0]}: она выше по вижну и ближе к финишу", "deputy", decision=ROLES[0])   # С-5
    rp.settle_disputes(s, roles_vision.roles(p.vision()))
    s.close()
    d = rp.disputes(p.dir)["матч"]
    assert d["winner"] == ROLES[0] and d["by"] == "deputy"
    assert _apply(p, ROLES[0], ["матч"], "матч") == "story"


def test_r6_through_the_cycle_the_loser_of_a_step_files_no_story(tmp_path: Path):
    """The same dispute through a batch of the cycle: both personas fail on the shared step; only the winner's story is filed."""
    st, p = _site(tmp_path)
    _released(p, ROLES[1], "матч", "B builds the match page")
    _released(p, ROLES[0], "матч", "A changes the match page")
    r = LaneRunner()
    r.answers["role-persona"] = _walk(fail="матч", reached=["матч"])
    _batch(st, p, r)
    stories = _stories(p)
    assert r.calls.count("role-persona") == 2
    assert [t["persona_story"]["role"] for t in stories] == [ROLES[0]], "the loser of the dispute filed a story"


def test_c2_a_persona_story_never_goes_before_the_owners_work(tmp_path: Path):
    """С-2 (the third check of 08.12): the top role's stories were P1 and went before «Игровой день N» (P2) and the finish line
    on the one seat of the developer. A persona story is P2 at most (the top role), the rest P3; the race makes them all P3."""
    st, p = _site(tmp_path)
    _released(p, ROLES[0], "матч", "A")
    _released(p, ROLES[1], "главная", "B")
    r = LaneRunner()
    r.work["role-persona"] = lambda cwd, n: _walk(fail="матч" if cwd.name.endswith("-1") else "главная",
                                                  reached=["матч"] if cwd.name.endswith("-1") else ["главная"])
    _batch(st, p, r)
    pr = {t["persona_story"]["role"]: t["priority"] for t in _stories(p)}
    assert pr == {ROLES[0]: "P2", ROLES[1]: "P3"}


def test_c2_the_race_puts_every_persona_story_after_the_owners_work():
    import yaml
    from team import config as C
    root = Path(__file__).resolve().parent.parent
    raw = C._merge(C.DEFAULTS, C.apply_profile(yaml.safe_load((root / "team.yaml").read_text(encoding="utf-8")), "race"))
    from team import role_personas as rp
    cfg = rp.settings(raw["cycle"])
    assert rp.priority_of(cfg, 1) == rp.priority_of(cfg, 2) == "P3"
    race = yaml.safe_load((root / "deploy" / "race" / "product.race.yaml").read_text(encoding="utf-8"))
    assert race["writer"]["day_task"]["priority"] == "P1"            # the game day, split by the dispatcher, goes first


def test_only_the_roles_of_the_released_tasks_walk_even_when_others_have_built_steps(tmp_path: Path):
    """The third check: the test of «one role of four» had no built steps for the others, so «only the named roles» and
    «only the roles with built steps» could not be told apart."""
    st, p = _site(tmp_path)
    for i, role in enumerate(ROLES):
        _released(p, role, "главная", f"old {i}")
    r = LaneRunner()
    r.answers["role-persona"] = _walk(reached=["главная"])
    _batch(st, p, r, "c1")                                    # the first batch: all four were released
    _released(p, ROLES[2], "главная", "new")                  # the next release names one role
    r = LaneRunner()
    r.answers["role-persona"] = _walk(reached=["главная"])
    _batch(st, p, r, "c2")
    assert r.calls.count("role-persona") == 1 and ROLES[2] in r.prompts["role-persona"][0]


def test_l12_a_step_on_reverted_code_is_not_built(tmp_path: Path):
    """The fourth check: the predicates of L-12 were declared and never called. `merged()` is what builds a step now: code
    that L-13 reverted builds nothing."""
    from team import role_personas as rp, roles_vision
    st, p = _site(tmp_path)
    tid = _released(p, ROLES[0], "матч")
    s = Store(p.dir)
    role = roles_vision.roles(p.vision())[0]
    assert rp.built_steps(s, role) == ["матч"]
    t = s.task(tid); t["code"] = {"state": "reverted"}; s.save_task(t)
    assert rp.built_steps(s, role) == []
    s.close()


def test_r6_an_answer_that_picks_no_role_is_asked_again(tmp_path: Path):
    """The fourth check: the dispute's question asked again on an unclear answer had no test."""
    from team import role_personas as rp, roles_vision
    st, p = _site(tmp_path)
    _released(p, ROLES[0], "матч", "A builds the match page")
    _released(p, "Букмекер", "матч", "a role outside VISION changes it")
    assert _apply(p, ROLES[0], ["матч"], "матч") == "dispute_asked"
    s = Store(p.dir)
    q = next(x for x in s.questions(["open"]) if "матч" in x["question"])
    s.answer(q["id"], "Обе важны, решите сами", "owner")
    rp.settle_disputes(s, roles_vision.roles(p.vision()))
    d = rp.disputes(p.dir)["матч"]
    again = next(x for x in s.questions(["open"]) if x["id"] == d["question"])
    s.close()
    assert d.get("waiting") and d["question"] != q["id"] and set(again["options"]) == {ROLES[0], "Букмекер"}
    assert "Обе важны" in again["question"]
