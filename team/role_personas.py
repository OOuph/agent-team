"""R-4 (new version, part 4): the persona of a role — what it walks, when it runs, what its failure turns into.

The card of the persona is the card of the role in VISION («Роли и пути», team/roles_vision.py). The cycle runs a batch of
personas once per release: after merges, for the roles the released tasks name (`story.role`, R-3), each role once,
`lanes` at a time; the release does not wait for them (owner 06.12, О9). A persona walks only the built steps of its path
— a step is built when a task with that `story` was released. Its answer (schema role-persona-result) says per step
whether it got there:

- the first built step it did not reach is a failure of the pair «role, step»;
- no open story on the pair → one story (`persona_story: {role, step}`, `ready`, the priority by the role's order);
- an open story on the pair → an event on it (`persona.repeat`); at the REPEATS_TO_PO-th the PO gets a line;
- `open_max` open persona stories on the product → the failure is an event (`persona.over_limit`), no story;
- a failure on a step that is not built gives no story (`persona.unbuilt_step`);
- a run stopped by time or by the infrastructure (no structured answer) is not a failure (`persona.aborted`).

R-6 (a dispute of two roles on one step): a persona fails on a step that a story of ANOTHER role changed after this
role's own story built it. The order of the roles in VISION decides: the higher role wins, the dispute is written on the
step (`role-disputes.json`), and from then on the loser's failure there is an event (`persona.lost_dispute`), never a
story — the circle «the loser's story is done, the winner's persona fails, …» does not start. When the other role is not in
VISION there is no order: a question to the owner (after an hour the deputy answers it: owner 08.12); nothing waits but
that step, and the owner's answer naming a role settles it (`settle_disputes`).

The functions here read and write only the store; `Cycle.run_role_personas` runs the model.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from .roles_vision import Role
from .store import TERMINAL, Store, decision_of, utcnow

log = logging.getLogger("team.role_personas")

# ------------------------------------------------------------------ parameters (`cycle.role_personas` overrides)
DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "lanes": 2,               # personas at once on a product (plan R-4: 2 — one is enough by the queue model, the second is a reserve)
    "open_max": 50,           # open persona stories on a product (owner 06–07.12, О11)
    "repeats_to_po": 3,       # repeats on an open story after which the PO gets a line
    "cap_usd": 3.0,           # one persona run (the race: run_caps.persona)
    "max_turns": 25,
    "max_fetches": 15,
    # С-2 (the third check of 08.12): a persona's story never goes before the owner's work and the finish line — P2 at most
    "priorities": {1: "P2"},   # role order → priority; the race: {} (every story P3)
    "priority_rest": "P3",
}
MARK_FILE = "role-personas.json"          # products/<slug>/: {"since": iso of the last batch, "batches": n}
from .task_state import MERGED as BUILT_STATES, closed, merged   # L-12: the predicates decide
DISPUTES_FILE = "role-disputes.json"      # products/<slug>/: {step key: {step, winner, loser, by: order|owner, at, question?, waiting?}}


def settings(raw_cycle: dict[str, Any] | None) -> dict[str, Any]:
    out = dict(DEFAULTS)
    out.update({k: v for k, v in ((raw_cycle or {}).get("role_personas") or {}).items() if k in DEFAULTS})
    return out


def priority_of(cfg: dict[str, Any], order: int) -> str:
    """The priority of a persona's story of the role with this order (С-2); never above P2."""
    pr = {int(k): str(v) for k, v in (cfg.get("priorities") or {}).items()}.get(int(order), str(cfg.get("priority_rest") or "P3"))
    return pr if pr in ("P2", "P3") else "P2"


def _key(s: str) -> str:
    return " ".join(str(s or "").lower().split())


# ------------------------------------------------------------------ the mark of the last batch

def mark(product_dir: Path) -> dict[str, Any]:
    try:
        return json.loads((product_dir / MARK_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_mark(product_dir: Path, m: dict[str, Any]) -> None:
    p = product_dir / MARK_FILE
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


# ------------------------------------------------------------------ what a batch runs

def released_since(store: Store, since: str) -> list[dict[str, Any]]:
    """Story tasks released after `since` (ISO): the release this batch belongs to."""
    out = []
    for t in [x for x in store.tasks(list(BUILT_STATES)) if merged(x)]:      # L-12: reverted code builds nothing
        role = (t.get("story") or {}).get("role")
        if role and str(t.get("released_at") or "") > str(since or ""):
            out.append(t)
    return out


def roles_of(tasks: list[dict[str, Any]], roles_: list[Role]) -> list[Role]:
    """The roles the tasks name, each once, in the order of VISION; a name VISION does not know is left out."""
    named = {_key((t.get("story") or {}).get("role")) for t in tasks}
    return [r for r in roles_ if _key(r.name) in named]


def built_steps(store: Store, role: Role) -> list[str]:
    """The steps of the role's path that a released story task built, in the path's order."""
    done = {_key((t.get("story") or {}).get("step")) for t in store.tasks(list(BUILT_STATES))
            if merged(t) and _key((t.get("story") or {}).get("role")) == _key(role.name)}
    return [s for s in role.steps if _key(s) in done]


def prompt(role: Role, steps: list[str], site_base: str, sha: str, max_fetches: int) -> str:
    card = (f"### {role.name}\n- С чем приходит: {role.comes_with}\n- Цель визита: {role.goal}\n"
            f"- Шаги: {' → '.join(role.steps)}\n- Признак успеха: {role.success}\n")
    return ("# ROLE (from VISION «Роли и пути»)\n" + card +
            "\n# BUILT STEPS (walk these, in this order; nothing else)\n" + "\n".join(f"{i + 1}. {s}" for i, s in enumerate(steps)) +
            f"\n\n# WHERE\nStart at {site_base or '(no site address)'} — the site as built from commit {sha[:12] or '?'}. "
            f"At most {max_fetches} fetches.\n")


# ------------------------------------------------------------------ R-6: disputes of two roles on one step

def disputes(product_dir: Path) -> dict[str, dict[str, Any]]:
    try:
        return json.loads((Path(product_dir) / DISPUTES_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_disputes(product_dir: Path, d: dict[str, dict[str, Any]]) -> None:
    p = Path(product_dir) / DISPUTES_FILE
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def rival(store: Store, role: Role, step: str) -> str | None:
    """The other role whose released story changed the step after this role's own latest story on it, else None."""
    own, other = "", None
    other_at = ""
    for t in [x for x in store.tasks(list(BUILT_STATES)) if merged(x)]:      # L-12: reverted code builds nothing
        st = t.get("story") or {}
        if _key(st.get("step")) != _key(step):
            continue
        at = str(t.get("released_at") or "")
        if _key(st.get("role")) == _key(role.name):
            own = max(own, at)
        elif at > other_at:
            other, other_at = str(st.get("role") or ""), at
    return other if other and other_at > own else None


def _dispute(store: Store, role: Role, step: str, roles_: list[Role], run_id: str) -> str | None:
    """None = no dispute stands in the way of a story; else what happened (lost_dispute / dispute_asked / dispute_waiting)."""
    d = disputes(store.dir)
    cur = d.get(_key(step))
    if cur and cur.get("waiting"):
        store.event("persona.dispute_waiting", role.name, "dispatcher", {"step": step, "question": cur.get("question"), "run": run_id})
        return "dispute_waiting"
    if cur:
        if _key(cur.get("loser")) == _key(role.name):
            store.event("persona.lost_dispute", role.name, "dispatcher", {"step": step, "winner": cur.get("winner"), "run": run_id})
            return "lost_dispute"
        return None
    name = rival(store, role, step)
    if not name:
        return None
    other = next((r for r in roles_ if _key(r.name) == _key(name)), None)
    if other is None:
        q = store.ask(from_="dispatcher", to="owner", options=[role.name, name], question=(
            f"Роли «{role.name}» и «{name}» спорят о шаге «{step}»: правка для «{name}» сломала этот шаг для «{role.name}», а "
            f"порядка между ними в вижне нет («{name}» в «Роли и пути» не названа). Чья роль главнее на этом шаге? Ответьте названием роли."))
        store.mark_question(q["id"], {"about_step": step})        # owner 08.12 «заместитель на все»: the deputy may answer
        d[_key(step)] = {"step": step, "roles": [role.name, name], "waiting": True, "question": q["id"], "at": utcnow()}
        _write_disputes(store.dir, d)
        store.event("persona.dispute_asked", role.name, "dispatcher", {"step": step, "other": name, "question": q["id"], "run": run_id})
        log.info("dispute of %s and %s on «%s»: no order in VISION — question %s to the owner", role.name, name, step, q["id"])
        return "dispute_asked"
    win, lose = (role, other) if role.order < other.order else (other, role)
    d[_key(step)] = {"step": step, "winner": win.name, "loser": lose.name, "by": "order", "at": utcnow()}
    _write_disputes(store.dir, d)
    store.event("persona.dispute_settled", step, "dispatcher", {"winner": win.name, "loser": lose.name, "by": "order", "run": run_id})
    log.info("dispute on «%s»: %s (order %d) over %s (order %d), by the order of VISION", step, win.name, win.order, lose.name, lose.order)
    if lose is role:
        store.event("persona.lost_dispute", role.name, "dispatcher", {"step": step, "winner": win.name, "run": run_id})
        return "lost_dispute"
    return None


def ask_again(store: Store, q: dict[str, Any], away: bool = False) -> dict[str, Any]:
    """С-5: the dispute's answer named no role (or both) — the question again with that answer quoted; after two such
    rounds it is the owner's alone — or, `away` (`deputy.owner_away`, 09.12), the deputy's again with «choose yourself»."""
    n = int(q.get("asked_again_n") or 0) + 1
    opts = list(q.get("options") or [])
    new = store.ask(from_="dispatcher", to=str(q.get("to") or "owner"), options=opts, question=(
        f"{str(q.get('question') or '')[:900]} — The answer «{str(q.get('answer') or '')[:300]}» picked none of: {', '.join(opts)}. "
        f"Answer with exactly one role's name (round {n + 1})."))
    store.mark_question(new["id"], {"about_step": q.get("about_step"), "asked_again_n": n, "asked_again_of": q["id"],
                                    **(({"choose_yourself": f"{n} answers picked no role: put exactly one role's name into `decision` — nobody else will answer"}
                                        if away else {"deputy_left": {"why": f"{n} answers picked no option"}}) if n >= 2 else {})})
    return new


def settle_disputes(store: Store, roles_: list[Role], away: bool = False) -> list[str]:
    """The owner's answer to a dispute's question names the winning role → the dispute is decided on its step."""
    d = disputes(store.dir)
    qs = {q["id"]: q for q in store.questions(["answered"])}
    notes = []
    for k, cur in d.items():
        q = qs.get(str(cur.get("question") or "")) if cur.get("waiting") else None
        if not q:
            continue
        win = decision_of(q)                              # С-5: the decision field, or a text that starts with a role's name
        if not win:
            again = ask_again(store, q, away)
            d[k] = {**cur, "question": again["id"]}
            notes.append(f"«{cur.get('step')}»: asked again ({again['id']})")
            continue
        lose = next(n for n in cur["roles"] if n != win)
        by = str(q.get("answered_by") or "owner")
        d[k] = {"step": cur.get("step"), "winner": win, "loser": lose, "by": by, "at": utcnow(), "question": q["id"]}
        store.event("persona.dispute_settled", str(cur.get("step")), by, {"winner": win, "loser": lose, "by": by, "question": q["id"]})
        notes.append(f"«{cur.get('step')}»: {win}")
    if notes:
        _write_disputes(store.dir, d)
    return notes


# ------------------------------------------------------------------ what a failure turns into

def open_stories(store: Store) -> list[dict[str, Any]]:
    return [t for t in store.tasks() if t.get("persona_story") and not closed(t)]


def first_failure(answer: dict[str, Any]) -> dict[str, Any] | None:
    return next((s for s in answer.get("steps") or [] if s.get("reached") is False), None)


def apply(store: Store, role: Role, built: list[str], answer: dict[str, Any], cfg: dict[str, Any], run_id: str,
          roles_: list[Role] | None = None) -> str:
    """Turn one persona's answer into a story, an event or nothing. Returns what happened (for the log and the tests):
    passed / unbuilt / story / repeat / over_limit, and with `roles_` (R-6) lost_dispute / dispute_asked / dispute_waiting."""
    fail = first_failure(answer)
    if fail is None:
        store.event("persona.passed", role.name, "dispatcher", {"steps": built, "run": run_id})
        return "passed"
    step = next((s for s in built if _key(s) == _key(fail.get("step"))), None)
    why = str(fail.get("why") or "")[:300]
    url = str(fail.get("url") or "")[:300]
    if step is None:
        store.event("persona.unbuilt_step", role.name, "dispatcher", {"step": str(fail.get("step"))[:120], "why": why, "run": run_id})
        log.info("persona of %s failed on «%s», a step that is not built: no story", role.name, fail.get("step"))
        return "unbuilt"
    pair = {"role": role.name, "step": step}
    if roles_ is not None:
        held = _dispute(store, role, step, roles_, run_id)
        if held:
            return held
    opened = open_stories(store)
    same = next((t for t in opened if _key(t["persona_story"].get("role")) == _key(role.name)
                 and _key(t["persona_story"].get("step")) == _key(step)), None)
    if same is not None:
        n = int(same.get("persona_repeats") or 0) + 1
        same["persona_repeats"] = n
        same.setdefault("persona_failures", []).append({"at": utcnow(), "run": run_id, "why": why, "url": url})
        same["persona_failures"] = same["persona_failures"][-10:]
        store.save_task(same)
        store.event("persona.repeat", same["id"], "dispatcher", {**pair, "n": n, "why": why, "run": run_id})
        if n == int(cfg["repeats_to_po"]):
            store.event("persona.repeat_po", same["id"], "dispatcher", {**pair, "n": n})
        log.info("persona of %s failed again on «%s»: event %d on %s", role.name, step, n, same["id"])
        return "repeat"
    if len(opened) >= int(cfg["open_max"]):
        store.event("persona.over_limit", role.name, "dispatcher", {**pair, "open": len(opened), "why": why, "run": run_id})
        log.warning("persona of %s failed on «%s»: %d open persona stories (limit %d) — an event, no story", role.name, step,
                    len(opened), cfg["open_max"])
        return "over_limit"
    goal = role.goal or role.success or "дойти до конца пути"
    t = store.create_task(
        title=f"{role.name}: шаг «{step}» не проходится"[:140], type_="quality",
        problem=f"Персона роли «{role.name}» не дошла до шага «{step}»: {why}",
        scope=f"Шаг «{step}» пути роли «{role.name}» ({' → '.join(role.steps)}). Где: {url}. Сделать так, чтобы посетитель этой "
              f"роли доходил до шага по ссылкам сайта.",
        acceptance=[f"персона роли «{role.name}» проходит шаг «{step}» по ссылкам сайта"], goal="G1", created_by="persona",
        priority=priority_of(cfg, role.order), role="developer", state="ready", note=f"persona run {run_id}")
    t = store.task(t["id"]) or t
    t["story"] = {**pair, "text": f"как {role.name} хочу пройти шаг «{step}», чтобы {goal}"[:400]}
    t["persona_story"] = pair
    t["persona_failures"] = [{"at": utcnow(), "run": run_id, "why": why, "url": url}]
    store.save_task(t)
    store.event("persona.story", t["id"], "dispatcher", {**pair, "why": why, "run": run_id})
    log.info("persona of %s failed on «%s»: story %s", role.name, step, t["id"])
    return "story"


def po_block(store: Store, cfg: dict[str, Any]) -> str:
    """The lines of the PO's prompt: open persona stories that failed again `repeats_to_po` times or more."""
    rows = [t for t in open_stories(store) if int(t.get("persona_repeats") or 0) >= int(cfg["repeats_to_po"])]
    if not rows:
        return ""
    lines = [f"- {t['id']} ({t['persona_story'].get('role')}, шаг «{t['persona_story'].get('step')}», {t.get('state')}): the persona "
             f"failed there {int(t.get('persona_repeats') or 0) + 1} times; last: {((t.get('persona_failures') or [{}])[-1]).get('why', '')[:160]}"
             for t in rows[:20]]
    return ("# PERSONA STORIES THAT KEEP FAILING (R-4: one story per role and step; repeats are counted on it)\n" + "\n".join(lines) +
            "\nRe-cut each (what blocks the visitor on that step), give it to another role, or close it with a reason.")
