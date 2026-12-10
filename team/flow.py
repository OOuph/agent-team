"""Continuous work of the seats (owner 25.11: «если у нас так простои постоянно, то надо что-то менять»; SCHEME §3
«Непрерывная работа мест»).

Measured on ai-battles, 21–25.11: the execute seats worked 18 % of the time of the four run slots while 8–28 ready
tasks waited the whole time. Two causes sat in the shape of the cycle, not in the backlog:

  one task per seat per cycle   a seat that finished after 8 minutes waited for the longest run of the cycle (25–45
                                minutes) and for the next cycle's triage before it took its next task;
  the pause between cycles      `cycle.every_min` is counted from the END of the last cycle and cron looks every five
                                minutes: 5–10 minutes of nothing after every cycle, 15–30 % of the day.

`cycle.flow` (team.yaml, product.yaml `cycle: {flow: {...}}` overrides key by key) switches two remedies on:

  refill   inside the execute phase a seat that finished its task takes the next startable one — read fresh from the
           store, in the usual order — until the phase is `refill_min` minutes old. `execute_slots` then means «places
           working at once», not «tasks per cycle». The cycle is not held longer than it would be by one long run:
           nothing new starts after `refill_min`. One exception, measured 24–25.11: in 23–29 % of the minutes inside a
           cycle only reviews were running — play-tests of 25 minutes queued for the run slots — and every execute seat
           waited for them. While reviews of the cycle still run or wait for a slot the cycle is held anyway, so refill
           stays open, up to `refill_max_min`.
  chain    `team cycle --due` starts the product's next cycle right after the previous one, in the same process, while
           the cycle did work and startable work is waiting — at most `chain_max` cycles per process. Between two
           cycles every lock is given up for `chain_pause_s` seconds: an operator script waiting for the product lock
           gets in there, a code update gets its turn at the gate; a changed checkout ends the chain.

Both are EXTRA work on top of the cadence the owner set, so both stop by themselves where they would cost what the owner
did not approve (`allowed` below): while the subscription's weekly window is above `max_utilization`, and while the team
runs on bought credits — real money — unless `on_credits: true`. The product's daily cap holds in any case
(`Cycle.role_run`). With both switches off (the default) the cycle is exactly the one of before 25.11.
"""
from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

log = logging.getLogger("team.flow")

# ------------------------------------------------------------------ parameters (team.yaml `cycle.flow`, product.yaml `cycle.flow` overrides)

DEFAULTS: dict[str, Any] = {
    "refill": False,              # a freed seat takes the next startable task inside the same execute phase
    "refill_min": 20,             # … until the execute phase is this many minutes old (1..180); later starts wait for the next cycle
    "refill_max_min": 60,         # … and beyond that while reviews of this cycle still run or wait for a slot — the cycle is held by
                                  # them anyway — but never after the phase is this old (refill_min..360)
    "refill_until_idle": False,   # true = the window does not close by the clock at all: a freed seat takes the next startable
                                  # task as long as there is one, up to `refill_idle_max_min`. 28.11, ai-battles: the seats stood
                                  # idle 1352 of 4228 minutes, 1247 of them in cycles where 23–34 tasks could have been started
    "refill_idle_max_min": 240,   # … the execute phase is never older than this (refill_min..1440); the collect, the PO's triage,
                                  # the measure and the digest of the cycle wait for the phase to end
    "refill_keep_on_failure": False,  # true = a run that failed for its own reason (its cap, the time limit, no answer) does not
                                  # close refill for the cycle; an outage or repeated failures still do (27.11)
    "refill_while_running": False,    # true = past refill_min refill stays open while ANY run of the cycle still goes — an execute
                                  # seat or a review — up to refill_max_min (27.11)
    "early_execute": False,       # true = the seats start on the tasks that are ready at the START of the cycle, beside collect
                                  # and the PO's triage, instead of after them (needs refill; 27.11)
    "retake": False,              # true = a task that became `ready` again inside the cycle (its question was answered, its run
                                  # failed) may be taken again in that cycle while refill is open (27.11)
    "retake_max": 1,              # … this many more times per task and cycle (0..3)
    "fair_seats": False,          # true = every seat with a startable task gets a run slot in turn: the first lane of each seat
                                  # is queued before the second lane of any, a seat lane gives its slot to a waiting one between
                                  # two tasks, and a seat that got its first task in mid-cycle gets its lane then (needs refill; 27.11)
    "no_late_pass": False,        # true = once refill has closed, the execute phase starts no further pass: what is startable then
                                  # is the next cycle's, which begins at once. 28.11: a pass at minute 65 seated one game designer
                                  # for a 25-minute run while three developer seats, shut out by the closed refill, stood idle
    "fast_store": False,          # true = the store reads task files with the C parser of the YAML library and keeps what it parsed
                                  # while a file is unchanged (its time, size and inode): 29.11, ai-battles — 933 task files, 15 s
                                  # for ONE listing with the Python parser, 1.4 s with the C one; a seat lists the tasks for every
                                  # task it looks at, and a refused pick cost 40 s
    "skip_waiting": False,        # true = a seat does not take a task whose dependency is not finished yet (and is not a dead
                                  # one): it looks at the next. 28.11: 11 such picks at the start of a cycle, the second and the
                                  # third developer seat began 8–9 minutes after the first
    "review_in_cycle": False,     # true = a merged task is queued for its review as soon as it may be reviewed — after the batch
                                  # deploy that made it live, or between two tasks of a seat — instead of at the start of the NEXT
                                  # cycle (27.11: 27 of the 60 minutes from «merged» to «accepted» were that wait)
    "chain": False,               # `team cycle --due` starts the next cycle right after a cycle that did work, while work waits
    "chain_max": 6,               # cycles of one product in one `team cycle --due` process (1..50; 1 = no chaining)
    "chain_pause_s": 5,           # seconds without any lock between two chained cycles: the window of a waiting operator script
    "chain_lock_wait_s": 120,     # the next chained cycle waits this long for whoever took the product lock in that window
    "max_utilization": 1.0,       # share of the subscription's weekly window above which refill and chain are off (0.05..1.0)
    "on_credits": False,          # true = refill and chain also while the team runs on bought credits (real money)
    "limit_by_model": False,      # true = the two checks above read the limit of the models the executing roles run on,
                                  # not what the last run of ANY model left (29.11: the dearer model of the PO stood at 97 %
                                  # of its own window and closed refill for developers on another model at 68 %)
}
DEFAULT_MODEL = "sonnet"          # what the runner takes when neither the product nor the dispatcher names a model
GIT_TIMEOUT_S = 10                # `git rev-parse HEAD` of the dispatcher checkout, between two chained cycles


@dataclass(frozen=True)
class Config:
    refill: bool = False
    refill_min: float = 20.0
    refill_max_min: float = 60.0
    refill_until_idle: bool = False
    refill_idle_max_min: float = 240.0
    refill_keep_on_failure: bool = False
    refill_while_running: bool = False
    early_execute: bool = False
    retake: bool = False
    retake_max: int = 1
    fair_seats: bool = False
    review_in_cycle: bool = False
    fast_store: bool = False
    skip_waiting: bool = False
    no_late_pass: bool = False
    chain: bool = False
    chain_max: int = 6
    chain_pause_s: float = 5.0
    chain_lock_wait_s: float = 120.0
    max_utilization: float = 1.0
    on_credits: bool = False
    limit_by_model: bool = False

    def describe(self) -> str:
        parts = []
        if self.refill:
            parts.append(f"a freed seat takes the next task for the first {self.refill_min:g} min of the execute phase"
                         + (f" (up to {self.refill_max_min:g} min while reviews hold the cycle)" if self.refill_max_min > self.refill_min else ""))
        if self.chain:
            parts.append(f"up to {self.chain_max} cycles back to back while work waits")
        if not parts:
            return "one task per seat per cycle, a pause between cycles (cycle.flow is off)"
        limit = (f"; off above {self.max_utilization:.0%} of the weekly limit" + ("" if self.on_credits else " and on credits")
                 + (" (by the model of the executing roles)" if self.limit_by_model else ""))
        return "; ".join(parts) + limit


def _num(v: Any, default: float, lo: float, hi: float, where: str, whole: bool = False) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or (whole and int(v) != v):
        log.warning("%s=%r is not a %snumber — %s in use", where, v, "whole " if whole else "", default)
        return default
    if not lo <= v <= hi:
        log.warning("%s=%r is outside %s..%s — clamped", where, v, lo, hi)
    return max(lo, min(hi, float(v)))


def _bool(v: Any, default: bool, where: str) -> bool:
    if not isinstance(v, bool):
        log.warning("%s=%r is not true/false — %s in use", where, v, default)
        return default
    return v


def settings(team_cycle: dict[str, Any] | None, product_raw: dict[str, Any] | None = None, slug: str = "-") -> Config:
    """`cycle.flow` of team.yaml with the product's own `cycle.flow` on top, validated like `cycle.parallel`: a wrong
    value is logged and replaced by the default, never an exception — a typo must not stop the product's cycle."""
    raw = dict(DEFAULTS)
    pcycle = (product_raw or {}).get("cycle")
    for where, block in (("team.yaml", (team_cycle or {}).get("flow")), ("product.yaml", pcycle.get("flow") if isinstance(pcycle, dict) else None)):
        if block is None:
            continue
        if isinstance(block, bool):                      # `flow: true` is the short form of `flow: {refill: true, chain: true}`
            block = {"refill": block, "chain": block}
        if not isinstance(block, dict):
            log.warning("%s: %s cycle.flow must be a mapping like {refill: true, chain: true}, got %r — ignored", slug, where, block)
            continue
        unknown = sorted(set(block) - set(DEFAULTS))
        if unknown:
            log.warning("%s: %s cycle.flow has unknown key(s) %s — ignored", slug, where, ", ".join(unknown))
        raw.update({k: v for k, v in block.items() if k in DEFAULTS})
    pre = f"{slug}: cycle.flow."
    refill_min = _num(raw["refill_min"], float(DEFAULTS["refill_min"]), 1, 180, pre + "refill_min")
    cfg = Config(refill=_bool(raw["refill"], bool(DEFAULTS["refill"]), pre + "refill"),
                 refill_min=refill_min,
                 refill_max_min=max(refill_min, _num(raw["refill_max_min"], float(DEFAULTS["refill_max_min"]), 1, 360, pre + "refill_max_min")),
                 refill_until_idle=_bool(raw["refill_until_idle"], False, pre + "refill_until_idle"),
                 refill_idle_max_min=max(refill_min, _num(raw["refill_idle_max_min"], float(DEFAULTS["refill_idle_max_min"]), 1, 1440, pre + "refill_idle_max_min")),
                 refill_keep_on_failure=_bool(raw["refill_keep_on_failure"], False, pre + "refill_keep_on_failure"),
                 refill_while_running=_bool(raw["refill_while_running"], False, pre + "refill_while_running"),
                 early_execute=_bool(raw["early_execute"], False, pre + "early_execute"),
                 retake=_bool(raw["retake"], False, pre + "retake"),
                 retake_max=int(_num(raw["retake_max"], 1, 0, 3, pre + "retake_max", whole=True)),
                 fair_seats=_bool(raw["fair_seats"], False, pre + "fair_seats"),
                 review_in_cycle=_bool(raw["review_in_cycle"], False, pre + "review_in_cycle"),
                 fast_store=_bool(raw["fast_store"], False, pre + "fast_store"),
                 skip_waiting=_bool(raw["skip_waiting"], False, pre + "skip_waiting"),
                 no_late_pass=_bool(raw["no_late_pass"], False, pre + "no_late_pass"),
                 chain=_bool(raw["chain"], bool(DEFAULTS["chain"]), pre + "chain"),
                 chain_max=int(_num(raw["chain_max"], int(DEFAULTS["chain_max"]), 1, 50, pre + "chain_max", whole=True)),
                 chain_pause_s=_num(raw["chain_pause_s"], float(DEFAULTS["chain_pause_s"]), 0, 600, pre + "chain_pause_s"),
                 chain_lock_wait_s=_num(raw["chain_lock_wait_s"], float(DEFAULTS["chain_lock_wait_s"]), 0, 3600, pre + "chain_lock_wait_s"),
                 max_utilization=_num(raw["max_utilization"], float(DEFAULTS["max_utilization"]), 0.05, 1.0, pre + "max_utilization"),
                 on_credits=_bool(raw["on_credits"], bool(DEFAULTS["on_credits"]), pre + "on_credits"),
                 limit_by_model=_bool(raw["limit_by_model"], False, pre + "limit_by_model"))
    log.debug("%s: flow: %s", slug, cfg.describe())
    return cfg


def role_models(st: Any, raw: dict[str, Any] | None, roles: Iterable[str]) -> list[str]:
    """The models `roles` run on in this product, in the order of `roles`, each once: product.yaml `models`, else the
    dispatcher's `claude.models`, else the runner's default — the same order the run itself resolves it in."""
    own = (raw or {}).get("models") or {}
    shared = (getattr(st, "claude", None) or {}).get("models") or {}
    out: list[str] = []
    for role in roles:
        m = str(own.get(role) or shared.get(role) or DEFAULT_MODEL)
        if m not in out:
            out.append(m)
    return out


def _over(s: dict[str, Any], cfg: Config, who: str = "", data_dir: Any = None) -> str | None:
    from . import tokens
    if data_dir is not None and tokens.other_up(data_dir, s.get("token_slot")):
        return None                                   # that token is down and a spare is up: its limit is not the team's now
    if s.get("using_credits") and not cfg.on_credits:
        return f"the team runs on bought credits{who} (cycle.flow.on_credits is false)"
    util = s.get("utilization")
    # at 100 % the CLI switches to credits by itself, so a ceiling of 1.0 means «no ceiling»: `using_credits` is the stop there
    if cfg.max_utilization < 1.0 and isinstance(util, (int, float)) and not isinstance(util, bool) and util >= cfg.max_utilization:
        return f"the weekly limit of the subscription is at {util:.0%}{who}, cycle.flow.max_utilization is {cfg.max_utilization:.0%}"
    return None


def allowed(st: Any, cfg: Config, models: Iterable[str] | None = None) -> str | None:
    """None while extra work (refill, chain) may start; else the reason it may not. Reads data/billing.json — the state
    the last finished run of any product left there (team/billing.py); no state yet = nothing is known against it.

    With `limit_by_model` and the models of the roles that would do the extra work, each of those models is judged by
    what ITS last run learned; a model with no run in the current window has nothing against it. The limit of a model
    none of them runs on does not count."""
    from . import billing
    if cfg.limit_by_model and models:
        for m in models:
            rec = billing.model_limits(st, m)
            why = _over(rec, cfg, f" on the model {m}", getattr(st, "data_dir", None)) if rec else None
            if why:
                return why
        return None
    return _over(billing.load(st), cfg, data_dir=getattr(st, "data_dir", None))


def code_version(root: Path) -> str:
    """HEAD of the dispatcher checkout, "" when it cannot be read. A chain ends when it changes: the process holds the
    code of the commit it started on, and the role cards and prompts on disk are then of another one."""
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(root), capture_output=True, text=True, timeout=GIT_TIMEOUT_S)
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("code version of %s not read: %s", root, exc)
        return ""
