"""Rolling back a split (01.12, ai-battles T-1146).

The PO answers a stuck task's question by cutting it into slices: the task is closed with `replaced_by` and the slices
carry `continues: [<task>]`. When the owner rolls that back — the slices rejected, the task moved back to work — the
card must stop saying it was replaced, and the PO's split answer must stop reaching the executor's prompt as a decision
(«decided: act on them»): on 01.12 the developer of T-1146 read it and refused to work.

`rollback(store, task_id, by, why)`:
- drops `replaced_by` from the task;
- marks `revoked` on the answered questions of this task whose answer is the split: it says «split» or names a slice
  (its id or its exact title), and the PO gave it; other answers stay;
- writes `unsplit` on the task (who, when, why, the slices) — the executor's prompt shows it in its own block;
- a line in the task's history and a `task.unsplit` event.
Idempotent: a second call revokes nothing more. It does not move the slices: they are listed, the open ones apart, so the
caller can reject them with `team task move`."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger(__name__)

SPLIT_WORDS_RE = re.compile(r"\bsplit\b|\bslices?\b", re.IGNORECASE)   # an answer that cuts the task (the PO writes English)
SPLIT_BY = ("po",)                          # who cuts tasks; an answer of the owner or the operator («the split is rolled back») stays
FINAL_STATES = ("rejected", "accepted", "released", "measured")                   # a slice in one of these is not open


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _continues(t: dict[str, Any]) -> list[str]:
    c = t.get("continues")
    if isinstance(c, str):
        return [c] if c else []
    return [str(x) for x in (c or [])]


def slices_of(store: Any, task_id: str, replaced_by: str | None = None) -> list[dict[str, Any]]:
    """The tasks that continue `task_id`, and the task named in its `replaced_by`."""
    out = {t["id"]: t for t in store.tasks() if task_id in _continues(t)}
    if replaced_by and replaced_by not in out:
        r = store.task(replaced_by)
        if r:
            out[r["id"]] = r
    return sorted(out.values(), key=lambda t: t["id"])


def is_split_answer(answer: str, slices: list[dict[str, Any]]) -> bool:
    a = str(answer or "")
    if SPLIT_WORDS_RE.search(a):
        return True
    return any(s["id"] in a or (s.get("title") and str(s["title"]) in a) for s in slices)


def rollback(store: Any, task_id: str, by: str, why: str = "") -> dict[str, Any]:
    with store.lock:
        t = store.task(task_id)
        if t is None:
            raise ValueError(f"{task_id}: not found")
        old = str(t.get("replaced_by") or "") or None
        slices = slices_of(store, task_id, old)
        revoked: list[str] = []
        at = _now()
        for q in store.questions(["answered"]):
            if q.get("revoked") or not (task_id in (q.get("blocks") or []) or q.get("task") == task_id):
                continue
            if q.get("answered_by") in SPLIT_BY and is_split_answer(q.get("answer"), slices):
                store.mark_question(q["id"], {"revoked": {"at": at, "by": by, "why": why or "split rolled back"}})
                revoked.append(q["id"])
        changed = bool(old or revoked or (slices and not t.get("unsplit")))      # a task never split: nothing is written
        if changed:
            t = store.task(task_id)
            t.pop("replaced_by", None)
            t["unsplit"] = {"at": at, "by": by, "why": why or "split rolled back", "slices": [s["id"] for s in slices]}
            from .store import open_epoch
            open_epoch(t, by, f"split rolled back: {why or ''}")          # L-08: the rollback is a decision on the goal
            note = "split rolled back" + (f": replaced_by {old} cleared" if old else "") + (f"; answers revoked {', '.join(revoked)}" if revoked else "")
            t.setdefault("history", []).append({"ts": at, "actor": by, "from": t.get("state"), "to": t.get("state"), "note": note + (f" ({why})" if why else "")})
            store.save_task(t)
            store.event("task.unsplit", task_id, by, {"replaced_by": old, "revoked": revoked, "slices": [s["id"] for s in slices], "why": (why or "")[:200]})
        open_slices = [s["id"] for s in slices if s.get("state") not in FINAL_STATES]
        log.info("unsplit %s by %s: replaced_by %s cleared, revoked %s, slices %s, open %s", task_id, by, old, revoked,
                 [s["id"] for s in slices], open_slices)
        return {"task": task_id, "replaced_by": old, "revoked": revoked, "slices": [s["id"] for s in slices], "open_slices": open_slices}
