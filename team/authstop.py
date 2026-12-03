"""`cycle.guards.auth_stop` (03.12): when the login of the Claude CLI is refused, no run can work — stop them all.

From 17:55 UTC on 03.12 every run of every product failed in 4–5 s with «Failed to authenticate. API Error: 401 OAuth
access token is invalid». Each was booked at the unknown-cost reserve ($0.50), cycles went on at $1.00 with no work,
and three such runs in a row blocked tasks (hittheline T-0443, T-0444) as if they had failed on their own.

One flag file for the whole server (`data/auth-down.json`): the login is the same for every product. While it is
there, a run starts only as the probe — one run every `auth_probe_min` minutes across all products and lanes; the
others are skipped like a run over the budget (the caller puts its task back to `ready`, no attempt counted). A probe
that gets through removes the flag.
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

log = logging.getLogger("team.authstop")

FLAG = "auth-down.json"
AUTH_RE = re.compile(r"\b401\b|failed to authenticate|oauth (access )?token (is )?(invalid|expired|revoked)|"
                     r"invalid (x-)?api.?key|authentication_error|please run /login", re.IGNORECASE)
SIGNALLED_RE = re.compile(r"no result event \(exit (-?(15|9|2)|143|137|130)\)")


def is_auth_error(error: Any) -> bool:
    """Does a failed run's error say that the login was refused? A run killed by a signal is never one."""
    text = str(error or "")
    return bool(text) and not SIGNALLED_RE.search(text) and bool(AUTH_RE.search(text))


def _path(data_dir: Path) -> Path:
    return Path(data_dir) / FLAG


@contextmanager
def _locked(data_dir: Path) -> Iterator[None]:
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    with open(Path(data_dir) / (FLAG + ".lock"), "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _read(data_dir: Path) -> dict[str, Any] | None:
    try:
        d = json.loads(_path(data_dir).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}                     # a broken flag is still a flag: the login was found down


def _write(data_dir: Path, d: dict[str, Any]) -> None:
    p = _path(data_dir)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def _ts(now: datetime) -> str:
    return now.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse(v: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(v))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def down(data_dir: Path) -> dict[str, Any] | None:
    """The flag as written, or None when the login is not known to be down."""
    return _read(data_dir)


def gate(data_dir: Path, probe_min: int, run_id: str, now: datetime | None = None) -> str | None:
    """Before a run: None = start it (no flag, or this run is the probe); a reason = skip it."""
    now = now or datetime.now(timezone.utc)
    with _locked(data_dir):
        d = _read(data_dir)
        if d is None:
            return None
        last = _parse(d.get("last_probe")) or _parse(d.get("since"))
        if last is None or now - last >= timedelta(minutes=probe_min):
            d["last_probe"], d["probe_run"] = _ts(now), run_id
            _write(data_dir, d)
            log.info("login down since %s: run %s is the probe", d.get("since"), run_id)
            return None
        wait = int((last + timedelta(minutes=probe_min) - now).total_seconds() // 60) + 1
        return f"the Claude login is refused since {d.get('since')} (401); the next probe run in about {wait} min"


def mark_down(data_dir: Path, run_id: str, error: str, now: datetime | None = None) -> bool:
    """After a run refused by the login. True = the flag is new (the owner is told once)."""
    now = now or datetime.now(timezone.utc)
    with _locked(data_dir):
        d = _read(data_dir)
        first = d is None
        d = d or {"since": _ts(now), "first_run": run_id}
        d.update({"last_probe": _ts(now), "last_run": run_id, "error": str(error)[:300], "failures": int(d.get("failures") or 0) + 1})
        _write(data_dir, d)
    if first:
        log.error("login refused (run %s: %s) — all runs stop until a probe gets through", run_id, str(error)[:200])
    return first


def mark_up(data_dir: Path, run_id: str) -> dict[str, Any] | None:
    """After a run that got through: the flag that was there (the owner is told), or None."""
    with _locked(data_dir):
        d = _read(data_dir)
        if d is None:
            return None
        try:
            _path(data_dir).unlink()
        except FileNotFoundError:
            pass
    log.warning("login is back (run %s); it was down since %s, %s runs refused", run_id, d.get("since"), d.get("failures"))
    return d
