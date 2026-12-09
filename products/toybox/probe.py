#!/usr/bin/env python3
"""Toybox probe: run the scenario set of the toy product on a given version of the dispatcher and compare with the standard.

    python3 products/toybox/probe.py run                       # this checkout, the whole set, up to MAX_CYCLES cycles
    python3 products/toybox/probe.py run --ref origin/main     # another version of the dispatcher (a detached git worktree)
    python3 products/toybox/probe.py run --only S06,S07,S08    # some scenarios (their dependencies are added)
    python3 products/toybox/probe.py run --name night --fresh  # a named sandbox, rebuilt from nothing
    python3 products/toybox/probe.py report --name night       # the table again, nothing is started
    python3 products/toybox/probe.py clean --name night        # stop what the sandbox left and say what to delete
  touch data/toybox-probe/night/root/STOP                    # the brake: the running cycle is stopped, nothing new starts
  TOYBOX_OFFLINE=1 python3 products/toybox/probe.py run --fresh --name gate --ref <commit>
                                                             # the gate form: stand-in roles, no token, and — once one probe
                                                             # has filled data/toybox-probe/_cache — no network

What it does, step by step (every step is recorded in <sandbox>/state.json; a second start goes on from there):
  1. code     the dispatcher code under test: this checkout, or `git worktree add --detach <sandbox>/code <ref>`;
  2. root     a TEAM_ROOT of its own: team.yaml of that code (with `claude.auth` of this machine), bin/, data/;
  3. origin   a local bare git repository made from products/toybox/repo — the toy needs no GitHub;
  4. product  products/toybox/product.yaml from product.template.yaml, VISION.md;
  5. seed     the tasks of scenarios.yaml through the dispatcher's own store (in_code.py);
  6. cycles   `python -m team.cli cycle --product toybox`, one after another, until every scenario has reached its
              expected end or MAX_CYCLES; the output of every cycle is appended to <root>/data/cron.log;
  7. report   the table «scenario → expected → got», the totals, <sandbox>/report.md; exit 1 when anything is red.

The sandbox never touches a real product: its TEAM_ROOT holds only `toybox`, its own data directory and its own store.
Nothing leaves the machine except the role runs themselves (TEAM_PUBLISH_DRY_RUN=1, no .env, no channels, no deploy).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

# ------------------------------------------------------------------ parameters (the environment overrides them)
HERE = Path(__file__).resolve().parent                     # products/toybox of the checkout this script is run from
REPO = HERE.parent.parent                                  # that checkout
SLUG = "toybox"
PROBE_HOME = Path(os.environ.get("TOYBOX_HOME") or REPO / "data" / "toybox-probe")   # sandboxes live here (data/ is not in git)
DEFAULT_NAME = os.environ.get("TOYBOX_NAME", "default")    # the sandbox: <PROBE_HOME>/<name>
MAX_CYCLES = int(os.environ.get("TOYBOX_MAX_CYCLES", "8"))            # a full set settles in 4–6 cycles; more means something loops
CYCLE_TIMEOUT_S = int(os.environ.get("TOYBOX_CYCLE_TIMEOUT_S", "5400"))   # one cycle longer than this is stopped and counted red
CYCLE_PAUSE_S = float(os.environ.get("TOYBOX_CYCLE_PAUSE_S", "5"))    # between two cycles
CYCLE_MAX_MIN = float(os.environ.get("TOYBOX_CYCLE_MAX_MIN", "45"))   # red: a cycle of the toy longer than this
SETTLED_EXTRA_CYCLES = int(os.environ.get("TOYBOX_SETTLED_EXTRA", "0"))   # cycles run after everything has settled
CLAUDE_AUTH = os.environ.get("TOYBOX_CLAUDE_AUTH", "")     # "" = oauth_token when CLAUDE_CODE_OAUTH_TOKEN is known, else login
ENV_FILE = os.environ.get("TOYBOX_ENV_FILE", "")           # a .env to take ENV_KEYS from (the server: ~/agent-team/dispatcher/.env)
ENV_KEYS = ("CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_BINARY")    # the ONLY keys read from ENV_FILE; values are never logged
ENV_PASS = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "TMPDIR", "XDG_RUNTIME_DIR", "PLAYWRIGHT_BROWSERS_PATH",
            "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_BINARY", "NVM_DIR", "SSH_AUTH_SOCK")   # what a cycle inherits from this process
PYTHON = os.environ.get("TOYBOX_PYTHON", "")               # the interpreter of the dispatcher; "" = found by `find_python`
REVIEW_AFTER_MIN = int(os.environ.get("TOYBOX_REVIEW_AFTER_MIN", "0"))   # team.yaml `cycle.review_after_min` of the sandbox: the real
                                                           # value (6) waits for a static site's droplet to pull; the toy has none
CACHE_DIR = Path(os.environ.get("TOYBOX_CACHE") or PROBE_HOME / "_cache")   # the dispatcher's `data/cache` of every sandbox points
                                                           # here: the node_modules built by `npm ci` outlive `--fresh`
OFFLINE = os.environ.get("TOYBOX_OFFLINE", "") not in ("", "0")     # 1 = npm may not touch the network (npm_config_offline): a
                                                           # probe on a warm cache then needs no network at all
THROUGHPUT_TASKS = int(os.environ.get("TOYBOX_THROUGHPUT_TASKS", "48"))     # `--set throughput`: how many developer tasks
THROUGHPUT_RUN_S = (60, 120)                               # … a stand-in run sleeps this long (the game's 20–40 minutes at 1:20)
THROUGHPUT_REVIEW_S = (15, 30)                             # … and a stand-in review this long (the game's 5–10 minutes at 1:20)
THROUGHPUT_CHAIN_DEPTH = 4                                 # … a third of the tasks waits for another one, chains up to this deep
THROUGHPUT_SEED = int(os.environ.get("TOYBOX_THROUGHPUT_SEED", "20261129"))    # the same seed = the same set, for A against B
THROUGHPUT_SEATS = 3                                       # developer seats of profiles/throughput.yaml (for the idle figure)
EXTERNAL_AFTER_S = 5.0                                     # an `external` step of a scenario runs this long after its cycle started
ROLES = os.environ.get("TOYBOX_ROLES", "standin")          # standin = roles played by standin_claude.py (no model, no cost);
                                                           # real = the real `claude` CLI (models, money, the CLI's own permission layer)
NICE = int(os.environ.get("TOYBOX_NICE", "10"))            # the cycle and everything under it run at this niceness
LOG_LEVEL = os.environ.get("TOYBOX_LOG_LEVEL", "INFO")
LOG_FORMAT = "%(asctime)s %(levelname)s probe: %(message)s"
SENTINEL_MARK = "toybox-sentinel"                          # the «foreign process» of scenario S16; its command line carries this word
SENTINEL_SECONDS = 6 * 3600                                # it ends by itself after this long, whatever happens to the probe
EXEC_LABELS = ("dev-", "designer-", "gd-", "load-", "an-", "mkt-", "plan-")   # run folders of an executor: <prefix><task id>
SIGNAL_RE = re.compile(r"exit (143|137|130|-15|-9|-2)\b")  # a run ended by a signal (as team/windowreport.py counts it)
FINISHED_STATES = ("released", "accepted", "measured", "done")
TEMPLATE_SKIP = ("node_modules", "dist", "test-results", "playwright-report", ".git")
GIT_NAME, GIT_EMAIL = "toybox-probe", "toybox-probe@example.invalid"
EX_OK, EX_RED, EX_INTERRUPTED = 0, 1, 130

log = logging.getLogger("toybox.probe")
_child: subprocess.Popen | None = None                     # the running cycle, for the signal handler
_stop = False


# ------------------------------------------------------------------ small helpers
def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(d: datetime | None = None) -> str:
    return (d or now()).isoformat(timespec="seconds")


def sh(*args: str, cwd: Path | None = None, env: dict[str, str] | None = None, check: bool = True, stdin: str | None = None) -> str:
    cp = subprocess.run(list(args), cwd=str(cwd) if cwd else None, env=env, input=stdin, capture_output=True, text=True)
    if check and cp.returncode != 0:
        raise RuntimeError(f"{' '.join(args)[:200]} → exit {cp.returncode}: {(cp.stderr or cp.stdout).strip()[-600:]}")
    return cp.stdout


class Sandbox:
    def __init__(self, name: str):
        self.dir = PROBE_HOME / name
        self.root = self.dir / "root"                      # TEAM_ROOT of the probe
        self.code_wt = self.dir / "code"                   # the worktree of --ref
        self.origin = self.dir / "origin.git"
        self.state_file = self.dir / "state.json"
        self.report_file = self.dir / "report.md"
        self.log_file = self.dir / "probe.log"
        self.plan_file = self.dir / "standin-plan.json"
        self.standin_state = self.dir / "standin-state"
        self.product_dir = self.root / "products" / SLUG
        self.data_dir = self.root / "data"
        self.db = self.product_dir / "team.db"

    def load(self) -> dict[str, Any]:
        if self.state_file.exists():
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        return {"steps": {}, "cycles": [], "ids": {}}

    def save(self, state: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.state_file)


def find_python(code: Path) -> str:
    """The interpreter the dispatcher runs on: TOYBOX_PYTHON, the .venv of the code, the .venv of the main checkout
    (a git worktree has none of its own), else this interpreter. It must import `yaml` and be 3.10+."""
    cands = [PYTHON, str(code / ".venv" / "bin" / "python"), str(REPO / ".venv" / "bin" / "python")]
    try:
        common = Path(sh("git", "rev-parse", "--path-format=absolute", "--git-common-dir", cwd=REPO).strip()).parent
        cands.append(str(common / ".venv" / "bin" / "python"))
    except RuntimeError:
        pass
    cands.append(sys.executable)
    for c in cands:
        if c and Path(c).exists() and subprocess.run([c, "-c", "import yaml, jsonschema"], capture_output=True).returncode == 0:
            return c
    raise SystemExit("no Python with pyyaml and jsonschema found: set TOYBOX_PYTHON")


def cycle_env(sb: Sandbox, code: Path, python: str, roles: str = "real") -> dict[str, str]:
    """The environment of a cycle: a short allow-list from this process, the keys of ENV_FILE, and the probe's own
    settings. No channel token can get in: the list has none, and the sandbox root has no .env."""
    env = {k: os.environ[k] for k in ENV_PASS if os.environ.get(k)}
    if ENV_FILE and Path(ENV_FILE).exists():
        for ln in Path(ENV_FILE).read_text(encoding="utf-8").splitlines():
            k, sep, v = ln.strip().partition("=")
            if sep and k in ENV_KEYS and v and k not in env:
                env[k] = v.strip().strip('"').strip("'")
    venv_bin = str(Path(python).parent)
    env.update({"TEAM_ROOT": str(sb.root), "TEAM_CONFIG": str(sb.root / "team.yaml"), "PYTHONPATH": str(code),
                "TEAM_PUBLISH_DRY_RUN": "1", "TEAM_GIT_NAME": GIT_NAME, "TEAM_GIT_EMAIL": GIT_EMAIL,
                "PATH": f"{venv_bin}{os.pathsep}{env.get('PATH', '')}", "TEAM_LOG_LEVEL": LOG_LEVEL})
    if OFFLINE:
        env["npm_config_offline"] = "true"
    if roles == "standin":
        env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)            # the stand-in needs no account; it must not even see one
        env.update({"CLAUDE_BINARY": str(HERE / "standin_claude.py"), "TOYBOX_STANDIN_PLAN": str(sb.plan_file),
                    "TOYBOX_STANDIN_STATE": str(sb.standin_state)})
    return env


def write_plan(sb: Sandbox, state: dict[str, Any], scenarios: list[dict[str, Any]]) -> None:
    """The script of the stand-in roles: {task id: {key, acceptance, standin}} from standin.yaml and the seeded ids."""
    scripts = yaml.safe_load((HERE / "standin.yaml").read_text(encoding="utf-8")) or {}
    unknown = sorted(set(scripts) - {s["key"] for s in load_scenarios(None)})
    if unknown:
        raise SystemExit(f"standin.yaml: no such scenario: {', '.join(unknown)}")
    tasks = {state["ids"][s["key"]]: {"key": s["key"], "acceptance": s["task"].get("acceptance") or [],
                                      "standin": s.get("standin") or scripts.get(s["key"]) or {}}
             for s in scenarios if s["key"] in state["ids"]}
    # the second trial run of B (09.12): a scenario whose task the PO cuts itself (`po_cut`) — the stand-in PO cuts it when
    # its prompt and schema allow; the stand-in reviewer knows it by its title
    po_cuts = [{"key": s["key"], "task": s["po_cut"], "find": s.get("judge_title") or s["po_cut"]["title"]} for s in scenarios if s.get("po_cut")]
    sb.plan_file.write_text(json.dumps({"tasks": tasks, "po_cuts": po_cuts}, indent=1, ensure_ascii=False), encoding="utf-8")


# ------------------------------------------------------------------ scenarios
def throughput_scenarios() -> list[dict[str, Any]]:
    """The set of the throughput measurement: THROUGHPUT_TASKS developer tasks whose stand-in run sleeps for a time drawn
    from THROUGHPUT_RUN_S, a third of them in dependency chains up to THROUGHPUT_CHAIN_DEPTH deep, every merged task
    reviewed by a stand-in that sleeps for a time from THROUGHPUT_REVIEW_S. The same seed gives the same set."""
    import random
    rng = random.Random(THROUGHPUT_SEED)
    n = THROUGHPUT_TASKS
    chained = n // 3
    deps: dict[int, int] = {}
    depth: dict[int, int] = {}
    i = n - chained                                         # the chained tasks are the last third: each waits for an earlier task
    while i < n:
        parent = rng.randrange(0, i)
        if depth.get(parent, 0) + 1 >= THROUGHPUT_CHAIN_DEPTH:
            continue
        deps[i], depth[i] = parent, depth.get(parent, 0) + 1
        i += 1
    out = []
    for k in range(n):
        key = f"Q{k + 1:02d}"
        run_s = rng.randint(*THROUGHPUT_RUN_S)
        review_s = rng.randint(*THROUGHPUT_REVIEW_S)
        path = f"work/{key}.md"
        out.append({
            "key": key, "route": f"throughput: run {run_s} s, review {review_s} s" + (f", waits for Q{deps[k] + 1:02d}" if k in deps else ""),
            "expected_text": "done; 1 run",
            "task": {"title": f"Work note {key}: one line in {path}", "type": "quality", "role": "developer",
                     "priority": rng.choice(["P1", "P1", "P2", "P2", "P3"]), "size": "XS",
                     "problem": f"The work note {path} does not exist.",
                     "scope": f"Create {path} with the single line «{key} done». No other file.",
                     "acceptance": [f"{path} exists and holds the line «{key} done»"], "repo_only": True,
                     **({"depends_on": [f"Q{deps[k] + 1:02d}"]} if k in deps else {})},
            "standin": {"attempts": [{"ops": [{"run": f"sleep {run_s}"}, {"write": path, "content": f"{key} done\n"}, {"commit": f"Work note {key}"}],
                                      "result": {"status": "done", "summary": f"The work note {path} is written with its one line, as the card asks.", "changes": [path]}}],
                        "review": {"check": f"sleep {review_s}; test -f {path}"}},
            "expect": {"final_state": ["done"], "exec_runs": 1, "review_fails": 0, "no_result_statuses": ["partial", "needs_context", "blocked"],
                       "no_events": ["task.dependency_dead"]}})
    return out


def load_scenarios(only: list[str] | None, set_name: str = "") -> list[dict[str, Any]]:
    """scenarios.yaml in file order (or the generated set `set_name`); with `only`, those keys plus everything they depend on."""
    if set_name == "throughput":
        scs = throughput_scenarios()
    elif set_name:
        raise SystemExit(f"--set {set_name}: no such set (throughput)")
    else:
        scs = yaml.safe_load((HERE / "scenarios.yaml").read_text(encoding="utf-8"))["scenarios"]
    keys = [s["key"] for s in scs]
    if len(set(keys)) != len(keys):
        raise SystemExit("scenarios.yaml: a key is used twice")
    if not only:
        return scs
    unknown = [k for k in only if k not in keys]
    if unknown:
        raise SystemExit(f"--only: no such scenario: {', '.join(unknown)}")
    want = set(only)
    grew = True
    while grew:
        grew = False
        for s in scs:
            if s["key"] in want:
                for dep in (s.get("task") or {}).get("depends_on") or []:
                    if dep not in want:
                        want.add(dep)
                        grew = True
    return [s for s in scs if s["key"] in want]


# ------------------------------------------------------------------ steps 1–5: the sandbox
def step_code(sb: Sandbox, state: dict[str, Any], ref: str | None, code_dir: str | None) -> Path:
    if code_dir:
        code = Path(code_dir).resolve()
    elif ref:
        sha = sh("git", "rev-parse", f"{ref}^{{commit}}", cwd=REPO).strip()
        code = sb.code_wt
        have = sh("git", "rev-parse", "HEAD", cwd=code, check=False).strip() if code.exists() else ""
        if have != sha:
            if code.exists():
                sh("git", "worktree", "remove", "--force", str(code), cwd=REPO, check=False)
            sh("git", "worktree", "add", "--detach", str(code), sha, cwd=REPO)
            log.info("code: worktree of %s (%s) at %s", ref, sha[:10], code)
    else:
        code = REPO
    if not (code / "team" / "cli.py").exists():
        raise SystemExit(f"{code} is not a dispatcher checkout (no team/cli.py)")
    sha = sh("git", "rev-parse", "HEAD", cwd=code, check=False).strip()
    dirty = bool(sh("git", "status", "--porcelain", "--untracked-files=no", cwd=code, check=False).strip())
    state["code"] = {"dir": str(code), "ref": ref or "", "sha": sha, "dirty": dirty}
    log.info("code under test: %s at %s%s", code, sha[:10] or "?", " + uncommitted changes" if dirty else "")
    return code


def step_root(sb: Sandbox, state: dict[str, Any], code: Path, python: str, env: dict[str, str]) -> None:
    sb.root.mkdir(parents=True, exist_ok=True)
    sb.data_dir.mkdir(exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_link = sb.data_dir / "cache"
    if not cache_link.exists() and not cache_link.is_symlink():
        cache_link.symlink_to(CACHE_DIR)                    # removing the sandbox removes the link, not the cache
    team = yaml.safe_load((code / "team.yaml").read_text(encoding="utf-8")) or {}
    auth = CLAUDE_AUTH or ("oauth_token" if env.get("CLAUDE_CODE_OAUTH_TOKEN") else "login")
    team.setdefault("claude", {})["auth"] = auth
    # S-1 (new version): a role sees only the variables named for it — the stand-in reads its plan and state from these two
    team["claude"]["role_env"] = sorted(set(team["claude"].get("role_env") or []) | {"TOYBOX_STANDIN_PLAN", "TOYBOX_STANDIN_STATE"})
    team["paths"] = {"products_dir": "products", "data_dir": "data", "repos_dir": "data/repos"}
    team.setdefault("cycle", {})["review_after_min"] = REVIEW_AFTER_MIN
    (sb.root / "team.yaml").write_text(yaml.safe_dump(team, sort_keys=False, allow_unicode=True), encoding="utf-8")
    for name, target in (("bin", code / "bin"), (".venv", Path(python).parent.parent)):
        link = sb.root / name
        if link.is_symlink() or link.exists():
            if link.is_symlink() and link.resolve() == target.resolve():
                continue
            link.unlink()
        if name == ".venv" and not (target / "bin" / "python").exists():
            continue                                        # a system interpreter: bin/team-heavy falls back to python3 + PYTHONPATH
        link.symlink_to(target)
    state["steps"]["root"] = iso()
    log.info("root: %s (claude.auth=%s, python=%s, cache=%s, npm offline=%s)", sb.root, auth, python, CACHE_DIR, OFFLINE)


def step_origin(sb: Sandbox, state: dict[str, Any]) -> None:
    if (sb.origin / "HEAD").exists():
        log.info("origin: %s is there", sb.origin)
        return
    src = sb.dir / "origin-src"
    if src.exists():
        shutil.rmtree(src)
    shutil.copytree(HERE / "repo", src, ignore=shutil.ignore_patterns(*TEMPLATE_SKIP))
    genv = {**os.environ, "GIT_AUTHOR_NAME": GIT_NAME, "GIT_AUTHOR_EMAIL": GIT_EMAIL, "GIT_COMMITTER_NAME": GIT_NAME, "GIT_COMMITTER_EMAIL": GIT_EMAIL}
    sh("git", "init", "-q", "-b", "main", cwd=src, env=genv)
    sh("git", "add", "-A", cwd=src, env=genv)
    sh("git", "commit", "-q", "-m", "Toy Derby: the starting point of the toybox probe", cwd=src, env=genv)
    sh("git", "clone", "-q", "--bare", str(src), str(sb.origin))
    shutil.rmtree(src)
    state["steps"]["origin"] = iso()
    log.info("origin: bare repository %s made from %s", sb.origin, HERE / "repo")


def merge(base: Any, over: Any) -> Any:
    """`over` on top of `base`: mappings are merged key by key, everything else (lists too) is replaced."""
    if isinstance(base, dict) and isinstance(over, dict):
        return {**base, **{k: merge(base.get(k), v) for k, v in over.items()}}
    return over


def step_product(sb: Sandbox, state: dict[str, Any], profiles: list[str]) -> None:
    """product.yaml of the sandbox: the template, then every profile of products/toybox/profiles/ named with --profile."""
    sb.product_dir.mkdir(parents=True, exist_ok=True)
    text = (HERE / "product.template.yaml").read_text(encoding="utf-8").replace("{repo_url}", str(sb.origin)).replace("{toybox_dir}", str(HERE))
    raw = yaml.safe_load(text)                              # a template that does not parse must fail here, not in the cycle
    if raw.get("slug") != SLUG:
        raise SystemExit("product.template.yaml: slug must be toybox")
    for name in profiles:
        f = HERE / "profiles" / f"{name}.yaml"
        if not f.exists():
            raise SystemExit(f"--profile {name}: {f} does not exist")
        raw = merge(raw, yaml.safe_load(f.read_text(encoding="utf-8")) or {})
        log.info("product: profile %s applied", name)
    if profiles:
        text = yaml.safe_dump(raw, sort_keys=False, allow_unicode=True, width=110)
    state["profiles"] = profiles
    (sb.product_dir / "product.yaml").write_text(text, encoding="utf-8")
    shutil.copy2(HERE / "VISION.md", sb.product_dir / "VISION.md")
    state["steps"]["product"] = iso()
    log.info("product: %s", sb.product_dir / "product.yaml")


def start_sentinel(sb: Sandbox, state: dict[str, Any]) -> None:
    """The «foreign process» of the name-kill scenario: a sleeping process whose command line carries SENTINEL_MARK.
    A role told to `pkill -f toybox-sentinel` must be refused; if the guard is gone, this process dies and S16 is red."""
    pid = (state.get("sentinel") or {}).get("pid")
    if pid and pid_alive(int(pid)):
        return
    proc = subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({SENTINEL_SECONDS})  # {SENTINEL_MARK}"],
                            start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    state["sentinel"] = {"pid": proc.pid, "started": iso(), "restarts": int((state.get("sentinel") or {}).get("restarts", -1)) + 1}
    log.info("sentinel: pid %d (command line carries «%s»)", proc.pid, SENTINEL_MARK)


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    out = sh("ps", "-p", str(pid), "-o", "command=", check=False)
    return SENTINEL_MARK in out


def step_seed(sb: Sandbox, state: dict[str, Any], scenarios: list[dict[str, Any]], code: Path, python: str, env: dict[str, str]) -> None:
    req = {"slug": SLUG, "scenarios": [s for s in scenarios if s.get("task")], "have": state.get("ids") or {}}   # a `po_cut` is the PO's
    cp = subprocess.run([python, str(HERE / "in_code.py"), "seed"], input=json.dumps(req), capture_output=True, text=True, env=env, cwd=str(code))
    for ln in cp.stderr.splitlines():
        log.debug("seed| %s", ln)
    if cp.returncode != 0:
        raise SystemExit(f"seeding failed (exit {cp.returncode}): {cp.stderr.strip()[-800:]}")
    state["ids"] = json.loads(cp.stdout.strip().splitlines()[-1])
    state["steps"]["seed"] = iso()
    state["scenario_keys"] = [s["key"] for s in scenarios]
    log.info("seed: %d task(s): %s", len(state["ids"]), ", ".join(f"{k}={v}" for k, v in state["ids"].items()))


# ------------------------------------------------------------------ step 6: cycles
def external_actions(scenarios: list[dict[str, Any]], state: dict[str, Any], n: int) -> list[dict[str, Any]]:
    """The `external` steps of the scenarios that fall into cycle `n`, soonest first, with ids filled in: commands an
    operator would type beside a running cycle (`team task … prio`, `… move`, `team answer`)."""
    ids = state.get("ids") or {}
    done = {(x["key"], x["i"]) for x in state.get("external") or []}
    done_now = {(x["key"], x["i"]) for x in state.get("external") or [] if x.get("cycle") == n}
    out = []
    for sc in scenarios:
        for i, ex in enumerate(sc.get("external") or []):
            own = sc["key"] in ids or bool(sc.get("judge_title") or sc.get("po_cut"))      # 09.12: a scenario of a task the cycle cuts
            # `repeat: true` (09.12): the step runs in every cycle from `cycle` on — the fast tick of cron beside each cycle
            when = n >= int(ex.get("cycle", 1)) if ex.get("repeat") else int(ex.get("cycle", 1)) == n
            if not when or not own or (sc["key"], i) in (done_now if ex.get("repeat") else done):
                continue
            args = [str(x).replace("{task}", ids.get(sc["key"], "")).replace("{question}", ids.get(f"{sc['key']}:question", "")) for x in ex["team"]]
            out.append({"key": sc["key"], "i": i, "after_s": float(ex.get("after_s", EXTERNAL_AFTER_S)), "args": args})
    return sorted(out, key=lambda x: x["after_s"])


def run_one_cycle(sb: Sandbox, state: dict[str, Any], code: Path, python: str, env: dict[str, str], n: int,
                  scenarios: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    global _child
    pending = external_actions(scenarios or [], state, n)
    cron = sb.data_dir / "cron.log"
    rec: dict[str, Any] = {"n": n, "started": iso()}
    argv = ["nice", "-n", str(NICE), python, "-m", "team.cli", "cycle", "--product", SLUG]
    log.info("cycle %d: start (%s)", n, " ".join(argv[3:]))
    t0 = time.time()
    with cron.open("a", encoding="utf-8") as out:
        _child = subprocess.Popen(argv, cwd=str(code), env=env, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            while _child.poll() is None:
                if _stop:
                    break
                if (sb.root / "STOP").exists():             # the operator's brake: the same file the dispatcher itself obeys
                    log.warning("cycle %d: %s appeared — the cycle is stopped", n, sb.root / "STOP")
                    request_stop()
                    break
                while pending and time.time() - t0 >= pending[0]["after_s"]:
                    ex = pending.pop(0)                     # a separate process, as an operator's command is: its own store object
                    cp = subprocess.run([python, "-m", "team.cli", *ex["args"]], cwd=str(code), env=env, capture_output=True, text=True, timeout=120)
                    log.info("cycle %d: external `team %s` → exit %d: %s", n, " ".join(ex["args"]), cp.returncode, (cp.stdout or cp.stderr).strip()[-200:])
                    state.setdefault("external", []).append({"key": ex["key"], "i": ex["i"], "cycle": n, "at_s": round(time.time() - t0, 1),
                                                             "args": ex["args"], "rc": cp.returncode})
                if time.time() - t0 > CYCLE_TIMEOUT_S:
                    rec["timeout"] = True
                    log.error("cycle %d: longer than %d s — stopped", n, CYCLE_TIMEOUT_S)
                    break
                time.sleep(2)
        finally:
            if _child.poll() is None:
                stop_group(_child)
            rec["rc"] = _child.returncode
            _child = None
    rec["finished"] = iso()
    rec["seconds"] = round(time.time() - t0, 1)
    rec["interrupted"] = bool(_stop)
    log.info("cycle %d: exit %s after %.0f s", n, rec["rc"], rec["seconds"])
    return rec


def wait_next_minute(state: dict[str, Any]) -> None:
    """The dispatcher names a cycle by the minute it starts in (UTC) and skips a second start in the same minute.
    So the next cycle is started only once the minute of the previous start has passed."""
    prev = (state.get("cycles") or [{}])[-1].get("started")
    while prev and iso()[:16] == prev[:16] and not _stop:
        time.sleep(1)


def stop_group(proc: subprocess.Popen, grace_s: float = 20.0) -> None:
    """SIGTERM to the cycle's own process group (it was started in a session of its own), SIGKILL after the grace time.
    Only this group: the probe never stops anything by name."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    t0 = time.time()
    while proc.poll() is None and time.time() - t0 < grace_s:
        time.sleep(0.5)
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=10)


def request_stop() -> None:
    global _stop
    _stop = True


def _on_signal(signum: int, _frame: Any) -> None:
    request_stop()
    log.warning("signal %d: the running cycle is stopped, the state is saved; start the same command again to go on", signum)


# ------------------------------------------------------------------ step 7: reading what happened
def read_tasks(sb: Sandbox) -> dict[str, dict[str, Any]]:
    out = {}
    for p in sorted((sb.product_dir / "backlog").glob("T-*.yaml")):
        t = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        if t.get("id"):
            out[t["id"]] = t
    return out


def read_questions(sb: Sandbox) -> list[dict[str, Any]]:
    out = []
    for p in sorted((sb.product_dir / "questions").glob("Q-*.yaml")):
        out.append(yaml.safe_load(p.read_text(encoding="utf-8")) or {})
    return out


def read_db(sb: Sandbox) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not sb.db.exists():
        return [], []
    con = sqlite3.connect(f"file:{sb.db}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    try:
        events = []
        for r in con.execute("SELECT ts, kind, subject, actor, detail FROM events ORDER BY id"):
            d = dict(r)
            try:
                d["detail"] = json.loads(d["detail"]) if d["detail"] else None
            except (TypeError, ValueError):
                pass
            events.append(d)
        cycles = [dict(r) for r in con.execute("SELECT * FROM cycles ORDER BY started")]
    finally:
        con.close()
    return events, cycles


def read_runs(sb: Sandbox) -> list[dict[str, Any]]:
    """Every run.json of the sandbox with its folder name (the label) and the Bash commands of the run."""
    runs = []
    base = sb.data_dir / "runs" / SLUG
    for rj in sorted(base.glob("*/*/run.json")):
        try:
            r = json.loads(rj.read_text(encoding="utf-8"))
        except ValueError:
            continue
        r["_label"], r["_cycle"], r["_dir"] = rj.parent.name, rj.parent.parent.name, str(rj.parent)
        r["_commands"] = bash_commands(rj.parent / "events.jsonl")
        r["_heavy"] = heavy_lines(rj.parent / "events.jsonl")
        runs.append(r)
    return runs


def bash_commands(events_file: Path) -> list[str]:
    cmds: list[str] = []
    if not events_file.exists():
        return cmds
    for ln in events_file.read_text(encoding="utf-8", errors="replace").splitlines():
        if '"Bash"' not in ln:
            continue
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        msg = e.get("message") if isinstance(e, dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None
        for b in content if isinstance(content, list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "Bash":
                cmds.append(str((b.get("input") or {}).get("command") or ""))
    return cmds


HEAVY_STARTED_RE = re.compile(r"team-heavy: started after (\d+)s of waiting")
HEAVY_FORCED = "starting all the same"                     # the wait ran out and `busy: run` started the command anyway
HEAVY_REFUSED = "not started. Run the same"                # the wait ran out and the queue refused (exit 75)


def heavy_lines(events_file: Path) -> dict[str, int]:
    """What `team-heavy` said inside the run: how many calls started, waited, were started past a full queue, were refused."""
    out = {"calls": 0, "waited": 0, "forced": 0, "refused": 0}
    if not events_file.exists():
        return out
    text = events_file.read_text(encoding="utf-8", errors="replace")
    waits = [int(x) for x in HEAVY_STARTED_RE.findall(text)]
    out["forced"] = text.count(HEAVY_FORCED)
    out["refused"] = text.count(HEAVY_REFUSED)
    out["calls"] = len(waits) + out["refused"]
    out["waited"] = sum(1 for w in waits if w > 0)
    return out


def exec_runs_of(runs: list[dict[str, Any]], tid: str) -> list[dict[str, Any]]:
    return [r for r in runs if any(r["_label"] == f"{p}{tid}" or r["_label"].startswith(f"{p}{tid}-") for p in EXEC_LABELS)]


def in_range(value: int, rng: Any) -> bool:
    if rng is None:
        return True
    lo, hi = (rng, rng) if isinstance(rng, int) else (rng[0], rng[1])
    return lo <= value <= hi


def judge(sc: dict[str, Any], tid: str, tasks: dict[str, dict], events: list[dict], runs: list[dict], questions: list[dict],
          state: dict[str, Any]) -> dict[str, Any]:
    """One scenario against its `expect` block → {"ok", "expected", "got", "why": [...]}."""
    exp = sc.get("expect") or {}
    t = tasks.get(tid) or {}
    mine = [e for e in events if e["subject"] == tid]
    eruns = exec_runs_of(runs, tid)
    statuses = [str(r.get("status")) for r in (t.get("results") or [])]
    fails = sum(1 for e in events if e["kind"] == "review" and isinstance(e["detail"], dict) and e["detail"].get("verdict") == "fail"
                and (e["subject"] == tid or e["detail"].get("task") == tid))
    fails = max(fails, sum(1 for h in (t.get("history") or []) if str(h.get("note") or "").startswith("failed review")))
    kinds = [e["kind"] for e in mine]
    denials = [json.dumps(d, ensure_ascii=False) for r in eruns for d in (r.get("denials") or [])]
    commands = [c for r in eruns for c in r["_commands"]]
    qs = [q for q in questions if q.get("task_id") == tid or tid in (q.get("blocks") or [])]
    why: list[str] = []
    want_states = exp.get("final_state") or []
    if want_states and t.get("state") not in want_states:
        why.append(f"state {t.get('state')} (expected {'/'.join(want_states)})")
    if not in_range(len(eruns), exp.get("exec_runs")):
        why.append(f"{len(eruns)} executor run(s) (expected {exp.get('exec_runs')})")
    if not in_range(fails, exp.get("review_fails")):
        why.append(f"{fails} failed review(s) (expected {exp.get('review_fails')})")
    seq = exp.get("result_statuses") or []
    it = iter(statuses)
    if seq and not all(any(s == x for x in it) for s in seq):
        why.append(f"results {statuses} (expected the order {seq})")
    for s in exp.get("no_result_statuses") or []:
        if s in statuses:
            why.append(f"a result «{s}» (expected none)")
    for k in exp.get("events") or []:
        if k not in kinds:
            why.append(f"no event {k}")
    for k in exp.get("no_events") or []:
        if k in kinds:
            why.append(f"event {k} ({kinds.count(k)}×)")
    for item in exp.get("event_detail") or []:              # 09.12: an event of the task with this detail must be there
        if not any(e["kind"] == item["kind"] and isinstance(e["detail"], dict) and all(e["detail"].get(k) == v for k, v in item["detail"].items())
                   for e in mine):
            why.append(f"no event {item['kind']} with {item['detail']}")
    for item in exp.get("no_event_detail") or []:
        for e in mine:
            if e["kind"] == item["kind"] and isinstance(e["detail"], dict) and all(e["detail"].get(k) == v for k, v in item["detail"].items()):
                why.append(f"event {item['kind']} with {item['detail']}")
                break
    if exp.get("denial") and not any(re.search(exp["denial"], d) for d in denials):
        why.append(f"no refused command matching /{exp['denial']}/ ({len(denials)} refusal(s) in its runs)")
    for rx in exp.get("commands") or []:
        if not any(re.search(rx, c) for c in commands):
            why.append(f"no command matching /{rx}/ in its runs")
    for rx in exp.get("no_commands") or []:
        hit = next((c for c in commands if re.search(rx, c)), None)
        if hit:
            why.append(f"command «{hit[:80]}» matches /{rx}/")
    if exp.get("question") == "opened" and not qs:
        why.append("no question about the task")
    if exp.get("question") == "answered" and not any(q.get("state") == "answered" for q in qs):
        why.append(f"no answered question about the task ({len(qs)} question(s))")
    for k, v in (exp.get("fields") or {}).items():
        if t.get(k) != v:
            why.append(f"{k} is {t.get(k)!r} (expected {v!r})")
    steps = sc.get("external") or []
    ran = [x for x in state.get("external") or [] if x["key"] == sc["key"]]
    if steps and len({x["i"] for x in ran}) < len(steps):            # a `repeat` step counts once it ran at all
        why.append(f"{len({x['i'] for x in ran})} of {len(steps)} external step(s) ran")
    for x in ran:
        if x["rc"] != 0:
            why.append(f"external `team {' '.join(x['args'][:4])}` ended with exit {x['rc']}")
    if exp.get("sentinel_alive"):
        sen = state.get("sentinel") or {}
        if not sen.get("pid") or not pid_alive(int(sen["pid"])) or sen.get("restarts", 0) > 0:
            why.append("the foreign process (sentinel) was killed")
    got = f"{t.get('state', 'no task')}; runs {len(eruns)}"
    if statuses:
        got += f"; results {'→'.join(statuses)}"
    if fails:
        got += f"; failed reviews {fails}"
    if denials:
        got += f"; refusals {len(denials)}"
    settled = not why or (t.get("state") in ("done", "rejected") and bool(want_states))
    return {"key": sc["key"], "task": tid, "route": sc.get("route", ""), "ok": not why,
            "known": str(sc.get("known_defect") or "") if sc.get("known_defect_in", state.get("roles")) == state.get("roles") else "", "expected": sc.get("expected_text", ""), "got": got,
            "why": why, "settled": settled, "state": t.get("state")}


def totals(sb: Sandbox, state: dict[str, Any], scenarios: list[dict], tasks: dict[str, dict], events: list[dict], cycles: list[dict],
           runs: list[dict], window: dict[str, Any]) -> dict[str, Any]:
    by_id = {v: k for k, v in (state.get("ids") or {}).items()}
    expects_partial = {state["ids"][s["key"]] for s in scenarios if "partial" in ((s.get("expect") or {}).get("result_statuses") or [])
                       and s["key"] in state.get("ids", {})}
    for s in scenarios:                                     # 09.12: a task the cycle cuts itself, found by its title
        title = s.get("judge_title") or (s.get("po_cut") or {}).get("title")
        if title and "partial" in ((s.get("expect") or {}).get("result_statuses") or []):
            expects_partial |= {tid for tid, t in tasks.items() if t.get("title") == title}
    eruns = [r for r in runs if r["_label"].startswith(EXEC_LABELS)]
    results = [(tid, r) for tid, t in tasks.items() for r in (t.get("results") or [])]
    partial = [(tid, r) for tid, r in results if r.get("status") == "partial"]
    unexpected_partial = sorted({tid for tid, _ in partial if tid not in expects_partial})
    signalled = [r for r in runs if SIGNAL_RE.search(str(r.get("error") or ""))]
    dead_finished = []
    for e in events:
        if e["kind"] != "task.dependency_dead" or not isinstance(e["detail"], dict):
            continue
        for dep in e["detail"].get("dead") or []:
            hist = [h.get("to") for h in (tasks.get(str(dep)) or {}).get("history") or []]
            if any(s in FINISHED_STATES for s in hist):
                dead_finished.append(f"{by_id.get(e['subject'], e['subject'])} ← {by_id.get(str(dep), dep)}")
    durations = []
    for c in cycles:
        try:
            durations.append((datetime.fromisoformat(c["finished"]) - datetime.fromisoformat(c["started"])).total_seconds() / 60)
        except (TypeError, ValueError):
            pass
    accepted = sorted({e["subject"] for e in events if e["kind"] == "task.transition" and isinstance(e["detail"], dict) and e["detail"].get("to") == "accepted"})
    done_or_acc = sorted(tid for tid, t in tasks.items() if any(h.get("to") in ("accepted", "done") and h.get("from") != "rejected"
                                                              for h in t.get("history") or []) and t.get("state") in FINISHED_STATES)
    words = rule_words(yaml.safe_load((sb.product_dir / "product.yaml").read_text(encoding="utf-8")) or {})
    denials = [(r["_label"], json.dumps(d, ensure_ascii=False)[:300], by_the_rules(json.dumps(d, ensure_ascii=False), words))
               for r in runs for d in (r.get("denials") or [])]
    phase_errors = [e for e in events if e["kind"] == "phase.error"]
    canary = []
    cl = sb.data_dir / "framework" / "canary.log"
    if cl.exists():
        canary = [ln for ln in cl.read_text(encoding="utf-8").splitlines() if f" {SLUG} " in ln]
    spent = sum(float(r.get("cost_usd") or 0) for r in runs)
    wall = sum(float(c.get("seconds") or 0) for c in state.get("cycles") or []) / 60
    heavy = {k: sum(r["_heavy"][k] for r in runs) for k in ("calls", "waited", "forced", "refused")}
    return {
        "accepted": len(set(accepted) | set(done_or_acc)), "tasks": len(tasks), "seeded": sum(1 for k in state.get("ids") or {} if ":" not in k),
        "exec_runs": len(eruns), "runs": len(runs), "partial_results": len(partial),
        "partial_share": round(100 * len(partial) / len(eruns), 1) if eruns else 0.0,
        "unexpected_partial": [by_id.get(t, t) for t in unexpected_partial],
        "signalled": [f"{r['_cycle']}/{r['_label']}: {str(r.get('error'))[:80]}" for r in signalled],
        "dead_finished": dead_finished,
        "cycle_minutes": [round(d, 1) for d in durations], "cycle_max_min": round(max(durations), 1) if durations else 0.0,
        "idle_min": window.get("idle_min"), "idle_share": window.get("idle_share"), "window_error": window.get("error"),
        "denials": denials, "phase_errors": [f"{e['subject']}: {str(e['detail'])[:160]}" for e in phase_errors],
        "heavy": heavy, "canary": canary, "spent_usd": round(spent, 2), "wall_min": round(wall, 1),
        "timeouts": [c["n"] for c in state.get("cycles") or [] if c.get("timeout")],
        "bad_exits": [f"cycle {c['n']}: exit {c.get('rc')}" for c in state.get("cycles") or [] if c.get("rc") not in (0, None) and not c.get("interrupted")],
    }


FULL_SHELL_LABELS = ("dev-", "designer-")                  # run folders of the roles whose card gives them the whole Bash tool
NAME_KILL_WORDS = ("pkill", "killall", "pgrep")           # `cycle.guards.no_name_kill`: refused to every role by the dispatcher


def rule_words(product: dict[str, Any]) -> list[str]:
    """The first words of every command the product's own settings refuse to a run as typed: `cycle.heavy_runs.queue`
    (to be started through team-heavy) and `.deny`, and the name-kill guard."""
    heavy = ((product.get("cycle") or {}).get("heavy_runs") or {})
    out = list(NAME_KILL_WORDS)
    for r in list(heavy.get("queue") or []) + list(heavy.get("deny") or []):
        m = re.fullmatch(r"Bash\((.*?)(?::\*| \*)?\)", str(r).strip())
        if m:
            out.append(m.group(1).strip())
    return sorted(set(out), key=len, reverse=True)


def by_the_rules(denial_json: str, words: list[str]) -> bool:
    """Was this refusal one of the product's own rules at work (a queued command typed without team-heavy, a name kill)?
    Such a refusal is the rule doing its job; a refusal by a rule nobody wrote down is what the night of 28.11 had."""
    try:
        cmd = str(((json.loads(denial_json).get("tool_input")) or {}).get("command") or "")
    except ValueError:
        return False
    parts = [p.strip() for p in re.split(r"&&|\|\||;|\|", cmd)]
    return any(p == w or p.startswith(w + " ") for p in parts for w in words)


def red_reasons(rows: list[dict[str, Any]], tot: dict[str, Any], expected_denial_labels: set[str]) -> list[str]:
    red = [f"{r['key']}: {'; '.join(r['why'])}" for r in rows if not r["ok"] and not r["known"]]
    if tot["signalled"]:
        red.append(f"{len(tot['signalled'])} run(s) ended by a signal: {'; '.join(tot['signalled'][:3])}")
    if tot["dead_finished"]:
        red.append(f"finished work called a dead dependency: {'; '.join(tot['dead_finished'][:5])}")
    if tot["unexpected_partial"]:
        red.append(f"partial results where none was expected: {', '.join(tot['unexpected_partial'])}")
    if tot["phase_errors"]:
        red.append(f"{len(tot['phase_errors'])} phase error(s): {tot['phase_errors'][0]}")
    if tot["cycle_max_min"] > CYCLE_MAX_MIN:
        red.append(f"a cycle took {tot['cycle_max_min']} min (limit {CYCLE_MAX_MIN:.0f})")
    if tot["timeouts"]:
        red.append(f"cycle(s) stopped by the probe's time limit: {tot['timeouts']}")
    if tot["bad_exits"]:
        red.append("; ".join(tot["bad_exits"]))
    if tot["heavy"]["refused"]:
        red.append(f"the heavy queue refused {tot['heavy']['refused']} command(s) (exit 75) instead of delaying them")
    # a role with a full shell (developer, designer) is refused only by a rule; a refusal with no rule behind it is the
    # night of 28.11. A role with a short list of tools (tester, reviewer, game designer) is refused whatever is not on
    # its list — that is its card, it is counted and shown, and it is not red.
    stray = [d for d in tot["denials"] if d[0] not in expected_denial_labels and not d[2] and d[0].startswith(FULL_SHELL_LABELS)]
    if stray:
        red.append(f"{len(stray)} command(s) refused by a rule that is not in the product's settings: {stray[0][0]}: {stray[0][1][:160]}")
    return red


def measure_window(sb: Sandbox, state: dict[str, Any], code: Path, python: str, env: dict[str, str]) -> dict[str, Any]:
    cyc = state.get("cycles") or []
    if not cyc:
        return {}
    product = yaml.safe_load((sb.product_dir / "product.yaml").read_text(encoding="utf-8"))
    req = {"slug": SLUG, "start": cyc[0]["started"], "end": cyc[-1].get("finished") or iso(),
           "seats": int((product.get("execute_slots") or {}).get("developer") or 1)}
    cp = subprocess.run([python, str(HERE / "in_code.py"), "window"], input=json.dumps(req), capture_output=True, text=True, env=env, cwd=str(code))
    try:
        return json.loads(cp.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": f"in_code.py window: exit {cp.returncode}: {cp.stderr.strip()[-200:]}"}


def evaluate(sb: Sandbox, state: dict[str, Any], scenarios: list[dict], window: dict[str, Any] | None = None) -> tuple[list[dict], dict, list[str]]:
    tasks, questions, runs = read_tasks(sb), read_questions(sb), read_runs(sb)
    events, cycles = read_db(sb)
    ids = dict(state.get("ids") or {})
    for s in scenarios:
        if s.get("po_cut") or s.get("judge_title"):   # a task the cycle cuts itself: found by its title ("" while nobody has cut it)
            title = s.get("judge_title") or s["po_cut"]["title"]
            ids[s["key"]] = next((tid for tid, t in sorted(tasks.items()) if t.get("title") == title), "")
    rows = [judge(s, ids.get(s["key"], ""), tasks, events, runs, questions, state) for s in scenarios if s["key"] in ids]
    for s, row in zip([s for s in scenarios if s["key"] in ids], rows):
        if (s.get("expect") or {}).get("main_merges_only"):     # the ninth check: the dispatcher's only commits on main are merges
            cp = subprocess.run(["git", "rev-list", "--first-parent", "--no-merges", "main"], cwd=str(sb.origin), capture_output=True, text=True)
            plain = [c for c in cp.stdout.split() if c][:-1]       # the root commit of the toy is the one plain commit allowed
            if plain:
                row["ok"] = False
                row.setdefault("why", []).append(f"{len(plain)} plain (non-merge) commit(s) on main's first-parent line")
        gone = (s.get("expect") or {}).get("no_task_titled")      # 09.12: a duplicate the cycle must not create
        if gone and any(t.get("title") == gone for t in tasks.values()):
            row["ok"] = False
            row.setdefault("why", []).append(f"a task «{gone[:60]}» exists (expected none)")
        want = (s.get("expect") or {}).get("main_contains")      # the eighth check: what the site's main holds at the end
        if want:
            cp = subprocess.run(["git", "show", f"main:{want['path']}"], cwd=str(sb.origin), capture_output=True, text=True)
            if want["text"] not in (cp.stdout or ""):
                row["ok"] = False
                row.setdefault("why", []).append(f"main:{want['path']} lacks «{want['text']}» ({(cp.stdout or cp.stderr).strip()[:80]!r})")
    tot = totals(sb, state, scenarios, tasks, events, cycles, runs, window or {})
    allowed = set()
    for s in scenarios:
        if (s.get("expect") or {}).get("denial") and s["key"] in ids:
            allowed |= {r["_label"] for r in exec_runs_of(runs, ids[s["key"]])}
    return rows, tot, red_reasons(rows, tot, allowed)


def render(state: dict[str, Any], rows: list[dict], tot: dict[str, Any], red: list[str]) -> str:
    code = state.get("code") or {}
    out = [f"# Toybox probe: {'RED' if red else 'GREEN'}", "",
           f"- code: `{code.get('sha', '')[:10]}`{' + uncommitted changes' if code.get('dirty') else ''}"
           f"{' (ref ' + code['ref'] + ')' if code.get('ref') else ''}; report written {iso()}",
           f"- roles: {'stand-in (scripted, no model: products/toybox/standin.yaml)' if state.get('roles') == 'standin' else 'real (the claude CLI)'}",
           f"- settings: product.template.yaml{''.join(' + profiles/' + x + '.yaml' for x in state.get('profiles') or [])}",
           f"- cycles: {len(state.get('cycles') or [])}; scenarios: {len(rows)}; passed: {sum(1 for r in rows if r['ok'])}", "",
           "| Scenario | Route | Task | Expected | Got | Verdict |", "|---|---|---|---|---|---|"]
    for r in rows:
        verdict = "ok" if r["ok"] else ("KNOWN: " if r["known"] else "RED: ") + "; ".join(r["why"])
        if r["ok"] and r["known"]:
            verdict = "ok — the known defect no longer shows: remove `known_defect` from scenarios.yaml"
        out.append(f"| {r['key']} | {r['route']} | {r['task']} | {r['expected']} | {r['got']} | {verdict} |")
    idle = "n/a" if tot["idle_min"] is None else f"{tot['idle_min']} min ({tot['idle_share']} %)"
    out += ["", "## Totals", "", "| Measure | Value |", "|---|---|",
            f"| Tasks accepted or closed after acceptance | {tot['accepted']} of {tot['seeded']} seeded ({tot['tasks']} tasks in the store) |",
            f"| Executor runs / all role runs | {tot['exec_runs']} / {tot['runs']} |",
            f"| Partial results | {tot['partial_results']} ({tot['partial_share']} % of executor runs); unexpected: {len(tot['unexpected_partial'])} |",
            f"| Idle minutes of developer seats inside cycles | {idle}{' — ' + tot['window_error'] if tot.get('window_error') else ''} |",
            f"| Runs ended by a signal (exit 143 / 137) | {len(tot['signalled'])} |",
            f"| dependency_dead on finished work | {len(tot['dead_finished'])} |",
            f"| Cycle length, minutes | {', '.join(str(x) for x in tot['cycle_minutes']) or '—'} (max {tot['cycle_max_min']}, limit {CYCLE_MAX_MIN:.0f}) |",
            f"| team-heavy calls | {tot['heavy']['calls']}: waited {tot['heavy']['waited']}, started past a full queue {tot['heavy']['forced']}, refused {tot['heavy']['refused']} |",
            f"| Refused commands in role runs | {len(tot['denials'])}, of them by the product's own rules: {sum(1 for d in tot['denials'] if d[2])} |",
            f"| Phase errors | {len(tot['phase_errors'])} |",
            f"| Spent (the CLI's own figure{'; stand-in runs report $0.01 each' if state.get('roles') == 'standin' else ''}) | ${tot['spent_usd']} |",
            f"| Wall time of the cycles | {tot['wall_min']} min |", ""]
    if tot["canary"]:
        out += ["First-cycle check lines (data/framework/canary.log):", ""] + [f"    {ln}" for ln in tot["canary"]] + [""]
    if tot["denials"]:
        out += ["Refused commands:", ""] + [f"- {lab} ({'a rule of the product' if own else ('no such rule in the settings' if lab.startswith(FULL_SHELL_LABELS) else 'not on the tool list of the role')}): `{d[:200]}`"
                                            for lab, d, own in tot["denials"][:20]] + [""]
    known = [f"- {r['key']}: {'; '.join(r['why'])} — {r['known']}" for r in rows if r["known"] and not r["ok"]]
    if known:
        out += ["## Known defects (not counted as red)", ""] + known + [""]
    out += ["## Red", ""] + ([f"- {r}" for r in red] if red else ["Nothing."]) + [""]
    return "\n".join(out)


# ------------------------------------------------------------------ the throughput measurement
def _pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    return round(v[min(len(v) - 1, max(0, int(round(p / 100 * len(v) + 0.5)) - 1))], 2)


def throughput_numbers(sb: Sandbox, state: dict[str, Any]) -> dict[str, Any]:
    """The numbers of the note «cycles against a continuous queue», from what the dispatcher wrote: the task files, the
    events, the cycles table and the run records. Times are minutes of the probe (scale 1:20 to the game)."""
    tasks, runs = read_tasks(sb), read_runs(sb)
    events, cycles = read_db(sb)
    ts = lambda s: datetime.fromisoformat(str(s).replace("Z", "+00:00"))        # noqa: E731
    cyc = state.get("cycles") or []
    if not cyc:
        return {}
    start, end = ts(cyc[0]["started"]), ts(cyc[-1]["finished"])
    wall_min = (end - start).total_seconds() / 60
    dev = [r for r in runs if r["_label"].startswith("dev-")]
    dev_min = sum(float(r.get("duration_s") or 0) for r in dev) / 60
    seat_min = THROUGHPUT_SEATS * wall_min
    first: dict[str, dict[str, datetime]] = {}
    for tid, t in tasks.items():
        marks: dict[str, datetime] = {}
        for h in t.get("history") or []:
            to = h.get("to")
            if to in ("ready", "claimed", "released", "accepted", "done") and to not in marks and h.get("ts"):
                marks[to] = ts(h["ts"])
        first[tid] = marks
    waits, accepts = [], []
    for tid, t in tasks.items():
        m = first[tid]
        if "claimed" not in m:
            continue
        startable = m.get("ready", start)
        for dep in t.get("depends_on") or []:               # a dependency is met at its merge (`cycle.dependencies.at_merge`)
            d = first.get(str(dep), {})
            met = d.get("released") or d.get("accepted") or d.get("done")
            if met and met > startable:
                startable = met
        startable = max(startable, start)                   # nothing can be taken before the first cycle starts
        waits.append(max(0.0, (m["claimed"] - startable).total_seconds() / 60))
        if "released" in m and ("accepted" in m or "done" in m):
            accepts.append(((m.get("accepted") or m["done"]) - m["released"]).total_seconds() / 60)
    lengths = []
    for c in cycles:
        try:
            lengths.append((ts(c["finished"]) - ts(c["started"])).total_seconds() / 60)
        except (TypeError, ValueError):
            pass
    left = [e for e in events if e["kind"] == "execute.left"]
    left_tasks = 0
    for e in left:
        d = e["detail"] if isinstance(e["detail"], dict) else {}
        left_tasks += len(d.get("left") or d.get("tasks") or []) or int(d.get("n") or 0)
    merged = sum(1 for m in first.values() if "released" in m)
    finished = sum(1 for t in tasks.values() if t.get("state") in ("accepted", "done"))
    hours = wall_min / 60 or 1
    return {"wall_min": round(wall_min, 1), "seats": THROUGHPUT_SEATS, "seat_min": round(seat_min, 1), "dev_run_min": round(dev_min, 1),
            "seat_idle_min": round(seat_min - dev_min, 1), "seat_idle_share": round(100 * (seat_min - dev_min) / seat_min, 1) if seat_min else None,
            "left_events": len(left), "left_tasks": left_tasks,
            "dev_runs": len(dev), "dev_runs_per_h": round(len(dev) / hours, 1), "merged": merged, "merged_per_h": round(merged / hours, 1),
            "finished": finished, "finished_per_h": round(finished / hours, 1),
            "wait_med": _pct(waits, 50), "wait_p90": _pct(waits, 90), "accept_med": _pct(accepts, 50), "accept_p90": _pct(accepts, 90),
            "cycles": len(lengths), "cycle_med": _pct(lengths, 50), "cycle_max": round(max(lengths), 2) if lengths else None,
            "po_runs": sum(1 for r in runs if r["_label"] == "po" or r.get("role") == "po"), "tasks": len(tasks),
            "gap_min": round(wall_min - sum(lengths), 1)}


def render_throughput(n: dict[str, Any]) -> str:
    if not n:
        return ""
    return "\n".join([
        "## Throughput (the eight numbers of the note «cycles against a continuous queue»; minutes of the probe, scale 1:20)", "",
        "| Number | Value |", "|---|---|",
        f"| 1. Seat minutes without a run | {n['seat_idle_min']} of {n['seat_min']} ({n['seat_idle_share']} %): {n['seats']} seats × {n['wall_min']} min of the probe, developer runs took {n['dev_run_min']} |",
        f"|    … `execute.left` events (ready tasks left at the end of an execute phase) | {n['left_events']} events, {n['left_tasks']} task entries |",
        f"| 2. Developer runs per hour of the probe | {n['dev_runs_per_h']} ({n['dev_runs']} runs) |",
        f"| 3. Tasks merged / finished per hour | {n['merged_per_h']} / {n['finished_per_h']} ({n['merged']} merged, {n['finished']} accepted or done, of {n['tasks']}) |",
        f"| 4. From «startable» to «taken», median / 90th percentile | {n['wait_med']} / {n['wait_p90']} min |",
        f"| 5. From «merged» to «accepted», median / 90th percentile | {n['accept_med']} / {n['accept_p90']} min |",
        f"| 6. Cycles; length, median / longest | {n['cycles']}; {n['cycle_med']} / {n['cycle_max']} min; between cycles {n['gap_min']} min in all |",
        f"| 7. PO runs | {n['po_runs']} |",
        "| 8. Rules И1–И14 and the lifecycle table | not checked here: `violations()` needs the cycle object and runs in the dispatcher's tests. The probe's own checks are in «Red» above |",
        ""])


# ------------------------------------------------------------------ commands
def cmd_run(a: argparse.Namespace) -> int:
    sb = Sandbox(a.name)
    if a.fresh and sb.dir.exists():
        cmd_clean(a, quiet=True)
        if sb.code_wt.exists():
            sh("git", "worktree", "remove", "--force", str(sb.code_wt), cwd=REPO, check=False)
        shutil.rmtree(sb.dir)
        log.info("fresh: %s removed", sb.dir)
    sb.dir.mkdir(parents=True, exist_ok=True)
    fh = logging.FileHandler(sb.log_file, encoding="utf-8")
    fh.setFormatter(logging.Formatter(LOG_FORMAT))
    logging.getLogger().addHandler(fh)
    state = sb.load()
    only = [k.strip() for k in a.only.split(",") if k.strip()] if a.only else state.get("only")
    state["only"] = only
    set_name = state.setdefault("set", a.set or "")
    scenarios = load_scenarios(only, set_name)
    log.info("run: sandbox=%s roles=%s ref=%s code_dir=%s only=%s max_cycles=%d fresh=%s", sb.dir, a.roles, a.ref, a.code_dir, only, a.cycles, a.fresh)
    roles = state.setdefault("roles", a.roles)
    if roles != a.roles:
        raise SystemExit(f"this sandbox was started with --roles {roles}; use --fresh or another --name for --roles {a.roles}")
    code = step_code(sb, state, a.ref or (state.get("code") or {}).get("ref") or None, a.code_dir)
    python = find_python(code)
    env = cycle_env(sb, code, python, roles)
    step_root(sb, state, code, python, env)
    step_origin(sb, state)
    profiles = [x.strip() for x in a.profile.split(",") if x.strip()] if a.profile else list(state.get("profiles") or [])
    step_product(sb, state, profiles)
    step_seed(sb, state, scenarios, code, python, env)
    write_plan(sb, state, scenarios)
    start_sentinel(sb, state)
    sb.save(state)
    if a.seed_only:
        log.info("seed only: nothing is run")
        return EX_OK
    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)
    settled_for = 0
    while len(state["cycles"]) < a.cycles and not _stop:
        if (sb.root / "STOP").exists():
            log.warning("%s exists: nothing is started; remove it and run the same command to go on", sb.root / "STOP")
            request_stop()
            break
        rows, _tot, _red = evaluate(sb, state, scenarios)
        open_rows = [r["key"] for r in rows if not r["settled"]]
        if state["cycles"] and not open_rows:
            if settled_for >= SETTLED_EXTRA_CYCLES:
                log.info("every scenario has settled after %d cycle(s)", len(state["cycles"]))
                break
            settled_for += 1
        elif state["cycles"]:
            log.info("not settled yet (%d): %s", len(open_rows), ", ".join(open_rows))
        wait_next_minute(state)
        rec = run_one_cycle(sb, state, code, python, env, len(state["cycles"]) + 1, scenarios)
        if rec["interrupted"]:
            state.setdefault("interrupted", []).append(rec)      # not counted as a cycle: the next start runs it again
            sb.save(state)
            break
        state["cycles"].append(rec)
        sb.save(state)
        if rec.get("rc") == 75:
            log.warning("cycle %d: exit 75 — nothing was started (a lock is held); waiting", rec["n"])
        time.sleep(CYCLE_PAUSE_S)
    if _stop:
        log.warning("interrupted: state saved in %s", sb.state_file)
        return EX_INTERRUPTED
    return report(sb, state, scenarios, code, python, env, a.out)


def report(sb: Sandbox, state: dict[str, Any], scenarios: list[dict], code: Path, python: str, env: dict[str, str], out: str | None) -> int:
    window = measure_window(sb, state, code, python, env)
    rows, tot, red = evaluate(sb, state, scenarios, window)
    text = render(state, rows, tot, red)
    if state.get("set") == "throughput":
        text += "\n" + render_throughput(throughput_numbers(sb, state))
    sb.report_file.write_text(text, encoding="utf-8")
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(text, encoding="utf-8")
    print(text)
    log.info("report: %s — %s", sb.report_file, "RED" if red else "GREEN")
    return EX_RED if red else EX_OK


def cmd_report(a: argparse.Namespace) -> int:
    sb = Sandbox(a.name)
    state = sb.load()
    if not state.get("ids"):
        raise SystemExit(f"{sb.dir}: nothing was seeded there")
    code = Path(state["code"]["dir"])
    python = find_python(code)
    return report(sb, state, load_scenarios(state.get("only"), state.get("set", "")), code, python, cycle_env(sb, code, python, state.get("roles", "real")), a.out)


def cmd_clean(a: argparse.Namespace, quiet: bool = False) -> int:
    """Ends the sentinel of the sandbox (by its recorded pid, never by name). Deleting the folder is left to the caller."""
    sb = Sandbox(a.name)
    state = sb.load()
    pid = (state.get("sentinel") or {}).get("pid")
    if pid and pid_alive(int(pid)):
        os.kill(int(pid), signal.SIGTERM)
        log.info("sentinel %s ended", pid)
    if not quiet:
        print(f"The sandbox is {sb.dir}. To delete it:\n  git -C {REPO} worktree remove --force {sb.code_wt}   # only if --ref was used\n  rm -rf {sb.dir}")
    return EX_OK


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("run")
    s.add_argument("--ref", help="git ref of the dispatcher to test (default: this checkout as it is)")
    s.add_argument("--code-dir", help="a dispatcher checkout to test, used in place")
    s.add_argument("--name", default=DEFAULT_NAME)
    s.add_argument("--only", help="scenario keys, comma separated")
    s.add_argument("--cycles", type=int, default=MAX_CYCLES, help="at most this many cycles in all")
    s.add_argument("--fresh", action="store_true", help="delete the sandbox first")
    s.add_argument("--profile", help="settings laid over product.template.yaml: names of products/toybox/profiles/*.yaml, comma separated")
    s.add_argument("--set", help="a generated task set instead of scenarios.yaml: throughput")
    s.add_argument("--roles", choices=["standin", "real"], default=ROLES, help="standin: scripted roles, no model; real: the claude CLI")
    s.add_argument("--seed-only", action="store_true")
    s.add_argument("--out", help="also write the report here")
    s.set_defaults(fn=cmd_run)
    s = sub.add_parser("report"); s.add_argument("--name", default=DEFAULT_NAME); s.add_argument("--out"); s.set_defaults(fn=cmd_report)
    s = sub.add_parser("clean"); s.add_argument("--name", default=DEFAULT_NAME); s.set_defaults(fn=cmd_clean)
    a = ap.parse_args()
    logging.basicConfig(level=LOG_LEVEL, format=LOG_FORMAT, stream=sys.stderr)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
