"""`team-heavy <command …>` — a heavy run from inside a role's run: one at a time on the server, at low priority.

27.11.2026, ai-battles on an 8-core server at a load of 28–37: a balance simulation of a developer's task took 174 % of a
core for minutes beside three test suites of other runs. A ban would stop balance work (the simulations ARE the task), so
they are queued instead: the commands named in `cycle.heavy_runs.queue` are denied to the run as typed, and the role
starts them as `team-heavy npm run sim:weapons`. This tool waits for the server-wide lock, then runs the command under
`nice`, with its output and its exit code passed through.

TEAM_HEAVY_BUSY=run: when no place comes free within the wait, the command runs all the same (default: it is refused, exit 75).

The dispatcher gives the run: TEAM_HEAVY_LOCK (the lock file), TEAM_HEAVY_SLOTS (how many such runs at once, 1 by default),
TEAM_HEAVY_NICE, TEAM_HEAVY_WAIT_S. The dispatcher's own test runs take a place of the same set (`take_slot`).

TEAM_HEAVY_CPU_QUOTA (`cycle.heavy_runs.cpu_quota`, percent of one core, 0 = off): the command is started inside the
systemd slice SLICE of the user, which the dispatcher keeps at that quota — every heavy run of the server shares it, so
however many of them start, together they get no more than that much processor (28.11: five heavy runs at two places,
because a run that waited `wait_s` starts all the same; load 38 on 8 cores). Where the slice cannot be used (no systemd
of the user, no `systemd-run`), the command runs as before and a line says why.
"""
from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

# ------------------------------------------------------------------ parameters (overridden by the environment the dispatcher sets)
DEFAULT_NICE = 15                 # 0..19; the simulation gets the processor that nothing else wants
DEFAULT_WAIT_S = 1800             # how long to wait for another heavy run to end before giving up
POLL_S = 2.0
EX_TEMPFAIL = 75
SLICE = "team-heavy.slice"        # the slice of the user's systemd all heavy runs share (it nests under team.slice)
ROLES_SLICE = "team-roles.slice"  # `cycle.isolation`: the slice of the runs of the roles; each run is a scope of its own in it
UNIT_RE_BAD = r"[^A-Za-z0-9:_.-]"  # what a systemd unit name may not hold: replaced by `-`
PROBE_TIMEOUT_S = 15              # how long the trial start in the slice, and the setting of its quota, may take


def _num(name: str, default: int, lo: int, hi: int) -> int:
    try:
        v = int(os.environ.get(name, default))
        return v if lo <= v <= hi else default
    except ValueError:
        return default


def scope_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """The environment for `systemd-run --user` / `systemctl --user`: cron gives a run no XDG_RUNTIME_DIR, and without
    it the user's systemd is not found («Failed to connect to bus: No medium found», seen 28.11)."""
    out = dict(os.environ if env is None else env)
    out.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return out


def scope_prefix(quota: int, env: dict[str, str] | None = None, weight: int = 0) -> tuple[list[str], str]:
    """(what to put in front of a command so that it runs in SLICE, "") — or ([], why not). Tried with a start of
    `true`: a prefix that does not work would otherwise look like a failed test run."""
    if int(quota or 0) <= 0:
        return [], "off"
    exe = shutil.which("systemd-run", path=(env or os.environ).get("PATH"))
    if not exe:
        return [], "systemd-run is not on this machine"
    prefix = [exe, "--user", "--scope", "--quiet", "--collect", f"--slice={SLICE}",
              *(["-p", f"CPUWeight={int(weight)}"] if int(weight or 0) > 0 else []), "--"]     # this run's share inside the slice
    try:
        cp = subprocess.run(prefix + ["true"], env=scope_env(env), capture_output=True, text=True, timeout=PROBE_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return [], f"the trial start failed: {str(exc)[:160]}"
    if cp.returncode != 0:
        return [], f"the trial start ended with {cp.returncode}: {(cp.stderr or cp.stdout).strip()[:160]}"
    return prefix, ""


def heavy_unit_prefix(run_id: str) -> str:
    """The beginning of the scope names of one run's heavy runs: `team-heavy-<run id>-` (`cycle.guards.end_run_tree`)."""
    import re
    return "team-heavy-" + re.sub(UNIT_RE_BAD, "-", str(run_id))[:150] + "-"


def set_slice_memory(max_mb: int, env: dict[str, str] | None = None) -> str:
    """All heavy runs together at most `max_mb` (MemoryMax, and MemoryHigh at 90 % of it so the kernel reclaims before it
    kills); "" = done. Runtime only, set again at every cycle start."""
    exe = shutil.which("systemctl", path=(env or os.environ).get("PATH"))
    if not exe:
        return "systemctl is not on this machine"
    try:
        cp = subprocess.run([exe, "--user", "set-property", "--runtime", SLICE, f"MemoryMax={int(max_mb)}M", f"MemoryHigh={int(max_mb * 0.9)}M"],
                            env=scope_env(env), capture_output=True, text=True, timeout=PROBE_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"the memory limit was not set: {str(exc)[:160]}"
    return "" if cp.returncode == 0 else f"the memory limit was not set ({cp.returncode}): {(cp.stderr or cp.stdout).strip()[:160]}"


def wait_for_memory(min_mb: float, wait_s: float, read: Any = None, sleep: Any = time.sleep, say: Any = None) -> float:
    """Wait while the server has less than `min_mb` available, at most `wait_s`; returns the seconds waited."""
    from . import reap
    read = read or reap.mem_available_mb
    t0, said = time.monotonic(), False
    while True:
        avail = read()
        if avail is None or avail >= min_mb or time.monotonic() - t0 >= wait_s:
            return time.monotonic() - t0
        if not said and say is not None:
            said = True
            say(avail)
        sleep(POLL_S)


def unit_name(run_id: str) -> str:
    """The scope of one run: `team-run-<run id>`, with what a unit name may not hold replaced."""
    import re
    return "team-run-" + re.sub(UNIT_RE_BAD, "-", str(run_id))[:180]


def run_scope_prefix(unit: str, props: list[str] | None = None, env: dict[str, str] | None = None) -> tuple[list[str], str]:
    """(what to put in front of a role's command so that it runs as the scope `unit` in ROLES_SLICE, "") — or ([], why
    not), after a trial start as in `scope_prefix`."""
    exe = shutil.which("systemd-run", path=(env or os.environ).get("PATH"))
    if not exe:
        return [], "systemd-run is not on this machine"
    base = [exe, "--user", "--scope", "--quiet", "--collect", f"--slice={ROLES_SLICE}"]
    for p in props or []:
        base += ["-p", p]
    try:
        cp = subprocess.run([*base, "--", "true"], env=scope_env(env), capture_output=True, text=True, timeout=PROBE_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return [], f"the trial start failed: {str(exc)[:160]}"
    if cp.returncode != 0:
        return [], f"the trial start ended with {cp.returncode}: {(cp.stderr or cp.stdout).strip()[:160]}"
    return [*base, f"--unit={unit}", "--"], ""


def stop_units(pattern: str, env: dict[str, str] | None = None) -> str:
    """End every scope of the user whose name matches `pattern` (`team-run-<id>*`): the processes a run left behind and
    the heavy runs it started. "" = asked; else why not. Units that are gone already are not an error."""
    exe = shutil.which("systemctl", path=(env or os.environ).get("PATH"))
    if not exe:
        return "systemctl is not on this machine"
    try:
        cp = subprocess.run([exe, "--user", "stop", "--no-block", pattern], env=scope_env(env), capture_output=True, text=True, timeout=PROBE_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"not stopped: {str(exc)[:160]}"
    return "" if cp.returncode == 0 else f"not stopped ({cp.returncode}): {(cp.stderr or cp.stdout).strip()[:160]}"


def set_slice_weight(slice_name: str, weight: int, env: dict[str, str] | None = None) -> str:
    """The share of a slice against its sibling when both want the processor ("" = done, else why not). Runtime only."""
    exe = shutil.which("systemctl", path=(env or os.environ).get("PATH"))
    if not exe:
        return "systemctl is not on this machine"
    try:
        cp = subprocess.run([exe, "--user", "set-property", "--runtime", slice_name, f"CPUWeight={int(weight)}"], env=scope_env(env),
                            capture_output=True, text=True, timeout=PROBE_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"the weight was not set: {str(exc)[:160]}"
    return "" if cp.returncode == 0 else f"the weight was not set ({cp.returncode}): {(cp.stderr or cp.stdout).strip()[:160]}"


def set_slice_quota(quota: int, env: dict[str, str] | None = None) -> str:
    """Keep SLICE at `quota` percent of one core in all ("" = done, else why not). Runtime only: nothing is written into
    the user's configuration; the dispatcher sets it again at the start of every cycle."""
    exe = shutil.which("systemctl", path=(env or os.environ).get("PATH"))
    if not exe:
        return "systemctl is not on this machine"
    try:
        cp = subprocess.run([exe, "--user", "set-property", "--runtime", SLICE, f"CPUQuota={int(quota)}%"], env=scope_env(env),
                            capture_output=True, text=True, timeout=PROBE_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"the quota was not set: {str(exc)[:160]}"
    return "" if cp.returncode == 0 else f"the quota was not set ({cp.returncode}): {(cp.stderr or cp.stdout).strip()[:160]}"


def is_priority(cmd: list[str], env: dict[str, str] | None = None) -> bool:
    """Is this command one of the product's waiting-sensitive ones (`cycle.heavy_runs.priority`)? Compared by the beginning
    of the command line, after leading `VAR=value` words and one `env`/`timeout N` wrapper."""
    import json
    try:
        starts = [str(x).strip() for x in json.loads((env or os.environ).get("TEAM_HEAVY_PRIORITY") or "[]") if str(x).strip()]
    except ValueError:
        return False
    words = list(cmd)
    while words and ("=" in words[0] and not words[0].startswith(("-", "/", "."))):
        words = words[1:]
    line = " ".join(words)
    return any(line == s or line.startswith(s + " ") for s in starts)


def take_slot(lock: str, slots: int, wait_s: float, on_wait: Any = None) -> Any:
    """One of `slots` server-wide places for a heavy run: the open lock file (close it to give the place back), or None
    when none came free within `wait_s`. The places are the files `<lock>` (the first) and `<lock>.2 … <lock>.N`."""
    Path(lock).parent.mkdir(parents=True, exist_ok=True)
    names = [lock] + [f"{lock}.{i}" for i in range(2, max(1, int(slots)) + 1)]
    t0 = time.monotonic()
    said = False
    while True:
        for name in names:
            fh = open(name, "a+", encoding="utf-8")
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fh
            except OSError:
                fh.close()
        if time.monotonic() - t0 >= wait_s:
            return None
        if not said and on_wait is not None:
            said = True
            on_wait()
        time.sleep(POLL_S)


def main(argv: list[str] | None = None) -> int:
    cmd = list(sys.argv[1:] if argv is None else argv)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("team-heavy: give the command to run, e.g. `team-heavy npm run sim:weapons`", file=sys.stderr)
        return 2
    lock = os.environ.get("TEAM_HEAVY_LOCK")
    nice, wait_s = _num("TEAM_HEAVY_NICE", DEFAULT_NICE, 0, 19), _num("TEAM_HEAVY_WAIT_S", DEFAULT_WAIT_S, 0, 86400)
    slots = _num("TEAM_HEAVY_SLOTS", 1, 1, 64)
    priority = bool(lock) and _num("TEAM_HEAVY_PRIORITY_WEIGHT", 0, 0, 10000) > 0 and is_priority(cmd)
    if priority:                                   # a browser test: its own places, so it does not queue behind the unit suites
        lock, slots = lock + ".pri", _num("TEAM_HEAVY_PRIORITY_SLOTS", 1, 1, 16)
    fh = None
    t0 = time.monotonic()
    if lock:
        fh = take_slot(lock, slots, wait_s, on_wait=lambda: print(
            f"team-heavy: all {slots} place(s) for heavy runs on this server are taken; waiting for one …", file=sys.stderr, flush=True))
        if fh is None and os.environ.get("TEAM_HEAVY_BUSY", "refuse") != "run":
            print(f"team-heavy: no place came free in {wait_s}s — not started. Run the same `team-heavy` command again (it only "
                  "waits); do not start the work another way.", file=sys.stderr)
            return EX_TEMPFAIL
        if fh is None:
            # `cycle.heavy_runs.busy: run` — the queue delays a run, it never refuses one (28.11: with a refusal after the
            # wait 36–40 % of the developers' runs ended «partial: the tests could not be run»)
            print(f"team-heavy: no place came free in {wait_s}s — starting all the same.", file=sys.stderr, flush=True)
    waited = time.monotonic() - t0
    quota = _num("TEAM_HEAVY_CPU_QUOTA", 0, 0, 6400)
    prefix, why = scope_prefix(quota, weight=_num("TEAM_HEAVY_PRIORITY_WEIGHT", 0, 0, 10000) if priority else _num("TEAM_HEAVY_CPU_WEIGHT", 0, 0, 10000))
    run_unit = os.environ.get("TEAM_RUN_UNIT", "")
    if prefix and run_unit:                        # `cycle.isolation`: named after the run, so ending the run ends this too
        prefix = [*prefix[:-1], f"--unit={run_unit}-heavy-{os.getpid()}", "--"]
    elif prefix and os.environ.get("TEAM_HEAVY_RUN_NAMED") and os.environ.get("TEAM_RUN_ID"):
        # `cycle.guards.end_run_tree`: named after the run too, so the dispatcher ends it when the run ends (01.12)
        prefix = [*prefix[:-1], f"--unit={heavy_unit_prefix(os.environ['TEAM_RUN_ID'])}{os.getpid()}", "--"]
    mem_max = _num("TEAM_HEAVY_MEMORY_MAX_MB", 0, 0, 1048576)
    if prefix and mem_max:                         # one heavy run: the kernel ends it inside its scope, not the server
        prefix = [*prefix[:-1], "-p", f"MemoryMax={int(mem_max)}M", "--"]
    mem_min = _num("TEAM_HEAVY_MEM_MIN_MB", 0, 0, 1048576)
    if mem_min:
        mw = wait_for_memory(mem_min, _num("TEAM_HEAVY_MEM_WAIT_S", 240, 0, 3600), say=lambda a: print(
            f"team-heavy: the server has {a:.0f} MB of memory available, less than {mem_min:.0f}; waiting …", file=sys.stderr, flush=True))
        waited += mw
    if quota and not prefix:
        print(f"team-heavy: the shared processor limit is not in use ({why}); the command runs without it.", file=sys.stderr, flush=True)
    print(f"team-heavy: started after {waited:.0f}s of waiting, at nice {nice}"
          + (f", inside {SLICE}" if prefix else "") + (" with priority" if priority else "") + f": {' '.join(cmd)}", file=sys.stderr, flush=True)
    try:
        return subprocess.run(prefix + cmd, env=scope_env() if prefix else None, preexec_fn=(lambda: os.nice(nice)) if nice else None).returncode
    except FileNotFoundError:
        print(f"team-heavy: command not found: {cmd[0]}", file=sys.stderr)
        return 127
    finally:
        if fh is not None:
            fh.close()                             # closing the description releases the lock


if __name__ == "__main__":
    raise SystemExit(main())
