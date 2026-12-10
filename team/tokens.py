"""Spare subscription tokens (owner 10.12: «если токен не работает, всё уходит на второй»).

The dispatcher's `.env` may hold more than one OAuth token of the owner's Claude subscriptions:
`CLAUDE_CODE_OAUTH_TOKEN` (slot 1, the main one) and `CLAUDE_CODE_OAUTH_TOKEN_2`, `_3`… (spares, in that order).
Every role run takes the first slot that is not marked down. A slot is marked down after a run on it:

- the weekly window says `rejected`, or its utilization is at `claude.token_switch_at` (default 0.95) or above —
  down until the window resets (`resetsAt` of that stream);
- the CLI fails with an authentication error (a revoked, cut or expired token) or with a usage-limit message —
  down for `claude.token_retry_s` (default 1 h), then it is tried again.

When every slot is down, the one that comes back first is used, so with a single token nothing changes.
State: data/claude-tokens.json — slot numbers, times and reasons only; token values never leave the environment.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("team.tokens")

STATE_FILE = "claude-tokens.json"
BASE_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
MAX_SLOTS = 5
DEFAULT_SWITCH_AT = 0.95           # cycle.flow.max_utilization stops extra work at 95 %: move before that ceiling
DEFAULT_RETRY_S = 3600             # an auth or limit failure without a reset time: try the slot again after an hour
AUTH_ERROR_RE = re.compile(r"\b401\b|authentication_error|invalid (?:api key|bearer token|x-api-key)|oauth token (?:has )?(?:expired|revoked)"
                           r"|invalid.*oauth|please run /login|not logged in", re.I)
LIMIT_RESET_RE = re.compile(r"limit reached\|(\d{9,})", re.I)    # the CLI's «Claude AI usage limit reached|<epoch>»
LIMIT_ERROR_RE = re.compile(r"limit reached|you(?:'ve| have) (?:hit|reached) your (?:usage |weekly )?limit", re.I)


def env_name(slot: int) -> str:
    return BASE_ENV if slot == 1 else f"{BASE_ENV}_{slot}"


def slots(environ: dict[str, str] | None = None) -> list[int]:
    """The slots that hold a token, in order of preference."""
    env = os.environ if environ is None else environ
    return [n for n in range(1, MAX_SLOTS + 1) if (env.get(env_name(n)) or "").strip()]


def _path(data_dir: Path) -> Path:
    return Path(data_dir) / STATE_FILE


def load(data_dir: Path | None) -> dict[str, Any]:
    if data_dir is None:
        return {}
    p = _path(data_dir)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save(data_dir: Path, state: dict[str, Any]) -> None:
    p = _path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _ts(x: float) -> str:
    return datetime.fromtimestamp(float(x), tz=timezone.utc).isoformat(timespec="minutes")


def down_until(data_dir: Path | None, slot: int, now: float | None = None) -> float | None:
    """When `slot` comes back, or None while it is up."""
    rec = (load(data_dir).get("down") or {}).get(str(slot))
    now = time.time() if now is None else now
    if isinstance(rec, dict):
        try:
            until = float(rec.get("until") or 0)
        except (TypeError, ValueError):
            return None
        if until > now:
            return until
    return None


def pick(data_dir: Path | None, environ: dict[str, str] | None = None, now: float | None = None) -> int | None:
    """The slot the next run uses: the first one up; all down — the one back soonest; no token at all — None."""
    have = slots(environ)
    if not have:
        return None
    downs = {n: down_until(data_dir, n, now) for n in have}
    for n in have:
        if downs[n] is None:
            return n
    return min(have, key=lambda n: downs[n] or 0)


def other_up(data_dir: Path | None, slot: Any, environ: dict[str, str] | None = None, now: float | None = None) -> bool:
    """True when `slot` is marked down and another slot with a token is up: what that slot's limit says no longer
    stops the team (billing.paused, flow.allowed)."""
    try:
        slot = int(slot)
    except (TypeError, ValueError):
        return False
    if down_until(data_dir, slot, now) is None:
        return False
    return any(n != slot and down_until(data_dir, n, now) is None for n in slots(environ))


def mark_down(data_dir: Path | None, slot: int, until: float, why: str, now: float | None = None) -> bool:
    """Mark `slot` down until `until`; True when this is news (it was up, or back sooner)."""
    if data_dir is None:
        return False
    now = time.time() if now is None else now
    state = load(data_dir)
    down = state.setdefault("down", {})
    old = down.get(str(slot)) or {}
    try:
        old_until = float(old.get("until") or 0)
    except (TypeError, ValueError):
        old_until = 0.0
    news = old_until <= now
    if news or until > old_until:
        down[str(slot)] = {"until": float(until), "why": why, "since": _ts(now) if news else old.get("since", _ts(now))}
        _save(data_dir, state)
    if news:
        log.warning("claude token slot %d (%s) is down until %s: %s", slot, env_name(slot), _ts(until), why)
    return news


def _num(x: Any) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def judge(data_dir: Path | None, slot: int | None, limit_info: dict[str, Any] | None, error: str | None,
          cfg: dict[str, Any] | None = None, now: float | None = None) -> str | None:
    """After a run on `slot`: mark it down when its limit or its failure says so. Returns the reason, or None."""
    if data_dir is None or slot is None:
        return None
    cfg = cfg or {}
    now = time.time() if now is None else now
    switch_at = _num(cfg.get("token_switch_at"))
    switch_at = DEFAULT_SWITCH_AT if switch_at is None else switch_at
    retry_s = _num(cfg.get("token_retry_s")) or DEFAULT_RETRY_S
    info = limit_info or {}
    resets = _num(info.get("resetsAt"))
    status = str(info.get("status") or "")
    using = bool(info.get("isUsingOverage"))
    util = _num(((info.get("unifiedWindows") or {}).get(str(info.get("rateLimitType") or "")) or {}).get("utilization"))
    why: str | None = None
    until: float | None = None
    if status == "rejected" and not using:
        why, until = "weekly window rejected", resets
    elif util is not None and switch_at < 1.0 and util >= switch_at and not using:
        why, until = f"weekly window at {util:.0%} (switch at {switch_at:.0%})", resets
    elif error and AUTH_ERROR_RE.search(error):
        why, until = "authentication failed", now + retry_s
    elif error and LIMIT_ERROR_RE.search(error):
        m = LIMIT_RESET_RE.search(error)
        at = _num(m.group(1)) if m else None
        why, until = "usage limit reached", (at if at and at > now else now + retry_s)
    if not why:
        return None
    if not until or until <= now:
        until = now + retry_s
    mark_down(data_dir, slot, until, why, now)
    return why


def status_line(data_dir: Path | None, environ: dict[str, str] | None = None, now: float | None = None) -> str:
    have = slots(environ)
    if len(have) < 2:
        return f"токенов подписки: {len(have)}"
    parts = []
    for n in have:
        until = down_until(data_dir, n, now)
        parts.append(f"{n}: " + (f"выключен до {_ts(until)}" if until else "в работе"))
    return f"токены подписки ({pick(data_dir, environ, now)} сейчас): " + "; ".join(parts)
