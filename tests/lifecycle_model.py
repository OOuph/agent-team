"""The life cycle of a task as a model the tests can enumerate (owner 28.11: «дыры в переходах находит тест, а не ночь»).

Not a test file. It gives the other lifecycle files three things:

  SITUATIONS  where a task can be: its state plus the hidden variant the code tells apart (an `in_progress` task is
              one of four different things — a run holds it, its run is gone, a review sent it back, it continues a
              partial result; a `blocked` task has a question bound to it or has none; …)
  EVENTS      what can happen to it and who does it: the operator's CLI, a role's question, an answer, the dispatcher's
              housekeeping, a review verdict, a PO decision, the measure phase, a guard, a whole execute phase
  observe()   put a task into a situation, apply an event, and describe what came out as a CELL of the table:
              the state, the error, the question bound to it, the lease, the fields and events written, what a task
              that depends on it sees — and which invariants (`INVARIANTS`) the outcome breaks

The table itself is `tests/task_lifecycle.yaml` (written by `python3 tests/lifecycle_model.py --write`, read by
`tests/test_lifecycle_table.py`); the rules that say which cell is meant and which is a finding are
`tests/task_lifecycle_rules.yaml`. Nothing here reaches the network or starts a role: runs are the stand-in runner.
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import fnmatch
import io
import logging
import random
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import yaml

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))

from team import rules
from team import cli, gitops, locks, replan                      # noqa: E402
from team import config as C                                     # noqa: E402
from team import cycle as cycle_mod                              # noqa: E402
from team.cycle import Cycle                                     # noqa: E402
from team.runner import RunResult                                # noqa: E402
from team.store import TASK_STATES, TRANSITIONS, Store   # noqa: E402,F401 — TRANSITIONS is read by the tests through this module

from cycle_invariants import SETTINGS, run_cycle                 # noqa: E402
from test_parallel_lanes import DONE, FAIL, PASS, LaneRunner, _commit, _killed, _product, _settings   # noqa: E402

log = logging.getLogger("tests.lifecycle")

# ------------------------------------------------------------------ parameters
TABLE_PATH = HERE / "task_lifecycle.yaml"            # the cells, observed from the code (machine-written, reviewed in the PR diff)
RULES_PATH = HERE / "task_lifecycle_rules.yaml"      # hand-written: intent of every cell, the findings, the owner's open questions
DOC_PATH = HERE.parent / "docs" / "task-lifecycle.md"
TABLE_SET = "game"                                   # the settings the table is taken on: every switch on, as the live game runs
EXECUTE_OVER = {"cycle": {"flow": {"review_in_cycle": False}}}   # whole-phase events: a review inside the cycle would depend on timing
OLD_TS = "2020-01-01T00:00:00+00:00"                 # «long ago»: a release the review may take, an acceptance the measure may close
FAKE_SHA = "0" * 40                                  # a commit id in a world without a repository
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
PROPERTY_STEPS = 12                                  # events in one random sequence
PRODUCT_EXTRA = "review:\n  inconclusive: ask\n"     # as the game profile: three unproven reviews are not an acceptance
HALF_CHECK = [{"criterion": "the screen is drawn", "met": True, "evidence": "seen"},        # a partial result: one criterion the role
              {"criterion": "an observation is filed for the developer", "met": False, "evidence": "cannot see it"}]   # cannot meet (T-0962)
SIGNAL_ERROR = "no result event (exit 143): "        # what a run killed by another process leaves (ai-battles 27.11 23:52)
BUDGET_ERROR = "error_max_budget_usd: the run reached its cap"
OUTAGE_ERROR = "API Error: 529 overloaded"


def bare_product(st: C.Settings, slug: str = "fleets") -> C.Product:
    """A product without a repository: enough for the store, the CLI and every dispatcher step that starts no run."""
    d = st.products_dir / slug
    d.mkdir(parents=True)
    (d / "product.yaml").write_text(f"slug: {slug}\nname: {slug}\nhost: ''\nrepo:\n  url: ''\n  branch: main\n  kind: service\n{PRODUCT_EXTRA}",
                                    encoding="utf-8")
    (d / "VISION.md").write_text("# VISION\n\nGoals: G1.\n", encoding="utf-8")
    return C.load_product(st, d)


class World:
    """One product with its store, on one of the two sets of settings (`cycle_invariants.SETTINGS`)."""

    def __init__(self, tmp: Path, name: str = TABLE_SET, git: bool = False, over: dict[str, Any] | None = None):
        self.name, self.git = name, git
        self.st = _settings(tmp, C._merge(copy.deepcopy(SETTINGS[name]), over or {}))
        self.p = _product(self.st, extra=PRODUCT_EXTRA) if git else bare_product(self.st)
        self.store = Store(self.p.dir)
        self.n_cycles = 0
        self.sha = gitops.head(self.p.repo_dir) if git else FAKE_SHA

    def cycle(self, runner: Any = None) -> Cycle:
        self.n_cycles += 1
        return Cycle(self.st, self.p, runner, f"c{self.n_cycles}")

    def close(self) -> None:
        self.store.close()


# ------------------------------------------------------------------ situations

@dataclass(frozen=True)
class Situation:
    name: str
    state: str
    about: str            # Russian: what it is, for the document


SITUATIONS: dict[str, Situation] = {s.name: s for s in [
    Situation("proposed", "proposed", "идея: ждёт, пока PO её поднимет или закроет"),
    Situation("ready", "ready", "готова к работе, ничего её не держит"),
    Situation("ready.successor", "ready", "замена: PO завёл её вместо застрявшей задачи, по которой владелец уже ответил; своих запусков нет"),
    Situation("ready.question", "ready", "возвращена в ready, а её вопрос ещё открыт (`blocked_by` указывает на открытый вопрос)"),
    Situation("claimed", "claimed", "место взяло задачу, аренда жива (миг между ready и in_progress)"),
    Situation("in_progress.running", "in_progress", "запуск роли идёт: `assignee_run` и живая аренда"),
    Situation("in_progress.orphan", "in_progress", "запуск пропал: `assignee_run` остался, аренды нет"),
    Situation("in_progress.returned", "in_progress", "ревью вернуло на доработку: есть `last_review`"),
    Situation("in_progress.partial", "in_progress", "последний итог частичный: продолжит следующий запуск"),
    Situation("review", "review", "ждёт ревью без слияния («изменений не требуется»)"),
    Situation("review.pre_merge", "review", "видимая правка: коммит на ветке задачи, ревью до слияния (`pre_merge`)"),
    Situation("released", "released", "слита, ждёт ревью"),
    Situation("accepted", "accepted", "принята ревью, ждёт замера или закрытия"),
    Situation("measured", "measured", "замер записан (миг перед done)"),
    Situation("done", "done", "закрыта после приёмки"),
    Situation("blocked.question", "blocked", "стоит, к ней привязан открытый вопрос PO"),
    Situation("blocked.bare", "blocked", "стоит без вопроса: только запись в истории"),
    Situation("waiting_owner", "waiting_owner", "ждёт владельца: к ней привязан открытый вопрос владельцу"),
    Situation("rejected", "rejected", "закрыта PO без результата"),
    Situation("deferred", "deferred", "отложена (онбординг или оператор)"),
]}


def put(w: World, sit: str, *, role: str = "developer", type_: str = "defect", title: str | None = None, **kw: Any) -> str:
    """Create a task and walk it into `sit` the way the dispatcher leaves it there (fields, lease, question)."""
    s = w.store
    t = s.create_task(title=title or f"{sit} task", type_=type_, problem="p", scope="src/", acceptance=["works"], goal="G1",
                      created_by="po", role=role, state="proposed" if sit == "proposed" else "ready", **kw)
    tid = t["id"]
    run = f"c0-exec-{tid}"

    def start() -> None:
        s.claim(tid, role, run)
        s.transition(tid, "claimed", "dispatcher", run, assignee_run=run)
        s.transition(tid, "in_progress", "dispatcher", "started", assignee_run=run)

    def release() -> None:
        start()
        s.add_result(tid, {"run_id": run, "status": "done", "summary": "done.", "changes": ["README.md"], "how_to_verify": [], "self_check": []})
        s.transition(tid, "released", "dispatcher", f"merged {w.sha[:10]}", force=True, released_at=OLD_TS, released_sha=w.sha, last_review=None)
        s.release(tid)                              # `execute_task` lets go of the lease when the run is over

    def accept() -> None:
        release()
        s.transition(tid, "accepted", "reviewer", "read. fine.", accepted_at=OLD_TS)

    if sit in ("proposed", "ready"):
        pass
    elif sit == "ready.successor":
        # ai-battles 28.11, T-0871 → T-0888 → T-0916: the first task failed until it was stuck, the second continued it and
        # went to the owner («stuck again after a replan»), the owner answered, the PO closed the second as «split» and
        # made this one to continue it. It has not run once.
        first, second = put(w, "ready", title="the goal, first try"), put(w, "ready", title="the goal, second try")
        for old, why in ((first, "stuck: 3 failed attempts on this goal; the PO replans it with 3 alternatives"), (second, "stuck again after a replan")):
            for i in range(int(replan.settings(w.st.raw.get("replan"))["threshold"]) if old == first else 1):
                s.add_result(old, {"run_id": f"old-{old}-{i}", "status": "error", "summary": f"run failed: attempt {i}"})
            s.transition(old, "blocked", "dispatcher", why, force=True, replan={"state": "asked" if old == first else "exhausted", "failures": 3})
        cur = s.task(second)
        cur["continues"] = [first]
        s.save_task(cur)
        s.transition(first, "rejected", "po", "closed by PO: replaced", force=True)
        q = s.ask(from_="dispatcher", to="owner", question=f"Task {second} is stuck again after a replan. Decide.", task_id=second)
        s.answer(q["id"], "split it in two halves", "owner")
        s.transition(second, "rejected", "po", f"closed by PO: split, the first half is {tid}", force=True)
        cur = s.task(tid)
        cur["continues"] = [second]
        s.save_task(cur)
    elif sit == "ready.question":
        start()
        s.ask(from_=role, to="po", question=f"Where is the text {tid} needs?", task_id=tid)
        s.transition(tid, "ready", "operator", "moved back, the question stays open", force=True)
    elif sit == "claimed":
        s.claim(tid, role, run)
        s.transition(tid, "claimed", "dispatcher", run, assignee_run=run)
    elif sit == "in_progress.running":
        start()
    elif sit == "in_progress.orphan":
        start()
        s.release(tid)
    elif sit == "in_progress.returned":
        release()
        s.transition(tid, "in_progress", "reviewer", "failed: it does not work", review_fails=1, last_review=dict(FAIL))
    elif sit == "in_progress.partial":
        start()
        s.add_result(tid, {"run_id": run, "status": "partial", "summary": "half of it is written", "self_check": list(HALF_CHECK)})
        s.transition(tid, "in_progress", "dispatcher", "partial — continues next cycle", force=True, last_review=None)
        s.release(tid)
    elif sit in ("review", "review.pre_merge"):
        start()
        s.add_result(tid, {"run_id": run, "status": "done", "summary": "done.", "changes": [], "how_to_verify": [], "self_check": []})
        s.transition(tid, "review", "dispatcher", "no change needed" if sit == "review" else "visible change: reviewed before the merge", force=True,
                     released_at=OLD_TS, released_sha=w.sha, last_review=None, assignee_run=None,
                     **({cycle_mod.PRE_MERGE: True} if sit == "review.pre_merge" else {}))
        s.release(tid)
        if sit == "review.pre_merge" and w.git:      # the commit the review judges lies on task/<id>, as `hold_for_review` leaves it
            repo = w.p.repo_dir
            gitops.git(repo, "checkout", "-q", "-b", f"task/{tid}")
            _commit(repo, f"src/visible-{tid}.ts", "visible\n")
            head = gitops.head(repo)
            gitops.git(repo, "checkout", "-q", "main")
            cur = s.task(tid)
            cur["released_sha"] = head
            s.save_task(cur)
    elif sit == "released":
        release()
    elif sit == "accepted":
        accept()
    elif sit == "measured":
        accept()
        s.transition(tid, "measured", "analyst", "effect: insufficient_data", effect="insufficient_data")
    elif sit == "done":
        accept()
        s.transition(tid, "done", "dispatcher", "no user metric of its own: closed without a measurement", force=True, effect="not_applicable")
    elif sit == "blocked.question":
        start()
        s.ask(from_=role, to="po", question=f"Where is the text {tid} needs?", task_id=tid)
    elif sit == "blocked.bare":
        start()
        s.add_result(tid, {"run_id": run, "status": "error", "summary": "run failed: no structured answer"})
        s.transition(tid, "blocked", "dispatcher", "run failed: no structured answer", force=True, attempts=3)
    elif sit == "waiting_owner":
        start()
        s.ask(from_="po", to="owner", question=f"Which of the two ways for {tid}? (why the owner: money)", task_id=tid)
    elif sit == "rejected":
        s.transition(tid, "rejected", "po", "closed by PO: not needed", force=True)
    elif sit == "deferred":
        s.transition(tid, "deferred", "onboarding", "later")
    else:
        raise KeyError(sit)
    assert s.task(tid)["state"] == SITUATIONS[sit].state, (sit, s.task(tid)["state"])
    return tid


# ------------------------------------------------------------------ events

@dataclass(frozen=True)
class Event:
    name: str
    actor: str                     # оператор / роль / PO / владелец / заместитель / ревьюер / диспетчер
    about: str                     # Russian: what happens
    source: str                    # where in the code
    fn: Callable[[World, str], Any]
    prepare: Callable[[World, str], Any] | None = None
    git: bool = False              # needs a repository and the stand-in runner (a whole phase)
    only: tuple[str, ...] = ()     # situations the event is enumerated for (() = all)
    over: dict[str, Any] | None = None


def _ns(w: World, action: str, **kw: Any) -> argparse.Namespace:
    a = argparse.Namespace(product=w.p.slug, action=action, id=None, to=None, note=None, force=False, title=None, type="feature", problem=None,
                           scope=None, acceptance=None, goal=None, priority=None, role="developer", ready=False, by="operator", wait_s=0.0)
    vars(a).update(kw)
    return a


def cli_task(w: World, action: str, **kw: Any) -> dict[str, Any]:
    """`team task <product> <action> …` in this process. An exception goes up to the caller: for the operator it is a
    traceback, since `cli.main` catches nothing."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.cmd_task(w.st, _ns(w, action, **kw))
    return {"rc": int(rc or 0), "msg": (out.getvalue() + err.getvalue()).strip()}


def _bound_question(w: World, tid: str, to: str) -> dict[str, Any]:
    """The open question to `to` that blocks the task; when there is none, one is bound to it without moving it (the
    PO's `owner_questions` with a `task_id` does exactly that to a task that may not go to `waiting_owner`)."""
    for q in w.store.questions(["open"]):
        if tid in (q.get("blocks") or []) and q.get("to") == to:
            return q
    return w.store.ask(from_="developer", to=to, question=f"A point about {tid} for the {to}?", task_id=None, blocks=[tid])


def _answer(to: str, by: str, not_before: bool = False) -> Callable[[World, str], Any]:
    def fn(w: World, tid: str) -> None:
        q = _bound_question(w, tid, to)
        later = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat(timespec="seconds") if not_before else None
        w.store.answer(q["id"], "do it the first way", by, not_before=later)
    return fn


def _ask(to: str) -> Callable[[World, str], Any]:
    def fn(w: World, tid: str) -> None:
        w.store.ask(from_="developer", to=to, question=f"A new point about {tid}: which file?", task_id=tid)
    return fn


def _ask_again(w: World, tid: str) -> None:
    """The role asks the PO the very question that was answered within the last QUESTION_DEDUPE_H hours."""
    text = f"Which file does {tid} change?"
    q = w.store.ask(from_="developer", to="po", question=text, task_id=None, blocks=[])
    w.store.answer(q["id"], "src/server.ts", "po")
    w.store.ask(from_="developer", to="po", question=text, task_id=tid)


def _ask_same_as_other(w: World, tid: str) -> None:
    """The role asks a question another task has already asked and that is still open."""
    other = put(w, "in_progress.running", title="the other task")
    text = "Where is the text of OBS-0001?"
    w.store.ask(from_="developer", to="po", question=text, task_id=other)
    q = w.store.ask(from_="developer", to="po", question=text, task_id=tid)
    w.store.answer(q["id"], "in the design document", "po")        # … and the PO answers it


def _answered_second_time(w: World, tid: str) -> None:
    """The task asked the PO, was answered and went on; later (past the 72 hours in which repeats are glued together) it
    asks the very same thing, and the PO answers again."""
    import team.store as store_mod
    text = f"Which of the two files does {tid} change?"
    keep = store_mod.QUESTION_DEDUPE_H
    store_mod.QUESTION_DEDUPE_H = -1                # as if the first question were older than the window
    try:
        q1 = w.store.ask(from_="developer", to="po", question=text, task_id=None, blocks=[tid])
        w.store.mark_question(q1["id"], {"state": "answered", "answer": "the first", "answered_by": "po"})
        q2 = w.store.ask(from_="developer", to="po", question=text, task_id=tid)
        w.store.answer(q2["id"], "the first, as I said", "po")
    finally:
        store_mod.QUESTION_DEDUPE_H = keep


def _with_cycle(body: Callable[[Cycle, World, str], Any], runner: Callable[[], Any] | None = None) -> Callable[[World, str], Any]:
    def fn(w: World, tid: str) -> Any:
        cyc = w.cycle(runner() if runner else None)
        try:
            return body(cyc, w, tid)
        finally:
            cyc.store.close()
    return fn


def _lease_expired(cyc: Cycle, w: World, tid: str) -> None:
    w.store.db.execute("UPDATE claims SET lease_until=? WHERE task_id=?", (time.time() - 60, tid))      # no lease: nothing expires
    w.store.db.commit()
    cyc.release_stale_claims()


def _crash(cyc: Cycle, w: World, tid: str) -> None:
    t = w.store.task(tid)
    cyc.crash_release(tid, str(t.get("assignee_run") or f"c0-exec-{tid}"), RuntimeError("the lane broke"))


def _review(verdict: dict[str, Any] | None, error: str = "") -> Callable[[Cycle, World, str], Any]:
    def body(cyc: Cycle, w: World, tid: str) -> None:
        rr = RunResult(bool(verdict), dict(verdict) if verdict else None, None, 0.1, 2, error or None)
        merged: list[str] = []
        real = cycle_mod.gitops.merge_and_push
        cycle_mod.gitops.merge_and_push = lambda *a, **k: (merged.append("x"), FAKE_SHA)[1]      # a pass of a pre-merge task merges it
        cyc.deploy_after_merge = lambda t, sha: True                                           # type: ignore[method-assign]
        try:
            with cyc.store.lock:
                now = cyc.store.task(tid)
                reviewed = cyc.apply_review(now, rr)
            if reviewed:
                cyc.merge_task(now, None, "developer", f"{cyc.cycle_id}-review-{tid}", reviewed=reviewed)
        finally:
            cycle_mod.gitops.merge_and_push = real
    return body


INCONCLUSIVE = {"verdict": "inconclusive", "steps": [], "criteria": [], "summary": "could not open the page", "limits": "no browser"}


def _set(**fields: Any) -> Callable[[World, str], Any]:
    def prep(w: World, tid: str) -> None:
        t = w.store.task(tid)
        t.update(fields)
        w.store.save_task(t)
    return prep


def _po(key: str, item: Callable[[str], dict[str, Any]]) -> Callable[[Cycle, World, str], Any]:
    def body(cyc: Cycle, w: World, tid: str) -> None:
        cyc.apply_po({"decisions": [], "answers": [], "owner_questions": [], "digest_md": "ok", "ready_tasks": [], key: [item(tid)]}, [])
    return body


def _failed_results(w: World, tid: str) -> None:
    for i in range(int(replan.settings(w.st.raw.get("replan"))["threshold"])):
        w.store.add_result(tid, {"run_id": f"old-{i}", "status": "error", "summary": f"run failed: attempt {i}"})


def _no_commit_history(w: World, tid: str) -> None:
    t = w.store.task(tid)
    for _ in range(2):
        t.setdefault("history", []).append({"ts": OLD_TS, "actor": "dispatcher", "from": "in_progress", "to": "ready",
                                            "note": "developer reported done but committed nothing — summary: nothing to do"})
    w.store.save_task(t)


def _conflict(count: int) -> Callable[[Cycle, World, str], Any]:
    def body(cyc: Cycle, w: World, tid: str) -> None:
        t = w.store.task(tid)
        if count:
            t[cycle_mod.MERGE_CONFLICT] = {"count": count}
        cyc.merge_conflict_back(t, gitops.MergeConflict(tid, "main", ["src/server.ts"], "CONFLICT (content): src/server.ts"), "developer", f"{cyc.cycle_id}-exec-{tid}")
    return body


def _measure_analyst(cyc: Cycle, w: World, tid: str) -> None:
    (w.p.dir / "metrics").mkdir(exist_ok=True)
    (w.p.dir / "metrics" / "2026-11-28.json").write_text("{}", encoding="utf-8")
    cyc.measure_with_analyst(False)                 # the rule without `cycle.measure.by_day`: accepted long enough ago → measured → done


# what the developer's run returns in a whole execute phase -----------------------------------------------------------

def _dev(outcome: str) -> Callable[[Path, int], Any]:
    def work(cwd: Path, n: int) -> Any:
        if outcome == "done":
            _commit(cwd, f"src/part-{cwd.name}.ts", f"work {n} {time.time_ns()}\n")
            return None
        if outcome == "no_commit":
            return dict(DONE)
        if outcome in ("question", "question_again"):
            return {**DONE, "status": "blocked", "question": f"Which file does {cwd.name} change?"}
        if outcome == "needs_context":
            return {**DONE, "status": "needs_context", "missing": ["the text of the screen"]}
        if outcome == "partial":
            _commit(cwd, f"src/part-{cwd.name}.ts", f"half {n} {time.time_ns()}\n")
            return {**DONE, "status": "partial", "summary": f"half of it is written, pass {n} of {cwd.name}"}
        if outcome == "partial_no_progress":       # no commit, the same criterion unmet, new words every time
            return {**DONE, "status": "partial", "summary": f"still one criterion open, looked at it again in pass {n} at {time.time_ns()}",
                    "self_check": [dict(c) for c in HALF_CHECK]}
        if outcome == "failed":
            return RunResult(False, None, None, 0.2, 3, "no structured answer", duration_s=30.0)
        if outcome == "killed":
            return _killed()
        if outcome == "signalled":
            return RunResult(False, None, None, 0.2, 3, SIGNAL_ERROR, duration_s=30.0)
        if outcome == "outage":
            return RunResult(False, None, None, 0.0, 0, OUTAGE_ERROR, duration_s=3.0)
        if outcome == "over_budget":
            return RunResult(False, None, None, 3.0, 40, BUDGET_ERROR, duration_s=60.0)
        if outcome == "raises":
            raise RuntimeError("the lane broke")
        raise KeyError(outcome)
    return work


def _asked_and_answered(w: World, tid: str) -> None:
    """The role's question of this task was put to the PO and answered a moment ago: the task is back at work."""
    cyc = w.cycle()
    try:
        res = cyc.context_result({**DONE, "status": "blocked", "question": f"Which file does {tid} change?"})
        t = w.store.task(tid)
        back = {k: t.get(k) for k in ("state", "blocked_by", "assignee_run")}
        if res.get("status") == cycle_mod.NEEDS_CONTEXT:
            q = cyc.ask_for_context(t, "developer", res)
        else:
            q = w.store.ask(from_="developer", to="po", question=str(res.get("question")), task_id=tid)
        w.store.answer(q["id"], "the file is src/server.ts", "po")
        w.store.transition(tid, back["state"], "dispatcher", "as it was before the question", force=True, blocked_by=back["blocked_by"], assignee_run=back["assignee_run"])
    finally:
        cyc.store.close()


def _execute(outcome: str) -> Callable[[World, str], Any]:
    def fn(w: World, tid: str) -> dict[str, Any]:
        r = LaneRunner()
        r.work["developer"] = _dev(outcome)
        cyc = w.cycle(r)
        try:
            try:
                run_cycle(cyc, ["execute"])
            except RuntimeError:
                pass                                # a lane that raises fails its phase; the cell records the `phase.error` event
            return {"runs": r.calls.count("developer")}
        finally:
            cyc.store.close()
    return fn


def _review_phase(w: World, tid: str) -> dict[str, Any]:
    r = LaneRunner()
    cyc = w.cycle(r)
    try:
        run_cycle(cyc, ["review"])
        return {"runs": r.calls.count("reviewer") + r.calls.count("tester")}
    finally:
        cyc.store.close()


def _seat_beside_review_lane(w: World, tid: str) -> dict[str, Any]:
    """A seat lane reaches this task in its feed while another lane of the same cycle holds it — its review, queued
    inside the cycle after the feed was made (27.11 23:57, «task T-0767 is already in lane review-T-0767»)."""
    r = LaneRunner()
    r.work["developer"] = _dev("done")
    cyc = w.cycle(r)
    try:
        cyc.execute_prepare()
        with cyc.lanes._mu:                         # the mark `Lanes.submit(..., task_id=...)` sets for a review lane
            cyc.lanes._working[tid] = f"review-{tid}"
        cyc._refill_closed = "closed for the test: the lane reads its feed"
        cyc.seat_lane("developer", cycle_mod._Feed([cyc.store.task(tid)]), {"developer": 1}, {}, set())
        return {"runs": r.calls.count("developer")}
    finally:
        with cyc.lanes._mu:
            cyc.lanes._working.pop(tid, None)
        cyc.store.close()


def _cli_move_busy(w: World, tid: str) -> dict[str, Any]:
    with locks.product_cycle(w.st, w.p.slug, note="a cycle") as free:
        assert free
        w.store.mark_working(tid, "exec-developer-1")
        try:
            return cli_task(w, "move", id=tid, to="ready", force=True)
        finally:
            w.store.unmark_working(tid)


PICKABLE = ("ready", "ready.successor", "in_progress.orphan", "in_progress.returned", "in_progress.partial")     # what a seat may start


def _events() -> dict[str, Event]:
    ev: list[Event] = []
    for to in TASK_STATES:
        ev.append(Event(f"cli_move:{to}", "оператор", f"`team task move --to {to}`", "team/cli.py _move_task → store.transition",
                        lambda w, tid, to=to: cli_task(w, "move", id=tid, to=to, note="by hand")))
    for to in TASK_STATES:
        ev.append(Event(f"cli_move_force:{to}", "оператор", f"`team task move --to {to} --force`", "team/cli.py _move_task → store.transition(force)",
                        lambda w, tid, to=to: cli_task(w, "move", id=tid, to=to, note="by hand", force=True)))
    ev += [
        Event("cli_move_busy", "оператор", "`team task move --force`, пока дорожка идущего цикла держит задачу", "team/cli.py _move_task", _cli_move_busy),
        Event("cli_take", "оператор", "`team task take`: оператор берёт задачу себе", "team/cli.py _hold_task → store.hold_task",
              lambda w, tid: cli_task(w, "take", id=tid, note="by hand")),
        Event("cli_give", "оператор", "`team task give`: оператор возвращает задачу", "team/cli.py _hold_task → store.give_task",
              lambda w, tid: cli_task(w, "give", id=tid)),
        Event("cli_prio", "оператор", "`team task prio --priority P1`", "team/cli.py _prio_task",
              lambda w, tid: cli_task(w, "prio", id=tid, priority="P1")),
        Event("ask_po", "роль", "роль задаёт PO вопрос по задаче", "store.ask(to=po, task_id)", _ask("po")),
        Event("ask_owner", "PO", "вопрос владельцу по задаче (`owner_questions` с `task_id`)", "store.ask(to=owner, task_id)", _ask("owner")),
        Event("ask_po_again", "роль", "роль снова задаёт вопрос, на который уже ответили за последние 72 часа", "store.ask: повтор отвеченного вопроса",
              _ask_again),
        Event("ask_same_as_other", "роль", "роль задаёт вопрос, который уже открыт от другой задачи; затем PO отвечает на него",
              "store.ask: повтор открытого вопроса без задачи в `blocks`", _ask_same_as_other),
        Event("answer_po", "PO", "PO отвечает на вопрос, привязанный к задаче", "store.answer(by=po)", _answer("po", "po")),
        Event("answer_po_second_time", "PO", "задача второй раз задала тот же вопрос (позже 72 часов), PO ответил снова",
              "store.answer: task.restart_suppressed", _answered_second_time),
        Event("answer_po_later", "PO", "PO отвечает и откладывает запуск (`not_before`)", "store.answer(by=po, not_before)", _answer("po", "po", True)),
        Event("answer_deputy", "заместитель", "заместитель отвечает на вопрос владельцу", "team/deputy.py → store.answer(by=deputy)", _answer("owner", "deputy")),
        Event("answer_owner", "владелец", "владелец отвечает на свой вопрос (`team answer`)", "team/cli.py cmd_answer → store.answer(by=owner)",
              _answer("owner", "owner")),
        Event("lease_expired", "диспетчер", "аренда запуска истекла", "cycle.release_stale_claims", _with_cycle(_lease_expired)),
        Event("orphan_sweep", "диспетчер", "уборка перед посадкой мест: задачи за пропавшим запуском", "cycle.release_orphans",
              _with_cycle(lambda cyc, w, tid: cyc.release_orphans())),
        Event("crash", "диспетчер", "код диспетчера упал, пока вёл задачу", "cycle.crash_release", _with_cycle(_crash)),
        Event("crash_3rd", "диспетчер", "третье такое падение подряд", "cycle.crash_release (CRASHES_MAX)", _with_cycle(_crash), prepare=_set(crashes=2)),
        Event("review_pass", "ревьюер", "вердикт ревью: принято", "cycle.apply_review", _with_cycle(_review(PASS))),
        Event("review_fail", "ревьюер", "вердикт ревью: не принято, первый раз", "cycle.apply_review", _with_cycle(_review(FAIL)), prepare=_set(review_fails=0)),
        Event("review_fail_2nd", "ревьюер", "вердикт ревью: не принято второй раз", "cycle.apply_review + ask_after_review", _with_cycle(_review(FAIL)),
              prepare=_set(review_fails=1)),
        Event("review_unproven_3rd", "ревьюер", "третье «не доказано» подряд", "cycle.apply_review → return_from_review", _with_cycle(_review(INCONCLUSIVE)),
              prepare=_set(review_inconclusive=2)),
        Event("review_unproven_last", "ревьюер", "третье «не доказано» после двух возвратов", "cycle.apply_review → blocked + вопрос",
              _with_cycle(_review(INCONCLUSIVE)), prepare=_set(review_inconclusive=2, review_returns=cycle_mod.REVIEW_RETURN_MAX)),
        Event("review_run_failed_3rd", "ревьюер", "запуск ревью не дал ответа третий раз (попытки среды исчерпаны)", "cycle.apply_review: review failed to run 3×",
              _with_cycle(_review(None, "no structured answer")), prepare=_set(review_inconclusive=2, review_env_retries=cycle_mod.REVIEW_ENV_RETRIES)),
        Event("po_close", "PO", "PO закрывает задачу (`close_tasks`)", "cycle._apply_po", _with_cycle(_po("close_tasks", lambda tid: {"task_id": tid, "reason": "not needed"}))),
        Event("po_promote", "PO", "PO поднимает задачу в работу (`promote_tasks`)", "cycle._apply_po",
              _with_cycle(_po("promote_tasks", lambda tid: {"task_id": tid, "hypothesis": None}))),
        Event("po_return", "PO", "PO возвращает стоящую задачу в работу (`return_tasks`)", "cycle.apply_task_returns",
              _with_cycle(_po("return_tasks", lambda tid: {"task_id": tid, "what_to_fix": "use the other file"}))),
        Event("po_return_3rd", "PO", "PO возвращает задачу в третий раз", "cycle.apply_task_returns (REVIEW_ASKS_MAX)",
              _with_cycle(_po("return_tasks", lambda tid: {"task_id": tid, "what_to_fix": "use the other file"})), prepare=_set(review_asks=cycle_mod.REVIEW_ASKS_MAX)),
        Event("measure_close", "диспетчер", "фаза замера закрывает принятую задачу без замера (`measure.by_day`)", "cycle.close_unmeasured",
              _with_cycle(lambda cyc, w, tid: cyc.close_unmeasured())),
        Event("measure_analyst", "аналитик", "замер аналитика: принятая давно задача измерена и закрыта", "cycle.measure_with_analyst",
              _with_cycle(_measure_analyst, LaneRunner)),
        Event("stuck_guard", "диспетчер", "цель провалилась столько раз, что нужен новый план", "cycle.guard_replan",
              _with_cycle(lambda cyc, w, tid: cyc.guard_replan(w.store.task(tid))), prepare=_failed_results),
        Event("no_commit_guard", "диспетчер", "разработчик дважды сдал «готово» без коммита", "cycle.guard_no_commit_loop",
              _with_cycle(lambda cyc, w, tid: cyc.guard_no_commit_loop(w.store.task(tid))), prepare=_no_commit_history),
        Event("merge_conflict", "диспетчер", "ветка задачи не сливается: конфликт", "cycle.merge_conflict_back", _with_cycle(_conflict(0))),
        Event("merge_conflict_last", "диспетчер", "конфликт слияния в последний разрешённый раз", "cycle.merge_conflict_back (max_merge_conflicts)",
              _with_cycle(_conflict(99))),
        Event("needs_context", "роль", "роль остановилась: ей не хватает данных", "cycle.ask_for_context",
              _with_cycle(lambda cyc, w, tid: cyc.ask_for_context(w.store.task(tid), "developer", {"missing": ["the text of the screen"]}))),
        Event("budget_split", "диспетчер", "запуск упёрся в предел расхода", "cycle.budget_split",
              _with_cycle(lambda cyc, w, tid: cyc.budget_split(w.store.task(tid), "developer", RunResult(False, None, None, 3.0, 40, BUDGET_ERROR), f"{cyc.cycle_id}-exec-{tid}"))),
        Event("execute_done", "диспетчер + разработчик", "фаза исполнения: место берёт задачу, запуск сдаёт работу с коммитом", "cycle.phase_execute → exec_developer → merge_task",
              _execute("done"), git=True, over=EXECUTE_OVER),
        Event("review_phase", "диспетчер + ревьюер", "фаза ревью: кого берёт ревью и чем кончается «принято»", "cycle.phase_review → review_task",
              _review_phase, git=True, over=EXECUTE_OVER),
        Event("seat_beside_review_lane", "диспетчер", "место ищет работу, пока задачу держит дорожка ревью этого же цикла", "cycle.seat_lane: lanes.busy",
              _seat_beside_review_lane, git=True, over=EXECUTE_OVER),
    ]
    for outcome, about in [("no_commit", "«готово» без коммита"), ("question", "вопрос вместо работы"), ("needs_context", "«не хватает данных»"),
                           ("partial", "частичный итог"), ("failed", "нет ответа"), ("killed", "остановлен по времени"),
                           ("signalled", "убит сигналом другого процесса"), ("outage", "отказ сервиса"), ("over_budget", "предел расхода"),
                           ("raises", "код диспетчера упал")]:
        ev.append(Event(f"execute_{outcome}", "диспетчер + разработчик", f"фаза исполнения, запуск разработчика: {about}", "cycle.exec_developer",
                        _execute(outcome), git=True, only=PICKABLE, over=EXECUTE_OVER))
    ev.append(Event("execute_question_again", "диспетчер + разработчик", "фаза исполнения: роль задаёт тот же вопрос, на который PO уже ответил",
                    "cycle.exec_developer → store.ask: повтор отвеченного вопроса", _execute("question_again"), prepare=_asked_and_answered, git=True,
                    only=PICKABLE, over=EXECUTE_OVER))
    ev.append(Event("execute_partial_no_progress", "диспетчер + разработчик",
                    "фаза исполнения: снова частичный итог, тот же критерий не выполнен, нового коммита нет, слова другие",
                    "cycle.exec_developer: no progress (L-03), counted by guard_runs", _execute("partial_no_progress"), git=True, only=PICKABLE, over=EXECUTE_OVER))
    ev.append(Event("execute_failed_3rd", "диспетчер + разработчик", "фаза исполнения: запуск без ответа, третья попытка", "cycle.exec_developer: attempts >= 3",
                    _execute("failed"), prepare=_set(attempts=2), git=True, only=PICKABLE, over=EXECUTE_OVER))
    return {e.name: e for e in ev}


EVENTS = _events()


def pairs() -> list[tuple[str, str]]:
    """Every (situation, event) of the table, in a stable order."""
    return [(s, e.name) for e in EVENTS.values() for s in SITUATIONS if not e.only or s in e.only]


# ------------------------------------------------------------------ observing one pair

IGNORED_FIELDS = ("state", "updated", "history")


def dependency_view(w: World, tid: str) -> str:
    """What a task that names `tid` in `depends_on` sees: met / met_at_merge / waits / dead:<why>."""
    watcher = {"id": "T-9999", "depends_on": [tid]}
    if not cycle_mod.unmet_dependencies(w.store, watcher, None):
        return "met"
    dead = cycle_mod.dead_reason(w.store, watcher, tid, True)
    if dead:
        return "dead: " + dead
    if not cycle_mod.unmet_dependencies(w.store, watcher, cycle_mod.merged_counts({"at_merge": True})):
        return "met_at_merge"
    return "waits"


def bound_questions(w: World, tid: str) -> list[str]:
    return sorted({str(q.get("to")) for q in w.store.questions(["open"]) if tid in (q.get("blocks") or [])})


def blocked_by_kind(w: World, t: dict[str, Any]) -> str:
    b = str(t.get("blocked_by") or "")
    if not b:
        return ""
    if not b.startswith("Q-"):
        return "word"
    q = next((x for x in w.store.questions() if x.get("id") == b), None)
    return "missing" if q is None else str(q.get("state"))


def has_lease(w: World, tid: str) -> bool:
    return w.store.db.execute("SELECT 1 FROM claims WHERE task_id=?", (tid,)).fetchone() is not None


def lease_alive(w: World, tid: str) -> bool:
    r = w.store.db.execute("SELECT lease_until FROM claims WHERE task_id=?", (tid,)).fetchone()
    return bool(r) and float(r[0]) > time.time()


def observe(w: World, tid: str, ev: Event) -> dict[str, Any]:
    """Apply the event to the task and describe the outcome (one cell of the table)."""
    if ev.prepare:
        ev.prepare(w, tid)
    before = w.store.task(tid)
    was_broken = [b for b in broken(w, tid) if b in STATIC]
    last = int(w.store.db.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0])
    error, extra = "", {}
    try:
        extra = ev.fn(w, tid)
        extra = extra if isinstance(extra, dict) else {}
    except Exception as exc:  # noqa: BLE001 — the outcome of the pair
        error = type(exc).__name__
        extra = {"msg": str(exc)}
    if extra.get("rc"):
        error = f"exit {extra['rc']}"
    after = w.store.task(tid)
    kinds = sorted({r[0] for r in w.store.db.execute("SELECT kind FROM events WHERE id > ?", (last,)).fetchall()})
    keys = sorted((set(before) | set(after)) - set(IGNORED_FIELDS))
    changed = [k for k in keys if before.get(k) != after.get(k)]
    cell: dict[str, Any] = {
        "to": after["state"],
        "error": error,
        "question": bound_questions(w, tid),
        "blocked_by": blocked_by_kind(w, after),
        "lease": has_lease(w, tid),
        "set": [k for k in changed if after.get(k) not in (None, "", [], {})],
        "cleared": [k for k in changed if after.get(k) in (None, "", [], {})],
        "history": len(after.get("history") or []) - len(before.get("history") or []),
        "events": kinds,
        "dependent": dependency_view(w, tid),
    }
    if "runs" in extra:
        cell["runs"] = extra["runs"]
    cell["breaks"] = [b for b in broken(w, tid, before=before, cell=cell, cli=ev.name.startswith("cli_"), msg=str(extra.get("msg") or ""))
                      if b not in was_broken]
    return cell


# ------------------------------------------------------------------ invariants

INVARIANTS: dict[str, str] = {
    "L1": "принятая или слитая задача, которая закрыта (accepted, measured, done) и не стоит на проваленной проверке (своей или ниже по цепочке, L-06), для зависимых задач выполнена, чем бы она ни закрылась",
    "L2": "после события на задаче не остаётся отметки дорожки, а аренда остаётся только у задачи в claimed или in_progress",
    "L3": "из любого незакрытого положения есть выход: следующий шаг машины, открытый вопрос или действие роли",
    "L4": "команда оператора либо выполняется, либо отказывает кодом возврата и понятной строкой, без исключения и без изменения задачи",
    "L5": "сбой запуска одной задачи не меняет состояние чужих задач и не закрывает пополнение мест",
    "L6": "роль задачи однозначно задаёт способ исполнения; сочетание роли и типа, которое исполнить нельзя, отвергается при создании",
    "L7": "у задачи в blocked есть причина в истории и адресат: открытый вопрос, привязанный к ней, или запрос нового плана у PO",
    "L8": "задача не уходит из ожидания, пока открыт вопрос, которого она ждёт; ответ на вопрос двигает все задачи, которые его ждали",
    "L9": "закрытая задача (done, rejected) не меняет состояние без явного решения человека",
    "L10": "когда задача закрывается, привязанные к ней открытые вопросы закрываются вместе с ней",
    "L11": "если роль остановилась с вопросом, задача ждёт ответа: она в blocked или waiting_owner с открытым привязанным вопросом",
    "L12": "задачу без единой собственной неудачи диспетчер не останавливает как застрявшую за неудачи других задач цепочки",
    "L13": "запусков без продвижения в эпохе не больше порога (L-03, `team/rules.py`): перед следующим запуском задача получает вопрос с адресатом",
}
STATIC = ("L1", "L2", "L3", "L7")      # hold or do not hold for a task as it stands; an event is blamed only for what it adds
CLI_REFUSALS = ("exit 2", "exit 75")


def exit_exists(w: World, t: dict[str, Any]) -> str:
    """"" when something will move the task on; otherwise why nothing will (L3)."""
    tid, state = t["id"], t.get("state")
    bound = bound_questions(w, tid)
    crash_release = bool(w.p.guards_cfg["crash_release"])
    if state == "blocked":
        if bound or (t.get("replan") or {}).get("state") in ("asked", "probing"):
            return ""
        return "blocked, and no open question is bound to it"
    if state == "waiting_owner":
        return "" if "owner" in bound else "waits for the owner, and no open question to the owner is bound to it"
    if state == "measured":
        return "measured: only the two steps of one function lead on to done; nothing looks at a task left here"
    if state in ("claimed", "in_progress"):
        if lease_alive(w, tid):
            return ""
        if state == "in_progress" and (t.get("last_review") or (t.get("results") or [{}])[-1].get("status") == "partial" or not t.get("assignee_run")):
            return ""                               # a seat may start it as it is
        if crash_release and t.get("assignee_run"):
            return ""                               # `release_orphans` puts it back before the seats start
        if has_lease(w, tid):
            return ""                               # an expired lease: `release_stale_claims`
        return f"{state} with no lease and nothing that would release it"
    return ""


def broken(w: World, tid: str, *, before: dict[str, Any] | None = None, cell: dict[str, Any] | None = None, cli: bool = False, msg: str = "") -> list[str]:
    """The invariants the task's present state breaks (L5 and L6 are checked by their own tests)."""
    t = w.store.task(tid)
    bad: list[str] = []
    state = t.get("state")
    chain_failed = not all(cycle_mod.dependency_met(w.store, x) for dep in t.get("depends_on") or [] for x in cycle_mod.resolve_all(w.store, str(dep)))
    if state in cycle_mod.DEPENDENCY_DONE and cycle_mod.proven(t) and (t.get("check") or {}).get("verdict") != "fail" and not chain_failed \
            and dependency_view(w, tid) != "met":
        bad.append("L1")
    if w.store.working_lane(tid) is not None or (has_lease(w, tid) and state not in ("claimed", "in_progress")):
        bad.append("L2")
    if exit_exists(w, t):
        bad.append("L3")
    if cli and cell is not None:
        refused = cell["error"] in CLI_REFUSALS
        if (cell["error"] and not refused) or (refused and (not msg or (before or {}).get("state") != state)):
            bad.append("L4")
    if state == "blocked":
        hist = t.get("history") or [{}]
        if not str(hist[-1].get("note") or "").strip() or exit_exists(w, t):
            bad.append("L7")
    if before is not None and before.get("state") in ("blocked", "waiting_owner") and state in ("ready", "in_progress"):
        waited = str(before.get("blocked_by") or "")
        still_open = waited.startswith("Q-") and any(q["id"] == waited for q in w.store.questions(["open"]))
        if still_open and not (state == "ready" and t.get("blocked_by") == waited):      # ready with `blocked_by` kept: a seat refuses it (T-0091)
            bad.append("L8")
    if before is not None and state == "blocked" and blocked_by_kind(w, t) == "answered" and not bound_questions(w, tid):
        bad.append("L8")                            # its question is answered and it still stands
    if before is not None and before.get("state") in ("done", "rejected") and state != before.get("state") and not cli:
        bad.append("L9")
    if before is not None and state in ("done", "rejected") and before.get("state") not in ("done", "rejected") and bound_questions(w, tid):
        bad.append("L10")
    if before is not None and state in ("blocked", "waiting_owner") and before.get("state") not in ("blocked", "waiting_owner"):
        note = str((t.get("history") or [{}])[-1].get("note") or "")
        if any(str(h.get("note") or "").startswith("stuck") for h in (t.get("history") or [])[len(before.get("history") or []):]) or note.startswith("stuck"):
            if replan.failures(t) == 0:
                bad.append("L12")                   # stopped as stuck, and not one failed attempt is its own
    if before is not None and state == "in_progress" and len(t.get("results") or []) > len(before.get("results") or []):
        last = (t.get("results") or [{}])[-1]
        if last.get("status") == "partial" and rules.failures(t) > rules.FAIL_THRESHOLD:
            bad.append("L13")                       # round and round: more runs without progress than the threshold (L-03)
    if before is not None and len(t.get("results") or []) > len(before.get("results") or []):
        asked = str((t.get("results") or [{}])[-1].get("status") or "") in ("blocked", cycle_mod.NEEDS_CONTEXT)
        if asked and state not in ("blocked", "waiting_owner"):
            bad.append("L11")                       # the role stopped with a question and the task does not wait for an answer
    return sorted(set(bad))


# ------------------------------------------------------------------ the table: observe every pair, read, write

def observe_pair(tmp: Path, sit: str, event: str, name: str = TABLE_SET) -> dict[str, Any]:
    ev = EVENTS[event]
    w = World(tmp, name, git=ev.git, over=ev.over)
    try:
        return observe(w, put(w, sit), ev)
    finally:
        w.close()


def observe_all(name: str = TABLE_SET, only: str = "*") -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    todo = [(s, e) for s, e in pairs() if fnmatch.fnmatch(f"{s} × {e}", only)]
    t0 = time.monotonic()
    for i, (sit, event) in enumerate(todo, 1):
        with tempfile.TemporaryDirectory(prefix="lifecycle-") as d:
            out[f"{sit} × {event}"] = observe_pair(Path(d), sit, event, name)
        if i % 100 == 0 or i == len(todo):
            log.info("observed %d of %d pairs in %.0f s", i, len(todo), time.monotonic() - t0)
    return out


def observe_situations(name: str = TABLE_SET) -> dict[str, dict[str, Any]]:
    """Every situation as it stands, before any event: what a dependent task sees and which invariants it breaks by itself."""
    out: dict[str, dict[str, Any]] = {}
    for sit in SITUATIONS:
        with tempfile.TemporaryDirectory(prefix="lifecycle-") as d:
            w = World(Path(d), name)
            try:
                tid = put(w, sit)
                t = w.store.task(tid)
                out[sit] = {"state": t["state"], "question": bound_questions(w, tid), "blocked_by": blocked_by_kind(w, t), "lease": has_lease(w, tid),
                            "dependent": dependency_view(w, tid), "breaks": [b for b in broken(w, tid) if b in STATIC]}
            finally:
                w.close()
    return out


def load_situations() -> dict[str, dict[str, Any]]:
    return (yaml.safe_load(TABLE_PATH.read_text(encoding="utf-8")) or {}).get("situations") or {}


def load_table() -> dict[str, dict[str, Any]]:
    return (yaml.safe_load(TABLE_PATH.read_text(encoding="utf-8")) or {}).get("cells") or {}


def load_rules() -> dict[str, Any]:
    return yaml.safe_load(RULES_PATH.read_text(encoding="utf-8")) or {}


def _match(r: dict[str, Any], sit: str, event: str) -> bool:
    return fnmatch.fnmatch(event, str(r.get("event", "*"))) and fnmatch.fnmatch(sit, str(r.get("situation", "*")))


def reach_for(rules: dict[str, Any], sit: str, event: str) -> dict[str, Any]:
    """`normal` or `guarded` for the pair (the first rule of `reach` that matches)."""
    return next((r for r in rules.get("reach") or [] if _match(r, sit, event)), {"reach": "normal"})


def intent_for(rules: dict[str, Any], sit: str, event: str, cell: dict[str, Any]) -> dict[str, Any]:
    """`designed` or `emerged` for the cell (the first rule of `intent` that matches). A pair only its caller keeps from
    happening has no intent of its own: nobody decided what it should do."""
    if reach_for(rules, sit, event).get("reach") == "guarded":
        return {"intent": "emerged", "note": "при нынешних вызовах не случается; сама функция состояние не проверяет"}
    for r in rules.get("intent") or []:
        if not _match(r, sit, event):
            continue
        if "to" in r and cell.get("to") not in (r["to"] if isinstance(r["to"], list) else [r["to"]]):
            continue
        if "error" in r and bool(cell.get("error")) != bool(r["error"]):
            continue
        if "moved" in r and (cell.get("to") != SITUATIONS[sit].state) != bool(r["moved"]):
            continue
        return r
    return {"intent": "designed"}


def finding_for(rules: dict[str, Any], sit: str, event: str, inv: str) -> str:
    """The finding a broken invariant of this cell belongs to ("" = nobody has looked at it: the table is incomplete)."""
    guarded = reach_for(rules, sit, event).get("reach") == "guarded"
    for fid, f in (rules.get("findings") or {}).items():
        if (f.get("reach") == "guarded") != guarded:
            continue
        if guarded:
            return str(fid)
        if any(m.get("breaks") == inv and _match(m, sit, event) for m in f.get("cells") or []):
            return str(fid)
    return ""


def findings_of_table(rules: dict[str, Any], cells: dict[str, dict[str, Any]]) -> dict[str, list[tuple[str, str]]]:
    """finding id → [(pair, invariant)], and under "" what belongs to no finding."""
    out: dict[str, list[tuple[str, str]]] = {}
    for key, cell in cells.items():
        sit, event = key.split(" × ")
        for inv in cell.get("breaks") or []:
            out.setdefault(finding_for(rules, sit, event, inv), []).append((key, inv))
    return out


def write_table(cells: dict[str, dict[str, Any]]) -> None:
    head = ("# The life cycle of a task, pair by pair: «situation × event» → what the code does.\n"
            "# Written by `python3 tests/lifecycle_model.py --write` from the code itself; never edited by hand.\n"
            f"# Settings: `{TABLE_SET}` of tests/cycle_invariants.py (every switch on). Read with tests/task_lifecycle_rules.yaml\n"
            "# (intent, findings) and docs/task-lifecycle.md. tests/test_lifecycle_table.py fails when the code and this file part.\n")
    body = yaml.safe_dump({"settings": TABLE_SET, "pairs": len(cells), "situations": observe_situations(), "cells": cells}, sort_keys=False, allow_unicode=True, width=200,
                          default_flow_style=None)
    TABLE_PATH.write_text(head + body, encoding="utf-8")
    log.info("table written: %d pairs → %s", len(cells), TABLE_PATH)


# ------------------------------------------------------------------ the document

SHORT = {"proposed": "prop", "ready": "ready", "claimed": "claim", "in_progress": "work", "review": "rev", "released": "rel", "accepted": "acc",
         "measured": "meas", "done": "done", "blocked": "block", "waiting_owner": "owner", "rejected": "rej", "deferred": "defer"}
SEVERITY_RU = {"high": "высокая", "medium": "средняя", "low": "низкая"}
GROUPS: list[tuple[str, str]] = [                    # title → pattern of the events in the group
    ("Оператор: `team task move` без `--force`", "cli_move:*"),
    ("Оператор: `team task move --force`", "cli_move_force:*"),
    ("Оператор: остальные команды", "cli_[!m]*|cli_move_busy"),
    ("Вопросы и ответы", "ask_*|answer_*|needs_context"),
    ("Диспетчер: аренда, пропавшие запуски, сторожа, слияние", "lease_expired|orphan_sweep|crash*|*_guard|merge_conflict*|budget_split"),
    ("Ревью", "review_*"),
    ("PO и замер", "po_*|measure_*"),
    ("Фаза исполнения целиком (запуск разработчика на подставном исполнителе)", "execute_*|seat_*"),
]
NOT_COVERED = [
    "режим `repo.mode: pr` (`release_as_pull_request`, `check_pull_requests`): задача уходит в waiting_owner со ссылкой на PR, без вопроса владельцу",
    "исход выкладки после слияния (`_deploy_outcome`, пакетная выкладка)",
    "собственные пути исполнения маркетолога, аналитика, геймдизайнера и тестировщика: перебор идёт на пути разработчика; для остальных ролей проверено только, какой путь выбирается",
    "перепланирование застрявшей цели дальше первого шага (пробы, `settle_replans`, `apply_replans`)",
    "PO: `ready_tasks`, `edit_tasks`, `reprioritize`, склейка дублей — это создание и правка, а не переход",
    "гонки двух процессов на одном хранилище (их держит `Store.lock` и отметка дорожки; здесь проверена только отметка)",
]
NIGHT_CHECK = [
    ("Мёртвая зависимость после `accepted → done` (до PR 572)", "`proven()` возвращает False", "179 красных: все пары положений accepted, measured, done (столбец «для зависимой» стал «dead: … without a usable result») и `test_a_task_accepted_or_merged_is_a_met_dependency…` на двух наборах"),
    ("Место берёт задачу, которую держит дорожка ревью (до PR 565)", "проверка `lanes.busy` в `seat_lane` снята", "19 красных: все пары события `seat_beside_review_lane` (в клетке появляется `RuntimeError`)"),
    ("Замена уходит владельцу до первого запуска (живая игра 28.11, T-0916; не исправлено)", "—", "положение `ready.successor` и находка F-15: 13 пар фазы исполнения нарушают L12"),
    ("Частичный итог по кругу без продвижения (живая игра 29.11, T-0962; до PR 636)", "`cycle.guards.partial_limit` выключен (набор по умолчанию)",
     "пара `in_progress.partial × execute_partial_no_progress` остаётся в in_progress и нарушает L13; на наборе игры задача встаёт с вопросом PO"),
    ("Убитый сигналом запуск закрывает пополнение (до PR 565)", "проверка `SIGNALLED_RE` в `is_outage` снята", "5 красных: четыре пары `execute_signalled` (в клетке появляется событие `flow.refill_closed`) и `test_a_run_another_process_killed…`"),
]


def _events_of(pattern: str) -> list[str]:
    return [n for n in EVENTS if any(fnmatch.fnmatch(n, p) for p in pattern.split("|"))]


def _cell_text(rules: dict[str, Any], sit: str, event: str, cell: dict[str, Any]) -> str:
    if cell["error"]:
        text = "отказ" if cell["error"] in CLI_REFUSALS else "✗"
    elif cell["to"] != SITUATIONS[sit].state:
        text = "→ " + SHORT[cell["to"]]
    else:
        text = "·"
    if "runs" in cell and cell["runs"]:
        text += f" ({cell['runs']} зап.)"
    guarded = reach_for(rules, sit, event).get("reach") == "guarded"
    if not guarded and intent_for(rules, sit, event, cell).get("intent") == "emerged":
        text += " ~"
    found = sorted({finding_for(rules, sit, event, inv) for inv in cell.get("breaks") or []})
    if found:
        text += " **" + ", ".join(found) + "**"
    return f"({text})" if guarded else text


def render_doc(rules: dict[str, Any], cells: dict[str, dict[str, Any]], situations: dict[str, dict[str, Any]]) -> str:
    found = findings_of_table(rules, cells)
    every = {**rules["findings"], **rules["other_findings"]}
    by_sev = {sev: sorted(f for f, v in every.items() if v["severity"] == sev) for sev in ("high", "medium", "low")}
    n_intent = {"designed": 0, "emerged": 0, "guarded": 0}
    for key, cell in cells.items():
        sit, event = key.split(" × ")
        if reach_for(rules, sit, event).get("reach") == "guarded":
            n_intent["guarded"] += 1
        else:
            n_intent[intent_for(rules, sit, event, cell).get("intent", "designed")] += 1
    L: list[str] = []
    add = L.append
    add("# Жизненный цикл задачи: таблица состояний")
    add("")
    add("Собирается командой `python3 tests/lifecycle_model.py --doc` из трёх источников; руками не правится.")
    add("")
    add("- `tests/task_lifecycle.yaml` — что код делает в каждой паре «положение × событие». Снято с кода.")
    add("- `tests/task_lifecycle_rules.yaml` — что из этого задумано, что так вышло, какие нарушения относятся к каким находкам. Пишется руками.")
    add("- `tests/lifecycle_model.py` — положения, события и инварианты; `tests/test_lifecycle_table.py` — тесты.")
    add("")
    add(f"Набор настроек: `{TABLE_SET}` из `tests/cycle_invariants.py` (все выключатели включены, правило «не доказано» как у игры). "
        "Инварианты и случайные последовательности проверяются на обоих наборах.")
    add("")
    add("## Итог в числах")
    add("")
    add(f"- Пар «положение × событие»: **{len(cells)}** ({len(SITUATIONS)} положений, {len(EVENTS)} событий).")
    add(f"- Задумано: {n_intent['designed']}. Так вышло, намерение неизвестно: {n_intent['emerged']}. "
        f"Не случается при нынешних вызовах, защита только у вызывающего кода: {n_intent['guarded']}.")
    add(f"- Находок: **{len(every)}**. Высокая тяжесть: {len(by_sev['high'])}, средняя: {len(by_sev['medium'])}, низкая: {len(by_sev['low'])}.")
    add(f"- Пар, которые нарушают хотя бы один инвариант: {sum(1 for c in cells.values() if c.get('breaks'))}.")
    add("")
    add("## Положения задачи")
    add("")
    add("Состояний в хранилище тринадцать (`store.TASK_STATES`). Код различает внутри них больше: задача в `in_progress` бывает четырёх видов, "
        "в `ready` трёх, в `blocked` и `review` двух. Таблица ведётся по положениям.")
    add("")
    add("| Положение | Состояние | Что это | Вопрос | Аренда | Для зависимой задачи | Само по себе нарушает |")
    add("|---|---|---|---|---|---|---|")
    for sit, s in SITUATIONS.items():
        o = situations[sit]
        add(f"| `{sit}` | {s.state} | {s.about} | {', '.join(o['question']) or '—'} | {'есть' if o['lease'] else '—'} | {o['dependent']} | "
            f"{', '.join(o['breaks']) or '—'} |")
    add("")
    add("«Для зависимой задачи»: `met` — зависимость выполнена; `met_at_merge` — выполнена при `dependencies.at_merge`; `waits` — зависимая ждёт молча; "
        "`dead: …` — не будет выполнена никогда, PO получает вопрос.")
    add("")
    add("## События и действующие лица")
    add("")
    add("| Событие | Кто | Что происходит | Где в коде |")
    add("|---|---|---|---|")
    for e in EVENTS.values():
        if e.name.startswith("cli_move:") or e.name.startswith("cli_move_force:"):
            continue
        add(f"| `{e.name}` | {e.actor} | {e.about} | `{e.source}` |")
    add("| `cli_move:<состояние>` | оператор | `team task move --to <состояние>`, 13 событий | `team/cli.py _move_task → store.transition` |")
    add("| `cli_move_force:<состояние>` | оператор | то же с `--force`, 13 событий | `store.transition(force=True)` |")
    add("")
    add("## Инварианты")
    add("")
    for k, v in INVARIANTS.items():
        add(f"- **{k}.** {v[0].upper() + v[1:]}.")
    add("")
    add("L5 и L6 проверяют отдельные тесты (пополнение мест, роль и тип); остальные считаются на каждой паре и на каждом шаге случайной последовательности. "
        "Правила И1–И14 целого цикла из `tests/cycle_invariants.py` остаются как были и проверяются на случайных циклах.")
    add("")
    add("## Таблица переходов")
    add("")
    add("Как читать клетку: `·` — состояние не изменилось; `→ work` — новое состояние; `✗` — исключение; `отказ` — код возврата 2 или 75 со строкой; "
        "`(N зап.)` — сколько запусков роли было; `~` — так вышло, намерение неизвестно; **F-NN** — находка; в скобках — пара, которая при нынешних "
        "вызовах не случается. Сокращения: " + ", ".join(f"{v} = {k}" for k, v in SHORT.items() if v != k) + ". "
        "Поля, события журнала, вопрос и аренда каждой клетки лежат в `tests/task_lifecycle.yaml`.")
    for title, pattern in GROUPS:
        names = _events_of(pattern)
        add("")
        add(f"### {title}")
        add("")
        head = [n.split(":")[1] if ":" in n else n for n in names]
        add("| Положение | " + " | ".join(f"`{h}`" for h in head) + " |")
        add("|---|" + "---|" * len(names))
        for sit in SITUATIONS:
            row = [(_cell_text(rules, sit, n, cells[f"{sit} × {n}"]) if f"{sit} × {n}" in cells else "") for n in names]
            if any(row):
                add(f"| `{sit}` | " + " | ".join(row) + " |")
    add("")
    add("## Находки")
    add("")
    add("Каждая находка — красный тест с пометкой «ожидаемо падает» (`xfail`, строгий): исправление ядра делает его зелёным, набор это замечает "
        "и требует убрать находку из правил и пересобрать таблицу.")
    for sev in ("high", "medium", "low"):
        for fid in by_sev[sev]:
            f, d = every[fid], rules["details"][fid]
            n = len({k for k, _ in found.get(fid, [])})
            add("")
            add(f"### {fid}. {f['title']}")
            add("")
            add(f"- Тяжесть: {SEVERITY_RU[sev]}. Инварианты: {', '.join(f['invariants'])}. "
                + (f"Пар в таблице: {n}. Тест: `test_finding[{fid}]`." if fid in rules["findings"] else f"Тест: `{f['test']}`."))
            add(f"- Шаги: {d['steps']}")
            add(f"- Что происходит: {d['now']}")
            add(f"- Что должно: {d['should']}")
            add(f"- Вероятность на живой команде: {d['likely']}")
            add(f"- Ночь 27–28.11: {d['night']}")
    add("")
    add("## Намерение неизвестно: решить владельцу или сессии ядра")
    add("")
    for q in rules.get("open") or []:
        add(f"- **{q['id']}** ({q['who']}). {q['text']}")
    add("")
    add("Сюда же относятся все клетки с пометкой `~`: по ним в коде нет ни правила, ни комментария, ни теста.")
    add("")
    add("## Известное только на настройках по умолчанию")
    add("")
    for d in rules.get("defaults_known") or []:
        add(f"- {d['breaks']}, события `{d['event']}`: {d['what']}. Закрывает `{d['switch']}`.")
    add("")
    add("## Проверка на ночных дефектах")
    add("")
    add("Исправление отменялось на копии репозитория, после чего запускался `tests/test_lifecycle_table.py`.")
    add("")
    add("| Дефект | Что отменено | Что покраснело |")
    add("|---|---|---|")
    for a, b, c in NIGHT_CHECK:
        add(f"| {a} | {b} | {c} |")
    add("")
    add("## Что перебором не покрыто")
    add("")
    for x in NOT_COVERED:
        add(f"- {x[0].upper() + x[1:]}.")
    add("")
    add("## Как обновлять")
    add("")
    add("1. Поведение пары изменилось намеренно: `python3 tests/lifecycle_model.py --write`, прочитать разницу в `tests/task_lifecycle.yaml`, "
        "затем `--doc`. Обе правки идут тем же PR, что и правка ядра.")
    add("2. Находка исправлена: её тест `test_finding[F-NN]` начнёт проходить и уронит набор. Убрать находку из `findings` и `details` в правилах, "
        "пересобрать таблицу и документ.")
    add("3. Новое событие или положение: добавить в `EVENTS` или `SITUATIONS`, пересобрать. Нарушение инварианта без находки роняет "
        "`test_every_broken_invariant_belongs_to_a_finding`: его надо разобрать и записать в правила.")
    add("4. Посмотреть одну пару: `python3 tests/lifecycle_model.py --show 'released × review_*'`.")
    add("")
    return "\n".join(L)


def write_doc() -> None:
    DOC_PATH.write_text(render_doc(load_rules(), load_table(), load_situations()), encoding="utf-8")
    log.info("document written → %s", DOC_PATH)


# ------------------------------------------------------------------ random sequences (property tests)

FAST_EVENTS = [e.name for e in EVENTS.values() if not e.git and e.name not in ("ask_same_as_other", "cli_move_busy", "answer_po_second_time")]
MACHINE_EVENTS = [n for n in FAST_EVENTS if not n.startswith("cli_")]      # everything but the operator's hand


def random_walk(w: World, rng: random.Random, names: list[str], steps: int = PROPERTY_STEPS) -> list[dict[str, Any]]:
    """Two tasks, the second depends on the first; `steps` random events on either. Returns every broken invariant
    with the path that led to it."""
    a = put(w, "ready", title="the support")
    b = put(w, "ready", title="built on the support", depends_on=[a])
    path: list[str] = []
    found: list[dict[str, Any]] = []
    for _ in range(steps):
        tid, name = rng.choice((a, b)), rng.choice(names)
        ev = EVENTS[name]
        other = b if tid == a else a
        other_before = w.store.task(other)
        other_broken = broken(w, other)
        sit_state = w.store.task(tid)["state"]
        cell = observe(w, tid, ev)
        path.append(f"{'A' if tid == a else 'B'}:{name}")
        for inv in cell["breaks"]:
            found.append({"inv": inv, "event": name, "from": sit_state, "to": cell["to"], "path": list(path)})
        other_after = w.store.task(other)
        if other_after["state"] != other_before["state"] and name != "ask_same_as_other":
            found.append({"inv": "L5", "event": name, "from": sit_state, "to": cell["to"], "path": list(path),
                          "note": f"the other task went {other_before['state']} → {other_after['state']}"})
        for inv in broken(w, other):
            if inv not in other_broken:
                found.append({"inv": inv, "event": f"(other task after) {name}", "from": other_before["state"], "to": other_after["state"], "path": list(path)})
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="The task life-cycle table: observe the code, write the table and the document.")
    ap.add_argument("--write", action="store_true", help="observe every pair and write tests/task_lifecycle.yaml")
    ap.add_argument("--doc", action="store_true", help="write docs/task-lifecycle.md from the table and the rules")
    ap.add_argument("--show", default="", help="print the cells whose «situation × event» matches this pattern")
    ap.add_argument("--log-level", default="INFO")
    a = ap.parse_args(argv)
    logging.basicConfig(level=a.log_level.upper(), format=LOG_FORMAT, stream=sys.stderr)
    # The events `execute_raises` and `crash*` make the dispatcher's code raise on purpose («the lane broke»), and the
    # dispatcher logs that with a traceback: silenced here, or whoever rebuilds the table takes it for a failure of the tool.
    logging.getLogger("team").setLevel(logging.CRITICAL + 1)
    logging.getLogger("lanes").setLevel(logging.CRITICAL + 1)
    log.info("the dispatcher's own log is silenced: some events make its code raise on purpose")
    if a.show:
        print(yaml.safe_dump(observe_all(only=a.show), sort_keys=False, allow_unicode=True, width=200, default_flow_style=None))
        return 0
    if a.write:
        write_table(observe_all())
    if a.doc:
        write_doc()
    if a.write or a.doc:
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
