"""The part of the toybox probe that runs INSIDE the dispatcher code under test (PYTHONPATH = that checkout).

probe.py is an outside observer: it reads files and SQLite and starts processes. Two things need the dispatcher's own
modules, and they live here so that probe.py never imports the code it judges:

  seed    — tasks of the scenario set are created through `team.store.Store.create_task` (the same door the PO uses);
  window  — the measures of `team window` (team/windowreport.py) for the time of the probe, when that module exists.

Both read JSON on stdin and print JSON on stdout; the log goes to stderr.
"""
from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

LOG_FORMAT = "%(asctime)s %(levelname)s in_code: %(message)s"
SEED_ACTOR = "probe"              # `created_by` of every seeded task and the actor of forced transitions
log = logging.getLogger("toybox.in_code")


def _offset(value: str | None) -> str | None:
    """`+6h` / `-1h` / `+30m` → an ISO time that far from now (UTC); anything else is passed through."""
    if not value:
        return None
    v = str(value).strip()
    if v[0] in "+-" and v[-1] in "hm" and v[1:-1].isdigit():
        delta = timedelta(hours=int(v[1:-1])) if v[-1] == "h" else timedelta(minutes=int(v[1:-1]))
        when = datetime.now(timezone.utc) + (delta if v[0] == "+" else -delta)
        return when.isoformat(timespec="seconds")
    return v


def seed(req: dict) -> dict:
    """Creates the tasks of `req["scenarios"]` that `req["have"]` does not list yet (idempotent: a second call adds only
    what is missing). `depends_on` names scenario keys; they are turned into task ids. Returns {key: task id}."""
    from team import config as C
    from team.store import Store

    st = C.load()
    product = C.load_product(st, req["slug"])
    store = Store(product.dir)
    ids: dict[str, str] = dict(req.get("have") or {})
    for sc in req["scenarios"]:
        key = sc["key"]
        if key in ids and store.task(ids[key]) is not None:
            log.info("%s is already seeded as %s", key, ids[key])
            continue
        t = dict(sc["task"])
        deps = []
        for dep in t.pop("depends_on", []) or []:
            if dep not in ids:
                raise SystemExit(f"{key}: depends on {dep}, which is not seeded before it — order scenarios.yaml")
            deps.append(ids[dep])
        state = t.pop("state", "ready")
        owner_question = t.pop("question_to_owner", None)
        extra = {k: t.pop(k) for k in list(t) if k in ("visible", "repo_only", "playtest", "redesign", "new_function", "story", "day")}
        created = store.create_task(
            title=t["title"], type_=t.get("type", "feature"), problem=t.get("problem", ""), scope=t.get("scope", ""),
            acceptance=list(t.get("acceptance") or []), goal=t.get("goal", "G2"), created_by=SEED_ACTOR,
            priority=t.get("priority", "P2"), size=t.get("size", "S"), negative_cases=list(t.get("negative_cases") or []),
            role=t.get("role", "developer"), state="ready" if state == "rejected" else state,
            budget_usd=t.get("budget_usd"), note=f"toybox scenario {key}", not_before=_offset(t.get("not_before")),
            depends_on=deps)
        if extra:
            cur = store.task(created["id"])
            cur.update(extra)
            store.save_task(cur)
        if state == "rejected":
            store.transition(created["id"], "rejected", SEED_ACTOR, f"toybox scenario {key}: seeded as rejected", force=True)
        if owner_question:
            # a task that waits for the owner: blocked, with an open question only the owner (or `team answer`) closes
            store.transition(created["id"], "blocked", SEED_ACTOR, f"toybox scenario {key}: seeded as waiting for the owner", force=True)
            q = store.ask(from_="developer", to="owner", question=str(owner_question), task_id=created["id"], blocks=[created["id"]])
            ids[f"{key}:question"] = q["id"]
        ids[key] = created["id"]
        log.info("%s seeded as %s (%s, role %s)", key, created["id"], state, t.get("role", "developer"))
    return ids


def window(req: dict) -> dict:
    """The measures of `team window` between two moments, or {"error": why} on a code version without that module."""
    try:
        from team import config as C
        from team import windowreport
    except ImportError as exc:
        return {"error": f"this code version has no team/windowreport.py: {exc}"}
    st = C.load()
    product = C.load_product(st, req["slug"])
    start = datetime.fromisoformat(req["start"])
    end = datetime.fromisoformat(req["end"])
    try:
        m = windowreport.measure(product.dir, st.data_dir, req["slug"], start, end, int(req.get("seats") or 1))
    except Exception as exc:  # noqa: BLE001 — the probe reports the reason instead of dying on a foreign module
        return {"error": f"windowreport.measure failed: {exc!r}"[:400]}
    return {k: v for k, v in m.items() if isinstance(v, (int, float, str)) or v is None}


def main() -> int:
    logging.basicConfig(level=os.environ.get("TEAM_LOG_LEVEL", "INFO"), format=LOG_FORMAT, stream=sys.stderr)
    if len(sys.argv) != 2 or sys.argv[1] not in ("seed", "window"):
        sys.exit("usage: in_code.py seed|window  (JSON request on stdin)")
    req = json.loads(sys.stdin.read() or "{}")
    log.info("%s: slug=%s root=%s", sys.argv[1], req.get("slug"), os.environ.get("TEAM_ROOT"))
    out = seed(req) if sys.argv[1] == "seed" else window(req)
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
