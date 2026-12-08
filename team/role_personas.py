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

The functions here read and write only the store; `Cycle.run_role_personas` runs the model.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from .roles_vision import Role
from .store import TERMINAL, Store, utcnow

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
}
MARK_FILE = "role-personas.json"          # products/<slug>/: {"since": iso of the last batch, "batches": n}
BUILT_STATES = ("released", "accepted", "measured", "done")
PRIORITY_BY_ORDER = {1: "P1", 2: "P2"}    # the rest P3
OPEN_STATES_EXCLUDED = TERMINAL           # a story is open until done or rejected (a released fix that still fails is a repeat)


def settings(raw_cycle: dict[str, Any] | None) -> dict[str, Any]:
    out = dict(DEFAULTS)
    out.update({k: v for k, v in ((raw_cycle or {}).get("role_personas") or {}).items() if k in DEFAULTS})
    return out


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
    for t in store.tasks(list(BUILT_STATES)):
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
            if _key((t.get("story") or {}).get("role")) == _key(role.name)}
    return [s for s in role.steps if _key(s) in done]


def prompt(role: Role, steps: list[str], site_base: str, sha: str, max_fetches: int) -> str:
    card = (f"### {role.name}\n- С чем приходит: {role.comes_with}\n- Цель визита: {role.goal}\n"
            f"- Шаги: {' → '.join(role.steps)}\n- Признак успеха: {role.success}\n")
    return ("# ROLE (from VISION «Роли и пути»)\n" + card +
            "\n# BUILT STEPS (walk these, in this order; nothing else)\n" + "\n".join(f"{i + 1}. {s}" for i, s in enumerate(steps)) +
            f"\n\n# WHERE\nStart at {site_base or '(no site address)'} — the site as built from commit {sha[:12] or '?'}. "
            f"At most {max_fetches} fetches.\n")


# ------------------------------------------------------------------ what a failure turns into

def open_stories(store: Store) -> list[dict[str, Any]]:
    return [t for t in store.tasks() if t.get("persona_story") and t.get("state") not in OPEN_STATES_EXCLUDED]


def first_failure(answer: dict[str, Any]) -> dict[str, Any] | None:
    return next((s for s in answer.get("steps") or [] if s.get("reached") is False), None)


def apply(store: Store, role: Role, built: list[str], answer: dict[str, Any], cfg: dict[str, Any], run_id: str) -> str:
    """Turn one persona's answer into a story, an event or nothing. Returns what happened (for the log and the tests):
    passed / unbuilt / story / repeat / over_limit."""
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
        priority=PRIORITY_BY_ORDER.get(role.order, "P3"), role="developer", state="ready", note=f"persona run {run_id}")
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
