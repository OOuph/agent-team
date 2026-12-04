"""When a product's site is rebuilt and published: a per-product mode (owner 02.12, Hit the Line: «когда идет режим
разработки - сайты выкладывать сразу, как готовы правки. А обычно - как цифры меняются»).

Before: the sites were rebuilt by fixed cron hours only (hittheline 06:00 + every 3 h, bateualinha 06:25/15:25); a task
reached «released» (its code in main) and the site showed it up to 3 h later.

product.yaml `publish:` (no block, or `mode: ""` = off: nothing changes, the cron hours stay):
  mode          dev  — rebuild soon after code reaches main, from the cached data (no FootyStats requests)
                data — a full build when the hourly check sees new results, plus one safety build a day; the code
                       waits for it (owner 02.12: «раз в час»). The cron hours of the build are removed when a product
                       is switched to data (they stay in dev mode: there they bring the new numbers).
  build         the product's build script on the server (…/run-daily.sh); started with FAST=1 in dev mode
  lock          the build's own flock file (default: daily.lock beside `build`); a running build is never doubled
  debounce_min  the last code commit must be this old: a burst of releases gives one build
  max_wait_min  04.12 (Hit the Line: nine seats commit every few minutes, the debounce held the build ~1.5 h): when the
                oldest code commit the live site lacks is this old, build even though commits go on; 0 = off
  cooldown_min  after a build of a head started, the same head is not built again for this long (the host pulls the
                new public/ every few minutes; the live marker lags behind)
  check         data mode: the product's «new results?» script (…/data-check.sh), run once an hour at `check_minute`;
                its last stdout line is JSON {"new": n, "requests": k}; exit 0 = new results → a full build (no FAST)
  check_minute  minute of the hour for the check (default 23: off the top of the hour, the data limits count by hour)
  safety_utc    data mode: one full build a day from this hour even when no check said «new»
  marker / key  the build marker on the live site (default /build.json, field source_commit)
  ignore        paths whose commits are the build's own output (default: the repo's public dir) — never a reason to build

`team publish-tick --product all` (cron, every 5 min) calls tick() for every product with the block. Each decision is
logged; the last start is kept in data/publish/<slug>.json."""
from __future__ import annotations

import fcntl
import json
import logging
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import live_build

log = logging.getLogger("team.site_publish")

# ------------------------------------------------------------------ parameters
MODES = ("dev", "data")
DEFAULTS: dict[str, Any] = {"mode": "", "build": "", "lock": "", "debounce_min": 10.0, "cooldown_min": 25.0, "max_wait_min": 0.0,
                            "marker": "/build.json", "key": "source_commit", "ignore": [],
                            "check": "", "check_minute": 23, "safety_utc": 6}
CHECK_TIMEOUT_S = 900
REQUESTS_KEEP_DAYS = 14
MINUTES_RANGE = (0.0, 24.0 * 60)
FAST_ENV = {"FAST": "1"}               # run-daily.sh: no collect / odds / card requests, metrics + build from the cache
GIT_TIMEOUT_S = 60
STATE_DIR = "publish"                  # under data/
LOG_NAME = "publish-build.log"         # beside the build script: the output of the builds this module starts

MODE_RU = {"dev": "dev — сайт пересобирается вскоре после выпуска кода (из кэша данных)",
           "data": "data — сайт собирается с новыми цифрами по расписанию сборок"}


def settings(raw: dict[str, Any] | None) -> dict[str, Any]:
    """The product's `publish` block over DEFAULTS; a wrong value keeps the default with a WARNING."""
    out = dict(DEFAULTS)
    out["ignore"] = []
    src = (raw or {}).get("publish")
    if src is None:
        return out
    if not isinstance(src, dict):
        log.warning("publish=%r is not a mapping — ignored", src)
        return out
    m = src.get("mode")
    if m is not None:
        if m in MODES or m == "":
            out["mode"] = m
        else:
            log.warning("publish.mode=%r is not one of %s — off", m, MODES)
    for k, rng in (("check_minute", (0, 59)), ("safety_utc", (0, 23))):
        v = src.get(k)
        if v is None:
            continue
        if isinstance(v, int) and not isinstance(v, bool) and rng[0] <= v <= rng[1]:
            out[k] = v
        else:
            log.warning("publish.%s=%r is not in %s — %s in use", k, v, rng, out[k])
    for k in ("build", "lock", "marker", "key", "check"):
        v = src.get(k)
        if v is None:
            continue
        if isinstance(v, str):
            out[k] = v.strip()
        else:
            log.warning("publish.%s=%r is not a string — %r in use", k, v, out[k])
    for k in ("debounce_min", "cooldown_min", "max_wait_min"):
        v = src.get(k)
        if v is None:
            continue
        if isinstance(v, (int, float)) and not isinstance(v, bool) and MINUTES_RANGE[0] <= v <= MINUTES_RANGE[1]:
            out[k] = float(v)
        else:
            log.warning("publish.%s=%r is not in %s — %s in use", k, v, MINUTES_RANGE, out[k])
    ig = src.get("ignore")
    if isinstance(ig, list) and all(isinstance(x, str) for x in ig):
        out["ignore"] = [x.strip().strip("/") for x in ig if x.strip()]
    elif ig is not None:
        log.warning("publish.ignore=%r is not a list of paths — ignored", ig)
    if out["marker"] and not out["marker"].startswith("/"):
        out["marker"] = "/" + out["marker"]
    if out["build"] and not out["lock"]:
        out["lock"] = str(Path(out["build"]).parent / "daily.lock")
    if out["mode"] and not out["build"]:
        log.warning("publish.mode=%s without publish.build — off", out["mode"])
        out["mode"] = ""
    if out["mode"] == "data" and not out["check"]:
        log.warning("publish.mode=data without publish.check — off")
        out["mode"] = ""
    return out


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, timeout=GIT_TIMEOUT_S)


def _main_ref(repo: Path, branch: str) -> str:
    """origin/<branch> after a quiet fetch; the local HEAD when there is no remote (tests, a fresh clone)."""
    if _git(repo, "remote").stdout.strip():
        cp = _git(repo, "fetch", "-q", "origin", branch)
        if cp.returncode != 0:
            log.info("fetch of %s in %s failed (the last fetched state is used): %s", branch, repo, cp.stderr.strip()[:200])
        if _git(repo, "rev-parse", "--verify", "-q", f"origin/{branch}").returncode == 0:
            return f"origin/{branch}"
    return "HEAD"


def _pathspec(ignore: list[str]) -> list[str]:
    return ["--", "."] + [f":(exclude){x}" for x in ignore]


def _code_head(repo: Path, ref: str, ignore: list[str]) -> tuple[str, float]:
    """The last commit on `ref` that touches code (not only the build's output) and its commit time (epoch s)."""
    cp = _git(repo, "log", "-1", "--format=%H %ct", ref, *_pathspec(ignore))
    parts = cp.stdout.split()
    if cp.returncode != 0 or len(parts) != 2:
        return "", 0.0
    return parts[0], float(parts[1])


def _live_has(repo: Path, live: str, code_head: str, ignore: list[str]) -> bool | None:
    """True when the live build has every code change up to `code_head`; None when `live` is unknown to the clone."""
    if _git(repo, "cat-file", "-e", f"{live}^{{commit}}").returncode != 0:
        return None
    cp = _git(repo, "diff", "--quiet", live, code_head, *_pathspec(ignore))
    return cp.returncode == 0 if cp.returncode in (0, 1) else None


def _behind_since(repo: Path, live: str, ref: str, ignore: list[str]) -> float:
    """Commit time (epoch s) of the oldest code commit on `ref` the live build lacks; 0.0 when there is none or it is unknown."""
    cp = _git(repo, "log", "--format=%ct", f"{live}..{ref}", *_pathspec(ignore))
    times = [float(x) for x in cp.stdout.split() if x.isdigit()] if cp.returncode == 0 else []
    return min(times) if times else 0.0


def _busy(lock_path: str) -> bool:
    """A build holds its flock (run-daily.sh: `flock -n 9` on daily.lock)."""
    if not lock_path or not Path(lock_path).exists():
        return False
    try:
        with open(lock_path, "a") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(fh, fcntl.LOCK_UN)
    except OSError as exc:
        log.warning("build lock %s not readable: %s — treated as busy", lock_path, exc)
        return True
    return False


def _start(cfg: dict[str, Any], log_path: Path, fast: bool = True) -> int:
    """Start the build detached (FAST=1 in dev mode); its output goes to `log_path`. Returns the pid."""
    env = {**os.environ, **(FAST_ENV if fast else {"FAST": "0"})}
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "ab") as out:
        proc = subprocess.Popen(["bash", cfg["build"]], stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                env=env, start_new_session=True, cwd=str(Path(cfg["build"]).parent))
    return proc.pid


def _state_path(st: Any, slug: str) -> Path:
    return Path(st.data_dir) / STATE_DIR / f"{slug}.json"


def _read_state(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_state(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def tick(st: Any, p: Any, now: datetime | None = None, dry_run: bool = False) -> dict[str, Any]:
    """One look at a product: start a build or say why not. action: off | cron | live | debounce | cooling | busy |
    built | started | error."""
    now = now or datetime.now(timezone.utc)
    cfg = settings(p.raw)
    res: dict[str, Any] = {"product": p.slug, "mode": cfg["mode"] or "off"}
    if not cfg["mode"]:
        return {**res, "action": "off"}
    if cfg["mode"] == "data":
        return _tick_data(st, p, cfg, now, res, dry_run)
    repo = Path(p.repo_dir)
    if not (repo / ".git").exists():
        log.warning("%s: no clone at %s — nothing to compare", p.slug, repo)
        return {**res, "action": "error", "why": "no clone"}
    ignore = cfg["ignore"] or [str((p.raw.get("repo") or {}).get("public_dir") or "public").strip("/")]
    ref = _main_ref(repo, str((p.raw.get("repo") or {}).get("branch") or "main"))
    head, ct = _code_head(repo, ref, ignore)
    if not head:
        return {**res, "action": "error", "why": f"no code commit on {ref}"}
    res["head"] = head[:12]
    live = live_build.live_commit(p.site_base, {"marker": cfg["marker"], "key": cfg["key"]},
                                  f"agent-team publish-tick (dispatcher; {p.slug})")
    res["live"] = live[:12]
    spath = _state_path(st, p.slug)
    state = _read_state(spath)
    has = _live_has(repo, live, head, ignore) if live else None
    if has:
        return {**res, "action": "live"}
    if has is None and state.get("head") == head:
        return {**res, "action": "built"}         # marker unreadable: one build per code head
    age_min = (now.timestamp() - ct) / 60.0
    if age_min < cfg["debounce_min"]:
        since = _behind_since(repo, live, ref, ignore) if (live and has is False and cfg["max_wait_min"]) else 0.0
        waited = (now.timestamp() - since) / 60.0 if since else 0.0
        if not (cfg["max_wait_min"] and waited >= cfg["max_wait_min"]):
            return {**res, "action": "debounce", "age_min": round(age_min, 1)}
        res["waited_min"] = round(waited, 1)        # `max_wait_min`: commits keep coming, the live site is this far behind
        log.info("%s: main has been ahead of the live build for %.0f min (max_wait_min %.0f) — building despite fresh commits",
                 p.slug, waited, cfg["max_wait_min"])
    started_at = state.get("started_at")
    if state.get("head") == head and started_at:
        since = (now - datetime.fromisoformat(started_at)).total_seconds() / 60.0
        if since < cfg["cooldown_min"]:
            return {**res, "action": "cooling", "since_min": round(since, 1)}
    if _busy(cfg["lock"]):
        return {**res, "action": "busy"}
    if dry_run:
        return {**res, "action": "would-start"}
    pid = _start(cfg, Path(cfg["build"]).parent / LOG_NAME)
    _write_state(spath, {"head": head, "started_at": now.isoformat(), "pid": pid, "live_before": live})
    log.info("%s: dev build started (pid %s) for code %s, live %s", p.slug, pid, head[:12], live[:12] or "unknown")
    return {**res, "action": "started", "pid": pid}


def _run_check(cfg: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Run the product's check; (exit code, its JSON line). A crash or a timeout is exit 2."""
    try:
        cp = subprocess.run(["bash", cfg["check"]], capture_output=True, text=True, timeout=CHECK_TIMEOUT_S,
                            cwd=str(Path(cfg["check"]).parent), stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("check %s failed: %s", cfg["check"], str(exc)[:200])
        return 2, {}
    out: dict[str, Any] = {}
    for ln in reversed(cp.stdout.strip().splitlines()):
        try:
            got = json.loads(ln)
        except ValueError:
            continue
        if isinstance(got, dict):
            out = got
            break
    if cp.returncode not in (0, 1):
        log.warning("check %s: exit %s: %s", cfg["check"], cp.returncode, cp.stderr.strip()[-300:])
    return cp.returncode, out


def _tick_data(st: Any, p: Any, cfg: dict[str, Any], now: datetime, res: dict[str, Any], dry_run: bool) -> dict[str, Any]:
    """Data mode: the hourly check at `check_minute`, the daily safety build, a full build when either asks for one."""
    spath = _state_path(st, p.slug)
    state = _read_state(spath)
    hour_key, day = now.strftime("%Y-%m-%dT%H"), now.strftime("%Y-%m-%d")
    if now.minute >= cfg["check_minute"] and state.get("last_check_hour") != hour_key and not dry_run:
        rc, got = _run_check(cfg)
        reqs = dict(state.get("requests") or {})
        n = got.get("requests")
        if isinstance(n, int) and n >= 0:
            reqs[day] = int(reqs.get(day, 0)) + n
        state["requests"] = {d: reqs[d] for d in sorted(reqs)[-REQUESTS_KEEP_DAYS:]}
        state["last_check_hour"] = hour_key
        state["last_check"] = {"at": now.isoformat(), "exit": rc, "new": got.get("new"), "requests": n}
        if rc == 0:
            state["pending"] = "new results"
        log.info("%s: data check exit %s, new %s, requests %s (today %s)", p.slug, rc, got.get("new"), n, state["requests"].get(day, 0))
        res["check"] = state["last_check"]
    if now.hour >= cfg["safety_utc"] and state.get("last_full_date") != day and not state.get("pending"):
        state["pending"] = "daily safety build"
    res["requests_today"] = int((state.get("requests") or {}).get(day, 0))
    if not state.get("pending"):
        _write_state(spath, state) if not dry_run else None
        return {**res, "action": "waiting"}
    if _busy(cfg["lock"]):
        _write_state(spath, state) if not dry_run else None
        return {**res, "action": "busy", "why": state["pending"]}
    if dry_run:
        return {**res, "action": "would-start", "why": state["pending"]}
    pid = _start(cfg, Path(cfg["build"]).parent / LOG_NAME, fast=False)
    why = state.pop("pending")
    state.update({"started_at": now.isoformat(), "pid": pid, "last_full_date": day, "why": why})
    _write_state(spath, state)
    log.info("%s: full build started (pid %s): %s", p.slug, pid, why)
    return {**res, "action": "started", "pid": pid, "why": why}


def requests_today(st: Any, p: Any, now: datetime | None = None) -> int:
    day = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
    return int((_read_state(_state_path(st, p.slug)).get("requests") or {}).get(day, 0))


def report_label(st: Any, p: Any, now: datetime | None = None) -> str:
    """The mode for the 12-hour report ("" = no mode); data mode adds the data requests spent today."""
    mode = settings(p.raw)["mode"]
    if mode == "data":
        return f"data (запросов данных сегодня: {requests_today(st, p, now)})"
    return mode


def status_line(p: Any) -> str:
    """One line for `team status` and the report: the mode and the last dev build this module started."""
    cfg = settings(p.raw)
    if not cfg["mode"]:
        return "publish: by the build's own cron (no publish mode)"
    line = f"publish: {cfg['mode']}"
    if cfg["mode"] == "dev":
        line += f" — build {Path(cfg['build']).name} with FAST=1 after code reaches main (debounce {cfg['debounce_min']:.0f} min)"
        st_ = getattr(p, "st", None)
        if st_ is not None:
            s = _read_state(_state_path(st_, p.slug))
            if s.get("started_at"):
                line += f"; last started {s['started_at'][:16]} UTC for {s.get('head', '')[:9]}"
    else:
        line += f" — check {Path(cfg['check']).name} at :{cfg['check_minute']:02d} every hour, safety build from {cfg['safety_utc']:02d}:00 UTC"
        st_ = getattr(p, "st", None)
        if st_ is not None:
            s = _read_state(_state_path(st_, p.slug))
            day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            line += f"; data requests today {int((s.get('requests') or {}).get(day, 0))}"
            if s.get("started_at"):
                line += f"; last build {s['started_at'][:16]} UTC ({s.get('why', '')})"
    return line
