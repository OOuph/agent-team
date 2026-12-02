"""Processes a role's run left behind (owner 01.12: «надо разобраться, как это вышло … вроде второй раз у нас так уже»).

01.12 12:20 UTC on the team server: load 117 on 8 cores, 77 MB of 16 GB free, ssh timing out. Test workers `node (vitest N)`
with parent 1, up to 3.5 GB each, 45 minutes old. How they lived on:
  - a heavy run (`team-heavy`) runs in a systemd scope of team-heavy.slice; the scope outlives the shell that started it,
    and nothing ended it when the run ended (that was done only with `cycle.isolation`) — one of them belonged to run
    20261201T1105-dev-T-1163, which had finished «ok» twenty minutes before;
  - the runner ended a run by killing the `claude` process alone; a test that the 600 s limit of one shell call cut, or
    a run killed by its own time limit, left its whole tree to parent 1.

What this module does (`cycle.reap`, team/cycle.py and team/runner.py use it):
  - `plan(...)`: from a list of processes and the runs alive, which processes to end — a process that carries a run id
    (`TEAM_RUN_ID` in its environment) whose run is no longer alive, older than `orphan_min`; and a test runner
    (vitest, playwright, jest) with parent 1 older than `orphan_min` whose run is unknown or gone;
  - `sweep(...)`: the same on this machine, ends them (SIGTERM, then SIGKILL), one line per process in data/logs/reap.log;
  - `team reap [--dry-run]` runs a sweep (cron, every minute).
A run is alive while a `claude` process with its `TEAM_RUN_ID` runs.
"""
from __future__ import annotations

import logging
import os
import re
import signal
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("team.reap")

ORPHAN_MIN = 15.0                 # minutes: what is younger is left alone (a run may be between two shell calls)
TERM_WAIT_S = 5.0                 # SIGTERM, then this long, then SIGKILL
RUNNER_RE = re.compile(r"(^|[/\s(])(vitest|playwright|jest)([\s)]|$)")
CLAUDE_RE = re.compile(r"(^|/)claude$")
LOG_FILE = "reap.log"
WORK_KEEP_H = 24.0                # cycle folders older than this lose their checkouts (`suite-*`, `playtest-*`)
WORK_HEAVY = ("suite-*", "playtest-*")   # 01.12: about 400 MB each (a checkout with node_modules); 3.5–5.8 GB per game cycle
CYCLE_DIR_RE = re.compile(r"^(\d{8}T\d{4})$")
CLK_TCK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100


def _boot_time() -> float:
    try:
        for ln in Path("/proc/stat").read_text().splitlines():
            if ln.startswith("btime "):
                return float(ln.split()[1])
    except OSError:
        pass
    return 0.0


def processes(uid: int | None = None) -> list[dict[str, Any]]:
    """This user's processes from /proc: pid, ppid, age_s, cmd, argv0, run (TEAM_RUN_ID or ""), product, cgroup. Linux only;
    elsewhere an empty list."""
    uid = os.getuid() if uid is None else uid
    boot, now, out = _boot_time(), time.time(), []
    for d in Path("/proc").glob("[0-9]*"):
        try:
            if d.stat().st_uid != uid:
                continue
            stat = (d / "stat").read_text()
            rest = stat[stat.rindex(")") + 2:].split()
            ppid, start = int(rest[1]), int(rest[19]) / CLK_TCK
            argv = (d / "cmdline").read_bytes().split(b"\0")
            env = dict(x.split("=", 1) for x in (d / "environ").read_bytes().decode("utf-8", "replace").split("\0") if "=" in x)
            cg = (d / "cgroup").read_text().strip().split("::")[-1]
        except (OSError, ValueError, IndexError):
            continue
        a0 = argv[0].decode("utf-8", "replace") if argv and argv[0] else ""
        out.append({"pid": int(d.name), "ppid": ppid, "age_s": max(0.0, now - (boot + start)) if boot else 0.0,
                    "cmd": " ".join(x.decode("utf-8", "replace") for x in argv if x)[:300], "argv0": a0,
                    "run": env.get("TEAM_RUN_ID", ""), "product": env.get("TEAM_PRODUCT", ""), "cgroup": cg})
    return out


def alive_runs(procs: list[dict[str, Any]]) -> set[str]:
    """Run ids with a `claude` process running."""
    return {p["run"] for p in procs if p.get("run") and CLAUDE_RE.search(str(p.get("argv0") or "").split(" ")[0])}


def plan(procs: list[dict[str, Any]], orphan_min: float = ORPHAN_MIN, protect: set[int] | None = None) -> list[dict[str, Any]]:
    """Which processes to end, each with `why`. Never a `claude` process, never one of `protect`, never this process."""
    alive = alive_runs(procs)
    protect = set(protect or ()) | {os.getpid()}
    out = []
    for p in procs:
        if p["pid"] in protect or CLAUDE_RE.search(str(p.get("argv0") or "")) or p["age_s"] < orphan_min * 60:
            continue
        run = str(p.get("run") or "")
        if run and run not in alive:
            out.append({**p, "why": f"its run {run} has ended"})
        elif p.get("ppid") == 1 and RUNNER_RE.search(str(p.get("cmd") or "")) and (not run or run not in alive):
            out.append({**p, "why": "a test runner left to parent 1 with no run alive"})
    return out


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def end(pids: list[int], wait_s: float = TERM_WAIT_S) -> list[int]:
    """SIGTERM, then SIGKILL what is still there after `wait_s`; returns the pids that had to be killed."""
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    t0 = time.monotonic()
    while time.monotonic() - t0 < wait_s and any(_alive(p) for p in pids):
        time.sleep(0.2)
    killed = []
    for pid in pids:
        if _alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
                killed.append(pid)
            except OSError:
                pass
    return killed


def sweep(log_dir: Path, orphan_min: float = ORPHAN_MIN, dry_run: bool = False,
          procs: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """End what `plan` names on this machine; one line per process in `log_dir`/reap.log. Returns what it ended."""
    procs = processes() if procs is None else procs
    todo = plan(procs, orphan_min)
    if not todo:
        return []
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with (log_dir / LOG_FILE).open("a", encoding="utf-8") as fh:
        for p in todo:
            fh.write(f"{stamp} {'DRY ' if dry_run else ''}ended pid={p['pid']} ppid={p['ppid']} age_min={p['age_s'] / 60:.0f} "
                     f"run={p.get('run') or '-'} product={p.get('product') or '-'} why=«{p['why']}» cmd={p['cmd'][:160]}\n")
    log.warning("reap: %s %d process(es) left behind: %s", "would end" if dry_run else "ending", len(todo),
                ", ".join(f"{p['pid']} ({p.get('run') or 'no run'})" for p in todo[:10]))
    if not dry_run:
        end([p["pid"] for p in todo])
    return todo


def prune_work(work_root: Path, keep_h: float = WORK_KEEP_H, now: float | None = None, dry_run: bool = False) -> list[Path]:
    """Remove the checkouts (`suite-*`, `playtest-*`) of the cycle folders `<work_root>/<product>/<YYYYMMDDTHHMM>` older
    than `keep_h` hours by their name; the cycle folder itself, its logs and the worktrees (`wt`) stay. Returns what
    was (or would be) removed. A cycle runs for hours at most, so a folder a day old belongs to no running cycle."""
    import shutil
    now = time.time() if now is None else now
    out: list[Path] = []
    if not work_root.is_dir():
        return out
    for prod in sorted(x for x in work_root.iterdir() if x.is_dir()):
        for cyc in sorted(x for x in prod.iterdir() if x.is_dir() and CYCLE_DIR_RE.match(x.name)):
            try:
                t = datetime.strptime(cyc.name, "%Y%m%dT%H%M").replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                continue
            if now - t < keep_h * 3600:
                continue
            for pat in WORK_HEAVY:
                for d in sorted(cyc.glob(pat)):
                    if not d.is_dir() or d.is_symlink():
                        continue
                    out.append(d)
                    if not dry_run:
                        shutil.rmtree(d, ignore_errors=True)
    if out:
        log.info("reap: %s %d checkout(s) of cycles older than %.0f h", "would remove" if dry_run else "removed", len(out), keep_h)
    return out


def mem_available_mb() -> float | None:
    try:
        for ln in Path("/proc/meminfo").read_text().splitlines():
            if ln.startswith("MemAvailable:"):
                return float(ln.split()[1]) / 1024
    except (OSError, ValueError, IndexError):
        pass
    return None
