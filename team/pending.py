"""Edits of a product waiting for its lock (04.12, the framework's backlog P0).

An operator's edit of `product.yaml` (or of anything else read under the product lock) used to be a script that waited for
the lock with `flock -w …`. Chained cycles hand the lock from one to the next, and the waiting script lost the race again
and again: on 03–04.12 such edits waited 15–40 minutes, once over an hour. Now the edit is put in a queue —
`team pending <product> add <script>` copies it to `data/pending/<product>/` — and the cycle, right after it has taken the
product lock and before it reads `product.yaml` again, runs every waiting script in order (`cycle.guards.pending_edits`).
A script that ends with code 0 goes to `done/`, any other to `failed/`, each with its output beside it; a failure is said
to the owner. The scripts run under the lock the cycle holds: they must not take the product lock themselves.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("team.pending")

TIMEOUT_S = 300                   # one edit script; an edit is a few seconds of Python
NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def queue_dir(st: Any, slug: str) -> Path:
    return Path(st.data_dir) / "pending" / slug


def add(st: Any, slug: str, script: Path, by: str = "operator", why: str = "") -> Path:
    """Copy `script` into the product's queue; returns the queued path. The name keeps the order of arrival."""
    src = Path(script)
    if not src.is_file():
        raise FileNotFoundError(f"{src}: no such script")
    d = queue_dir(st, slug)
    d.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    dest = d / f"{stamp}-{NAME_RE.sub('_', src.name)}"
    shutil.copy2(src, dest)
    (d / (dest.name + ".meta")).write_text(f"by: {by}\nwhy: {why}\nsource: {src}\n", encoding="utf-8")
    log.info("%s: edit queued: %s (by %s) %s", slug, dest.name, by, why)
    return dest


def waiting(st: Any, slug: str) -> list[Path]:
    d = queue_dir(st, slug)
    return sorted(p for p in d.glob("*") if p.is_file() and not p.name.endswith((".meta", ".log"))) if d.is_dir() else []


def apply(st: Any, slug: str, notify: Any = None) -> list[dict[str, Any]]:
    """Run every waiting script of `slug` in order; the caller holds the product lock. [{name, ok, rc, tail}]."""
    out: list[dict[str, Any]] = []
    d = queue_dir(st, slug)
    for f in waiting(st, slug):
        env = {**os.environ, "DISPATCHER_DIR": str(st.root), "TEAM_PENDING": "1", "TEAM_PRODUCT": slug}
        try:
            r = subprocess.run(["bash", str(f)], cwd=str(st.root), env=env, capture_output=True, text=True, timeout=TIMEOUT_S)
            rc, text = r.returncode, (r.stdout or "") + (("\n" + r.stderr) if r.stderr else "")
        except subprocess.TimeoutExpired as exc:
            rc, text = 124, f"{exc.stdout or ''}\nstopped after {TIMEOUT_S}s"
        except OSError as exc:
            rc, text = 2, f"could not run: {exc}"
        ok = rc == 0
        where = d / ("done" if ok else "failed")
        where.mkdir(exist_ok=True)
        shutil.move(str(f), str(where / f.name))
        meta = d / (f.name + ".meta")
        if meta.exists():
            shutil.move(str(meta), str(where / meta.name))
        (where / (f.name + ".log")).write_text(text, encoding="utf-8")
        tail = "\n".join(text.strip().splitlines()[-5:])[-600:]
        (log.info if ok else log.error)("%s: edit %s %s (code %s)%s", slug, f.name, "applied" if ok else "FAILED", rc,
                                        "" if ok else f": {tail}")
        if not ok and notify:
            try:
                notify(f"agent-team {slug}: правка {f.name} не прошла (код {rc}): {tail[-300:]}")
            except Exception as exc:  # noqa: BLE001
                log.warning("notify failed: %s", exc)
        out.append({"name": f.name, "ok": ok, "rc": rc, "tail": tail})
    return out
