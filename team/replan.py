"""Stuck goals: after N failed attempts on one goal the PO replans with three alternatives, probes test them, a working
probe becomes the next task, and when none works the goal goes to the owner (the deputy answers first).

Owner 11.11 (Luz T-0117 → T-0129 → T-0130): the developer asked the same OMIE URL seven times and reported «404, not
published yet» every hour; the per-task guards missed it because the PO re-created the goal under new ids and each
partial summary differed only by its timestamp. The common file with the Portuguese column was there all along.

Failures are counted over the chain of tasks that pursue one goal: a task's predecessors are named in `continues`
(set by the PO) or in its title/problem as «replaces T-0129», «retry of …», «instead of …». One replan per chain: a
chain that already went through a replan goes straight to the owner the next time it gets stuck.

Replan states on the stuck task (`task["replan"]["state"]`):
  asked     → the PO must answer in `replans` (diagnosis + 3 alternatives); the task stays blocked
  probing   → three probe tasks run (developer, no commit to the product)
  done      → a probe worked; the PO creates the implementation task with `continues` = this task
  exhausted → no probe worked; a question to the owner is open
  owner     → the owner (or deputy) answered; no further automatic replan on this chain
"""
from __future__ import annotations

import re
from typing import Any

from . import authstop

DEFAULTS = {"threshold": 3, "probe_budget_usd": 1.5, "tried_max": 8}
PREDECESSOR_RE = re.compile(r"\b(?:replaces|supersedes|retry of|retries|instead of|re-?opens?|continues|follow-?up (?:of|to))\s+(T-\d{3,5})",
                            re.IGNORECASE)
FAILED_STATUSES = ("partial", "blocked", "error")
TERMINAL = ("done", "rejected", "accepted", "measured")


def settings(raw: dict[str, Any] | None) -> dict[str, Any]:
    return {**DEFAULTS, **dict(raw or {})}


def predecessors(t: dict[str, Any]) -> list[str]:
    out = [str(x) for x in (t.get("continues") or []) if x] if isinstance(t.get("continues"), list) else \
        ([str(t["continues"])] if t.get("continues") else [])
    for text in (t.get("title"), t.get("problem")):
        out += PREDECESSOR_RE.findall(str(text or ""))
    seen, uniq = set(), []
    for x in out:
        if x != t.get("id") and x not in seen:
            seen.add(x)
            uniq.append(x)
    return uniq


CHAIN_ENDS = ("done", "owner")           # a predecessor whose replan finished: failures before it were answered by it
CHAIN_ENDS_OWN = CHAIN_ENDS + ("exhausted",)   # … and, with `successor_runs`, one the owner was asked about: the task that
                                               # continues it carries out a decision and counts its own failures only


STUCK_NOTES = ("stuck", "partial repeated")      # the dispatcher's notes when it blocks a task as stuck
ANSWER_NOTE_RE = re.compile(r"^answered Q-\d+")


def split_answered(t: dict[str, Any]) -> bool:
    """True when the task was blocked as stuck and the PO then answered the question (01.12, ai-battles T-1146: the PO
    answered Q-0407 by cutting the task into slices A and B). The answer is the decision on the chain, as a finished
    replan is: the tasks that continue it count their own failures."""
    hist = list(t.get("history") or [])
    for i, h in enumerate(hist):
        if h.get("to") == "blocked" and h.get("actor") == "dispatcher" and any(x in str(h.get("note") or "") for x in STUCK_NOTES):
            if any(x.get("actor") == "po" and ANSWER_NOTE_RE.match(str(x.get("note") or "")) for x in hist[i + 1:]):
                return True
    return False


def chain(store: Any, t: dict[str, Any], depth: int = 10, ends: tuple[str, ...] = CHAIN_ENDS,
          split_ends: bool = False) -> list[dict[str, Any]]:
    """The task and the tasks it continues, newest first, up to (not including) a task whose replan finished
    (`done`/`owner`): failures before a finished replan were already answered by it. With `split_ends`
    (`cycle.escalation.split_own_count`) a task whose stuck question the PO answered ends the chain the same way."""
    out, seen, todo = [], {t.get("id")}, [t]
    while todo and len(out) < depth:
        cur = todo.pop(0)
        out.append(cur)
        for pid in predecessors(cur):
            if pid in seen:
                continue
            seen.add(pid)
            prev = store.task(pid)
            if prev is None:
                continue
            if (prev.get("replan") or {}).get("state") in ends or (split_ends and split_answered(prev)):
                continue
            todo.append(prev)
    return out


def replanned_before(store: Any, t: dict[str, Any], depth: int = 10) -> bool:
    """True when any task in the full predecessor chain (finished replans included) already went through a replan."""
    seen, todo, n = {t.get("id")}, list(predecessors(t)), 0
    while todo and n < depth:
        pid = todo.pop(0)
        n += 1
        prev = store.task(pid)
        if prev is None:
            continue
        if prev.get("replan"):
            return True
        for x in predecessors(prev):
            if x not in seen:
                seen.add(x)
                todo.append(x)
    return False


def _run_started(run_id: Any) -> str:
    """«20261201T2215-exec-T-1146» → «2026-12-01T22:15» (the run id starts with its UTC start); "" when it does not."""
    m = re.match(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})", str(run_id or ""))
    return f"{m[1]}-{m[2]}-{m[3]}T{m[4]}:{m[5]}" if m else ""


def _refused_login(r: dict[str, Any]) -> bool:
    """A run the login refused (401) never ran the task: it is not a failure of the goal (03.12, 17:38–18:47 UTC: a cut
    token; hittheline T-0445 went to the PO for a replan on three such «attempts»). Results written before
    `cycle.guards.auth_stop` are read the same way."""
    return str(r.get("status")) == "error" and authstop.is_auth_error(r.get("summary"))


def failures(t: dict[str, Any], since_unsplit: bool = False) -> int:
    """Failed attempts on one task: partial/blocked/error results plus «committed nothing» records. `since_unsplit`
    (`cycle.guards.stuck_progress_aware`, 02.12): a task whose split was rolled back counts only what came after
    `unsplit.at` — the rollback is the owner's decision on the goal, as a finished replan is."""
    since = str((t.get("unsplit") or {}).get("at") or "")[:16] if since_unsplit else ""
    dropped = [str(d.get("dropped_at") or "")[:16] for d in t.get("replan_dropped") or [] if isinstance(d, dict)]
    if dropped:                       # 04.12 (hittheline T-0443): a replan the operator dropped is a decision on the goal —
        since = max([since, *dropped])  # the count starts again from it, as after an unsplit
    res = [r for r in (t.get("results") or []) if str(r.get("status")) in FAILED_STATUSES and not _refused_login(r)]
    hist = [h for h in (t.get("history") or []) if "committed nothing" in str(h.get("note") or "")]
    if since:
        res = [r for r in res if (_run_started(r.get("run_id")) or since) >= since]
        hist = [h for h in hist if str(h.get("ts") or h.get("at") or since)[:16] >= since]
    return len(res) + len(hist)


def chain_failures(store: Any, t: dict[str, Any], own_first: bool = False, split_ends: bool = False, since_unsplit: bool = False) -> int:
    return sum(failures(x, since_unsplit) for x in chain(store, t, ends=CHAIN_ENDS_OWN if own_first else CHAIN_ENDS, split_ends=split_ends))


def tried(store: Any, t: dict[str, Any], limit: int = 8) -> list[str]:
    """What was already tried on this goal, one line per failed attempt, oldest first (the PO's «do not repeat» list)."""
    lines = []
    for x in reversed(chain(store, t)):
        for r in x.get("results") or []:
            if (str(r.get("status")) in FAILED_STATUSES or str(r.get("status")) == "done") and not _refused_login(r):
                lines.append(f"{x['id']} [{r.get('status')}]: {' '.join(str(r.get('summary') or '').split())[:260]}")
        for h in x.get("history") or []:
            if "committed nothing" in str(h.get("note") or ""):
                lines.append(f"{x['id']} [no commit]: {' '.join(str(h.get('note')).split())[:260]}")
    return lines[-limit:]


def is_probe(t: dict[str, Any]) -> bool:
    return bool(t.get("probe_of"))


def needs_attention(store: Any, t: dict[str, Any], threshold: int, own_first: bool = False, split_ends: bool = False,
                    since_unsplit: bool = False) -> str | None:
    """None, or what to do with a developer task about to run: 'replan' (first time stuck) or 'owner' (stuck again
    after a replan on this chain). `own_first` (`cycle.escalation.successor_runs`): a task with no failed attempt of its
    own is never stopped for the failures of the tasks it continues — it runs at least once."""
    if (t.get("role") or "developer") != "developer" or is_probe(t):
        return None
    if own_first and failures(t, since_unsplit) == 0:
        # the lifecycle table's F-15 (28.11, ai-battles T-0916 and T-0919): a task cut to carry out the owner's or the
        # operator's decision on a stuck chain inherited the chain's failures and went to the owner before its first run
        return None
    if (t.get("replan") or {}).get("state"):
        return None                     # already in a replan (or the owner answered): the state machine owns it
    if chain_failures(store, t, own_first, split_ends, since_unsplit) < threshold:
        return None
    if replanned_before(store, t) or (is_framework_fix(t) and same_title_replanned(store, t)):
        return "owner"
    return "replan"


def is_framework_fix(t: dict[str, Any]) -> bool:
    return str(t.get("title") or "").lstrip().lower().startswith("[retro]")


def _norm_title(t: dict[str, Any]) -> str:
    return " ".join(str(t.get("title") or "").lower().split())


def same_title_replanned(store: Any, t: dict[str, Any]) -> bool:
    """A [retro] (framework-fix) task re-created under a new id without `continues`: an earlier task with the same title
    already went through a replan, so the owner gets it instead of a second replan (T-0186, F-0237, F-0238, F-0240)."""
    key = _norm_title(t)
    return any(x.get("id") != t.get("id") and _norm_title(x) == key and (x.get("replan") or {}).get("state")
               for x in store.tasks())


def validate(rp: dict[str, Any]) -> list[str]:
    alts = rp.get("alternatives") or []
    problems = []
    if len(alts) != 3:
        problems.append(f"{len(alts)} alternatives instead of 3")
    if not any(a.get("changes_source_or_framing") for a in alts):
        problems.append("no alternative changes the data source or the framing of the task")
    if not str(rp.get("diagnosis") or "").strip():
        problems.append("no diagnosis")
    for i, a in enumerate(alts):
        if not str(a.get("differs_from_tried") or "").strip():
            problems.append(f"alternative {i + 1} does not say how it differs from what was tried")
    return problems


def probe_verdict(res: dict[str, Any] | None) -> bool:
    """A probe works when it reported done and every self-check criterion is met with evidence."""
    if not res or res.get("status") != "done":
        return False
    checks = [c for c in res.get("self_check") or [] if isinstance(c, dict)]
    return bool(checks) and all(c.get("met") and str(c.get("evidence") or "").strip() for c in checks)


def prompt_block(store: Any, cfg: dict[str, Any]) -> str:
    """# STUCK GOALS for the PO prompt: every task in replan state `asked`, with what was tried."""
    stuck = [t for t in store.tasks() if (t.get("replan") or {}).get("state") == "asked"]
    if not stuck:
        return ""
    parts = []
    for t in stuck:
        lines = "\n".join(f"  - {x}" for x in tried(store, t, int(cfg.get("tried_max", 8)))) or "  (no results recorded)"
        parts.append(f"## {t['id']} — {t.get('title')}\nproblem: {' '.join(str(t.get('problem') or '').split())[:600]}\n"
                     f"failed attempts on this goal: {t['replan'].get('failures')}\nalready tried (do not propose these again):\n{lines}")
    return ("# STUCK GOALS — REPLAN REQUIRED (answer each in `replans`)\n"
            "The developer failed on each goal below several times. Do not re-create the same task. For each, write a short "
            "`diagnosis` (why the approach keeps failing: a wrong assumption, a source that changed, a goal that is not "
            "reachable as written) and exactly 3 `alternatives` that differ in substance from everything tried — not a "
            "rewording. At least one must change the data source or the framing of the task (another file, endpoint, "
            "provider, a fallback, or dropping the part that cannot be done). Each gets `probe_check`: one cheap check a "
            "developer can run in one run without committing (a command, a URL to fetch, a value to compare) that answers "
            "«does this approach give what the goal needs». The dispatcher runs the 3 probes; a working one comes back to "
            "you as a question; if none works, the goal goes to the owner.\n\n" + "\n\n".join(parts))


def rollback_asked(store: Any, task_id: str, by: str, why: str = "") -> dict[str, Any] | None:
    """`team task <p> move --id T-… [--to ready] --unreplan` (03.12, hittheline T-0443…T-0445: a replan asked on three
    runs refused at the login): drop a replan. `asked` — the PO has not answered; `probing` — its probe tasks are
    rejected too, but only while none of them has run (no result): a probe with a result is evidence, kept. Later states
    (done, exhausted, owner) have the PO's or the owner's work in them and are not undone. The old record is kept under
    `replan_dropped`. None = no replan to drop; ValueError = the task is unknown or its replan cannot be dropped."""
    from datetime import datetime, timezone
    with store.lock:
        t = store.task(task_id)
        if t is None:
            raise ValueError(f"{task_id}: not found")
        rp = t.get("replan")
        if not rp:
            return None
        probes: list[dict[str, Any]] = []
        if rp.get("state") == "probing":
            probes = [x for x in (store.task(pid) for pid in rp.get("probes") or []) if x]
            ran = [x["id"] for x in probes if x.get("results")]
            if ran:
                raise ValueError(f"{task_id}: probes {', '.join(ran)} have run — their results are evidence; not dropped")
        elif rp.get("state") != "asked":
            raise ValueError(f"{task_id}: its replan is {rp.get('state')!r} — the PO's or the owner's answer is in it; not dropped")
        at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        t.pop("replan", None)
        t.setdefault("replan_dropped", []).append({**rp, "dropped_at": at, "by": by, "why": why or "replan dropped"})
        t.setdefault("history", []).append({"ts": at, "actor": by, "from": t.get("state"), "to": t.get("state"),
                                            "note": f"replan dropped (was asked on {rp.get('failures')} failures)" + (f" ({why})" if why else "")})
        store.save_task(t)
        rejected = []
        for x in probes:
            if x.get("state") not in ("rejected", "done", "accepted", "measured"):
                store.transition(x["id"], "rejected", by, f"the replan of {task_id} was dropped" + (f" ({why})" if why else ""), force=True,
                                 assignee_run=None)
                rejected.append(x["id"])
        store.event("task.unreplan", task_id, by, {"failures": rp.get("failures"), "state": rp.get("state"), "probes_rejected": rejected,
                                                   "why": (why or "")[:200]})
        return {**rp, "probes_rejected": rejected}
