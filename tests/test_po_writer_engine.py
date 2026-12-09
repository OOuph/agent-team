"""The second trial run of B (09.12.2026, the plan session's decision (б)): with the outside article engine nobody could cut a
writer task but the split of «Игровой день N» — the PO's schema had no `writer`, its prompt said nothing of the engine, and the
harness posts no task for day 0 (the build: 20 reviews and 30 previews). B could write no text of the build in any product.
With `writer.engine_cmd` the PO may give a task to the writer (the engine's route, the current game day fixed at creation,
in the order of the days) and its prompt says how; without the engine nothing changes."""
from __future__ import annotations

import stat
from pathlib import Path

import pytest
import yaml

from team import config as C
from team import onboard
from team.cycle import Cycle, unmet_dependencies
from team.store import Store

from test_writer import _engine_after, WRITER, _setup
from test_writer_engine import DAY

pytestmark = pytest.mark.nv

TEXTS = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")


def _engine(tmp_path: Path, seen: Path) -> Path:
    eng = tmp_path / "engine-day.sh"
    eng.write_text(f"#!/bin/bash\necho $1 >> {seen}\nexit 0\n", encoding="utf-8")
    eng.chmod(eng.stat().st_mode | stat.S_IEXEC)
    return eng


def _race(tmp_path: Path, day: str = "2026-12-01"):
    day_file = tmp_path / "CURRENT_DAY"
    day_file.write_text(day + "\n", encoding="utf-8")
    seen = tmp_path / "seen.txt"
    eng = _engine(tmp_path, seen)
    st, p, tid0, r = _setup(tmp_path / "w", extra=TEXTS + f"  engine_cmd: \"{eng} {{day}}\"\n  day_file: {day_file}\n  editor: false\n" + DAY)
    s = Store(p.dir)
    s.transition(tid0, "rejected", "po", "not this one", force=True)
    s.close()
    return st, p, r, day_file, seen


def _writer_rt(title: str = "Тексты стройки: разборы и превью дня 0") -> dict:
    return {"title": title, "type": "content", "problem": "the build's texts are due", "scope": "every text the engine has due today",
            "acceptance": ["the engine has written every text due for the day"], "goal": "G1", "priority": "P1", "size": "M", "role": "writer"}


def _po_run(st, p, r) -> tuple[dict, str]:
    """One PO run through the cycle; the schema and the prompt the PO got."""
    got: dict = {}
    run = r.run

    def capture(role, prompt, schema, **kw):
        if role == "po":
            got["schema"], got["prompt"] = schema, prompt
        return run(role, prompt, schema, **kw)

    r.run = capture
    r.answers["po"] = {"decisions": [], "answers": [], "owner_questions": [], "no_new_tasks": True, "digest_md": "d", "ready_tasks": []}
    cyc = Cycle(st, p, r, "po1")
    cyc.run(["triage"])
    cyc.store.close()
    assert got, "the PO did not run"
    return got["schema"], got["prompt"]


def _roles(schema: dict) -> list[str]:
    return list(schema["properties"]["ready_tasks"]["items"]["properties"]["role"]["enum"])


def test_with_the_engine_the_po_may_give_a_task_to_the_writer_and_is_told_how(tmp_path: Path):
    st, p, r, _, _ = _race(tmp_path)
    schema, prompt = _po_run(st, p, r)
    assert "writer" in _roles(schema)
    assert "WRITER TASKS" in prompt and "runs the article engine" in prompt and "ONE writer task" in prompt
    assert "Never give a developer a task to start or run the engine" in prompt and "cuts the writer task of the build" in prompt


def test_without_the_engine_the_po_still_may_not_give_a_task_to_the_writer(tmp_path: Path):
    st, p, _, r = _setup(tmp_path / "w")                       # a writer block with no engine (the live products' way)
    schema, prompt = _po_run(st, p, r)
    assert "writer" not in _roles(schema)
    assert "runs the article engine" not in prompt


def test_a_po_writer_task_goes_to_the_engine_with_the_day_it_was_cut_on(tmp_path: Path):
    st, p, r, day_file, seen = _race(tmp_path)
    c = Cycle(st, p, None, "c0")
    c.apply_po({"decisions": [], "answers": [], "owner_questions": [], "no_new_tasks": False, "digest_md": "d", "ready_tasks": [_writer_rt()]}, [])
    c.store.close()
    s = Store(p.dir)
    w = next(t for t in s.tasks() if t.get("role") == "writer" and t["state"] == "ready")
    s.close()
    assert w.get("day") == "2026-12-01"
    day_file.write_text("2026-12-02\n", encoding="utf-8")          # day 1 came before the build's texts ran
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["execute"])
    cyc.store.close()
    _engine_after(cyc)
    assert "writer" not in r.calls, "the writer role is not run: the engine writes"
    assert seen.read_text(encoding="utf-8").split()[0] == "2026-12-01"


def test_a_po_writer_task_is_in_the_order_of_the_days(tmp_path: Path):
    st, p, r, day_file, _ = _race(tmp_path)
    c = Cycle(st, p, None, "c0")
    c.apply_po({"decisions": [], "answers": [], "owner_questions": [], "no_new_tasks": False, "digest_md": "d", "ready_tasks": [_writer_rt()]}, [])
    c.store.close()
    day_file.write_text("2026-12-02\n", encoding="utf-8")
    s = Store(p.dir)
    s.create_task(title="Игровой день 1", type_="ops", problem="", scope="", acceptance=[], goal="G1", created_by="owner", state="ready")
    s.close()
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["triage"])
    cyc.store.close()
    s = Store(p.dir)
    build = next(t for t in s.tasks() if t.get("role") == "writer" and t.get("created_by") == "po" and t["state"] != "rejected")
    day1 = next(t for t in s.tasks() if t.get("day_of") and t.get("day_of") != t["id"])
    held = unmet_dependencies(s, day1)
    s.close()
    assert day1["day"] == "2026-12-02" and build["id"] in held, "day 1's texts wait while the build's texts are in work"


def test_the_split_leaves_a_po_writer_task_named_after_the_game_day_alone(tmp_path: Path):
    st, p, r, _, _ = _race(tmp_path)
    c = Cycle(st, p, None, "c0")
    c.apply_po({"decisions": [], "answers": [], "owner_questions": [], "no_new_tasks": False, "digest_md": "d",
                "ready_tasks": [_writer_rt("Игровой день 0: тексты стройки")]}, [])
    c.store.close()
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["triage"])
    cyc.store.close()
    s = Store(p.dir)
    tasks = [t for t in s.tasks() if t["state"] not in ("rejected",)]
    s.close()
    assert len(tasks) == 1 and tasks[0]["role"] == "writer" and not tasks[0].get("day_split")


# ------------------------------------------------------------------ the build's writer task, cut by the dispatcher (the plan's addition)

def _triage(st, p, r, name: str) -> None:
    r.answers["po"] = {"decisions": [], "answers": [], "owner_questions": [], "no_new_tasks": True, "digest_md": "d", "ready_tasks": []}
    cyc = Cycle(st, p, r, name)
    cyc.run(["triage"])
    cyc.store.close()


def _writers(p) -> list[dict]:
    s = Store(p.dir)
    out = [t for t in s.tasks() if t.get("role") == "writer" and t.get("day")]
    s.close()
    return out


def test_after_the_approval_the_dispatcher_cuts_one_writer_task_for_the_build_without_the_po(tmp_path: Path):
    st, p, r, _, _ = _race(tmp_path)
    _triage(st, p, r, "c1")
    w = _writers(p)
    assert len(w) == 1 and w[0]["day"] == "2026-12-01" and w[0]["priority"] == "P1" and w[0]["created_by"] == "dispatcher" and w[0]["state"] == "ready"
    _triage(st, p, r, "c2")
    assert len(_writers(p)) == 1, "the second cycle cuts no second one"
    s = Store(p.dir)
    s.transition(w[0]["id"], "done", "dispatcher", "texts written", force=True)
    s.close()
    _triage(st, p, r, "c3")
    assert len(_writers(p)) == 1, "a closed build task is not cut again"


def test_a_later_days_writer_task_does_not_stand_for_the_build(tmp_path: Path):
    st, p, r, _, _ = _race(tmp_path)
    s = Store(p.dir)
    later = s.create_task(title="Тексты дня: Игровой день 3", type_="content", problem="", scope="", acceptance=["a"], goal="G1",
                          created_by="dispatcher", role="writer", state="deferred")
    later["day"] = "2026-12-04"
    s.save_task(later)
    s.close()
    _triage(st, p, r, "c1")
    assert sorted(t["day"] for t in _writers(p)) == ["2026-12-01", "2026-12-04"]


@pytest.mark.parametrize("when", ["before the first cycle", "after the build task"])
def test_a_posted_game_day_0_gives_one_writer_task_not_two(tmp_path: Path, when: str):
    st, p, r, _, _ = _race(tmp_path)
    if when == "after the build task":
        _triage(st, p, r, "c0")
    s = Store(p.dir)
    d0 = s.create_task(title="Игровой день 0", type_="ops", problem="", scope="", acceptance=[], goal="G1", created_by="owner", state="ready")["id"]
    s.close()
    _triage(st, p, r, "c1")
    _triage(st, p, r, "c2")
    w = _writers(p)
    s = Store(p.dir)
    d = s.task(d0)
    s.close()
    assert len(w) == 1 and w[0]["day"] == "2026-12-01"
    assert d["role"] == "developer" and w[0]["id"] in (d.get("depends_on") or [])


def test_the_po_cuts_no_second_writer_task_for_the_same_day(tmp_path: Path):
    st, p, r, _, _ = _race(tmp_path)
    _triage(st, p, r, "c1")
    c = Cycle(st, p, None, "c2")
    c.apply_po({"decisions": [], "answers": [], "owner_questions": [], "no_new_tasks": False, "digest_md": "d", "ready_tasks": [_writer_rt()]}, [])
    c.store.close()
    assert len(_writers(p)) == 1


REFUSED = ("This run is not allowed to start the article engine. The command `/home/ubuntu/race-pack/.venv/bin/python -m "
           "race_pack.articles write-due --day 2026-12-01 --detach` was denied twice. Please allow it or start it and tell me the PID.")


def test_a_developer_refused_the_engine_waits_for_the_writer_task_not_for_the_po(tmp_path: Path):
    """The second trial run of B (T-0004, Q-0003): the onboarding's story «the article engine: the day 0 texts and their pages»
    went to the developer; refused `write-due`, it asked the PO and stood blocked an hour. A cycle later it waits for the
    writer task of the day, unblocked, and the question is answered by the dispatcher."""
    st, p, r, _, _ = _race(tmp_path)
    eng = str((writer_eng := Path(str(p.raw["writer"]["engine_cmd"]).split()[0])))
    p.raw["writer"]["engine_cmd"] = f"{eng} -m race_pack.articles write-due --day {{day}} --max 2"
    (p.dir / "product.yaml").write_text(yaml.safe_dump(p.raw, allow_unicode=True), encoding="utf-8")
    p = C.load_product(st, p.dir)
    s = Store(p.dir)
    dev = s.create_task(title="Движок статей: 20 crónicas + 30 previas дня 0 и вывод их на страницы матчей", type_="feature",
                        problem="the build's texts and their pages", scope="reviews/, public/", acceptance=["the texts are on the match pages"],
                        goal="G1", created_by="onboarding", role="developer", state="ready")["id"]
    s.close()
    r.answers["developer"] = {"status": "blocked", "summary": "the engine is refused", "changes": [], "how_to_verify": [], "self_check": [],
                              "question": REFUSED}
    r.work["developer"] = lambda cwd, n: None
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["execute"])
    cyc.store.close()
    _engine_after(cyc)
    s = Store(p.dir)
    assert s.task(dev)["state"] == "blocked" and any(q.get("state") == "open" for q in s.questions())
    s.close()
    _triage(st, p, r, "c2")
    s = Store(p.dir)
    t = s.task(dev)
    qs = [q for q in s.questions() if dev in (q.get("blocks") or [])]
    s.close()
    w = _writers(p)
    assert len(w) == 1 and t["state"] == "ready" and w[0]["id"] in (t.get("depends_on") or [])
    assert qs and all(q["state"] == "answered" and q.get("answered_by") == "dispatcher" for q in qs)


# ------------------------------------------------------------------ the onboarding's starting set

class _SchemaRunner:
    def __init__(self):
        self.schemas: list[dict] = []
        self.prompts: list[str] = []

    def run(self, role, prompt, schema, *, max_usd, cwd, **kw):
        from team.runner import RunResult
        self.schemas.append(schema)
        self.prompts.append(prompt)
        fx = onboard.fixture()
        out = fx["questions"] if "step 1" in prompt else fx["plan"]
        return RunResult(True, out, {"total_cost_usd": 0.2}, 0.2, 2, None, session_id="s", duration_s=1.0)


def _onboard(tmp_path: Path, writer: dict | None) -> dict:
    st = C.Settings(C._merge(C.DEFAULTS, {}), tmp_path, tmp_path / "products", tmp_path / "data", tmp_path / "data" / "repos")
    brief = tmp_path / "brief.md"
    brief.write_text(onboard.SAMPLE_BRIEF.read_text(encoding="utf-8"), encoding="utf-8")
    r = _SchemaRunner()
    onboard.start(st, "g", brief, runner=r)
    if writer is not None:
        f = st.products_dir / "g" / "product.yaml"
        raw = yaml.safe_load(f.read_text(encoding="utf-8"))
        raw["writer"] = writer
        f.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    onboard.apply_answers(st, "g", runner=r)
    return {"schema": r.schemas[-1], "prompt": r.prompts[-1]}


def test_with_the_engine_the_onboarding_may_put_a_writer_task_into_the_starting_set(tmp_path: Path):
    got = _onboard(tmp_path, {"engine_cmd": "true", "texts": ["reviews/*.md"]})
    assert "writer" in got["schema"]["properties"]["backlog"]["items"]["properties"]["role"]["enum"]
    assert "Never give a developer a task to start or run the engine" in got["prompt"]


def test_without_the_engine_the_onboarding_gives_no_task_to_the_writer(tmp_path: Path):
    got = _onboard(tmp_path, None)
    assert "writer" not in got["schema"]["properties"]["backlog"]["items"]["properties"]["role"]["enum"]
    assert "THE ARTICLE ENGINE" not in got["prompt"]


def test_the_engine_with_no_seat_for_the_writer_is_said_aloud(tmp_path: Path):
    """The second trial run of B (T-0012): the writer task waited with no seat; the PO asked the owner for one. Now the
    configuration error is an event every cycle and one observation for the PO — not a task waiting in silence."""
    st, p, r, _, _ = _race(tmp_path)
    st.cycle["execute_slots"].pop("writer")
    _triage(st, p, r, "c1")
    _triage(st, p, r, "c2")
    s = Store(p.dir)
    kinds = [e["kind"] for e in s.events()]
    obs = [o for o in s.observations() if o.get("fingerprint") == "config-writer-no-seat"]
    s.close()
    assert kinds.count("config.writer_no_seat") == 2 and len(obs) == 1
