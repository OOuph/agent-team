"""L-12 (new version): three predicates instead of twelve sets of «closed» (audit Д4).

Before, every module kept its own tuple of states for «closed», «done» or «finished»; four of them were the same set under
four names and four others another set under four more names, and every new state or field (L-13's fate of the code) had
to be added in each. Now there are three groups, each with its predicate, and the old names are these groups:

- MERGED / merged(t)     — the task's code is in the base: released, accepted, measured, done — unless L-13 reverted it.
                           (cost, hypothesis readouts, the first-cycle check, the personas of the roles)
- FINISHED / finished(t) — the work is taken: accepted, measured, done. (a dependency is met — with L-06's check on top)
- SETTLED / settled(t)   — nobody has to act on it any more: done, rejected, accepted, measured. (standing directions,
                           replans, the journeys' open tasks, duplicates of closed work)

`state` stays the stored field and the view for prompts and the report; these predicates are what the rules read.
STANDING_STILL is the fourth question a rule may ask: the task is open but only a person or an answer can move it.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

MERGED = ("released", "accepted", "measured", "done")
FINISHED = ("accepted", "measured", "done")
SETTLED = ("done", "rejected", "accepted", "measured")
STANDING_STILL = ("blocked", "waiting_owner", "deferred", "proposed")
CODE_REVERTED = "reverted"                  # team/cycle.py CODE_REVERTED (L-13)


def _state(t: dict[str, Any] | None) -> str:
    return str((t or {}).get("state") or "")


def closed(t: dict[str, Any] | None) -> bool:
    """Done or rejected: the task's story is over (a released fix that still fails is not closed)."""
    return _state(t) in ("done", "rejected")


def merged(t: dict[str, Any] | None) -> bool:
    return _state(t) in MERGED and ((t or {}).get("code") or {}).get("state") != CODE_REVERTED


def finished(t: dict[str, Any] | None) -> bool:
    return _state(t) in FINISHED


def settled(t: dict[str, Any] | None) -> bool:
    return _state(t) in SETTLED


def standing_still(t: dict[str, Any] | None) -> bool:
    return _state(t) in STANDING_STILL


def still_since(t: dict[str, Any], parse) -> datetime | None:
    """When the task came into its present state: the last history line that moved it there, else its creation."""
    for h in reversed(t.get("history") or []):
        if h.get("to") == t.get("state"):
            ts = parse(h.get("ts"))
            if ts:
                return ts
            break
    return parse(t.get("created"))
