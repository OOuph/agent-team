"""Decision rules of the new version as plain functions of a task's history (plan, step Н-2 and slice L-03).

The cycle calls them on the live task; the journal player (`team/replay.py`) calls the same functions on the task files
of past days, so «how many decisions would have changed» is read without running a cycle. A rule reads only the task
dict: `results` (one per run of a role), `history` (state transitions), `epoch` (L-08, team/store.py `open_epoch`).

What the dispatcher writes into a result for these rules (L-03, from 07.12): `head_before` / `head_after` — the sha of
the task's branch before and after the run, read by the dispatcher itself; `head_lines` — lines the run's commits changed, whitespace
ignored (Н-5, 08.12); `wip` — the dispatcher saved the work with a
`wip:` commit when it stopped the run (that commit is not progress); `abort` — an infrastructure abort the dispatcher
recognised (one of ABORT_KINDS); `stopped` — "timeout" or "inactivity" when the dispatcher stopped a working run.
Results written before 07.12 have none of these: `abort_kind` and `progress` fall back to their text.
"""
from __future__ import annotations

import re
from typing import Any

# ------------------------------------------------------------------ parameters (owner 06.12: «5 и 30»)
TASK_RUN_LIMIT = 5                # runs of one task inside one epoch, aborts and continuations included → the PO
ABORT_STREAK = 3                  # aborts of one kind in a row on one task → a question to the PO (not a failure)
FAIL_THRESHOLD = 3                # runs without progress inside the epoch → the PO replans (as `replan.threshold`)
FAILED_STATUSES = ("partial", "blocked", "error", "interrupted")

# infrastructure aborts: the dispatcher did not let the role work. Not a failure of the task (L-03)
ABORT_KINDS = ("auth", "plan_limit", "lock", "git_fetch", "heavy_wait", "crash")
_ABORT_TEXT = (
    ("auth", re.compile(r"\b401\b|failed to authenticate|oauth (access )?token (is )?(invalid|expired|revoked)|authentication_error|"
                        r"please run /login|refused by the login", re.IGNORECASE)),
    ("plan_limit", re.compile(r"usage limit|plan limit|5-hour limit|limit reached|credit balance|out of credits|rate.?limit|\b429\b",
                              re.IGNORECASE)),
    ("git_fetch", re.compile(r"git fetch|connection reset|could not read from remote|early eof|unable to access 'https://github",
                             re.IGNORECASE)),
    ("lock", re.compile(r"\block(ed)? (is )?held|could not take the (product |test )?lock|waiting for the lock|flock", re.IGNORECASE)),
    ("heavy_wait", re.compile(r"heavy slot|team-heavy.*(wait|busy|refused)|exit 75\b", re.IGNORECASE)),
    ("crash", re.compile(r"the dispatcher's code raised|lane raised", re.IGNORECASE)),
)


def abort_kind(r: dict[str, Any]) -> str | None:
    """The kind of infrastructure abort of one run, or None when the role did work (successfully or not)."""
    k = r.get("abort")
    if k:
        return str(k) if str(k) in ABORT_KINDS else "other"
    # The kind of an abort is the dispatcher's to say, from its own data (`abort`). The text is read only in a result the
    # dispatcher wrote before 07.12 — status `error` («run failed: …»); a role writes done / partial / blocked / needs_context,
    # and its own words («the API answers 429») never turn its failure into an abort (the independent check of 07.12, С-3)
    if str(r.get("status")) != "error" or r.get("head_before") is not None:
        return None
    text = " ".join(str(r.get(x) or "") for x in ("summary", "error", "note"))
    for kind, rx in _ABORT_TEXT:
        if rx.search(text):
            return kind
    return None


def met_criteria(r: dict[str, Any] | None) -> int:
    """Criteria of the run's self-check that are met and carry evidence."""
    return sum(1 for c in (r or {}).get("self_check") or [] if isinstance(c, dict) and c.get("met") is True and str(c.get("evidence") or "").strip())


def progress(r: dict[str, Any], prev: dict[str, Any] | None = None) -> bool | None:
    """Did the run move the task? True / False; None = cannot be told from what was recorded (an old result).

    Progress is one of two: the head of the task's branch after the run differs from the head before it (read by the
    dispatcher, not from the role's report; a `wip:` commit the dispatcher made when it stopped the run does not count),
    or the self-check has more met criteria with evidence than the previous result."""
    if str(r.get("status")) == "done":
        return True
    if met_criteria(r) > met_criteria(prev):
        return True
    before, after = r.get("head_before"), r.get("head_after")
    if before and after:
        # `head_after` is read by the dispatcher BEFORE its own `wip:` commit: a commit of the role is progress whether or
        # not the role also left files uncommitted (found by the independent check of 07.12, Б-1); a commit that changed no
        # line but whitespace (`head_lines` 0, the dispatcher's own count) is not (the second check of 07.12, Н-5)
        if before != after and r.get("head_lines") is not None and int(r.get("head_lines") or 0) == 0:
            return False
        return before != after
    # a result written before 07.12 (the journal player): `no_new_commit` — the run left the branch where it found it;
    # a `wip_commit` hides whether the role committed anything itself; a bare `commit` — the branch moved
    if r.get("no_new_commit"):
        return False
    if r.get("wip_commit"):
        return None
    if r.get("commit") and str(r.get("status")) in ("partial", "blocked"):
        return True
    return None


def epoch_results(t: dict[str, Any]) -> list[dict[str, Any]]:
    """The results of the task's current epoch (all of them when no decision was made on it yet)."""
    res = list(t.get("results") or [])
    ep = t.get("epoch") or {}
    if "results" in ep:
        return res[int(ep["results"] or 0):]
    at = str(ep.get("at") or "")[:19]
    if not at:
        return res
    return [r for r in res if str(r.get("at") or "")[:19] >= at or not r.get("at")]


def is_failure(r: dict[str, Any], prev: dict[str, Any] | None = None) -> bool:
    """A run without progress that was not an infrastructure abort. An old result with nothing to read progress from
    counts by its status, as before (partial/blocked/error/interrupted)."""
    if abort_kind(r):
        return False
    if str(r.get("status")) in ("needs_context",):
        return False                                        # the role asked; the question is the way on, not a failure
    p = progress(r, prev)
    if p is None:
        return str(r.get("status")) in FAILED_STATUSES
    return not p


def failures(t: dict[str, Any]) -> int:
    """Runs without progress in the current epoch. Each result is compared with the one before it in the task — the first
    result of an epoch with the last one of the epoch before (more met criteria than THAT is progress, not more than none)."""
    every = list(t.get("results") or [])
    res = epoch_results(t)
    first = len(every) - len(res)
    return sum(1 for i, r in enumerate(res) if is_failure(r, every[first + i - 1] if first + i > 0 else None))


def abort_streak(t: dict[str, Any]) -> tuple[str | None, int]:
    """(kind, n): the last runs of the epoch were n aborts of the same kind in a row."""
    kind, n = None, 0
    for r in reversed(epoch_results(t)):
        k = abort_kind(r)
        if not k or (kind and k != kind):
            break
        kind, n = k, n + 1
    return kind, n


def counted_runs(t: dict[str, Any]) -> list[dict[str, Any]]:
    """The runs of the epoch the limit counts: all but the outside engine's runs that brought new finished texts (Н-4, owner
    08.12 «А, без текстов» — `engine_texts`, counted by the dispatcher from the files). A run without a new text counts."""
    return [r for r in epoch_results(t) if not int(r.get("engine_texts") or 0)]


def decide(t: dict[str, Any], run_limit: int = TASK_RUN_LIMIT, threshold: int = FAIL_THRESHOLD, streak: int = ABORT_STREAK) -> str | None:
    """What the dispatcher does with the task before its next run, by the new rules:
    "run_limit" — `run_limit` runs in this epoch: the task goes to the PO;
    "aborts"    — `streak` aborts of one kind in a row: a question to the PO, the count of failures is not touched;
    "stuck"     — `threshold` runs without progress in this epoch: a replan (or the owner, after one);
    None        — the next run may start."""
    if len(counted_runs(t)) >= run_limit:
        return "run_limit"
    kind, n = abort_streak(t)
    if kind and n >= streak:
        return "aborts"
    if failures(t) >= threshold:
        return "stuck"
    return None
