"""One dispatcher cycle for one product: collect → review → triage (PO) → execute → measure → digest.

Each phase is idempotent and checkpointed through the store (task states, events); a cycle that dies mid-way is
continued by the next one. Every model run is capped (per run, per product per day) and booked; a run without a
reported cost is booked at the reserve. A STOP file (product or root) ends the cycle before any model run.

Since 21.11 the role runs of one cycle overlap (team/lanes.py holds the executor and its invariants): the reviews of
released tasks run beside the PO's triage and beside execution, every seat of `cycle.execute_slots` is its own lane,
and a repository role works in its own `git worktree` of the task. `cycle.parallel.enabled: false` makes the cycle
strictly sequential again; the worktrees stay.
"""
from __future__ import annotations

import json
import logging
import os
import signal
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from . import writer as writer_mod
from . import authstop
from . import balance, geo, gitops, hypothesis, playtest, prompts, prfacts, publish, replan, servicedeploy, standing, voice
from .config import HYPOTHESIS_FROM_STAGE, Product, Settings, stage_index
from .config import WORKTREES_DIRNAME
from .runner import Runner, RunResult, front_matter
from .store import decision_of
from .store import Store, parse_ts, utcnow
from . import rules                                       # L-03: decisions as functions of the history
from . import runprofile                                  # own lines: the import lists above are edited by other branches
from .runner import KILLED_LOOP, killed_kind
from . import runner as runner_mod                      # the race: the engine gets the role's environment (S-1)
from . import canary as canary_mod
from . import nodecache
from . import testworkers
from . import firstcycle
from . import drain as drain_mod
from . import heavy as heavy_mod
from . import taskcheck
from . import keywords
from . import lanes as lanes_mod
from . import flow as flow_mod
from . import live_build
from . import cjm as cjm_mod
from . import factcheck as factcheck_mod
from .lanes import LANE_EXECUTE, LANE_REVIEW

# parallel lanes and per-task checkouts (owner 21.11, frictions F21/F29; team/lanes.py)
CRASH_RETRY_MIN = 15                                      # … and the task is not offered again for this many minutes (0 = at once)
ABORT_RETRY_MIN = 10              # L-03: an infrastructure abort (git) is retried this many minutes later, not in the same cycle
PO_FIX_CHARS, PO_FIX_MAX = 800, 3                        # `apply_task_returns`: the PO's instruction kept on the card, and how many of them
SUPPORT_WHY_CHARS, SUPPORT_NOTES_MAX = 400, 5            # `note_failed_support`: the reason kept on the card, and how many such lines
REVIEW_ASKS_MAX = 2                                       # `cycle.escalation.review_exit`: times the PO may send a task back after its review gave up; then the owner is asked
BLOCKED_LIST_AFTER_H = 2.0                                # … and a task `blocked` this long with no open question bound to it is listed for the PO
BLOCKED_LIST_MAX = 12                                     # … at most this many, oldest first
LEFT_EVENT_MAX = 80                                       # `record_left`: tasks named in one `execute.left` event
HEAVY_RUNS_PROMPT = ("\n\n# HEAVY RUNS ARE NOT STARTED FROM THIS RUN (the team's server is shared with every other run)\n"
                     "These commands are denied to you here; do not look for another way to start the same work:\n{rules}\n"
                     "If the task cannot be finished without such a run — a load test, a simulation of hundreds of battles — finish "
                     "everything else, then report `needs_context` (or `partial`) and name the exact command, how long it runs and what "
                     "its output must show: the operator starts it when the server is free and the result comes back to this task.\n")
HEAVY_QUEUE_PROMPT = ("\n\n# HEAVY COMMANDS GO THROUGH `team-heavy` — ONLY {slots} OF THEM RUN AT ONCE ON THIS SERVER\n"
                      "These commands are denied to you as typed:\n{rules}\n"
                      "Start them as `team-heavy <the same command>` — `team-heavy npm test`, `team-heavy npx vitest run tests/unit/x.test.ts`, "
                      "`team-heavy npm run sim:weapons`. The tool waits for a free place (up to {wait} minutes), then runs the command at low "
                      "priority and gives you its output and exit code. {how} {busy} Never start the work another way, and never run two "
                      "of them at once. The tests of your task ARE part of the task: a wait is not a reason to report without them.\n")
HEAVY_HOW_OLD = "Call it with the longest timeout your shell tool allows (600000 ms) or in the background: it may wait before it starts."
HEAVY_HOW_CALL = ("Call it in the foreground with the longest timeout your shell tool allows (600000 ms): it waits at most {lim} "
                  "inside the call, then prints the output and the exit code. If the command is still running then, it exits 124 and "
                  "names a job: run `team-heavy --wait <job>` to wait for the rest (the command keeps running meanwhile). Do not run "
                  "it in the background, do not start it again and do not poll it another way.")
HEAVY_BUSY_REFUSE = "Exit code 75 means no place came free — run the same `team-heavy` command again."
HEAVY_BUSY_RUN = "It never refuses: when no place comes free in that time, your command starts all the same."
TEST_BUDGET_PROMPT = ("\n\n# THE WHOLE TEST SUITE: AT MOST {times} IN THIS RUN (the server is shared: every whole run costs every other run minutes)\n"
                      "While you work, run only the tests of what you touched: the test files of the modules you changed and the ones that "
                      "import them (name the files on the command line of the test tool; do not run everything «to be sure»). Run the whole "
                      "suite — `{cmd}` or its test part — at most {times}: at the end, when you believe the task is done. If it is red, fix "
                      "it and check the fix with the failing files only; do not repeat the whole suite after every fix. The dispatcher runs "
                      "the whole suite again on the merged commit before the review, so nothing reaches the players untested.\n")
RELATED_ONLY_PROMPT = ("\n\n# RUN ONLY THE TESTS OF WHAT YOU TOUCHED — NEVER THE WHOLE SUITE\n"
                       "Run the test files of the modules you changed and the files that import them, naming them on the command "
                       "line: for Vitest `npx vitest related --run <the source files you changed>` or `npx vitest run <test files>`; "
                       "for a browser test only the spec of the screen you changed. Do NOT run the whole suite (`{cmd}`, `npm test` "
                       "and the like) and do not start tests in the background to wait for them: the dispatcher runs the whole "
                       "suite on the merged commit, and a red result comes back to your task through the review with the failing "
                       "files named. A related run that is red is yours to fix before you report done. The whole-suite commands are "
                       "denied to this run, `team-heavy` included: do not try them, name the files.\n")
# `cycle.e2e_tests.map` (01.12, point Г): which browser specs belong to a screen, and that the smoke set and the whole
# browser suite are the dispatcher's
E2E_MAP_PROMPT = ("For browser tests the file `{map}` in the repository names the specs of every screen: run only the specs "
                  "it lists for the screens you changed (with `--grep` for one test while you fix it). The smoke set of the "
                  "main screens and, once a night, the whole browser suite are run by the dispatcher on the merged commit. "
                  "A new spec you add goes into that file under its screen.\n")
# `cycle.guards.no_name_kill`. 27.11 23:33 and 23:52 UTC, ai-battles: a designer's run stopped «its» server with
# `pkill -f "dist/server/index.js"`, and later with `kill` of two PIDs that `pgrep -f "dist/server/index"` had printed. The
# pattern matched the command lines of OTHER roles' runs (the role card in their arguments quotes that very path): one
# developer run of another product and two of this one died with exit 143, and refill closed for the rest of the cycle.
NAME_KILL_RULES = ("Bash(pkill:*)", "Bash(pkill *)", "Bash(killall:*)", "Bash(killall *)", "Bash(pgrep:*)", "Bash(pgrep *)")
NAME_KILL_PROMPT = ("\n\n# STOP ONLY WHAT YOU STARTED, AND ONLY BY ITS PID\n"
                    "`pkill`, `killall` and `pgrep` are denied to you: this host runs other roles and other products under the same "
                    "user, and a name or a command-line pattern matches THEIR processes too (on 27.11 one run killed three others "
                    "this way). Keep the PID of what you start — `node server.js & echo $!` — and stop that PID alone with `kill <pid>`; "
                    "wait for your own background job with `wait <pid>`. Never `kill` a PID you did not start. A test runner that "
                    "starts a server itself stops it itself.\n")
SUITE_CACHE_KEEP = 30                                     # `cycle.review_tests.once_per_batch`: results of the suite kept per product
SUITE_NOTE = ("(the suite was run once on commit {head}, the head of the main branch that contains this task's commit {sha}; "
              "its result stands for every task merged up to it)\n")
PARKED_AFTER_H = 24.0                                     # `cycle.queue.remind_parked`: a proposed / deferred task this old is named
PARKED_LIST_MAX = 15                                      # … at most this many
CRASHES_MAX = 3                                           # `cycle.guards.crash_release`: returns to `ready` after an exception before the PO is asked
CHANGED_FILES_CHARS = 3000                                # `cycle.review_tests.changed_files`: this much of the commit's file list in a review prompt
OWNER_PING_MAX = 5                                        # `cycle.escalation.owner_ping`: at most this many question lines per look; the rest wait for the next look
OWNER_PING_CHARS = 300                                    # … and this much of a question's text in its line
EXECUTE_WAVES_MAX = 3                                     # passes of the execute phase in a parallel cycle: the first starts what is ready, a later one what the reviews and the other lanes of this cycle made startable
WORKTREE_LIVE_STATES = ("ready", "claimed", "in_progress")            # the task's checkout is kept: the next run works in it
WORKTREE_PARKED_STATES = ("blocked", "waiting_owner", "deferred")     # kept for `cycle.parallel.worktree_keep_h` hours, then removed (the branch stays)
MERGE_CONFLICT = "merge_conflict"                         # task field: the last merge into the base branch conflicted (cleared by a merge that went through)
CONFLICT_PROMPT_CHARS = 5000                              # of the conflict text kept on the task and shown to the author in the next prompt
CONFLICT_NOTE_CHARS = 200                                 # of the file list in the transition note
DEPLOY_PENDING = "deploy_pending"                         # task field (`deploy.batch: true`): merged at this ISO time, waits for the batch deploy
DEPLOY_ENV_EXITS = (servicedeploy.EXIT_PUSH_FAILED, servicedeploy.EXIT_LIVE_NOT_BEHIND, servicedeploy.EXIT_NGINX_FAILED, 124, 127, 255)   # the host or the way to it failed, not a commit: push, nginx, timeout, no script, ssh
DEPLOY_ENV_RETRIES = 3                                    # batches that may fail that way before each waiting task is deployed (and blamed) on its own
RUN_PORT_ENV = "TEAM_PORT"                                # environment of a repository role's run on a service repository: a port of its own for a server it starts

# run continuation (owner 21.11, frictions F23/F30): a run stopped by the time limit is continued, not restarted
# what a review leaves on the disk (25.11: 154 GB full after five days — 803 node_modules in 226 cycle folders, team/cycle.py
# `Cycle.drop_review_dirs` and `Cycle.sweep_work_dirs`)
WORKDIR_HEAVY_DIRS = ("checkout", "tests-run")           # data/work/<slug>/<cycle>/<label>/<one of these>: clones made for one run
WORKDIR_HEAVY_NAME = "node_modules"                      # removed wherever it lies inside a cycle folder
WORKDIR_KEEP = (WORKTREES_DIRNAME, "deploy", "onboarding")   # folders of data/work/<slug> that are not cycle folders: never swept
WORKDIR_SWEPT_MARK = ".swept"                            # written into a swept cycle folder: the next sweeps skip it
WORKDIR_SWEEP_MAX_S = 120.0                              # one sweep stops after this long; the rest waits for the next cycle
CONTINUE_ROLES = ("developer", "designer", "writer")               # roles that work in a product repository checkout
INTERRUPTED = "interrupted"                               # result status of a run the dispatcher stopped: not a failed attempt for the replan counter
WIP_WHY = {"timeout": "run stopped by the time limit, continues next cycle",          # text of the service commit, by reason
           "inactivity": "run stopped by the inactivity watchdog, continues next cycle",
           "partial": "partial result, continues next cycle"}
QUESTION_PROFILES_MAX = 4                                 # stopped runs listed in the «split this task» question to the PO
QUESTION_PROFILE_CHARS = 230                              # characters per run in that question, at most
QUESTION_MAX_CHARS = 1480                                 # the store keeps 1500 characters of a question: the profile lines are cut to fit

INCONCLUSIVE_LIMIT = 3                 # `inconclusive` verdicts of one released task before the rule below applies
NEEDS_CONTEXT = "needs_context"            # result status: the role lacks what the task needs and says what (rework slice 2a)
NEEDS_CONTEXT_ITEMS = 5                    # of the role's `missing` list that go into the question to the PO
NEEDS_CONTEXT_EVENT = "task.needs_context"
RUN_LOOP_EVENT, RUN_COST_EVENT = "run.loop", "run.cost_guard"
VERIFY_TIMEOUT_S = 900            # L-22: one verification command of a task, run by the dispatcher on the merged commit
VERIFY_OUT_CHARS = 4000           # … the tail of its output that goes to the reviewer
VERIFY_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "NODE_PATH")   # the only variables it sees; HOME and TMPDIR are empty folders of its own
VERIFY_ENV_RC = (126, 127)        # «cannot execute» / «command not found»: the environment, not the work — a question to the PO
ENGINE_MORE_DUE, ENGINE_NO_LOGIN = 10, 20   # the race package's exit codes (07.12): more texts are due / no model login (dry run)
MERGE_WAIT_TELL_H = 4                        # the ninth check (С1): a task waiting for a writer's merge is named to the PO again this often
ENGINE_PID_FILE = "engine.pid"                # Н6-2: products/<slug>/engine.pid — the pid (= group) of the dispatcher's engine while it runs
BUSY_MTIME_SLACK_S = 2                       # … a busy file counts when changed at most this long before the role's run began
REPO_LOCK_FILE = "repo.lock"                  # 09.12: products/<slug>/repo.lock — the clone's lock across processes (the engine's pass)
ENGINE_PASS_LOCK_FILE = "engine-pass.lock"    # 09.12: products/<slug>/engine-pass.lock — one pass of the engine at a time
ENGINE_LOCK_FILE = "engine.lock"              # С-4: products/<slug>/engine.lock — one engine of a product at a time
DAY_WRITER_TITLE = "Тексты дня: {title}"      # С-4: the writer task a game day is split into
BUILD_WRITER_TITLE = "Тексты дня {day}: всё, что движку положено на этот день"   # 09.12: the build's writer task, cut by the dispatcher
ENGINE_ANSWER = ("The article engine is not yours to start: the texts are written by {wid} — the writer task, the dispatcher runs the "
                 "engine for the day on its branch and merges what it writes. This task now waits for {wid}; then build the merged "
                 "texts into the pages from main (answered by the dispatcher, 09.12).")
ENGINE_QUESTION_WORDS = ("article engine", "движок")   # a question about starting the engine, besides the words of engine_cmd
DAY_REBUILD_NOTE = ("\n\nTHE DAY'S TEXTS are written by {wid} through the article engine (the writer route) — do not run the engine "
                    "yourself (the command is refused). This task waits for {wid}: then rebuild public/ with the day's data and its "
                    "texts, and fix what the day broke.")
ENGINE_BUSY = 11                             # … (08.12): another run of the engine is going — its lock, not a failure of the task
# L-13 (Р9-б): the fate of a task's code — `code: {state, sha}`; a rejected task whose merged code did not pass its check is
# reverted when no later commit touched its files, else the PO decides «revert or keep»
CODE_MERGED, CODE_REVERTED, CODE_DECISION, CODE_KEPT = "merged", "reverted", "decision", "kept"
CODE_FATE_MODES = ("keep", "ask", "auto")   # `cycle.code_fate.mode`, see Cycle.code_fate_cfg
CODE_REVERT_FAILED = "revert_failed"     # the fourth check: a failed revert is a question to the PO, never silent
QUEUE_EMPTY_QUESTION = ("{name}, round {n} ({at} UTC): the developer has nothing to do and the PO found nothing certainly needed. What "
                        "comes next? Name the work (a page, a function, a fix) — the PO cuts tasks from your answer; «nothing» is an "
                        "answer too.")   # L-27; the round and the time make every question its own (С-1: `Store.ask` dedupes by text)
ENGINE_STOPPED = 124                         # Н-2: the dispatcher stopped the engine's process group on `writer.engine_timeout_s`
ENGINE_KILL_GRACE_S = 10                     # … SIGTERM, this long, then SIGKILL
ENGINE_STOP_TIMEOUT_S = 60                   # `writer.engine_stop_cmd` (the race: `python -m race_pack.articles stop`) gets this long
OWNER_WAIT_H = 24
# (L-01 helpers `inconclusive_count`, `bump_inconclusive` are at the end of the module)                 # L-08: a dependency that waits for the owner longer than this is put to the PO, per dependent
OWNER_WAIT_EVENT = "task.dependency_waits_owner"
DEAD_DEPENDENCY_EVENT = "task.dependency_dead"   # a ready task waits for a rejected or missing task (hittheline 26.11)   # rework slice 4: a run stopped by the loop guard / the cost guard
ANALYST_FAILED_EVENT, UNMEASURED_CLOSED_EVENT = "analyst.failed", "measure.closed"     # rework slice 11 (`cycle.measure.by_day`)
NO_METRIC_TYPES = ("quality", "defect", "design")          # task types with no user metric of their own: never wait for a measurement
NO_METRIC_ROLES = ("game-designer", "designer", "tester", "analyst")
NO_METRIC_TITLE_RE = re.compile(r"\b(e2e|tests?|specs?|proofs?|unit|vitest|playwright)\b|\.md\b|\bdesign/|\bDESIGN\b|\bGAME-DESIGN\b", re.IGNORECASE)
QUEUE_ROLES = ("developer",)                # `cycle.queue.ahead`: the roles whose ready queue the PO keeps at `target_ready`
TASK_MARKS = ("visible", "redesign", "new_function", "verify", "story")   # the PO's marks of a visible change (rework slice 5) and its verification commands (L-22), kept on the task
PRE_MERGE = "pre_merge"                    # task field: in `review` with its commit on task/<id> only — not merged, not deployed
REVIEW_BEFORE_MERGE_EVENT, REDESIGN_REFUSED_EVENT = "review.before_merge", "task.redesign_refused"
# Н-6 / С-5: the options of a narrower successor's question, and the words an owner's answer may START with for each
NARROWER_OPTIONS = ("allow", "keep")
NARROWER_ALIASES = {"allow": ["разрешаю", "разрешить", "да"], "keep": ["оставить", "оставляем", "нет"]}
CODE_OPTIONS = ("revert", "keep")                                                   # L-13 / С-5
CODE_ALIASES = {"revert": ["откатить", "откат"], "keep": ["оставить", "оставляем"]}
ASK_AGAIN_MAX = 2          # С-5: answers that picked no option before the question is the owner's alone (the deputy is not asked again)
FAIL_REDESIGN = "redesign_without_function"   # `fail_reason` of a verdict: the change re-lays an existing screen and adds nothing to do
FAIL_REDESIGN_TODO = ("Put the screen back as it was and keep only what the task's new function needs: a new element goes into the existing "
                      "layout without moving the rest. Not a redesign: the repair of a plain break (an overlap, content outside the screen, "
                      "unreadable text).")
PRE_MERGE_PROMPT = (
    "\n# REVIEW BEFORE THE MERGE\nThis is a visible change and it is not on the live host: commit {sha} is on the task's branch only. It is "
    "merged and deployed only if you pass it, so players see nothing of it yet. Judge it on what you were given here — the server "
    "started from this commit, the checkout, the test run; the live site shows the game WITHOUT this change (useful as «before»). "
    "The owner's principle applies: «редизайн делаем только при новом функционале» — if the change re-lays or restyles a screen that "
    "already existed beyond what its new function needs, that is a `fail` with `fail_reason: redesign_without_function`, however "
    "well it matches a mock-up.\n")
# Three unproven reviews (rework slice 2b, `cycle.escalation.review_return`): what the role is told per reason word of
# team/play.py INCONCLUSIVE_REASONS when the task comes back to it …
REVIEW_RETURN_TODO = {
    "no_tests_live": "No test of this task runs against the deployed host. Give every acceptance criterion a scenario the tester can run: "
                     "tag it for the live host, or make sure the spec runs on the local test server (`team-play test <spec> --local`).",
    "no_tests": "The spec the task names holds no test the runner finds. Add the spec (or fix its name and tags) so that "
                "`team-play test <spec>` runs at least one test per acceptance criterion.",
    "no_test_for_criterion": "At least one acceptance criterion has no scenario. Add a spec scenario for each criterion the review lists as "
                             "not met, with `data-testid` hooks on what it reads.",
    "not_observable": "The result cannot be seen from outside. Make it observable: a `data-testid`, a line in the server log or the metrics, "
                      "a screenshot the tester can take — and say in `how_to_verify` exactly where to look.",
    "run_timeout": "The check does not finish inside the tester's time limit. Make the scenario shorter or split it (one spec per "
                   "criterion, no loops over random starts) so one spec runs in well under ten minutes.",
    "other": "The review could not prove the result for the reason it gives below. Remove that obstacle in the repository (a test, a hook, "
             "a report the acceptance asks for) and say in `how_to_verify` how the proof is obtained.",
}
# … and the reasons that are the environment's, not the role's: the review gets another try instead
REVIEW_RETRY_REASONS = ("lock_timeout", "server_not_started", "test_tooling")
REVIEW_RETURN_MAX = 2                      # returns to work per task; the next third unproven review is the old rule (blocked + PO)
REVIEW_ENV_RETRIES = 2                     # extra reviews per task after an environment reason; then the old rule
REVIEW_RETURN_EVENT, REVIEW_RETRY_EVENT = "review.returned", "review.retry"
DESIGN_TEST_SUFFIXES = (".json", ".yaml", ".yml", ".csv")   # game-designer files the code reads: the repository tests run before their merge
DESIGN_TESTS_EVENT = "design.tests_failed"
DESIGN_TESTS_TAIL_CHARS = 900          # how much of the failing test output goes into the result and the PO question
GAME_ROLE_SLOTS = {"designer": 1, "game-designer": 1, "tester": 1}   # owner 20.11: seats the game profile adds to cycle.execute_slots
PENDING_ROLES: tuple[str, ...] = ()                      # roles without an execute path (none since slice 6: a tester task = load test)
LOAD_TASK_TYPES = ("load",)                               # tester tasks: N clients against a threshold (slice 6, docs/game-metrics.md)
PLAYTEST_ROLES = ("developer", "designer")               # whose released tasks the tester plays (game profile)
TESTER_CAP_USD = 1.5
TESTER_MAX_TURNS = 40
TESTER_TOOLS = ["Bash(team-play *)", "Bash(team-play:*)", "Bash(team-fetch *)", "Bash(team-fetch:*)", "Read", "Glob", "Grep"]


def _y_short(obj: Any, n: int = 400) -> str:
    s = yaml.safe_dump(obj, sort_keys=False, allow_unicode=True, width=110)
    return s if len(s) <= n else s[:n] + "…"

log = logging.getLogger("team.cycle")

PHASES = ("collect", "review", "triage", "execute", "measure", "geo", "voice", "digest")
PRIO = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
SCHEMAS = Path(__file__).parent / "schemas"
# reviewer of a `repo_only` task (owner 15.11): read-only checkout + Read/Glob/Grep; the DISPATCHER runs the tests and puts
# their output into the prompt. The unittest allowlist it replaced never worked: Claude Code did not match patterns with
# `*` in the middle (`python3 -B -m unittest discover -s tests -t .` denied with that exact pattern listed), and six
# retro PRs (#218 #225 #238 #240 #244 #251) only added more patterns. Replan probe T-0146 (T-0143 stuck) proposed this.
DESIGN_REVIEW_PROMPT = ("# DESIGN REVIEW of {tid} — {title}\nThe reviewer passed this task; before it is accepted you, the designer, look at "
                        "what a visitor now sees. The task's scope: {scope}\nFiles the merged commit changed:\n{files}\n\n"
                        "# SCREENSHOTS (open every one with Read)\n{shots}\n\n# DESIGN DOCUMENT ({doc_name})\n{doc}\n\n"
                        "# WHAT YOU JUDGE\n"
                        "1. Nothing is broken at any width: no cut-off or overflowing text, no overlap, no raw markup (`**`, `#`, template tags), "
                        "nothing pushed off the screen.\n"
                        "2. It holds when the data grows: more items in a list or menu, longer names, more rows. A layout that fits only "
                        "today's count (a switcher sized for 3 leagues showing 7) is a fail — say what grows and how it breaks.\n"
                        "3. It follows the design document: palette, type, spacing, components.\n"
                        "Do NOT redesign: no new layout, no restyling beyond what the task changed (the owner's rule: a redesign only with a "
                        "new function). verdict `pass` when 1–3 hold; `fail` with `first_failure` = one concrete remark the author can act on "
                        "(the screenshot, the element, what to change). `criteria`: one per point above.\n")
REVIEW_SHOTS_PROMPT = ("\n\n# SCREENSHOTS OF THE LIVE PAGES (the dispatcher made them for this review — open every one with Read)\n"
                       "{files}\n"
                       "These are what a reader sees; they override «a viewport render is not available» in your card. A criterion "
                       "about how a page looks is checked on them. Fail the task, naming the screenshot, when a picture shows cut-off "
                       "text, overlapping elements, a broken layout at a width, or raw markup on the page (`**`, `#`, `[`…`]`, "
                       "template tags) — even if the HTML text looks right.\n")
REPO_ONLY_REVIEW_TOOLS = ["Read", "Glob", "Grep", "Bash(team-fetch *)", "Bash(team-fetch:*)"]
from . import secretscan, task_state
from .secretscan import SECRET_ENV_PREFIXES     # one list for the tests' environment, the logs and the merge guard
REVIEW_TEST_TIMEOUT_S = 900                               # the tests before a review, one command; product.yaml `review: {tests_timeout_s: N}` overrides
REVIEW_TEST_TIMEOUT_RANGE = (60, 7200)                    # … within these seconds
NO_SHELL_ROLES = ("game-designer",)                # roles that never get a shell: the blocks about commands are not theirs
NO_SHELL_HEAVY_PROMPT = ("\n\n# YOU RUN NOTHING\nYou have no shell in this run: you read, and your answer carries the files. `team-heavy`, "
                         "the tests and the simulations are not yours to start, and asking for them is refused. When the task cannot be "
                         "decided without a run (a simulation, a test), do what the documents and the numbers already in the repository "
                         "allow, and name the exact command and what its result would decide in `proposed_tasks` for a developer.\n")
GD_CHECKOUT_TOOLS = ["Read", "Glob", "Grep"]      # the game designer with `cycle.game_designer.checkout`: reads, never writes
GD_CHECKOUT_TURNS = 24                     # turns of such a run (8 without tools)
GD_CHECKOUT_PROMPT = (
    "\n\n# REPOSITORY CHECKOUT (read-only)\nThe working directory is a read-only checkout of the base branch at commit {sha}. You have Read, "
    "Glob and Grep: open the files the task names before you write — the documents above are only the ones the dispatcher always "
    "attaches. Files the task names that exist here: {named}. You still change nothing yourself: return complete documents in "
    "`files`, as before. Return `missing` only for what is neither in the prompt nor in this checkout.\n")
DOC_SUFFIXES = (".md", ".txt")             # `cycle.review_tests.skip_for_docs`: a commit of only such files is a document change
DOCS_ONLY_TESTS_NOTE = ("(not run: this commit changes documents only — " + ", ".join(DOC_SUFFIXES) + " files; judge the criteria by reading "
                        "the documents in the checkout)")


class DocsOnly(Exception):
    """Raised inside `review_task` to step over the test run of a document-only commit."""


REVIEW_TEST_OUTPUT_CHARS = 6000
UNIT_LOG_NAME = "unit-tests.log"           # the whole output of the dispatcher's test run, in the review folder (`team-play unit`)
TESTER_BASH_SLACK_S = 120   # over team-play's lock wait + run limits, for its own start and the teardown


def tester_bash_timeouts() -> dict[str, str]:
    """The tester's Bash tool: the agent CLI moves a command to the background after 2 minutes and stops it after 10
    (24-26.11: 4 team-play runs stopped there, and the agent polled the rest). A `team-play test` may wait for the host
    lock and then run (team/play.py LOCK_WAIT_S + TEST_TIMEOUT_S), so the default and the maximum cover both."""
    from .play import LOCK_WAIT_S, TEST_TIMEOUT_S
    ms = str((LOCK_WAIT_S + TEST_TIMEOUT_S + TESTER_BASH_SLACK_S) * 1000)
    return {"BASH_DEFAULT_TIMEOUT_MS": ms, "BASH_MAX_TIMEOUT_MS": ms}

REPO_ONLY_PROMPT = (
    "\n# READ-ONLY CHECKOUT\nThe working directory is a read-only checkout of commit {sha}. You have Read, Glob, Grep and "
    "team-fetch for the live site; no shell. The dispatcher already ran the repository's tests on this commit in a writable "
    "copy; their command, exit code and output are below. A criterion about tests is judged from that output: exit 0 and the "
    "named test present → pass; a failing or missing test → fail with its name. A criterion about code is judged by reading "
    "the files.\n\n## TEST RUN (by the dispatcher)\n{tests}\n")


def own_write(path: Path) -> None:
    """Give the owner write permission on the directory `path` itself (not its content). 04.12 (Hit the Line, repo.private):
    the reviewer's folder is the read-only checkout of the commit, and the screenshots for the review went there —
    `PermissionError` before the review's `try`, so the review crashed and its 2 GB of checkouts stayed on the disk."""
    try:
        p = Path(path)
        if p.is_dir() and not p.is_symlink() and not os.access(p, os.W_OK):
            os.chmod(p, p.stat().st_mode | 0o200)
    except OSError as exc:
        log.warning("write permission on %s not given: %s", path, exc)


def remove_tree(path: Path) -> bool:
    """Delete the directory `path` with everything in it, read-only files and folders included (`gitops.readonly_checkout`
    takes the write bit off). A symlink is never followed and never removed. Returns True when the directory is gone;
    a failure is logged, not raised — housekeeping must not cost a review its verdict."""
    path = Path(path)
    if path.is_symlink() or not path.is_dir():
        return False

    def _writable_then_retry(func: Any, failed: str, _exc: Any) -> None:
        for q in (os.path.dirname(failed), failed):
            try:
                if not os.path.islink(q):
                    os.chmod(q, 0o700)
            except OSError:
                pass
        func(failed)

    try:
        # `onerror` is deprecated since Python 3.12 in favour of `onexc`; the handler ignores its third argument
        shutil.rmtree(path, **{"onexc" if sys.version_info >= (3, 12) else "onerror": _writable_then_retry})
    except OSError as exc:
        log.warning("could not remove %s: %s", path, str(exc)[:200])
    return not path.exists()


def remove_named_dirs(root: Path, name: str = WORKDIR_HEAVY_NAME) -> list[Path]:
    """Delete every directory called `name` under `root` (not followed into, symlinks left alone). Returns what went."""
    gone: list[Path] = []
    if Path(root).is_symlink() or not Path(root).is_dir():
        return gone
    for r, ds, _fs in os.walk(root, followlinks=False):
        if name in ds:
            ds.remove(name)
            if remove_tree(Path(r) / name):
                gone.append(Path(r) / name)
    return gone


def run_tests_for_review(repo_dir: Path, sha: str, dest: Path, test_cmd: str = "", lock: Any = None, full_log: Path | None = None,
                         prepare: Any = None, timeout_s: int | None = None, wrap: list[str] | None = None,
                         extra_cmds: list[str] | None = None) -> str:
    """Runs the repository's tests on `sha` in a writable clone (tests may write scratch files, #163) with no secrets in the
    environment; returns «command / exit code / output tail» for the reviewer's prompt. Without `repo.test_cmd`:
    `python3 -m unittest discover -s <dir>` for every top-level directory that holds test_*.py files. `lock`: the
    cycle's repository lock, held only while the clone is copied (another lane may be merging into it); the tests
    themselves run outside it."""
    import shutil
    from contextlib import nullcontext
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with lock if lock is not None else nullcontext():
        gitops.git(repo_dir, "clone", "--quiet", "--no-hardlinks", "--no-checkout", str(repo_dir), str(dest))
    gitops.git(dest, "checkout", "--quiet", "--detach", sha)
    gitops.git(dest, "remote", "remove", "origin", check=False)
    if test_cmd:
        # `prepare(dest)` (27.11, team/nodecache.py): True = the copy got a ready node_modules, so the command runs without its install
        cmds = [nodecache.strip_install(test_cmd) if prepare is not None and prepare(dest) else test_cmd]
    else:
        dirs = sorted({p.relative_to(dest).parts[0] for p in dest.rglob("test_*.py")
                       if ".git" not in p.parts and len(p.relative_to(dest).parts) > 1})
        cmds = [f"python3 -m unittest discover -s {d}" for d in dirs]   # no -t: works without __init__.py
    if not cmds:
        return "(no tests found in the repository: no test_*.py files and no repo.test_cmd)"
    cmds += list(extra_cmds or [])                     # `cycle.heavy_tests`: the heavy tests, a command of their own after the suite
    env = {k: v for k, v in os.environ.items() if not k.startswith(SECRET_ENV_PREFIXES)}
    env.update({"TEAM_PUBLISH_DRY_RUN": "1", "PYTHONDONTWRITEBYTECODE": "1"})
    out, full = [], []
    for c in cmds:
        try:
            if wrap:                      # `cycle.heavy_runs.cpu_quota`: inside the slice all heavy runs share (team/heavy.py)
                cp = subprocess.run([*wrap, "sh", "-c", c], cwd=str(dest), capture_output=True, text=True, timeout=timeout_s or REVIEW_TEST_TIMEOUT_S,
                                    env=heavy_mod.scope_env(env))
            else:
                cp = subprocess.run(c, shell=True, cwd=str(dest), capture_output=True, text=True, timeout=timeout_s or REVIEW_TEST_TIMEOUT_S, env=env)
            text, code = (cp.stdout + "\n" + cp.stderr).strip(), cp.returncode
        except subprocess.TimeoutExpired:
            text, code = f"timed out after {timeout_s or REVIEW_TEST_TIMEOUT_S} s", "timeout"
        full.append(f"$ {c}\nexit code: {code}\n{text}")
        if len(text) > REVIEW_TEST_OUTPUT_CHARS:
            text = "… [head cut]\n" + text[-REVIEW_TEST_OUTPUT_CHARS:]
        out.append(f"$ {c}\nexit code: {code}\n{text}")
    if full_log is not None:                           # rework slice 6: the whole output, for `team-play unit --grep`
        try:
            full_log.parent.mkdir(parents=True, exist_ok=True)
            full_log.write_text("\n\n".join(full), encoding="utf-8")
        except OSError as exc:
            log.warning("full test output not kept in %s: %s", full_log, exc)
    return "\n\n".join(out)


def command_passed(report: str, cmd: str) -> bool:
    """`run_tests_for_review` output → did this one command run and exit with 0?"""
    m = re.search(r"^\$ " + re.escape(cmd) + r"\nexit code: (\S+)$", report or "", re.M)
    return bool(m) and m.group(1) == "0"


def tests_passed(report: str) -> bool:
    """`run_tests_for_review` output → did every command exit with 0? No command at all (no tests in the repository) counts
    as passed: there is nothing the change could break."""
    codes = re.findall(r"^exit code: (\S+)$", report or "", re.M)
    return all(c == "0" for c in codes)


def schema(name: str) -> dict[str, Any]:
    return json.loads((SCHEMAS / f"{name}.schema.json").read_text(encoding="utf-8"))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def shot_urls(t: dict[str, Any], base: str, max_pages: int) -> list[str]:
    """L-05 (new version): the pages of the site the TASK names — its scope, acceptance, problem, links — never the author's
    `how_to_verify` (the author chose what the reviewer looked at). The home page when the task names none."""
    host = re.sub(r"^https?://", "", base).split("/")[0]
    text = " ".join(str(x) for x in [t.get("scope"), t.get("acceptance"), t.get("problem"), t.get("links")] if x)
    urls: list[str] = []
    for u in re.findall(r"https?://[^\s'\"<>()\]]+", text):
        u = u.rstrip(".,;:")
        if re.sub(r"^https?://", "", u).split("/")[0] == host and u not in urls and "raw.githubusercontent" not in u:
            urls.append(u)
    return urls[:max_pages] or [base.rstrip("/") + "/"]


CANARY_EMPTY_REASON = "canary empty result"
CANARY_RESULT_DIRS = ("digests", "reviews", "observations", "backlog")   # reports and task results


def _canary_snapshot(pdir: Path) -> dict[str, str]:
    """relative path -> content hash of every non-blank file in the result directories."""
    import hashlib
    out: dict[str, str] = {}
    for d in CANARY_RESULT_DIRS:
        for f in sorted((pdir / d).rglob("*")) if (pdir / d).is_dir() else []:
            if f.is_file():
                data = f.read_bytes()
                if data.strip():
                    out[str(f.relative_to(pdir))] = hashlib.sha256(data).hexdigest()
    return out



def merged_code(t: dict[str, Any], sha: str) -> dict[str, Any]:
    """L-13 / Ч-3: the fate of the code after a merge — the list of every merge of the task, the newest last."""
    prev = [str(x) for x in ((t.get("code") or {}).get("merges") or []) if x]
    if not prev and (t.get("code") or {}).get("state") == CODE_MERGED and (t.get("code") or {}).get("sha"):
        prev = [str(t["code"]["sha"])]
    return {"state": CODE_MERGED, "sha": sha, "merges": prev + [sha]}


def engine_marked(path: Path, mark: str) -> bool:
    """Н-4: a text is the engine's when its FIRST line carries the engine's mark (the race package, 08.12); "" = any text."""
    if not mark:
        return True
    return mark in (_read_text(path).splitlines() or [""])[0]


def mark_fields(line: str) -> dict[str, str]:
    """The `key=value` fields of the engine's mark line (`<!-- race-review stem=… kind=retro day=… -->`)."""
    return dict(re.findall(r"(\w+)=([^\s>]+)", str(line or "")))


def _changed_since(path: Path, began: float | None) -> bool:
    """The file exists and was changed since `began` (BUSY_MTIME_SLACK_S of slack); a file that vanishes meanwhile is not."""
    try:
        mtime = path.stat().st_mtime
    except OSError:                                     # gone between the listing and the look (the seventh check)
        return False
    return began is None or mtime >= began - BUSY_MTIME_SLACK_S


def _first_line(text: str) -> str:
    return (str(text or "").splitlines() or [""])[0].strip()


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def run_group(argv: list[str], *, cwd: Path, env: dict[str, str], timeout_s: int, pidfile: Path | None = None) -> tuple[int, str]:
    """Run a command in its own process group (Н-2): on `timeout_s` the whole group gets SIGTERM, then SIGKILL after
    ENGINE_KILL_GRACE_S — a child the command left in the background does not outlive it. Returns (rc, stdout+stderr);
    rc = ENGINE_STOPPED when the dispatcher stopped it."""
    proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
    if pidfile is not None:
        try:
            pidfile.write_text(f"{proc.pid}\n", encoding="utf-8")       # the group's id is the pid: a new session
        except OSError:
            pass
    try:
        out, _ = proc.communicate(timeout=timeout_s)
        return proc.returncode, out or ""
    except subprocess.TimeoutExpired:
        log.warning("command over its %d s, stopping its process group %d: %s", timeout_s, proc.pid, " ".join(argv)[:200])
        return ENGINE_STOPPED, _stop_group(proc)
    except BaseException:
        _stop_group(proc)                                  # the dispatcher itself is stopping: the group goes with it
        raise
    finally:
        if pidfile is not None:
            pidfile.unlink(missing_ok=True)


def _stop_group(proc: "subprocess.Popen[str]") -> str:
    for sig, wait in ((signal.SIGTERM, ENGINE_KILL_GRACE_S), (signal.SIGKILL, ENGINE_KILL_GRACE_S)):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            break
        try:
            out, _ = proc.communicate(timeout=wait)
            try:
                os.killpg(proc.pid, signal.SIGKILL)       # the leader is gone; whatever of its group is still there goes now
            except (ProcessLookupError, PermissionError):
                pass
            return out or ""
        except subprocess.TimeoutExpired:
            continue
    return ""

class Cycle:
    def __init__(self, st: Settings, product: Product, runner: Runner | None, cycle_id: str, *, dry_run: bool = False,
                 engine_pass: bool = False):
        self.engine_pass = engine_pass                         # 09.12: the engine's own pass takes only the writer tasks of the engine
        self.st, self.p, self.runner, self.cycle_id, self.dry_run = st, product, runner, cycle_id, dry_run
        self.store = Store(product.dir)
        self.store.fast = bool(product.flow.fast_store)
        self.run_dir = product.runs_dir / cycle_id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.phases_done: list[str] = []
        self.n_runs = 0
        # parallel lanes (team/lanes.py): the executor, the repository lock, the live-host lock; what the lanes share in
        # this object is guarded here — the budget (cap reservations, `n_runs`) and the seats of the execute phase
        self.par = product.parallel
        self.lanes = lanes_mod.Lanes(self.par, product.slug, on_lane_exit=self.store.close_thread, on_working=self._task_mark,
                                     repo_lock_path=product.dir / REPO_LOCK_FILE)
        self.repo_lock = self.lanes.repo_lock                 # the product's clone: fetch, worktrees, merge, push, deploy
        self._budget_lock = threading.Lock()
        self._reserved: dict[str, float] = {}                 # run id -> the cap reserved for a run in flight
        self._seat_lock = threading.Lock()
        self._seat_running: dict[str, int] = {}               # seat key -> tasks being executed right now
        self._in_run = False                                  # True inside `run`: there the review lanes outlive their phase
        self._failed_phases: set[str] = set()                 # phases one of whose lanes raised
        self._tl = threading.local()                          # per thread: the run profile of its latest role_run
        # continuous work of the seats (owner 25.11, team/flow.py): refill inside the execute phase, the next cycle back to back
        self.flow = product.flow
        self._refill_deadline: float | None = None            # monotonic; set by a parallel execute phase with `cycle.flow.refill`
        self._refill_last: float | None = None                # monotonic; the latest moment refill may stay open for running reviews
        self._refill_closed: str | None = None                # why refill ended early in this cycle (logged once)
        self.canary_report: Path | None = None                # the report of this cycle's canary run (team/canary.py)
        self.canary_started: str | None = None                # ISO time the release that ran it began
        self._po_lock = threading.RLock()                      # one PO run at a time (the triage phase and `cut_after_design`)
        self._cuts = 0                                         # PO runs made inside this execute phase for merged documents
        self._drain = drain_mod.Watch(st, product.slug)   # a request to finish what runs and end (team/drain.py)
        self._drain_said = False
        self._plan_stop = ""                                   # `cycle.guards.plan_stop_drains`: the plan stop a run met in this cycle
        self._budget_out = ""                                  # `cycle.guards.budget_halt`: why the seats stopped taking tasks ("" = they have not);
                                                               # also `cycle.guards.auth_stop`: the login is refused (03.12)
        self.picks: dict[str, int] = {}                        # task → times a seat lane took it in this cycle (under `_seat_lock`)
        self._review_lock = threading.Lock()                   # `start_reviews`: one caller at a time decides which tasks get a review lane
        self._review_queued: set[str] = set()                  # tasks that got a review lane in this cycle
        self._live_commit: str | None = None                   # `cycle.review_waits_deploy`: the live build's commit, read once a cycle
        self._deploy_waits: set[str] = set()                   # tasks whose review waits for the live build (logged once a cycle)
        self._suite_mu = threading.Lock()                      # guards the two fields below
        self._suite_locks: dict[str, threading.Lock] = {}      # commit → the lock of the suite run on it
        self._suite_going = ""                                 # the commit a suite run is going on right now ("" = none)
        self._suite_lock = threading.Lock()                    # `batch_suite`: one run of the suite on a head at a time
        self._start_lock = threading.Lock()                    # `start_idle_seats`: one lane at a time looks for a seat without a lane
        self._dep_merged = merged_counts(product.dependencies_cfg)      # `cycle.dependencies.at_merge`: None = a dependency must be accepted
        self._retaken: dict[str, int] = {}                     # task → times it was picked again in this cycle (`retake_ok`; under `_seat_lock`)
        self._handled: dict[str, int] = {}                     # task → times a lane of this cycle ran it (`cycle.flow.retake`; under `_seat_lock`)
        self._early_lanes = 0                                  # seat lanes started before the first phase (`start_early_execute`)
        self._exec_ready = False                               # `execute_prepare` ran in this cycle
        self._exec_slots: dict[str, int] = {}                  # seats of this cycle (`execute_slots`)
        self._exec_used: dict[str, int] = {}                   # tasks each seat carried through in this cycle
        self._exec_seen: set[str] = set()                      # tasks a lane of this cycle has dealt with: not offered again in a later pass
        self._seat_lanes: dict[str, int] = {}                  # live lanes per seat (guarded by `_seat_lock`)
        self._refill_failures = 0                              # failed runs of this cycle that did not close refill (guarded by `_seat_lock`)
        self._not_started: list[dict[str, str]] = []           # tasks a lane of this cycle looked at and quietly did not start, with the reason
        self._role_median: dict[str, float | None] = {}       # role → median spend of a run (`cost_guard_cap`), read once per cycle
        self._taken: set[str] = set()                         # tasks handed to a seat lane in this pass of the execute phase (guarded by `_seat_lock`)
        self._not_done: set[str] = set()                      # tasks this cycle looked at and did not carry through: not «waiting work» for a chain
        self._batch_timer: threading.Timer | None = None      # `deploy.batch`: fires the batch when a merged commit has waited too long
        self.n_executed = 0                                   # tasks an execute lane carried through in this cycle
        self.n_refilled = 0                                   # of them taken beyond the seat's places, by refill

    @property
    def last_profile(self) -> dict[str, Any] | None:
        """Run profile of the calling thread's latest role_run (team/runprofile.py); lanes do not see each other's."""
        return getattr(self._tl, "profile", None)

    @last_profile.setter
    def last_profile(self, prof: dict[str, Any] | None) -> None:
        self._tl.profile = prof

    # ------------------------------------------------------------ guards

    def _task_mark(self, task_id: str, lane: str | None) -> None:
        """A lane took the task (label) or let go of it (None): kept in the store, where `team task move` of another
        process looks before it changes a task (team/lanes.py invariant 2, seen from outside the cycle)."""
        if lane is None:
            self.store.unmark_working(task_id)
        else:
            self.store.mark_working(task_id, lane)

    def draining(self) -> str | None:
        """A drain request stands (team/drain.py): nothing new is started in this cycle. Said once, as an event."""
        why = None if self.dry_run else self._drain()
        if not why and not self.dry_run and self.p.guards_cfg.get("stop_drains"):
            stop = self.stopped()             # `cycle.guards.stop_drains` (01.12): a STOP that came mid-cycle starts nothing new
            why = f"stopped ({stop})" if stop else None
        if not why and self._plan_stop:
            why = f"plan paused ({self._plan_stop})"
        if why and not self._drain_said:
            self._drain_said = True
            self.close_refill(f"drain requested ({why})")
            log.info("%s: drain requested (%s): no new task, review or phase is started; the runs in flight finish", self.p.slug, why)
            try:
                self.store.event("cycle.drain", self.cycle_id, "dispatcher", {"request": why, "in_flight": self.lanes.gate.at_work()})
            except Exception as exc:  # noqa: BLE001 — the event is for the record only
                log.debug("%s: cycle.drain event not written: %s", self.p.slug, exc)
        return why

    def stopped(self) -> str | None:
        from . import cadence
        return cadence.stop_reason(self.st, self.p)      # STOP files, `paused`, onboarding not finished — shared with `team cycle --due`

    def budget_ok(self, cap_run: float, reserved: float = 0.0) -> bool:
        """`reserved`: the caps of the runs in flight in the other lanes of this cycle — money that may still be spent."""
        spent, cap = self.store.spent_today(), self.p.daily_cap
        if spent + reserved + cap_run > cap + 1e-9:
            self.store.event("budget.stop", self.p.slug, "dispatcher", {"spent": round(spent, 3), "cap": cap, "run_cap": cap_run,
                                                                        **({"reserved": round(reserved, 3)} if reserved else {})})
            log.warning("%s: budget stop — spent $%.2f + reserved $%.2f + $%.2f > cap $%.2f", self.p.slug, spent, reserved, cap_run, cap)
            return False
        if spent > cap * float(self.st.budget.get("warn_share", 0.8)):
            log.warning("%s: spend $%.2f above %.0f%% of cap $%.2f", self.p.slug, spent, 100 * float(self.st.budget.get("warn_share", 0.8)), cap)
        return True

    # ------------------------------------------------------------ one role run

    def heavy_deny(self, role: str) -> list[str]:
        """`cycle.heavy_runs`: the permission rules this role's run is started with as denied ([] = none)."""
        cfg = self.p.heavy_runs_cfg
        kill = list(NAME_KILL_RULES) if self.p.guards_cfg["no_name_kill"] else []     # every role: any run with a shell can do it
        wcfg = writer_mod.settings(self.p) or {}
        if str(wcfg.get("engine_cmd") or "").strip():
            # С-4: the outside engine is started by the dispatcher only (one engine, the writer route) — never by a role
            kill += [str(x) for x in wcfg.get("engine_role_deny") or [] if str(x) not in kill]
        suite = self.whole_suite_rules(role)
        if not (cfg["deny"] or cfg["queue"]) or (cfg["roles"] and role not in cfg["roles"]):
            return kill + [r for r in suite if r not in kill]
        out = list(cfg["deny"]) + list(cfg["queue"]) + [k for k in kill if k not in cfg["deny"]]
        return out + [r for r in suite if r not in out]

    def whole_suite_rules(self, role: str) -> list[str]:
        """`cycle.test_budget.related_only` (04.12): the whole suite denied to the role, not only asked of it in words —
        ai-battles 04.12, T-1489 and T-1543 each ran `team-heavy npm test` (15 min, 4–5 vitest workers on a server at load
        33 on 8 cores) with «RUN ONLY THE TESTS OF WHAT YOU TOUCHED — NEVER THE WHOLE SUITE» in their prompt. The test parts
        of the product's `test_cmd` (not its build) and `npm test` / `npm run test`, directly and through `team-heavy`."""
        tb = self.p.test_budget_cfg
        if not (tb["related_only"] and role in tb["roles"] and self.p.test_cmd):
            return []
        parts = [x.strip() for x in re.split(r"&&|;|\|\|", self.p.test_cmd) if "test" in x and x.strip()]
        cmds = list(dict.fromkeys(parts + ["npm test", "npm run test"]))
        return [r for c in cmds for r in (f"Bash({c})", f"Bash({c}:*)", f"Bash(team-heavy {c})", f"Bash(team-heavy {c}:*)")]

    def heavy_prompt(self, role: str) -> str:
        """The block of the role's request about heavy runs ("" = the rule does not apply to this role)."""
        cfg = self.p.heavy_runs_cfg
        if not self.heavy_deny(role):
            return ""
        if role in NO_SHELL_ROLES:
            # 28.11, found on the toy product with real roles: the game designer was told «heavy commands go through team-heavy»,
            # typed it twice, got «This command requires approval», answered needs_context, and the PO closed the task
            return NO_SHELL_HEAVY_PROMPT if (cfg["queue"] or cfg["deny"]) and (not cfg["roles"] or role in cfg["roles"]) else ""
        out = NAME_KILL_PROMPT if self.p.guards_cfg["no_name_kill"] else ""
        if cfg["roles"] and role not in cfg["roles"]:
            return out
        if cfg["deny"]:
            out += HEAVY_RUNS_PROMPT.format(rules="\n".join(f"- `{d}`" for d in cfg["deny"]))
        if cfg["queue"]:
            lim = int(cfg["call_limit_s"])
            how = HEAVY_HOW_CALL.format(lim=f"{lim // 60} minutes" if lim >= 120 and lim % 60 == 0 else f"{lim} seconds") if lim else HEAVY_HOW_OLD
            out += HEAVY_QUEUE_PROMPT.format(rules="\n".join(f"- `{d}`" for d in cfg["queue"]), wait=max(1, int(cfg["wait_s"]) // 60), slots=int(cfg["slots"]), how=how,
                                             busy=HEAVY_BUSY_RUN if cfg["busy"] == "run" else HEAVY_BUSY_REFUSE)
        return out

    def test_budget_prompt(self, role: str) -> str:
        """`cycle.test_budget`: the block that tells a role how often it may run the WHOLE test suite ("" = no rule)."""
        cfg = self.p.test_budget_cfg
        if cfg["related_only"] and role in cfg["roles"] and self.p.test_cmd:
            e2e_map = self.p.e2e_tests_cfg["map"]
            return RELATED_ONLY_PROMPT.format(cmd=self.p.test_cmd) + (E2E_MAP_PROMPT.format(map=e2e_map) if e2e_map else "")
        n = int(cfg["full_runs"])
        if n <= 0 or role not in cfg["roles"] or not self.p.test_cmd:
            return ""
        return TEST_BUDGET_PROMPT.format(n=n, times="once" if n == 1 else f"{n} times", cmd=self.p.test_cmd)

    def heavy_env(self) -> dict[str, str]:
        cfg = self.p.heavy_runs_cfg
        if not cfg["queue"]:
            return {}
        return {"TEAM_HEAVY_LOCK": str(self.st.data_dir / "locks" / "heavy.lock"), "TEAM_HEAVY_NICE": str(cfg["nice"]), "TEAM_HEAVY_WAIT_S": str(cfg["wait_s"]),
                "TEAM_HEAVY_SLOTS": str(cfg["slots"]), "TEAM_HEAVY_BUSY": str(cfg["busy"]),
                **({"TEAM_HEAVY_CPU_QUOTA": str(cfg["cpu_quota"])} if cfg["cpu_quota"] else {}),
                **({"TEAM_HEAVY_CPU_WEIGHT": str(cfg["cpu_weight"])} if cfg["cpu_quota"] and cfg["cpu_weight"] else {}),
                **({"TEAM_HEAVY_PRIORITY": json.dumps(cfg["priority"]), "TEAM_HEAVY_PRIORITY_WEIGHT": str(cfg["priority_weight"]),
                    "TEAM_HEAVY_PRIORITY_SLOTS": str(cfg["priority_slots"])} if cfg["priority"] and cfg["priority_weight"] else {}),
                **({"TEAM_HEAVY_MEMORY_MAX_MB": str(cfg["memory_max_mb"])} if cfg["memory_max_mb"] else {}),
                **({"TEAM_HEAVY_MEM_MIN_MB": str(cfg["mem_min_mb"]), "TEAM_HEAVY_MEM_WAIT_S": str(cfg["mem_wait_s"])} if cfg["mem_min_mb"] else {}),
                **({"TEAM_HEAVY_CALL_LIMIT_S": str(cfg["call_limit_s"])} if cfg["call_limit_s"] else {}),
                **({"TEAM_HEAVY_RUN_NAMED": "1"} if self.p.guards_cfg["end_run_tree"] else {})}

    def suite_tests(self, sha: str, dest: Path, full_log: Path | None = None) -> str:
        """`run_tests_for_review` for this product — in one of the server's places for heavy runs when the product queues
        heavy runs (`cycle.heavy_runs.queue`): the dispatcher's own test runs then count in the same total as the roles'.
        A place that does not come free within the tests' own time limit: the run goes all the same (a review is never
        left without its tests)."""
        cfg = self.p.heavy_runs_cfg
        fh = None
        if cfg["queue"] and not self.dry_run:
            t0 = time.monotonic()
            fh = heavy_mod.take_slot(str(self.st.data_dir / "locks" / "heavy.lock"), int(cfg["slots"]), float(self.review_tests_timeout()))
            waited = time.monotonic() - t0
            if waited >= 5:
                log.info("%s: the test run on %s waited %.0fs for a place among the heavy runs%s", self.p.slug, sha[:12], waited,
                         "" if fh is not None else " and goes without one")
        wrap: list[str] = []
        if cfg["cpu_quota"] and not self.dry_run:
            wrap, why = heavy_mod.scope_prefix(int(cfg["cpu_quota"]), weight=int(cfg["cpu_weight"]))     # the dispatcher's own suite shares the limit of the heavy runs
            if not wrap:
                log.warning("%s: the test run on %s goes outside the shared processor limit: %s", self.p.slug, sha[:12], why)
        heavy, why = self.heavy_tests_for(sha)
        e2e = self.e2e_tests_for(sha)
        extras = ([("heavy", heavy, why)] if heavy else []) + [e for e in e2e if e[1]]
        try:
            report = run_tests_for_review(self.p.repo_dir, sha, dest, self.p.test_cmd, lock=self.repo_lock, prepare=self.seed_node_modules,
                                          timeout_s=self.review_tests_timeout(), full_log=full_log, wrap=wrap,
                                          extra_cmds=[c for _, c, _ in extras] or None)
        finally:
            if fh is not None:
                fh.close()
        if heavy:
            ok = command_passed(report, heavy)
            self.store.event("review.heavy_tests", sha[:12], "dispatcher", {"why": why[:200], "passed": ok})
            log.info("%s: the heavy tests ran on %s (%s): %s", self.p.slug, sha[:12], why, "green" if ok else "RED")
        elif self.p.heavy_tests_cfg["cmd"]:
            log.info("%s: the heavy tests are not run on %s: %s", self.p.slug, sha[:12], why)
        for kind, cmd, w in e2e:
            if cmd:
                ok = command_passed(report, cmd)
                self.store.event("review.e2e_tests", sha[:12], "dispatcher", {"kind": kind, "why": w[:200], "passed": ok})
                log.info("%s: %s ran on %s (%s): %s", self.p.slug, kind, sha[:12], w, "green" if ok else "RED")
            elif w != "off":
                log.info("%s: %s is not run on %s: %s", self.p.slug, kind, sha[:12], w)
        self.extra_tests_record(extras, report, sha)
        return report

    def extra_tests_file(self, kind: str) -> Path:
        """The record of the last green run of one command apart from the suite: heavy.json, e2e_smoke.json, e2e_full.json."""
        return self.st.data_dir / "cache" / "suite" / self.p.slug / f"{kind}.json"

    def heavy_tests_file(self) -> Path:
        return self.extra_tests_file("heavy")

    def extra_tests_mark(self, kind: str, sha: str, at: datetime | None = None) -> None:
        f = self.extra_tests_file(kind)
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps({"sha": sha, "at": (at or _now()).isoformat()}), encoding="utf-8")
        tmp.replace(f)

    def heavy_tests_mark(self, sha: str) -> None:
        self.extra_tests_mark("heavy", sha)

    def extra_tests_record(self, extras: list[tuple[str, str, str]], report: str, sha: str) -> None:
        """Marks every extra command of this suite run that exited with 0 — each on its own: a red night run does not
        cost the smoke its record."""
        for kind, cmd, _ in extras:
            if cmd and command_passed(report, cmd):
                self.extra_tests_mark(kind, sha)

    def _script_missing(self, cmd: str, sha: str) -> str:
        """"" when `cmd` is not `npm run <script>` or the commit's package.json has that script; else why not."""
        m = re.match(r"^npm run ([\w:.-]+)", cmd)
        if not m:
            return ""
        try:
            scripts = json.loads(gitops.git(self.p.repo_dir, "show", f"{sha}:package.json", check=False) or "{}").get("scripts") or {}
        except ValueError:
            scripts = {}
        return "" if m.group(1) in scripts else f"package.json at {sha[:12]} has no script {m.group(1)}"

    def _last_green(self, kind: str) -> tuple[str, datetime | None]:
        try:
            rec = json.loads(self.extra_tests_file(kind).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return "", None
        return str(rec.get("sha") or ""), parse_ts(rec.get("at"))

    def _changed_since(self, kind: str, sha: str, paths: list[str], name: str, what: str) -> tuple[bool, str]:
        """(True, why) when the merges since the last green run of `kind` touched `paths` or that run is not in the history."""
        last, _ = self._last_green(kind)
        if not last:
            return True, f"no green {name} run on record"
        if not gitops.is_ancestor(self.p.repo_dir, last, sha):
            return True, f"the last green {name} run ({last[:12]}) is not in the history of {sha[:12]}"
        changed = [f for f in gitops.git(self.p.repo_dir, "diff", "--name-only", f"{last}..{sha}", check=False).splitlines() if f.strip()]
        hit = [f for f in changed if writer_mod.matches(f, list(paths))]
        if hit:
            return True, f"{len(hit)} file(s) of {what} changed since {last[:12]}: {', '.join(hit[:3])}"
        return False, f"nothing of {what} changed since {last[:12]} ({len(changed)} file(s) changed)"

    def heavy_tests_for(self, sha: str) -> tuple[str, str]:
        """`cycle.heavy_tests`: (the command to add to this suite run, why) — ("", why not). Added when the merges since the
        last green heavy run touched `paths`, when that run is older than `every_h` hours, or when there was none; never
        when the commit's package.json has no such script (the product has not split its tests yet)."""
        cfg = self.p.heavy_tests_cfg
        cmd = str(cfg["cmd"])
        if not cmd:
            return "", "off"
        missing = self._script_missing(cmd, sha)
        if missing:
            return "", missing
        last, at = self._last_green("heavy")
        if not last and at is None:
            return cmd, "no green heavy run on record"
        if at is None or (_now() - at).total_seconds() >= float(cfg["every_h"]) * 3600:
            return cmd, f"the last green heavy run is older than {cfg['every_h']:g} h"
        hit, why = self._changed_since("heavy", sha, list(cfg["paths"]), "heavy", "heavy_tests.paths")
        return (cmd if hit else ""), why

    def e2e_tests_for(self, sha: str, now: datetime | None = None) -> list[tuple[str, str, str]]:
        """`cycle.e2e_tests`: [(kind, command or "", why)] for "e2e_smoke" and "e2e_full" — the browser commands to add to this
        suite run on the head. Smoke: the merges since its last green run touched `smoke_paths`, or there was none. Full:
        its last green run is older than `every_h` hours and the hour is inside `hours_utc`."""
        cfg = self.p.e2e_tests_cfg
        now = now or _now()
        out: list[tuple[str, str, str]] = []
        cmd = str(cfg["smoke_cmd"])
        if not cmd:
            out.append(("e2e_smoke", "", "off"))
        elif (missing := self._script_missing(cmd, sha)):
            out.append(("e2e_smoke", "", missing))
        else:
            hit, why = self._changed_since("e2e_smoke", sha, list(cfg["smoke_paths"]), "smoke", "e2e_tests.smoke_paths")
            out.append(("e2e_smoke", cmd if hit else "", why))
        cmd = str(cfg["full_cmd"])
        hours = list(cfg["hours_utc"])
        if not cmd:
            out.append(("e2e_full", "", "off"))
        elif (missing := self._script_missing(cmd, sha)):
            out.append(("e2e_full", "", missing))
        elif hours and not (hours[0] <= now.hour < hours[1] if hours[0] < hours[1] else (now.hour >= hours[0] or now.hour < hours[1])):
            out.append(("e2e_full", "", f"the hour {now.hour} UTC is outside {hours[0]}..{hours[1]}"))
        else:
            _, at = self._last_green("e2e_full")
            if at is None:
                out.append(("e2e_full", cmd, "no green full browser run on record"))
            elif (now - at).total_seconds() >= float(cfg["every_h"]) * 3600:
                out.append(("e2e_full", cmd, f"the last green full browser run is older than {cfg['every_h']:g} h"))
            else:
                out.append(("e2e_full", "", f"the last green full browser run was at {at.isoformat()[:16]}"))
        return out

    def run_scope(self, run_id: str, env: dict[str, str] | None) -> tuple[str, dict[str, Any], dict[str, str] | None]:
        """`cycle.isolation`: (the unit of this run, what to pass to the runner, the run's environment). The run starts as
        its own scope in the roles' slice; `team-heavy` names its scopes after the run (TEAM_RUN_UNIT), so one `stop`
        ends them all. Where the scope cannot be made the run starts as before, with a line that says why."""
        cfg = self.p.isolation_cfg
        unit = heavy_mod.unit_name(run_id)
        props = [f"MemoryMax={int(cfg['memory_max_mb'])}M"] if int(cfg["memory_max_mb"]) > 0 else []
        try:
            prefix, why = heavy_mod.run_scope_prefix(unit, props)
        except Exception as exc:  # noqa: BLE001 — isolation that cannot be set up must never cost a run
            prefix, why = [], str(exc)[:200]
        if not prefix:
            log.warning("%s: run %s starts outside its own scope: %s", self.p.slug, run_id, why)
            self.store.event("run.not_isolated", run_id, "dispatcher", {"why": why[:200]})
            return "", {}, env
        return unit, {"argv_prefix": prefix}, {**heavy_mod.scope_env(env or {}), "TEAM_RUN_UNIT": unit}

    def heavy_cpu_limit(self) -> bool | None:
        """`cycle.heavy_runs.cpu_quota`: keep the slice of the heavy runs at its quota and try a start in it; the result is
        one event per cycle (`heavy.cpu_limit`), so a server where the limit does not work says so instead of running
        without it in silence. None = the setting is off. Never raises."""
        quota = int(self.p.heavy_runs_cfg["cpu_quota"])
        iso = self.p.isolation_cfg
        if iso["enabled"]:                        # the roles' slice against the heavy runs' slice: weights, not nice
            for name, w in ((heavy_mod.ROLES_SLICE, iso["roles_weight"]), (heavy_mod.SLICE, iso["heavy_weight"])):
                bad = heavy_mod.set_slice_weight(name, int(w))
                if bad:
                    log.warning("%s: %s: %s", self.p.slug, name, bad)
        mem = int(self.p.heavy_runs_cfg["slice_memory_max_mb"])
        if mem and not self.dry_run:                 # 01.12: all heavy runs together, so they cannot take the server's memory
            bad = heavy_mod.set_slice_memory(mem)
            self.store.event("heavy.memory_limit", self.cycle_id, "dispatcher", {"ok": not bad, "max_mb": mem, "why": bad[:200]})
            log.log(logging.WARNING if bad else logging.INFO, "%s: memory of the heavy runs together: %d MB — %s", self.p.slug, mem,
                    f"NOT in use: {bad}" if bad else "in use")
        if not quota:
            return None
        try:
            why = heavy_mod.set_slice_quota(quota)
            if not why:
                why = heavy_mod.scope_prefix(quota)[1]
        except Exception as exc:  # noqa: BLE001 — a limit that cannot be set must never cost a cycle
            why = str(exc)[:200]
        self.store.event("heavy.cpu_limit", self.cycle_id, "dispatcher", {"ok": not why, "quota": quota, "slice": heavy_mod.SLICE, "why": why[:200]})
        log.log(logging.WARNING if why else logging.INFO, "%s: shared processor limit of the heavy runs: %s%% of a core in %s — %s", self.p.slug,
                quota, heavy_mod.SLICE, f"NOT in use: {why}" if why else "in use")
        return not why

    def reap_orphans(self) -> int:
        """`cycle.guards.reap_orphans`: end the processes whose working folder is a folder of this product's work directory
        that no longer exists — what a run left behind when its worktree was removed (a test runner started in the
        background, a server). The caller holds the product lock; a process of a live run sits in a folder that exists.
        Linux only (reads /proc); returns how many were signalled. Never raises."""
        if not self.p.guards_cfg["reap_orphans"] or self.dry_run:
            return 0
        n = 0
        for pid in orphan_pids(str(self.p.work_dir.resolve())):
            if pid == os.getpid():
                continue
            try:
                os.kill(pid, signal.SIGTERM)
                n += 1
            except OSError:
                continue
        if n:
            self.store.event("workdir.orphans", self.cycle_id, "dispatcher", {"ended": n})
            log.warning("%s: %d process(es) left in deleted work folders were ended", self.p.slug, n)
        return n

    def role_run(self, role: str, prompt: str, schema_name: str | None, *, cwd: Path, label: str, cap: float | None = None,
                 allowed_tools: list[str] | None = None, env_extra: dict[str, str] | None = None,
                 max_turns: int | None = None, model: str | None = None, schema_obj: dict[str, Any] | None = None,
                 resume: tuple[str, float] | None = None) -> RunResult | None:
        """`resume` = (session id, what that session has cost so far): the run continues that CLI session (Runner.run)."""
        self._tl.run_ok = False                                     # until a run really finished well (read by `seat_lane` for refill)
        if self.runner is None:
            log.error("no runner: %s skipped", label)
            return None
        from . import billing
        stop = billing.paused(self.st)                              # owner 04.11: shared $100/day cap, plan + credits state
        if stop:
            self.store.event("budget.stop", self.p.slug, "dispatcher", {"reason": stop, "label": label})
            log.warning("%s: %s skipped: %s", self.p.slug, label, stop)
            if self.p.guards_cfg.get("plan_stop_drains") and not self.dry_run and not self._plan_stop:
                self._plan_stop = stop                              # the cycle ends; the next one after the reset starts fresh
                self.draining()
            return None
        run_id = f"{self.cycle_id}-{label}"
        auth_on = bool(self.p.guards_cfg["auth_stop"]) and not self.dry_run
        if auth_on:                                                 # 03.12: the login refused → one probe run per interval
            why = authstop.gate(self.st.data_dir, int(self.p.guards_cfg["auth_probe_min"]), run_id)
            if why:
                self.store.event("auth.skip", self.p.slug, "dispatcher", {"label": label, "reason": why})
                log.warning("%s: %s skipped: %s", self.p.slug, label, why)
                self.auth_out(why)
                return None
        with self._budget_lock:
            # Reserve before the run starts (team/lanes.py invariant 7): the caps of the runs in flight count as spent, so
            # N lanes starting together cannot each see the same «remaining» and overshoot the daily cap between them.
            reserved = sum(self._reserved.values())
            cap = float(cap or self.st.budget["max_usd_per_run"])
            own = self.p.run_cap(role)                                  # owner 23.11: the cap of one run follows the role's model
            if own is not None:
                log.info("%s: run %s: cap of one %s run $%.2f (%s) instead of $%.2f", self.p.slug, run_id, role, own[0], own[1], cap)
                cap = own[0]
            credit_left = billing.remaining_today(self.st)             # None inside the subscription
            remaining = self.p.daily_cap - self.store.spent_today() - reserved
            if credit_left is not None:
                remaining = min(remaining, credit_left - reserved)
            cap = min(cap, remaining)                                   # a run may use what is left of the day
            guards = self.p.guards_cfg                                  # rework slice 4: off by default
            guard_cap = self.cost_guard_cap(role, guards) if guards["cost"] else None
            guarded = guard_cap is not None and guard_cap < cap
            if guarded:
                log.info("%s: run %s: cost guard caps the %s run at $%.2f instead of $%.2f", self.p.slug, run_id, role, guard_cap, cap)
                cap = guard_cap
            if cap < float(self.st.budget.get("min_usd_per_run", 0.3)) or not self.budget_ok(cap, reserved):
                if cap < float(self.st.budget.get("min_usd_per_run", 0.3)):
                    self.store.event("budget.stop", self.p.slug, "dispatcher", {"remaining": round(remaining, 3), "cap": self.p.daily_cap,
                                                                                **({"reserved": round(reserved, 3)} if reserved else {})})
                    if (guards["budget_halt"] and not reserved and remaining < float(self.st.budget.get("min_usd_per_run", 0.3))
                            and not self._budget_out):
                        # nothing is in flight that could come in under its cap: the day is over for this product
                        self._budget_out = f"the day's budget is used up (${max(0.0, remaining):.2f} left of ${self.p.daily_cap:.2f})"
                        log.info("%s: %s — the seats take no further task in this cycle", self.p.slug, self._budget_out)
                        self.close_refill(self._budget_out)
                return None
            if self.dry_run:
                log.info("[dry-run] would run %s (%s): prompt %d chars", role, label, len(prompt))
                return None
            self.n_runs += 1
            self._reserved[run_id] = cap
            if reserved:
                log.info("%s: run %s reserves $%.2f; $%.2f more is reserved by %d run(s) in flight", self.p.slug, run_id, cap, reserved,
                         len(self._reserved) - 1)
        rr: RunResult | None = None
        cost = 0.0
        try:
            deny = self.heavy_deny(role)
            if deny:
                prompt += self.heavy_prompt(role)
            prompt += self.test_budget_prompt(role)
            rd = self.run_dir / label
            rd.mkdir(parents=True, exist_ok=True)
            (rd / "prompt.md").write_text(prompt, encoding="utf-8")
            env = {"TEAM_USER_AGENT": f"agent-team/{run_id} ({role}; {self.p.slug})", "TEAM_ALLOWED_HOSTS": self._allowed_hosts(role),
                   "TEAM_TRACE_FILE": str(rd / "fetch.jsonl"), "TEAM_PRODUCT": self.p.slug, "TEAM_RUN_ID": run_id,
                   "PATH": f"{self._bin_dir()}{os.pathsep}{os.environ.get('PATH', '')}", **(self.heavy_env() if deny else {}), **(env_extra or {})}
            model = model or (self.p.raw.get("models") or {}).get(role)   # explicit override (series editing), else product.yaml per role
            limits = self.p.run_limits(role)                              # owner 21.11: the time budget is per role and per product
            with self.lanes.run_slot(label):                              # a lane holds its slot already; the main thread takes one here
                log.info("%s: run %s time budget: timeout %ds (%s), inactivity %ds (%s)", self.p.slug, run_id, limits["timeout_s"],
                         limits["source"]["timeout_s"], limits["inactivity_s"], limits["source"]["inactivity_s"])
                unit, iso = "", {}
                if self.p.isolation_cfg["enabled"] and not self.dry_run:
                    unit, iso, env = self.run_scope(run_id, env)
                tree = bool(self.p.guards_cfg["end_run_tree"]) and not self.dry_run
                try:
                    rr = self.runner.run(role, prompt, schema_obj or (schema(schema_name) if schema_name else None), max_usd=cap, cwd=cwd, model=str(model) if model else None,
                                         allowed_tools=allowed_tools, env_extra=env, run_dir=rd, run_id=run_id, max_turns=max_turns or limits.get("max_turns"),
                                         timeout_s=int(limits["timeout_s"]), inactivity_s=int(limits["inactivity_s"]), **({"disallowed_tools": deny} if deny else {}),
                                         **({"loop_repeats": int(guards["loop_repeats"])} if guards["loop"] else {}), **iso,
                                         **({"resume": resume[0], "resume_cost": float(resume[1])} if resume else {}),
                                         **({"end_group": True} if tree else {}))
                finally:
                    if unit:                      # whatever the run left behind — a server, a test runner, its heavy runs — ends with it
                        why = heavy_mod.stop_units(f"{unit}*")
                        if why:
                            log.warning("%s: run %s: what it left behind was not ended: %s", self.p.slug, run_id, why)
                    if tree:                      # `cycle.guards.end_run_tree` (01.12): the heavy runs of this run end with it
                        why = heavy_mod.stop_units(f"{heavy_mod.heavy_unit_prefix(run_id)}*")
                        if why:
                            log.warning("%s: run %s: its heavy runs were not ended: %s", self.p.slug, run_id, why)
        finally:
            with self._budget_lock:                                       # the spend is booked and the reservation dropped in one step
                if rr is not None:
                    cost = rr.cost_usd if rr.cost_usd is not None else float(self.st.budget["unknown_cost_reserve_usd"])
                    if auth_on and rr.cost_usd is None and not rr.ok and authstop.is_auth_error(rr.error):
                        cost = 0.0                                # refused at the login: nothing was spent (03.12: booked $0.50 each)
                    self.store.book_spend(run_id, role, cost, rr.cost_usd is not None)
                self._reserved.pop(run_id, None)
        for kind in billing.observe(self.st, rr.limit_info, run_id, notify=billing.owner_notify(), cost=cost,
                                    model=model or flow_mod.role_models(self.st, self.p.raw, [role])[0]):
            self.store.event(f"billing.{kind}", self.p.slug, "dispatcher", {"run": run_id, "line": billing.status_line(self.st)})
        rec = {"run_id": run_id, "role": role, "ok": rr.ok, "error": rr.error, "cost_usd": cost, "cost_reported": rr.cost_usd is not None,
               "num_turns": rr.num_turns, "duration_s": round(rr.duration_s, 1), "session_id": rr.session_id,
               "denials": rr.denials, "structured": rr.structured, "finished": utcnow(),
               "limits": limits, "killed": killed_kind(rr), "profile": self.profile_run(rr, role, run_id, limits),
               "lane": lanes_mod.current_lane() or "main"}
        (rd / "run.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        self.store.event("run", run_id, role, {"ok": rr.ok, "cost": round(cost, 3), "turns": rr.num_turns, "error": (rr.error or "")[:200]})
        if killed_kind(rr) == KILLED_LOOP:                                # both go to the friction register (team/friction.py)
            self.store.event(RUN_LOOP_EVENT, run_id, role, {"what": str(rr.error or "")[:300], "duration_s": round(rr.duration_s, 1)})
        elif guarded and not rr.ok and over_budget(rr):
            self.store.event(RUN_COST_EVENT, run_id, role, {"cap": round(cap, 3), "median": self._role_median.get(role),
                                                            "factor": guards["cost_factor"], "cost": round(cost, 3)})
            log.warning("%s: run %s stopped by the cost guard at $%.2f (%s × the role's median $%s)", self.p.slug, run_id, cap,
                        guards["cost_factor"], self._role_median.get(role))
        self._tl.run_ok = bool(rr.ok)
        self._tl.run_error = rr.error
        if auth_on and self.auth_outcome(rr, run_id, label):
            return None                       # like a run over the budget: the caller puts its task back, no attempt counted
        return rr

    def auth_outcome(self, rr: RunResult, run_id: str, label: str) -> bool:
        """`cycle.guards.auth_stop`, after a run: True = it was refused by the login (the flag is set, the owner is told
        the first time); a run that got through clears the flag and tells the owner the login is back."""
        if not rr.ok and authstop.is_auth_error(rr.error):
            first = authstop.mark_down(self.st.data_dir, run_id, str(rr.error))
            self.store.event("auth.down", self.p.slug, "dispatcher", {"run": run_id, "error": str(rr.error)[:200], "first": first})
            self.auth_out("the Claude login is refused (401)")
            if first:
                self.tell_owner(f"agent-team: вход Claude на сервере не принимается (401, прогон {run_id}). Все прогоны всех продуктов "
                                f"остановлены, пробный прогон раз в {self.p.guards_cfg['auth_probe_min']} мин. Нужен повторный вход "
                                f"на сервере (токен в .env или claude login).")
            return True
        if rr.ok or rr.raw is not None:            # the CLI got an answer from the service: the login works
            was = authstop.mark_up(self.st.data_dir, run_id)
            if was is not None:
                self.store.event("auth.up", self.p.slug, "dispatcher", {"run": run_id, "since": was.get("since"), "failures": was.get("failures")})
                self.tell_owner(f"agent-team: вход Claude на сервере снова работает (прогон {run_id}); не работал с {was.get('since')}, "
                                f"отказано прогонов: {was.get('failures')}.")
        return False

    def auth_out(self, why: str) -> None:
        """The seats take no further task in this cycle: each would only walk ready → in_progress → ready (03.12 18:35,
        ai-battles: 12 picks, 0 runs carried, the canary red). Refill closes, too."""
        with self._budget_lock:
            if not self._budget_out:
                self._budget_out = why
                log.info("%s: %s — the seats take no further task in this cycle", self.p.slug, why)
        self.close_refill(why)

    def cost_guard_cap(self, role: str, guards: dict[str, Any] | None = None) -> float | None:
        """`cycle.guards.cost`: the most one run of `role` may spend — `cost_factor` × the median of the role's runs of
        the last `cost_days` days (the `spend` table), never below `cost_floor_usd`. None while the role has fewer than
        `cost_min_runs` runs there: no median, no guard. The median is read once per cycle and role."""
        g = guards or self.p.guards_cfg
        if role not in self._role_median:
            since = (_now() - timedelta(days=int(g["cost_days"]))).isoformat(timespec="seconds")
            rows = [float(r[0]) for r in self.store.db.execute("SELECT usd FROM spend WHERE role = ? AND ts >= ? AND reported = 1 AND usd > 0",
                                                                 (role, since)).fetchall()]
            self._role_median[role] = round(statistics.median(rows), 4) if len(rows) >= int(g["cost_min_runs"]) else None
        med = self._role_median[role]
        return None if med is None else max(float(g["cost_floor_usd"]), float(g["cost_factor"]) * med)

    def profile_run(self, rr: RunResult, role: str, run_id: str, limits: dict[str, Any]) -> dict[str, Any] | None:
        """Where the run's time went (team/runprofile.py): computed from the events of every run and kept in run.json; a
        run longer than `run_profile.event_min_s` or stopped by a limit also gets the compact `run.profile` event the PO
        prompt and the report read. No model call; a failure here never fails the run."""
        self.last_profile = None
        cfg = runprofile.settings_for(self.p)
        if not cfg.get("enabled", True):
            return None
        try:
            prof = runprofile.build(list(getattr(rr, "events", None) or []), wall_s=float(rr.duration_s or 0.0),
                                    started=float(getattr(rr, "started", 0.0) or 0.0) or None, killed=killed_kind(rr),
                                    limit_s=int(limits["timeout_s"]), cfg=cfg)
            if runprofile.worth_event(prof, cfg):
                self.store.event(runprofile.RUN_EVENT, run_id, role, runprofile.event_detail(prof, role=role, run_id=run_id))
        except Exception as exc:  # noqa: BLE001
            log.warning("%s: run profile of %s failed: %s", self.p.slug, run_id, exc)
            return None
        self.last_profile = prof
        return prof

    def _allowed_hosts(self, role: str | None = None) -> str:
        """Hosts team-fetch may open for a run: the product site, product extra_hosts, the publishing channels, and the
        per-role list from team.yaml `fetch.extra_hosts_by_role` (03.11: the reviewer reads repo-only deliverables on
        raw.githubusercontent.com; without this every such review was denied_permission and stayed inconclusive)."""
        hosts = [self.p.host] if self.p.host else []
        hosts += [str(h) for h in self.p.raw.get("extra_hosts") or []]
        hosts += ["bsky.app", "t.me", "dev.to"]
        by_role = (self.st.raw.get("fetch") or {}).get("extra_hosts_by_role") or {}
        if role:
            hosts += [str(h) for h in by_role.get(role) or []]
        return ",".join(dict.fromkeys(h for h in hosts if h))

    def _bin_dir(self) -> Path:
        return self.st.root / "bin"

    # ------------------------------------------------------------ phases

    def run(self, phases: list[str] | None = None) -> dict[str, Any]:
        self.store.cycle_start(self.cycle_id)
        self.store.clear_working()                # the caller holds the product lock: a mark found now is of a cycle that died
        reason = self.stopped()
        if reason:
            log.warning("%s: stopped (%s)", self.p.slug, reason)
            self.store.event("cycle.stopped", self.cycle_id, "dispatcher", reason)
            return {"stopped": reason}
        if not self.dry_run:
            from . import codegate              # the checkout moved outside update-code.sh: said aloud, the cycle goes on
            codegate.check(self.st, self.p.slug, self.store.event, self.tell_owner)
            self.heavy_cpu_limit()
        t0 = time.time()
        log.debug("%s cycle %s: lanes %s", self.p.slug, self.cycle_id, self.par.describe())      # `team status` shows the same line
        self._in_run = True
        self._sched0 = firstcycle.sched_wait()    # the check of the cycle compares it with the end: was the dispatcher itself starved
        with testworkers.applied(testworkers.env_for(self.st.raw.get("cycle"), self.p.raw, self.par.max_runs, self.p.slug), self.p.slug):
            return self._run_phases(phases, t0)

    def _run_phases(self, phases: list[str] | None, t0: float) -> dict[str, Any]:
        try:
            if "execute" in (phases or PHASES):
                try:
                    self.start_early_execute()    # `cycle.flow.early_execute`: the seats begin beside collect and triage
                except Exception as exc:  # noqa: BLE001 — the phases go on in their order; the execute phase starts the seats itself
                    log.exception("%s: early start of the seats failed: %s", self.p.slug, exc)
            self.ping_owner_questions()           # a question asked between the cycles (the operator, onboarding)
            for ph in phases or PHASES:
                if self.draining():
                    break                         # the phases that are left would start new runs; `finish_lanes` waits for the ones going
                try:
                    getattr(self, f"phase_{ph}")()
                    self.phases_done.append(ph)
                    self.ping_owner_questions()   # … and one a phase of this cycle asked
                except Exception as exc:  # noqa: BLE001 — one phase failing must not kill the cycle
                    log.exception("%s: phase %s failed: %s", self.p.slug, ph, exc)
                    self.store.event("phase.error", ph, "dispatcher", str(exc)[:500])
                if self.stopped():
                    break
        finally:
            # lanes still in flight (the reviews, when the execute phase did not run or the cycle was stopped): their runs
            # finish and their results are applied before the cycle is summed up — nothing is left half-done behind it
            self.finish_lanes()
            self._in_run = False
        self.phases_done = [ph for ph in self.phases_done if ph not in self._failed_phases]      # a phase whose lane raised did not finish
        spent = self.store.spent_by_cycle(self.cycle_id)        # the cycle's own runs, not a difference of two days' totals
        self.store.cycle_finish(self.cycle_id, self.phases_done, round(spent, 4))
        peak = self.lanes.gate.peak
        log.info("%s cycle %s: phases %s, runs %d, spent $%.2f, %.0fs%s%s", self.p.slug, self.cycle_id, self.phases_done, self.n_runs, spent,
                 time.time() - t0, f", {self.lanes.started} lane(s), up to {peak} at once" if self.lanes.started else "",
                 f", {self.n_executed} task(s) executed, {self.n_refilled} of them by refill" if self.n_refilled else "")
        result = {"phases": self.phases_done, "runs": self.n_runs, "spent_usd": round(spent, 4)}
        try:
            firstcycle.check(self, result)        # the first cycle of this product on a new commit of the dispatcher: say what is off
        except Exception as exc:  # noqa: BLE001 — the check reports on the cycle, it never fails it
            log.warning("%s: first cycle check failed: %s", self.p.slug, exc)
        return result

    # ------------------------------------------------------------ continuous work of the seats (team/flow.py)

    REFILL_FAILURES_MAX = 3               # `refill_keep_on_failure`: failed runs of one cycle after which refill closes all the same

    def exec_models(self) -> list[str]:
        """The models of the roles that take tasks in the execute phase: whose limit `cycle.flow.limit_by_model` looks at."""
        return flow_mod.role_models(self.st, self.p.raw, EXEC_ROLES)

    def refill_open(self) -> bool:
        """May a seat that finished its task take one more in this execute phase? Only in a parallel cycle with
        `cycle.flow.refill`, while the phase is younger than `refill_min`, nothing stopped the product, the last run of
        every refilling lane went well, and extra work is allowed (weekly limit, credits: `flow.allowed`). The reason it
        closed is logged once and kept as the `flow.refill_closed` event."""
        if self._refill_deadline is None or self._refill_closed:
            return False
        why = None
        now = time.monotonic()
        if self.flow.refill_until_idle:
            # the window is not closed by the clock: a freed seat takes the next startable task while there is one. What
            # still closes it: the hard length of the phase, a stop or a drain request, the limits of extra work
            if now >= (getattr(self, "_refill_hard", None) or self._refill_last or self._refill_deadline):
                why = f"the execute phase is older than cycle.flow.refill_idle_max_min ({self.flow.refill_idle_max_min:g} min)"
            else:
                why = self.stopped() or flow_mod.allowed(self.st, self.flow, self.exec_models())
        elif now >= (self._refill_last or self._refill_deadline):
            why = f"the execute phase is older than cycle.flow.refill_max_min ({self.flow.refill_max_min:g} min)"
        elif now >= self._refill_deadline and not self.lanes.gate.in_flight(LANE_REVIEW) and not (
                self.flow.refill_while_running and sum(self._seat_running.values()) > 0):
            # past refill_min the window stays open only while reviews of this cycle hold the cycle anyway — and, with
            # `refill_while_running`, while another execute seat is still at work (its run holds the cycle just the same)
            why = (f"the execute phase is older than cycle.flow.refill_min ({self.flow.refill_min:g} min) and no review is running"
                   + (" and no other seat is at work" if self.flow.refill_while_running else ""))
        else:
            why = self.stopped() or flow_mod.allowed(self.st, self.flow, self.exec_models())
        if why:
            self.close_refill(why)
            return False
        return True

    def close_refill(self, why: str) -> None:
        if self._refill_deadline is None or self._refill_closed:
            return
        self._refill_closed = why
        log.info("%s: refill closed for this cycle: %s (%d task(s) were taken by refill)", self.p.slug, why, self.n_refilled)
        self.store.event("flow.refill_closed", self.cycle_id, "dispatcher", {"why": why[:300], "refilled": self.n_refilled})

    def next_for_seat(self, key: str, slots: dict[str, int], seen: set[str]) -> dict[str, Any] | None:
        """Refill: the next task of seat `key`, read from the store now — what a review of this cycle sent back and what
        another lane unblocked included — in the order of `execute_candidates`. Never a task a lane of this cycle has
        taken or is working on. Called under `_seat_lock`."""
        for t in self.execute_candidates():
            if (t["id"] in seen and not self.retake_ok(t)) or t["id"] in self._taken or self.lanes.busy(t["id"]):
                continue
            if self.seat_key(str(t.get("role") or "developer"), slots) == key:
                if self.flow.skip_waiting and self.only_waits(t):
                    continue                      # its dependency is in work: not this seat's now — the next task is looked at
                if t["id"] in seen:
                    self._retaken[t["id"]] = self._retaken.get(t["id"], 0) + 1       # counted when PICKED, not when run: see `retake_ok`
                    self.store.event("flow.retake", t["id"], "dispatcher", {"n": self._handled.get(t["id"], 0)})
                    log.info("%s: %s is ready again inside the cycle: taken once more (run %d of this cycle)", self.p.slug, t["id"],
                             self._handled.get(t["id"], 0) + 1)
                return t
        return None

    def only_waits(self, t: dict[str, Any]) -> bool:
        """`cycle.flow.skip_waiting`: the task is `ready`, a dependency of it is not finished, and none of them is a dead
        one (a dead dependency is `startable`'s to report: an event and a question). Such a task is not picked at all —
        picking it cost a seat 40 seconds a time (28.11) and got «not started: waits for …»."""
        if t.get("state") != "ready" or not (t.get("depends_on") or t.get("after_accepted")):
            return False
        try:
            if not unmet_dependencies(self.store, t, self._dep_merged):
                return False
            if self.p.dependencies_cfg["gate_notice"] and dead_gates(self.store, t):
                return False                      # a dead `after_accepted`: `startable` says it, not skipped in silence
            if self.owner_wait_due(t):
                return False                      # L-08: a day of waiting for the owner — `startable` puts it to the PO
            return not dead_dependencies(self.store, t, self.p.dependencies_cfg["report_stuck"])
        except Exception as exc:  # noqa: BLE001 — when in doubt the task is picked and `startable` decides, as before
            log.debug("%s: %s: dependencies not read for the pick: %s", self.p.slug, t.get("id"), exc)
            return False

    def retake_ok(self, t: dict[str, Any]) -> bool:
        """`cycle.flow.retake` (27.11): may a task a lane of this cycle has already dealt with be taken again? Only when it
        is `ready` now — its question was answered, or its run failed and it came back — and it ran fewer than
        1 + `retake_max` times in this cycle. Without the switch: never, as before («one handling per task and cycle»)."""
        # The count is of picks. 27.11, first live cycle: T-0619 was `ready` again but not startable (its question was still
        # open), so it was picked, refused, and picked again three times in a minute — a count of RUNS never grew.
        nb = parse_ts(t.get("not_before"))
        if nb and _now() < nb:
            return False                  # L-03: put off on purpose (an infrastructure abort, a crash): not taken again now
        return bool(self.flow.retake and t.get("state") == "ready" and self._handled.get(t["id"], 0) > 0
                    and self._retaken.get(t["id"], 0) < self.flow.retake_max)

    def work_waiting(self) -> list[str]:
        """Tasks an execute phase starting now could take: ready or in progress, the role has a seat, not scheduled for
        later, no open question, no unfinished dependency — and not one this cycle already looked at and did not carry
        through (it would be refused or fail again). Read-only: the checks that write (`startable`) are not called."""
        slots = self.execute_slots()
        out: list[str] = []
        for t in self.execute_candidates():
            if t["id"] in self._not_done or self.seat_key(str(t.get("role") or "developer"), slots) is None:
                continue
            if str(t.get("role") or "developer") in PENDING_ROLES:
                continue
            nb = parse_ts(t.get("not_before"))
            if nb and _now() < nb:
                continue
            if t.get("state") == "ready" and (self.open_question_blocks(t) or unmet_dependencies(self.store, t, self._dep_merged)):
                continue
            out.append(t["id"])
        return out

    def chain_reason(self, res: dict[str, Any]) -> tuple[bool, str]:
        """Should `team cycle --due` start this product's next cycle right away (`cycle.flow.chain`)? (yes/no, why) —
        yes only after a cycle that carried a task through, while startable work waits and extra work is allowed."""
        if not self.flow.chain:
            return False, "cycle.flow.chain is off"
        if self.dry_run:
            return False, "dry run"
        if res.get("stopped") or self.stopped():
            return False, f"stopped ({res.get('stopped') or self.stopped()})"
        if self.draining():
            return False, f"a drain request stands ({self.draining()})"
        if "execute" not in (res.get("phases") or []):
            return False, "the execute phase did not finish"
        if not self.n_executed:
            return False, "this cycle carried no task through"
        why = flow_mod.allowed(self.st, self.flow, self.exec_models())
        if why:
            return False, why
        waiting = self.work_waiting()
        if not waiting:
            return False, "no startable task is waiting"
        return True, f"{len(waiting)} startable task(s) waiting ({', '.join(waiting[:5])}{'…' if len(waiting) > 5 else ''})"

    def finish_lanes(self) -> list[lanes_mod.LaneError]:
        """Wait for every lane in flight. A lane that raised is recorded like a phase that raised: `phase.error`, and
        `run` takes its phase out of the cycle's list of finished phases — the summary line and `team status` say what
        really happened. Returns the failures (empty in a sequential cycle: there an exception ends the phase itself).
        A phase method called on its own, outside `run`, raises the first failure instead: it is complete, or it failed,
        when it returns — like any other phase."""
        errors = self.lanes.join()
        for e in errors:
            log.error("%s: phase %s failed in lane %s: %s", self.p.slug, e.phase, e.label, e.error,
                      exc_info=(type(e.error), e.error, e.error.__traceback__))
            self.store.event("phase.error", e.phase, "dispatcher", f"lane {e.label}: {e.error}"[:500])
            self._failed_phases.add(e.phase)
        if errors and not self._in_run:
            raise errors[0].error
        return errors

    # collect: stale claims, metrics snapshot, personas ------------------------------------------------

    def phase_collect(self) -> None:
        self.release_stale_claims()
        self.fetch_metrics()
        self.collect_feedback()
        self.collect_critic()
        self.support_replies()
        self.seo_check()
        if self.personas_due():
            self.run_personas()
        try:
            self.run_role_personas()          # R-4: after a release, the personas of the roles it named
        except Exception as exc:  # noqa: BLE001 — a persona never costs the cycle
            log.exception("%s: role personas failed: %s", self.p.slug, exc)
            self.store.event("persona.error", self.p.slug, "dispatcher", str(exc)[:300])
        self.cjm_tick()

    def run_role_personas(self) -> int:
        """R-4 (new version, team/role_personas.py): one batch per release — the story tasks released since the last batch
        name the roles; each named role's persona walks its built steps, `cycle.role_personas.lanes` at a time. The release
        never waits: the batch runs here, after the merges. Returns the number of persona runs started."""
        from concurrent.futures import ThreadPoolExecutor
        from . import role_personas as rp, roles_vision
        cfg = rp.settings(self.st.cycle)
        gate = "role_persona" if "role_persona" in self.p.phase_gates else "persona"
        if not cfg["enabled"] or not self.p.gate_open(gate):
            return 0
        roles_ = roles_vision.roles(self.p.vision())
        if not roles_:
            return 0
        with self.store.lock:
            from . import deputy as _dep
            for note in rp.settle_disputes(self.store, roles_, away=_dep.owner_away(self.st)):        # R-6: the owner named the winner of a dispute
                log.info("%s: dispute settled by the owner: %s", self.p.slug, note)
        prev = rp.mark(self.p.dir)
        released = rp.released_since(self.store, str(prev.get("since") or ""))
        named = rp.roles_of(released, roles_)
        if not named:
            return 0
        since = max(str(t.get("released_at") or "") for t in released)
        sha = str(max(released, key=lambda t: str(t.get("released_at") or "")).get("released_sha") or "")
        if self.dry_run:
            log.info("%s: role personas due for %s [dry-run: not run]", self.p.slug, ", ".join(r.name for r in named))
            return 0
        rp.write_mark(self.p.dir, {"since": since, "at": utcnow(), "cycle": self.cycle_id, "roles": [r.name for r in named],
                                   "batches": int(prev.get("batches") or 0) + 1})       # before the runs: a killed cycle does not repeat the batch
        log.info("%s: role personas — one batch for %d released task(s): %s (%d lane(s))", self.p.slug, len(released),
                 ", ".join(r.name for r in named), cfg["lanes"])
        self.store.event("persona.batch", self.p.slug, "dispatcher", {"roles": [r.name for r in named], "tasks": [t["id"] for t in released][:20]})

        def one(role: Any) -> str:
            built = rp.built_steps(self.store, role)
            if not built:
                return "nothing built"
            run_id = f"{self.cycle_id}-role-persona-{role.order}"
            rr = self.role_run("role-persona", rp.prompt(role, built, self.p.site_base, sha, int(cfg["max_fetches"])), "role-persona-result",
                               cwd=self.p.work_dir / self.cycle_id / f"role-persona-{role.order}", label=f"role-persona-{role.order}",
                               cap=float(cfg["cap_usd"]), max_turns=int(cfg["max_turns"]))
            if not (rr and rr.ok and rr.structured):
                # stopped by time, by the infrastructure or by the budget: the persona did not fail, nothing is filed
                why = "not started: budget or cap" if rr is None else (rr.error or "no structured answer")
                self.store.event("persona.aborted", role.name, "dispatcher", {"run": run_id, "why": str(why)[:200]})
                log.warning("%s: persona of %s brought no answer (%s): not a failure", self.p.slug, role.name, str(why)[:160])
                return "aborted"
            with self.store.lock:
                return rp.apply(self.store, role, built, rr.structured, cfg, run_id, roles_)

        with ThreadPoolExecutor(max_workers=max(1, int(cfg["lanes"])), thread_name_prefix="role-persona") as pool:
            outcomes = list(pool.map(one, named))
        log.info("%s: role personas: %s", self.p.slug, ", ".join(f"{r.name}: {o}" for r, o in zip(named, outcomes)))
        by_role = {" ".join(r.name.lower().split()): o for r, o in zip(named, outcomes)}
        for t in released:                    # on the task itself: which persona walked after its release, and what came of it
            o = by_role.get(" ".join(str((t.get("story") or {}).get("role") or "").lower().split()))
            if o:
                self.store.event("persona.walked", t["id"], "dispatcher", {"role": (t.get("story") or {}).get("role"), "outcome": o})
        return sum(1 for o in outcomes if o != "nothing built")

    def role_persona_block(self) -> str:
        from . import role_personas as rp
        return rp.po_block(self.store, rp.settings(self.st.cycle))

    def cjm_tick(self) -> list[str]:
        """Player journeys (owner 02.12, team/cjm.py): the author's task when the journeys file is missing or VISION
        changed, the tester's daily check when due. Off while `cycle.cjm.file` is empty; a failure here never stops the cycle."""
        if not self.p.cjm_cfg["file"]:
            return []
        try:
            repo = self.p.repo_dir
            with self.repo_lock:                      # the file is read on the base branch, never on a task branch
                if self.p.repo_url:
                    gitops.ensure_clone(repo, self.p.repo_url, self.p.repo_branch)
                if (repo / ".git").exists():
                    gitops.park_on_base(repo, self.p.repo_branch)
                return cjm_mod.tick(self.p, self.store)
        except Exception as exc:                      # noqa: BLE001 — the journeys must not cost the cycle
            log.error("%s: cjm tick failed: %s", self.p.slug, exc, exc_info=True)
            self.store.event("cjm.error", "", "dispatcher", str(exc)[:400])
            return []

    def personas_due(self) -> bool:
        """Personas run by the clock: every `cycle.persona_every_h` hours per product (default 12), the last run is
        in products/<slug>/personas-last.json (team/ux.py). A game product starts them at the stage VISION names
        (gate `persona`)."""
        from . import ux
        every = ux.persona_every_h(self.st.cycle)
        if every <= 0 or not self.p.gate_open("persona"):
            log.debug("%s: personas not scheduled (every %s h, gate open: %s)", self.p.slug, every, self.p.gate_open("persona"))
            return False
        due = ux.personas_due(self.p.dir, every, _now(), ux.persona_retry_h(self.st.cycle))
        mark = ux.persona_mark(self.p.dir)
        log.log(logging.INFO if due else logging.DEBUG, "%s: personas %s (every %d h; last run started %s, results %s)", self.p.slug,
                "due" if due else "not due", every, mark.get("started") or "never", mark.get("ok", "—"))
        return due

    def collect_feedback(self) -> int:
        """External feedback -> observation cards: GitHub issues of the site repository, replies and mentions on Bluesky.
        Real people's words weigh above anything synthetic; each item becomes one card, deduped by its id."""
        if self.dry_run:
            return 0
        from . import feedback
        n = 0
        try:
            for card in feedback.collect(self.p):
                self.store.add_observation(card)
                n += 1
        except Exception as exc:  # noqa: BLE001 - a feedback source failing must not stop the cycle
            log.warning("%s: feedback collection failed: %s", self.p.slug, exc)
            self.store.event("feedback.error", self.p.slug, "dispatcher", str(exc)[:300])
        if n:
            self.store.event("feedback.collected", self.p.slug, "dispatcher", {"items": n})
        return n

    def collect_critic(self) -> int:
        """Reports of the external critic (owner 03.11) → observation cards for this product, like another reviewer."""
        from . import critic
        from .config import load_products
        try:
            n = critic.ingest(self.st, self.p, self.store, load_products(self.st))
        except Exception as exc:  # noqa: BLE001
            log.warning("%s: critic ingest failed: %s", self.p.slug, exc)
            self.store.event("critic.error", self.p.slug, "dispatcher", str(exc)[:300])
            return 0
        return n

    def support_replies(self) -> int:
        """People who wrote to the product get an answer within VISION (role support); outside VISION → question to the PO."""
        if self.dry_run or self.runner is None:
            return 0
        from . import support
        cfg = dict(self.st.raw.get("support") or {})
        if not cfg.get("enabled", True):
            return 0
        cap_day = int(cfg.get("max_replies_per_day", support.DEFAULT_MAX_PER_DAY))
        todo = support.pending(self.p, self.store)[: int(cfg.get("max_per_cycle", support.DEFAULT_MAX_PER_CYCLE))]
        n = 0
        for o in todo:
            if support.replies_today(self.store) >= cap_day:
                log.info("%s: support daily cap %d reached", self.p.slug, cap_day)
                break
            try:
                channel, how = support.channel_for(o)
            except ValueError as exc:
                self.store.event("support.skip", str(o.get("fingerprint")), "dispatcher", str(exc))
                continue
            work = self.p.work_dir / self.cycle_id / f"support-{o['id']}"
            work.mkdir(parents=True, exist_ok=True)
            rr = self.role_run("support", support.support_prompt(self.p, o, self.p.vision()), "support-reply", cwd=work,
                               label=f"support-{o['id']}", cap=0.5, max_turns=12)
            if rr is None or not (rr.ok and rr.structured):
                continue
            res = rr.structured
            if res.get("action") == "escalate" and res.get("question"):
                self.store.ask(from_="support", to="po", question=f"{res['question']} (from {o.get('author')}: {o.get('url')})")
            if res.get("action") == "skip" or not (res.get("text") or "").strip():
                self.store.event("support.skip", str(o.get("fingerprint")), "support", str(res.get("reason"))[:200])
                continue
            disc = self.st.publish.get("disclosure", "")
            disc_s = (disc.get(channel) or disc.get("default")) if isinstance(disc, dict) else str(disc)
            r = publish.post(channel, str(res["text"]), disclosure=str(disc_s or ""), dry_run=bool(self.st.publish.get("dry_run")), **how)
            if r.ok:
                self.store.event("support.reply", str(o.get("fingerprint")), "support", {"channel": channel, "url": r.url, "action": res.get("action")})
                self.store.record_post(channel + publish.REPLY_SUFFIX, str(r.post_id or ""), str(r.url or ""), None)   # T-0071: not a post
                n += 1
            else:
                self.store.event("support.error", str(o.get("fingerprint")), "support", str(r.error)[:300])
        return n

    def seo_check(self) -> None:
        """Programmatic SEO/GEO page checks every `seo_every_h` hours: defects become observation cards, the full table
        goes to metrics/seo-<date>.json for the analyst."""
        if self.dry_run or not self.p.site_base or not self.p.gate_open("seo"):
            return
        from . import seocheck
        every = int(self.st.cycle.get("seo_every_h", 12))
        last = sorted((self.p.dir / "metrics").glob("seo-*.json"))
        if last:
            prev = parse_ts(json.loads(last[-1].read_text(encoding="utf-8")).get("generated") or "")
            if prev and _now() - prev < timedelta(hours=every):
                return
        langs = [str(x) for x in (self.p.raw.get("langs") or [])] or None
        try:
            rep = seocheck.report(self.p.site_base, seocheck.default_fetch, max_pages=8, langs=langs)
        except Exception as exc:  # noqa: BLE001
            log.warning("%s: seocheck failed: %s", self.p.slug, exc)
            return
        rep["generated"] = utcnow()
        (self.p.dir / "metrics" / f"seo-{_now().strftime('%Y-%m-%d')}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        for card in rep.get("cards") or []:
            self.store.add_observation({**card, "run_id": f"{self.cycle_id}-seo"})
        self.store.event("seo.checked", self.p.slug, "dispatcher", {"passed": rep.get("passed"), "failed": rep.get("failed")})

    def fetch_metrics(self) -> Path | None:
        if not self.p.site_base or self.dry_run:
            return None
        url = self.p.site_base.rstrip("/") + "/_team/metrics.json"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": f"agent-team/{self.cycle_id} (dispatcher; {self.p.slug})"})
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.loads(r.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            log.info("%s: metrics not available at %s: %s", self.p.slug, url, exc)
            return None
        day = _now().strftime("%Y-%m-%d")
        out = self.p.dir / "metrics" / f"{day}.json"
        txt = json.dumps(data, ensure_ascii=False, indent=1)
        if not out.exists() or out.read_text(encoding="utf-8") != txt:
            out.write_text(txt, encoding="utf-8")
            md = self.p.dir / "metrics" / "latest.md"
            md.write_text(metrics_md(data, balance.settings(self.p.raw)), encoding="utf-8")
        return out

    def run_personas(self) -> None:
        """Personas judge the reader's experience (owner 04.11). A run takes `persona_scenarios_per_run` scenarios in
        rotation (not all of them every time), records the experience scores (team/ux.py) and files only what should
        change: successes live in the scores, not in the PO's triage."""
        from . import ux
        sdir, pdir = self.p.dir / "scenarios", self.p.dir / "personas"
        if not sdir.exists():
            return
        all_sc = sorted(sdir.glob("*.md"))
        if not all_sc:
            return
        per_run = max(1, int(self.st.cycle.get("persona_scenarios_per_run", 2)))
        prev = ux.persona_mark(self.p.dir)
        try:
            start = int(prev.get("next") or 0) % len(all_sc)             # the rotation continues where the last run stopped
        except (TypeError, ValueError):
            start = 0
        picked = [all_sc[(start + i) % len(all_sc)] for i in range(min(per_run, len(all_sc)))]
        mark = {"started": utcnow(), "cycle": self.cycle_id, "scenarios": [sp.stem for sp in picked],
                "next": (start + len(picked)) % len(all_sc), "finished": None, "ok": 0, "last_ok": prev.get("last_ok")}
        if not self.dry_run:
            ux.write_persona_mark(self.p.dir, mark)                      # before the runs: a cycle killed mid-run is not retried every cycle
        log.info("%s: persona run: scenarios %s (%d of %d, from index %d)%s", self.p.slug, ", ".join(mark["scenarios"]), len(picked),
                 len(all_sc), start, " [dry-run: no mark written]" if self.dry_run else "")
        try:
            mark["ok"] = self._run_persona_scenarios(picked, sdir, pdir)
        finally:
            if not self.dry_run:
                mark["finished"] = utcnow()
                if mark["ok"]:
                    mark["last_ok"] = mark["started"]
                ux.write_persona_mark(self.p.dir, mark)
                self.store.event("persona.run", self.p.slug, "dispatcher", {"scenarios": mark["scenarios"], "ok": mark["ok"]})

    def _run_persona_scenarios(self, picked: list[Path], sdir: Path, pdir: Path) -> int:
        """One persona run per picked scenario; returns how many returned a result."""
        from . import ux
        ok = 0
        for sp in picked:
            smeta, sbody = front_matter(sp.read_text(encoding="utf-8"))
            pp = pdir / f"{smeta.get('persona', '')}.md"
            if not smeta.get("id") or not pp.exists():
                continue
            pmeta, pbody = front_matter(pp.read_text(encoding="utf-8"))
            shown = {k: v for k, v in smeta.items() if k not in ("success", "expected_gaps", "title")}
            prompt = prompts.persona_prompt(pmeta, pbody.strip(), shown, sbody.strip())
            work = self.p.work_dir / self.cycle_id / f"persona-{smeta['id']}"
            run_id = f"{self.cycle_id}-persona-{smeta['id']}"
            rr = self.role_run("persona", prompt, "persona-result", cwd=work, label=f"persona-{smeta['id']}",
                               cap=float(self.st.cycle.get("persona_cap_usd", 1.0)), max_turns=25)
            if not (rr and rr.ok and rr.structured):
                if not self.dry_run:
                    log.warning("%s: persona scenario %s brought no result (%s)", self.p.slug, smeta["id"],
                                "not started: budget or cap" if rr is None else (rr.error or "empty result"))
                continue
            ok += 1
            res = rr.structured
            persona = str(smeta.get("persona"))
            exp = res.get("experience") or {}
            if exp:
                ux.record(self.p, persona, smeta["id"], run_id, exp, str(res.get("outcome", "")))
            filed = False
            for o in res.get("observations") or []:
                if o.get("classification") == "success":
                    continue
                filed = filed or o.get("classification") in ("value_gap", "ux_friction")
                self.store.add_observation({**o, "source": f"persona:{persona}", "scenario": smeta["id"], "run_id": run_id,
                                            "fingerprint": fingerprint(smeta["id"], o.get("classification", ""), o.get("url", ""), o.get("title", "")),
                                            "scenario_success": str(smeta.get("success", ""))[:400],
                                            "experience": {k: exp.get(k) for k in ("interest", "usefulness", "would_return")}})
            low = (exp.get("interest") or 5) <= ux.LOW_SCORE or (exp.get("usefulness") or 5) <= ux.LOW_SCORE
            if low and not filed:
                self.store.add_observation({
                    "title": f"{persona}: interest {exp.get('interest')}/5, usefulness {exp.get('usefulness')}/5 — {exp.get('why', '')}"[:140],
                    "classification": "value_gap", "source": f"persona:{persona}", "scenario": smeta["id"], "run_id": run_id,
                    "url": self.p.site_base, "expected": str(exp.get("wish") or "")[:300], "actual": str(exp.get("first_impression") or "")[:300],
                    "fingerprint": fingerprint(smeta["id"], "value_gap", "", persona)})
        return ok

    # review: released tasks → reviewer --------------------------------------------------------------

    def phase_review(self) -> None:
        if self.p.repo_mode == "pr":
            self.check_pull_requests()
        try:
            self.settle_merge_waits()             # the eighth check: a writer merged or closed lets its waiting tasks go
        except Exception as exc:  # noqa: BLE001
            log.exception("%s: merge waits failed: %s", self.p.slug, exc)
        after = timedelta(minutes=int(self.st.cycle.get("review_after_min", 6)))
        # «review» = the developer answered «no change needed» (T-0041); it waited here for a reviewer that only read
        # «released», and 14 tasks sat unreviewed 06.11 → 18.11 (owner 18.11)
        try:
            self.deploy_batch("merged commits left by the previous cycle")      # a cycle that died or was stopped before its batch
        except Exception as exc:  # noqa: BLE001 — the reviews of what is live must not wait for a host that is down
            log.exception("%s: batch deploy at the start of the review phase failed: %s", self.p.slug, exc)
        self.start_reviews(after)
        if not self._in_run:
            self.finish_lanes()                   # called on its own: the reviews are done when the phase returns

    def start_reviews(self, after: timedelta | None = None, quiet: bool = False) -> int:
        """Queue a review lane for every task that may be reviewed now and has none in this cycle yet. Called by the review
        phase — and, with `cycle.flow.review_in_cycle`, again inside the cycle (`reviews_in_cycle`). Returns how many lanes
        were queued."""
        if after is None:
            after = timedelta(minutes=int(self.st.cycle.get("review_after_min", 6)))
        n = 0
        with self._review_lock:
            for t in self.not_held(self.store.tasks(["released", "review"])):
                if self.merge_wait_holds(t):
                    continue                      # the eighth check: it waits for a writer's merge — reviewed after it
                if t["id"] in self._review_queued:
                    continue                      # one review per task and cycle: its verdict, whatever it is, belongs to the next one
                if t.get(DEPLOY_PENDING):
                    # `deploy.batch`: merged, not live yet — the tester plays the live host, so the review waits for the batch
                    if not quiet:
                        log.info("%s: %s is not reviewed now: its commit waits for the batch deploy", self.p.slug, t["id"])
                    continue
                rel = parse_ts(t.get("released_at"))
                if rel and _now() - rel < after:
                    continue
                if self.waits_for_live_build(t, rel, quiet):
                    continue
                if self.lanes.busy(t["id"]):
                    # its merge or deploy is in flight in another lane of this cycle: never reviewed before that is over
                    if not quiet:
                        log.info("%s: %s is not reviewed now: another lane of this cycle is still working on it", self.p.slug, t["id"])
                    continue
                # Parallel cycle: one lane per task — the reviews overlap each other, the PO's triage and the execute phase
                # (which joins them). Sequential cycle: the review runs here and now, one after another, as before.
                self._review_queued.add(t["id"])
                self.lanes.submit("review", LANE_REVIEW, f"review-{t['id']}", self.review_task, t, task_id=t["id"], outside=self.light_review(t))
                n += 1
        return n

    def waits_for_live_build(self, t: dict[str, Any], released: datetime | None, quiet: bool = False) -> bool:
        """`cycle.review_waits_deploy` (02.12): True = the live site is still built from a commit older than the task's
        released commit, so its review would read the old site and fail (hittheline T-0319, bateualinha T-0036: «failed
        review 2×», the developer's «already in main», blocked). Off, a pre-merge or repo-only review, an unreadable marker,
        an unknown commit, or a wait longer than `max_wait_h`: False — the review runs as before. Never raises."""
        cfg = self.p.review_deploy_cfg
        sha = str(t.get("released_sha") or "")
        if not cfg["marker"] or not sha or t.get(PRE_MERGE) or t.get("repo_only") or self.dry_run:
            return False
        try:
            if released and _now() - released > timedelta(hours=float(cfg["max_wait_h"])):
                if t["id"] not in self._deploy_waits:
                    self._deploy_waits.add(t["id"])
                    log.warning("%s: %s: released %s ago and the live build still lacks %s? the review runs anyway (max_wait_h %s)",
                                self.p.slug, t["id"], _now() - released, sha[:12], cfg["max_wait_h"])
                return False
            if self._live_commit is None:
                self._live_commit = live_build.live_commit(self.p.site_base, cfg, f"agent-team/{self.cycle_id} (dispatcher; {self.p.slug})")
            with self.repo_lock:
                got = live_build.state(self.p.repo_dir, sha, self._live_commit)
        except Exception as exc:  # noqa: BLE001 — the check never costs a review
            log.warning("%s: %s: live build check failed, the review runs: %s", self.p.slug, t["id"], str(exc)[:200])
            return False
        if got != live_build.WAIT:
            return False
        if t["id"] not in self._deploy_waits:
            self._deploy_waits.add(t["id"])
            self.store.event("review.wait_deploy", t["id"], "dispatcher", {"sha": sha[:12], "live": self._live_commit[:12]})
            if not quiet:
                log.info("%s: %s is not reviewed now: the live site is built from %s, before its commit %s", self.p.slug, t["id"],
                         self._live_commit[:12], sha[:12])
        return True

    def reviews_in_cycle(self, why: str) -> int:
        """`cycle.flow.review_in_cycle` (27.11): the tasks merged in THIS cycle are queued for their reviews now — after the
        batch deploy that made them live, and between two tasks of a seat (a product without a batch, or a task whose
        pause after the merge has passed) — instead of by the review phase of the next cycle. Only in a parallel cycle, never
        in a dry run, never once a drain request stands. Never raises."""
        if not (self.flow.review_in_cycle and self.lanes.parallel and self._in_run) or self.dry_run:
            return 0
        try:
            if self.draining():
                return 0
            with self._seat_lock:
                working = any(self._seat_lanes.values())
            if not working:
                # the seats are done: a review queued now would hold the cycle for its whole length, and the next cycle —
                # which starts at once and queues it first thing — would only begin after it
                return 0
            n = self.start_reviews(quiet=True)
            if n:
                self.store.event("review.in_cycle", self.cycle_id, "dispatcher", {"lanes": n, "why": why[:120]})
                log.info("%s: %d review(s) queued inside the cycle (%s)", self.p.slug, n, why)
            return n
        except Exception as exc:  # noqa: BLE001 — the next cycle's review phase takes them, as before
            log.warning("%s: reviews inside the cycle not queued: %s", self.p.slug, str(exc)[:200])
            return 0

    def run_verify(self, t: dict[str, Any], sha: str, verify: list[dict[str, Any]]) -> str | None:
        """L-22 (new version): the task's verification commands (`verify: [{criterion, cmd}]`, set by the task, never by the
        author's report) run by the dispatcher in a read-only checkout of the reviewed commit, with no secret in the
        environment, in one of the server's places for heavy runs. The reviewer gets their outputs and judges the criteria
        from them (Hit the Line T-1588, T-1609, T-1613: «sha256 of the file», «the clip renders» — unverifiable without a
        shell). Returns the block for the reviewer's prompt; None when a command could not run in this environment
        (exit 126/127) — the task is blocked with a question to the PO and gets no verdict."""
        work = self.p.work_dir / self.cycle_id / f"verify-{t['id']}"
        with self.repo_lock:
            co = gitops.readonly_checkout(self.p.repo_dir, sha, work / "checkout")
        env = {k: os.environ[k] for k in VERIFY_ENV_KEYS if k in os.environ}
        # the independent check of 07.12, С-4: the command (written by the PO, a model) must not read the credentials in the
        # dispatcher user's home — it gets an empty home and temp folder of its own
        home = work / "home"
        (home / "tmp").mkdir(parents=True, exist_ok=True)
        env.update(HOME=str(home), TMPDIR=str(home / "tmp"))
        cfg = self.p.heavy_runs_cfg
        fh = heavy_mod.take_slot(str(self.st.data_dir / "locks" / "heavy.lock"), int(cfg["slots"]), float(VERIFY_TIMEOUT_S))
        lines, broken = [], []
        try:
            for v in verify:
                cmd = str(v["cmd"])
                try:
                    cp = subprocess.run(["bash", "-c", cmd], cwd=co, env=env, capture_output=True, text=True, timeout=VERIFY_TIMEOUT_S)
                    rc, out = cp.returncode, (cp.stdout or "") + (cp.stderr or "")
                except subprocess.TimeoutExpired:
                    rc, out = 124, f"(stopped by the dispatcher after {VERIFY_TIMEOUT_S} s)"
                self.store.event("review.verify", t["id"], "dispatcher", {"cmd": cmd[:200], "rc": rc, "sha": sha[:12]})
                if rc in VERIFY_ENV_RC:
                    broken.append((cmd, rc, out.strip()[-400:]))
                lines.append(f"## `{cmd}` (criterion: {_short_text(v.get('criterion'), 160) or '—'})\nexit code {rc}\n```\n{out[-VERIFY_OUT_CHARS:]}\n```")
        finally:
            if fh is not None:
                fh.close()
        if broken:
            what = "; ".join(f"`{c}` → exit {rc}: {o}" for c, rc, o in broken)
            log.warning("%s: %s — a verification command could not run here (%s): question to the PO", self.p.slug, t["id"], what[:300])
            self.store.transition(t["id"], "blocked", "dispatcher", f"verification command cannot run in this environment: {what}"[:400], force=True)
            self.store.ask(from_="dispatcher", to="po", task_id=t["id"], blocks=[t["id"]], question=(
                f"Task {t['id']} ({_short_text(t.get('title'), 100)}): its verification command could not run on the server — {what[:600]}. "
                "This is the environment (a program or a secret is missing), not a verdict on the work. Give a command that runs here "
                "(`edit_tasks` with `verify`), or answer «close without proof» — the code stays, nothing is rolled back."))
            return None
        return ("\n# THE DISPATCHER RAN THE TASK'S VERIFICATION COMMANDS on the reviewed commit (no secrets; you cannot run them, "
                "and need not): judge the criteria they name from these outputs — pass or fail, not «inconclusive»\n" + "\n\n".join(lines) + "\n")

    def review_task(self, t: dict[str, Any]) -> None:
        """One review lane; whatever happens inside, the checkouts it made do not outlive it (04.12: a review that crashed
        before its own `try` left 2 GB a time on the disk — 35 GB of hittheline's 37)."""
        try:
            self._review_task(t)
        finally:
            self.drop_review_dirs(t["id"])

    def _review_task(self, t: dict[str, Any]) -> None:
        if self.draining():
            log.info("%s: review of %s not started: a drain request stands; the next cycle reviews it", self.p.slug, t["id"])
            return                                # the lane waited for its slot and the request came meanwhile
        result = (t.get("results") or [None])[-1]
        prompt = prompts.reviewer_prompt(self.p, t, result, t.get("released_sha"))
        files_block = ""
        if self.p.review_tests_cfg["changed_files"] and t.get("released_sha"):
            try:                                  # the reviewer has no shell: what `git show --stat` would say is given to it
                stat = gitops.commit_stat(self.p.repo_dir, str(t["released_sha"])).strip()
            except Exception as exc:  # noqa: BLE001 — a missing list never costs a review
                stat = ""
                log.debug("%s: files of %s not listed for the review of %s: %s", self.p.slug, str(t["released_sha"])[:12], t["id"], str(exc)[:200])
            if stat:
                files_block = ("\n# FILES THE MERGED COMMIT CHANGED (`git show --stat`; you cannot run git, and need not)\n"
                               "A criterion about which files the change touches («the diff touches only …») is judged from this list.\n"
                               + stat[:CHANGED_FILES_CHARS] + "\n")
                prompt += files_block
        verify = [x for x in (t.get("verify") or []) if isinstance(x, dict) and str(x.get("cmd") or "").strip()]
        if verify and t.get("released_sha") and not self.dry_run:
            block = self.run_verify(t, str(t["released_sha"]), verify)
            if block is None:
                return                            # the environment could not run a command: the PO was asked, no verdict
            prompt += block
        work = self.p.work_dir / self.cycle_id / f"review-{t['id']}"
        tools = env = None
        sha = t.get("released_sha")
        tests_out = ""
        if not t.get("repo_only") and self.wants_checkout(t, str(t.get("released_sha") or ""), bool(t.get(PRE_MERGE))):
            with self.store.lock:                    # the PO may be changing this task beside the review: read it again, then write
                t = self.store.task(t["id"]) or t
                t["repo_only"] = True                # T-0017: nothing on the live site to check → read-only checkout (also: no site at all yet, game profile before deploy)
                self.store.save_task(t)
        pre_merge = bool(t.get(PRE_MERGE))            # rework slice 5: the commit is on the task branch only — nothing of it is live
        # 27.11: a commit that changes documents only needs no test run and no play-test server (ai-battles T-0602: 6.5 minutes
        # of `npm ci` and unit tests for one GDD text, 9 seconds of the reviewer); the reviewer reads the checkout
        docs_only = bool(sha) and self.p.review_tests_cfg["skip_for_docs"] and self.docs_only_change(str(sha), pre_merge)
        if docs_only:
            self.store.event("review.tests_skipped", t["id"], "dispatcher", {"sha": str(sha)[:12]})
            log.info("%s: %s: the reviewed commit changes documents only — no test run, no play-test", self.p.slug, t["id"])
        # `repo.private`: the reviewer cannot read a private repository by URL — the checkout is its only way to the files
        if (t.get("repo_only") or docs_only or self.p.repo_private or (pre_merge and not self.playtest_due(t))) and sha:   # read-only checkout of the commit (T-0011)
            try:
                try:
                    if docs_only:
                        raise DocsOnly()
                    # the whole output is kept beside the review's evidence: this run, not the one in `start_playtest`, is
                    # the one a game task gets (26.11: `team-play unit` found nothing on the first live reviews)
                    tests = self.review_tests(t, sha, work / "tests-run", self.p.dir / "reviews" / t["id"] / UNIT_LOG_NAME)
                except DocsOnly:
                    tests = DOCS_ONLY_TESTS_NOTE
                except Exception as e:  # noqa: BLE001 — the review still runs on the checkout, with the reason
                    tests = f"(the dispatcher could not run the tests: {str(e)[:300]})"
                tests_out = tests
                with self.repo_lock:                 # the clone is copied while no lane is merging into it
                    work = gitops.readonly_checkout(self.p.repo_dir, sha, work / "checkout")
                tools = list(REPO_ONLY_REVIEW_TOOLS)
                prompt += REPO_ONLY_PROMPT.format(sha=sha, tests=tests)
            except Exception as e:               # no checkout → the old URL-only review
                log.warning("%s: read-only checkout failed: %s", t["id"], e)
                work = self.p.work_dir / self.cycle_id / f"review-{t['id']}"
        role, schema_name, cap, turns = "reviewer", "review-verdict", 1.0, 30
        server = None
        if self.playtest_due(t) and sha and not docs_only:
            server, prompt, tools, env = self.start_playtest(t, result, sha, prompt, tests_out, force_local=pre_merge)
            if server is not None:
                prompt += files_block             # the tester's request is built anew: the list goes into it too (the toy product, 28.11)
                role, schema_name, cap, turns = "tester", "test-report", TESTER_CAP_USD, TESTER_MAX_TURNS
        if pre_merge:
            prompt += PRE_MERGE_PROMPT.format(sha=sha)
        shots: list[tuple[str, str, int]] = []
        dr = self.p.design_review_cfg
        local_site = bool(pre_merge and dr["build_cmd"] and role == "reviewer" and sha and not docs_only and not self.dry_run)
        design = role == "reviewer" and not docs_only and sha and (not pre_merge or local_site) and self.design_due(t, str(sha), pre_merge)
        site_server = None
        build_error = ""
        if design and local_site:
            # 04.12 (owner «Да, до слияния»): the site built from the held commit, served here, pictured — nothing merged yet
            site_server, base_local, build_error = self.local_site(t, str(sha), work)
            if site_server is not None:
                shots = self.review_shots(t, result, work, local_base=base_local)
        elif role == "reviewer" and not pre_merge and not docs_only and (self.p.review_shots_cfg["widths"] or design) and self.p.site_base and not self.dry_run:
            shots = self.review_shots(t, result, work)         # 04.12: what the page looks like, not only its HTML
        if shots:
            prompt += REVIEW_SHOTS_PROMPT.format(files="\n".join(f"- `{f}` — {u} at {w} px" for f, u, w in shots))
            card = list((self.runner.roles.get("reviewer") or {}).get("_tools") or []) if self.runner is not None and hasattr(self.runner, "roles") else []
            tools = list(dict.fromkeys((tools if tools is not None else card) + ["Read"]))
        try:
            # a play-test against the DEPLOYED host shares the host with the other play-tests and excludes a deploy of this
            # product for the length of the tester's run (team/lanes.py invariant 6); a local server needs nothing
            if build_error:
                # the branch does not build: a fail of the review, with the build's own words; nothing is merged
                rr = RunResult(True, {"verdict": "fail", "fail_reason": "build", "summary": "the site does not build from the task's branch",
                                      "first_failure": f"the site does not build from the branch: {build_error}"[:800], "criteria": []},
                               {}, 0.0, 0, None)
                self.store.event("review.build_failed", t["id"], "dispatcher", {"error": build_error[:400]})
            else:
                with self.lanes.host.shared(server is not None and not server.local):
                    rr = self.role_run(role, prompt, schema_name, cwd=work, label=f"review-{t['id']}", cap=cap, max_turns=turns,
                                       allowed_tools=tools, env_extra=env)
                if design and shots and rr is not None and rr.ok and (rr.structured or {}).get("verdict") == "pass":
                    rr = self.design_review(t, rr, shots, str(sha), work)     # 04.12: the designer before acceptance (or the merge)
        finally:
            if site_server is not None:
                site_server.terminate()
                try:
                    site_server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    site_server.kill()
            if server is not None:
                playtest.stop(server)
            self.drop_review_dirs(t["id"])           # the verdict needs none of it: the run is over, the evidence lies elsewhere
        if rr is None:
            return
        with self.store.lock:                        # applied as the run finishes, in one piece (team/lanes.py invariant 4)
            now = self.store.task(t["id"]) or t
            reviewed = self.apply_review(now, rr)
        if reviewed:
            # A pass of a task reviewed BEFORE its merge (rework slice 5) merges it — outside the store lock: the merge takes
            # the repository lock first and the store lock inside it, the order every execute lane uses. Taken the other way
            # round here, a review that passes while a developer's lane is merging would wait for it for ever, and it for us.
            self.merge_task(now, self.p.worktree_dir(now["id"]), str(now.get("role") or "developer"), f"{self.cycle_id}-review-{now['id']}",
                            reviewed=reviewed)

    def note_visible_without_role(self, t: dict[str, Any], sha: str) -> None:
        """R-3 (new version): a merged task that changed a file visitors see (`design_review.paths`) and names no role of
        VISION is a line of the digest (event `task.visible_without_role`) — never a block. Visible or not is read from the
        files the commit changed, not from the task's words. Without `design_review.paths` (the race) a site's `repo.public_dir`
        is what visitors see (the second independent check of 07.12)."""
        paths = self.p.design_review_cfg["paths"] or ([f"{self.p.public_dir.strip('/')}/**"] if self.p.site_base else [])
        if not paths or (t.get("story") or {}).get("role"):
            return
        try:
            files = [f for f in self.commit_files(sha, False) if writer_mod.matches(f, paths)]
        except Exception as exc:  # noqa: BLE001 — a note never costs a merge
            log.debug("%s: %s: visible files not read: %s", self.p.slug, t["id"], exc)
            return
        if files:
            self.store.event("task.visible_without_role", t["id"], "dispatcher", {"files": files[:8], "title": str(t.get("title") or "")[:140]})
            log.info("%s: %s changed what visitors see (%s) and names no role — a line of the digest", self.p.slug, t["id"], ", ".join(files[:3]))

    def wants_checkout(self, t: dict[str, Any], sha: str, pre_merge: bool = False) -> bool:
        """L-05 (new version): the review reads a checkout instead of the live site when there is no site, or when the
        reviewed commit changes no file a visitor sees (the product's `design_review.paths`) and the PO did not mark the
        task `visible`. Decided by the diff, not by the author's report (before: «every link is raw.githubusercontent»)."""
        if not self.p.site_base:
            return True
        paths = self.p.design_review_cfg["paths"]
        if not paths or t.get("visible") or not sha:
            return False
        return not any(writer_mod.matches(f, paths) for f in self.commit_files(sha, pre_merge))

    def design_due(self, t: dict[str, Any], sha: str, pre_merge: bool = False) -> bool:
        """`cycle.design_review` (04.12, Hit the Line, owner «Да, передай»: one designer task of 507; the league switcher built for 3
        leagues got 7 and cut their names; «Дизайн до встройки» was never carried to the sites): the merged commit changes a
        file a visitor sees (`paths`), or the PO marked the task `visible`."""
        cfg = self.p.design_review_cfg
        if not cfg["paths"]:
            return False
        if t.get("visible"):
            return True
        files = self.commit_files(sha, pre_merge)
        return any(writer_mod.matches(f, cfg["paths"]) for f in files)

    def commit_files(self, sha: str, pre_merge: bool) -> list[str]:
        """The files a reviewed commit changes: a merged task against its first parent, a held one against the base branch."""
        try:
            repo = self.p.repo_dir
            if pre_merge:
                ref = f"origin/{self.p.repo_branch}" if gitops.has_remote(repo) else self.p.repo_branch
                out = gitops.git(repo, "diff", "--name-only", f"{ref}...{sha}")
            else:
                out = gitops.git(repo, "diff", "--name-only", f"{sha}^1", sha)
        except (gitops.GitError, OSError):
            return []
        return [ln.strip() for ln in out.splitlines() if ln.strip()]

    def design_review(self, t: dict[str, Any], rr: RunResult, shots: list[tuple[str, str, int]], sha: str, work: Path) -> RunResult:
        """The designer looks at the reviewer-passed task's screenshots against DESIGN.md: approve → the pass stands; revise →
        the review becomes a fail with the designer's remark (the task goes back to its author). No answer → the pass stands,
        with an event. The designer does not redesign: the owner's rule «редизайн только с новой функцией» holds."""
        cfg = self.p.design_review_cfg
        doc = ""
        try:
            doc = gitops.git(self.p.repo_dir, "show", f"{sha}:{cfg['doc']}")[:20000] if cfg["doc"] else ""
        except gitops.GitError:
            doc = ""
        files = self.commit_files(sha, bool(t.get(PRE_MERGE)))[:40]
        prompt = DESIGN_REVIEW_PROMPT.format(
            tid=t["id"], title=_short_text(t.get("title"), 160), scope=_short_text(t.get("scope"), 800),
            files="\n".join(f"- {f}" for f in files) or "(unknown)", shots="\n".join(f"- `{f}` — {u} at {w} px" for f, u, w in shots),
            doc_name=cfg["doc"] or "none", doc=doc or "(no design document in the repository)")
        dr = self.role_run("designer", prompt, "review-verdict", cwd=work, label=f"design-{t['id']}", cap=1.0, max_turns=20, allowed_tools=["Read"])
        v = (dr.structured or {}) if dr is not None and dr.ok else {}
        verdict = str(v.get("verdict") or "")
        self.store.event("review.design", t["id"], "designer", {"verdict": verdict or "none", "summary": str(v.get("summary") or "")[:300]})
        if verdict != "fail":
            if not verdict:
                log.warning("%s: %s: the designer gave no verdict; the reviewer's pass stands", self.p.slug, t["id"])
            return rr
        why = str(v.get("first_failure") or v.get("summary") or "the designer asked for changes")
        st = dict(rr.structured or {})
        st.update({"verdict": "fail", "fail_reason": "design", "first_failure": f"design: {why}"[:800],
                   "summary": f"{st.get('summary') or ''} — DESIGNER: {v.get('summary') or why}"[:1200]})
        log.info("%s: %s: the designer sent it back: %s", self.p.slug, t["id"], _short_text(why, 200))
        import dataclasses
        return dataclasses.replace(rr, structured=st)

    def local_site(self, t: dict[str, Any], sha: str, work: Path) -> tuple[Any, str, str]:
        """The site built from `sha` (`design_review.build_cmd` in a fresh copy of the commit) and served on 127.0.0.1:
        (process, base url, "") — or (None, "", the build's error)."""
        import socket
        import sys as _sys
        dr = self.p.design_review_cfg
        dest = work / "site-src"
        own_write(work)                           # 04.12: `work` may be the reviewer's read-only checkout (repo.private)
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True)
        try:
            arch = subprocess.run(["git", "-C", str(self.p.repo_dir), "archive", sha], capture_output=True, timeout=120)
            if arch.returncode != 0:
                return None, "", f"git archive {sha[:12]}: {arch.stderr.decode(errors='replace')[-300:]}"
            subprocess.run(["tar", "-x", "-C", str(dest)], input=arch.stdout, capture_output=True, timeout=120, check=True)
            b = subprocess.run(dr["build_cmd"], shell=True, cwd=str(dest), capture_output=True, text=True, timeout=900)
        except (OSError, subprocess.SubprocessError) as exc:
            return None, "", f"{type(exc).__name__}: {exc}"[:600]
        out_dir = dest / dr["serve_dir"]
        if b.returncode != 0 or not (out_dir / "index.html").is_file():
            tail = "\n".join(((b.stdout or "") + (b.stderr or "")).strip().splitlines()[-12:])
            return None, "", (f"`{dr['build_cmd']}` exit {b.returncode}" + ("" if b.returncode else f", no {dr['serve_dir']}/index.html")
                              + f": {tail}")[:800]
        with socket.socket() as sk:
            sk.bind(("127.0.0.1", 0))
            port = sk.getsockname()[1]
        proc = subprocess.Popen([_sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1", "--directory", str(out_dir)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        time.sleep(1.0)
        self.store.event("review.local_site", t["id"], "dispatcher", {"sha": sha[:12], "port": port})
        return proc, f"http://127.0.0.1:{port}", ""

    def review_shots(self, t: dict[str, Any], result: dict[str, Any] | None, work: Path, local_base: str = "") -> list[tuple[str, str, int]]:
        """`cycle.review_shots`: screenshots of the live pages the task names (its result's `how_to_verify`, scope, acceptance;
        else the home page) at every width, into `work/shots`. [(file, url, width)]; [] when none could be made."""
        cfg = dict(self.p.review_shots_cfg)
        if not cfg["widths"]:
            cfg["widths"] = [375, 1280, 1440]     # `design_review` without `review_shots`: the designer still needs the pictures
        base = self.p.site_base.rstrip("/")
        host = re.sub(r"^https?://", "", base).split("/")[0]
        urls = shot_urls(t, base, int(cfg["max_pages"]))
        if local_base:                       # the held commit's build, served here: the same pages on the local server
            urls = [local_base + u[len(base):] if u.startswith(base) else u for u in urls]
            host = "127.0.0.1"
        out_dir = work / "shots"
        own_write(work)                           # 04.12: `work` may be the reviewer's read-only checkout (repo.private)
        out_dir.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "TEAM_PLAY_CWD": str(out_dir), "TEAM_PLAY_OUT": str(out_dir), "TEAM_ALLOWED_HOSTS": host}
        made: list[tuple[str, str, int]] = []
        for i, u in enumerate(urls, 1):
            for w in cfg["widths"]:
                name = f"page{i}-{w}.png"
                try:
                    cp = subprocess.run([str(self.st.root / "bin" / "team-play"), "screenshot", u, "--out", name, "--width", str(w),
                                         "--height", str(cfg["height"])], cwd=str(out_dir), env=env, capture_output=True, text=True, timeout=150)
                    ok = cp.returncode == 0 and (out_dir / name).is_file()
                except (OSError, subprocess.TimeoutExpired) as exc:
                    ok, cp = False, None
                    log.warning("%s: %s: screenshot of %s at %d px failed: %s", self.p.slug, t["id"], u, w, exc)
                if ok:
                    made.append((str(out_dir / name), u, w))
                elif cp is not None:
                    log.warning("%s: %s: screenshot of %s at %d px failed: %s", self.p.slug, t["id"], u, w, (cp.stdout + cp.stderr)[-300:])
        self.store.event("review.shots", t["id"], "dispatcher", {"pages": urls, "widths": cfg["widths"], "made": len(made)})
        return made

    def drop_review_dirs(self, task_id: str, labels: tuple[str, ...] = ("review", "playtest")) -> list[Path]:
        """Free what one review (or load test) put on the disk, as soon as its run is over: the clones the tests ran in
        (`tests-run`, with their node_modules), the reviewer's read-only checkout, and every node_modules of the
        play-test checkout. What stays: `server.log`, the play-test checkout itself (the files the server wrote; it goes
        with `sweep_work_dirs` later) and everything the run wrote beside them. The tester's screenshots and reports are
        not here at all — they are in products/<slug>/reviews/<task>. Never raises. Returns the directories removed."""
        gone: list[Path] = []
        try:
            for label in labels:
                work = self.p.work_dir / self.cycle_id / f"{label}-{task_id}"
                if work.is_symlink() or not work.is_dir():
                    continue
                drop_all = label == "review" or (label == "playtest" and self.p.guards_cfg.get("drop_checkouts") and not self.dry_run)
                for sub in ("tests-run",) + (("checkout",) if drop_all else ()):
                    if remove_tree(work / sub):
                        gone.append(work / sub)
                gone += remove_named_dirs(work)
            if gone:
                log.info("%s: %s: %d working director%s of the finished review removed: %s", self.p.slug, task_id, len(gone),
                         "y" if len(gone) == 1 else "ies", ", ".join(str(g.relative_to(self.p.work_dir / self.cycle_id)) for g in gone))
        except Exception as exc:  # noqa: BLE001 — housekeeping must not cost the review its verdict
            log.warning("%s: %s: review working directories not removed: %s", self.p.slug, task_id, str(exc)[:300])
        return gone

    def light_review(self, t: dict[str, Any]) -> bool:
        """`cycle.review_tests.docs_outside_slots`: is this review a read of documents only — no tests, no server — so that
        it may go beside the lanes without a run slot? Only with `skip_for_docs` (that is what makes it light)."""
        cfg = self.p.review_tests_cfg
        sha = t.get("released_sha")
        if not (cfg["docs_outside_slots"] and cfg["skip_for_docs"] and sha) or self.dry_run:
            return False
        try:
            return self.docs_only_change(str(sha), bool(t.get(PRE_MERGE)))
        except Exception:  # noqa: BLE001 — any doubt: a slot, as before
            return False

    def review_tests(self, t: dict[str, Any], sha: str, dest: Path, full_log: Path | None = None) -> str:
        """The tests before the review of task `t` at commit `sha`. As always: the repository's tests on that commit, in a
        clone of their own. `cycle.review_tests.once_per_batch`: for a MERGED task, the result of the one run on the head
        of the main branch, when that head contains `sha` and the run was green."""
        if self.p.review_tests_cfg["once_per_batch"] and not t.get(PRE_MERGE) and not self.dry_run:
            try:
                shared = self.batch_suite(t, str(sha))
            except Exception as exc:  # noqa: BLE001 — the task then gets its own run, as before
                log.warning("%s: %s: the shared test run failed (%s) — the task gets its own", self.p.slug, t["id"], str(exc)[:200])
                shared = None
            if shared is not None:
                if full_log is not None:
                    # the WHOLE output of the shared run, for `team-play unit --grep`: the report in the request is only its
                    # tail (27.11, Q-0273: the task's log got that tail, and the reviewer could not find the new tests' lines)
                    try:
                        full_log.parent.mkdir(parents=True, exist_ok=True)
                        whole = self.suite_full_log(shared)
                        full_log.write_text(whole.read_text(encoding="utf-8", errors="replace") if whole is not None else shared, encoding="utf-8")
                    except OSError as exc:
                        log.warning("full test output not kept in %s: %s", full_log, exc)
                return shared
        return self.suite_tests(str(sha), dest, full_log)

    def batch_suite(self, t: dict[str, Any], sha: str) -> str | None:
        """The report of the suite run on the head of the main branch, for a task whose commit is in that head — or None:
        the commit is not in the head, or the head is RED. One run per head, whichever review asks first; the others wait
        for it instead of each running the suite (they hold their slots meanwhile, but not the processor). The result is
        kept on disk by commit, so the next cycle of a chain does not run it again.

        A red head: nobody takes the shared result. Every task of the batch gets its own run on its own commit, exactly as
        before the switch — the task whose commit turns the suite red is the one whose review reads the failures and sends
        it back to its author; the tasks merged before it pass on their own green runs. The PO gets one observation per
        red head."""
        cache = self.st.data_dir / "cache" / "suite" / self.p.slug
        with self.repo_lock:
            head = gitops.head(self.p.repo_dir)
            inside = bool(head) and gitops.is_ancestor(self.p.repo_dir, sha, head)
        if not inside:
            return None
        covered = self.suite_covering(cache, sha)
        if covered is not None:
            # 27.11, the first live cycle: a second review found the head moved by a merge and ran the whole suite again
            # (692 s), though a green run on a commit that held its task was 15 minutes old. Any green run that contains the
            # task's commit stands for it.
            self.store.event("review.suite_reused", t["id"], "dispatcher", {"head": str(covered["sha"])[:12], "sha": sha[:12], "earlier": True})
            return SUITE_NOTE.format(head=str(covered["sha"])[:12], sha=sha[:12]) + str(covered["report"])
        with self._suite_mu:
            going = self._suite_going
            lock = self._suite_locks.setdefault(head, threading.Lock())
        if going and going != head:
            with self.repo_lock:
                waits = gitops.is_ancestor(self.p.repo_dir, sha, going)
            if waits:
                # a run on another commit that holds this task is going: its result will do — wait for it, not beside it
                lock = self._suite_locks.setdefault(going, threading.Lock())
                with lock:
                    pass
                covered = self.suite_covering(cache, sha)
                if covered is not None:
                    self.store.event("review.suite_reused", t["id"], "dispatcher", {"head": str(covered["sha"])[:12], "sha": sha[:12], "earlier": True})
                    return SUITE_NOTE.format(head=str(covered["sha"])[:12], sha=sha[:12]) + str(covered["report"])
                with self._suite_mu:
                    lock = self._suite_locks.setdefault(head, threading.Lock())
        f = cache / f"{head}.json"
        with lock:
            rec = None
            if f.exists():
                try:
                    rec = json.loads(f.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    rec = None
            if rec is None:
                with self._suite_mu:
                    self._suite_going = head
                t0 = time.time()
                cache.mkdir(parents=True, exist_ok=True)
                suite_dir = self.p.work_dir / self.cycle_id / f"suite-{head[:12]}"
                report = self.suite_tests(head, suite_dir, cache / f"{head}.log")
                if self.p.guards_cfg.get("drop_checkouts") and not self.dry_run and remove_tree(suite_dir):
                    log.info("%s: suite checkout %s removed: its result is in the cache", self.p.slug, suite_dir.name)
                rec = {"sha": head, "passed": tests_passed(report), "report": report, "at": utcnow(), "seconds": round(time.time() - t0, 1),
                       "cycle": self.cycle_id, "for": t["id"]}
                cache.mkdir(parents=True, exist_ok=True)
                tmp = f.with_suffix(".tmp")
                tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
                tmp.replace(f)
                for old_f in sorted(cache.glob("*.json"), key=lambda x: x.stat().st_mtime)[:-SUITE_CACHE_KEEP]:
                    old_f.unlink(missing_ok=True)
                    old_f.with_suffix(".log").unlink(missing_ok=True)
                self.store.event("review.suite_run", head[:12], "dispatcher", {"passed": rec["passed"], "seconds": rec["seconds"], "for": t["id"]})
                log.info("%s: the suite ran once on the head %s for the reviews of this batch: %s in %.0fs", self.p.slug, head[:12],
                         "green" if rec["passed"] else "RED", rec["seconds"])
                if not rec["passed"]:
                    self.store.add_observation({
                        "title": f"The test suite is red on the main branch at {head[:10]}", "classification": "defect", "source": "dispatcher",
                        "actual": "Every task merged up to this commit is now tested on its own commit, so its review names the one that broke "
                                  "the suite and sends it back. Tail of the run:\n" + str(rec["report"])[-1200:],
                        "fingerprint": f"suite-red-{head[:12]}", "run_id": f"{self.cycle_id}-suite"})
        with self._suite_mu:
            if self._suite_going == head:
                self._suite_going = ""
        if not rec.get("passed"):
            self.store.event("review.suite_red", t["id"], "dispatcher", {"head": head[:12]})
            log.info("%s: %s: the suite is red on the head %s — the task is tested on its own commit %s", self.p.slug, t["id"], head[:12], sha[:12])
            return None
        self.store.event("review.suite_reused", t["id"], "dispatcher", {"head": head[:12], "sha": sha[:12]})
        return SUITE_NOTE.format(head=head[:12], sha=sha[:12]) + str(rec["report"])

    def suite_full_log(self, shared: str) -> Path | None:
        """The file with the whole output of the shared run whose report is `shared` (None = it was not kept)."""
        m = re.search(r"the suite was run once on commit ([0-9a-f]{7,40})", shared[:400])
        if not m:
            return None
        hits = sorted((self.st.data_dir / "cache" / "suite" / self.p.slug).glob(f"{m.group(1)}*.log"))
        return hits[0] if hits else None

    def suite_covering(self, cache: Path, sha: str) -> dict[str, Any] | None:
        """The newest GREEN kept result of the suite whose commit contains `sha` (None = there is none)."""
        try:
            files = sorted(cache.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)
        except OSError:
            return None
        for f in files:
            try:
                rec = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not rec.get("passed") or not rec.get("sha"):
                continue
            with self.repo_lock:
                try:
                    if gitops.is_ancestor(self.p.repo_dir, sha, str(rec["sha"])):
                        return rec
                except (gitops.GitError, OSError):
                    continue
        return None

    def docs_only_change(self, sha: str, pre_merge: bool) -> bool:
        """Does the reviewed commit change documents only (`DOC_SUFFIXES`)? A merged task: the merge commit against its
        first parent; a task reviewed before the merge: its branch head against the base branch. Any doubt — no files,
        an unknown commit, a git error — is «no»: the tests run."""
        try:
            repo = self.p.repo_dir
            if pre_merge:
                ref = f"origin/{self.p.repo_branch}" if gitops.has_remote(repo) else self.p.repo_branch
                out = gitops.git(repo, "diff", "--name-only", f"{ref}...{sha}")
            else:
                out = gitops.git(repo, "diff", "--name-only", f"{sha}^1", sha)
        except (gitops.GitError, OSError):
            return False
        files = [ln.strip() for ln in out.splitlines() if ln.strip()]
        # 04.12 (Hit the Line): the writer's branch also carries the dispatcher's fact-check reports (`<stem>.factcheck.json`) —
        # documents about documents; a branch of drafts and their reports was tested 10–45 min a review
        return bool(files) and all(f.lower().endswith(DOC_SUFFIXES) or factcheck_mod.is_report(f) for f in files)

    def apply_review(self, t: dict[str, Any], rr: RunResult) -> str | None:
        """The verdict of a finished review run → the store. `t` is the task as it is NOW (read after the run).
        Returns the reviewer's summary when the verdict is a pass of a task that is not merged yet (`pre_merge`): the
        caller merges it after it has left the store lock (`review_task`); else None."""
        if not (rr.ok and rr.structured):
            n_bad = bump_inconclusive(t)                  # L-01: counted for the reviewed commit only
            self.store.save_task(t)
            if n_bad >= 3 and not self.retry_review(t, "test_tooling", f"the review run failed: {rr.error}"):
                self.store.transition(t["id"], "blocked", "reviewer", f"review failed to run 3×: {rr.error}", force=True)
                self.ask_after_failures(t, "review", 3, rr.error)
            return
        v = rr.structured
        if v.get("verdict") == "inconclusive":
            v = {**v, "inconclusive_reason": inconclusive_reason(v)}
        elif v.get("verdict") == "fail" and fail_reason(v):
            v = {**v, "fail_reason": fail_reason(v), "first_failure": f"{v.get('first_failure') or ''} {FAIL_REDESIGN_TODO}".strip()}
        self.store.add_review(t["id"], v, f"{self.cycle_id}-review-{t['id']}")
        for o in v.get("observations") or []:
            self.store.add_observation({**o, "source": "reviewer", "task": t["id"], "run_id": f"{self.cycle_id}-review-{t['id']}",
                                        "fingerprint": fingerprint("review", o.get("classification", ""), o.get("url", ""), o.get("title", ""))})
        verdict = v.get("verdict")
        if verdict == "pass" and "scenarios" in v:
            loose = unquoted_criteria(v)
            if loose:
                # L-15 (new version; ai-battles T-1583, T-1643: a test «passed» while the button was off the screen): a criterion
                # the tester calls met by a test, without quoting the spec's asserting line that checks it, is not a pass
                verdict = "inconclusive"
                v = {**v, "verdict": verdict, "inconclusive_reason": "no_assertion",
                     "first_failure": "met by a test without the spec's asserting line: " + "; ".join(f"«{_short_text(c, 100)}»" for c in loose[:4])}
                self.store.event("review.no_assertion", t["id"], "dispatcher", {"criteria": [c[:160] for c in loose[:6]]})
        if replan.is_probe(t):
            # L-02 (new version): a probe of a replan «works» only by the reviewer's pass, not by its author's self-check;
            # it never merges — the verdict goes to the stuck task through `settle_replans`
            works = verdict == "pass"
            self.store.transition(t["id"], "done", "reviewer", f"probe {'works' if works else 'does not work'} by its review ({verdict}): "
                                  f"{_short_text(v.get('first_failure') or v.get('summary'), 240)}", force=True, assignee_run=None, probe_works=works)
            return
        if verdict in ("pass", None, "inconclusive") and self.content_without_post(t):
            # a marketing task is accepted only by a recorded publication (release-radar T-0006 went `accepted` on
            # "inconclusive 3×" with posted 0); the PO re-plans it instead
            self.store.transition(t["id"], "blocked", "reviewer", "content task without a recorded publication: nothing to accept",
                                  force=True, blocked_by="po")
            self.store.ask(from_="reviewer", to="po", question=f"Task {t['id']} ({t.get('title', '')[:80]}) has no recorded publication; "
                           "re-plan it (new slot with not_before) or close it with close_tasks.", task_id=t["id"], blocks=[t["id"]])
            return
        if verdict == "pass" and t.get(PRE_MERGE):
            # reviewed on its branch: the pass is what merges it (by the caller, outside the store lock); a conflict returns it
            # to its author — nothing was live
            return str(v.get("summary") or "passed")
        elif verdict == "pass":
            self.store.transition(t["id"], "accepted", "reviewer", v.get("summary", "")[:300], accepted_at=utcnow(),
                                  check={"verdict": "pass", "by": "reviewer", "sha": str(t.get("released_sha") or "")})   # L-06
        elif verdict == "fail":
            self.record_failed_check(t, str(v.get("first_failure") or v.get("summary") or "failed its review"))
            self.note_failed_support(t, str(v.get("first_failure") or v.get("summary") or "failed its review"))
            fails = int(t.get("review_fails") or 0) + 1
            if fails >= int(self.st.cycle.get("max_review_fails", 2)):
                self.store.transition(t["id"], "blocked", "reviewer", f"failed review {fails}×: {v.get('first_failure', '')[:200]}",
                                      review_fails=fails, blocked_by="review", last_review=v)
                self.ask_after_review(t, f"Task {t['id']} failed review {fails} times: {v.get('first_failure', '')}. "
                                         f"Narrow the task, drop it, or re-specify?")
            else:
                self.store.transition(t["id"], "in_progress", "reviewer",
                                      f"failed{' [' + v['fail_reason'] + ']' if v.get('fail_reason') else ''}: {v.get('first_failure', '')[:200]}",
                                      review_fails=fails, last_review=v)
        else:
            n_bad = bump_inconclusive(t)                  # L-01: counted for the reviewed commit only
            reason = str(v.get("inconclusive_reason") or "other")
            t["last_inconclusive_reason"] = reason
            self.store.save_task(t)
            if n_bad >= INCONCLUSIVE_LIMIT:
                # L-02 (new version, Р6-а): «not checked» never becomes «accepted» — the PO decides
                # owner 22.11 (ai-battles day review): on 22.11 ten tasks were accepted by this rule with nobody having
                # seen the result, the description field among them. No proof → no acceptance: the PO decides.
                why = _short_text(v.get("first_failure") or v.get("limits") or v.get("summary"), 300)
                if self.return_from_review(t, v, why):
                    return
                returned = int(t.get("review_returns") or 0)
                if returned:
                    why = f"{why} (already returned to work {returned} time(s) for this, and still unproven)"
                self.store.transition(t["id"], "blocked", "reviewer",
                                      f"inconclusive {INCONCLUSIVE_LIMIT}× [{v['inconclusive_reason']}]: not accepted without proof: {why}"[:400],
                                      force=True, blocked_by="review")
                self.ask_after_review(t, f"Task {t['id']} ({str(t.get('title') or '')[:80]}) could not be checked {INCONCLUSIVE_LIMIT} times: {why}. "
                                         "Nobody has seen its result. Create a check that can run (a scenario, a screenshot, a narrower task) "
                                         "or close the task with close_tasks; do not treat it as accepted.")

    def ask_after_review(self, t: dict[str, Any], question: str) -> None:
        """The review gave up on a task (failed twice, unproven three times) and the task is `blocked`. Before 27.11 the
        question went to the PO bound to nothing: his answer moved nothing, he could only close the task, and what he did not
        close lay there until a person took it out (ai-battles: T-0119, T-0201, T-0313 for 2–5 days; 14 cases on 26–27.11,
        seven taken out by hand). `cycle.escalation.review_exit`: the question is BOUND to the task — any answer puts it back
        to work with the answer in the role's prompt. After REVIEW_ASKS_MAX such rounds the owner is asked instead."""
        cur = self.store.task(t["id"]) or t
        asked = int(cur.get("review_asks") or 0)
        to = "owner" if asked >= REVIEW_ASKS_MAX else "po"
        if to == "owner":
            question = f"{question} (The PO has sent it back to work {asked} times already and the review gave up again.)"
        else:
            question = f"{question} Your answer goes to the role with the task and puts it back to work: say what to fix. To drop it, use close_tasks."
        cur["review_asks"] = asked + 1
        self.store.save_task(cur)
        self.store.ask(from_="reviewer", to=to, question=question, task_id=t["id"])
        log.info("%s: %s: the review gave up — question to the %s, bound to the task (round %d of %d before the owner)", self.p.slug, t["id"], to,
                 asked + 1, REVIEW_ASKS_MAX)

    def blocked_without_question(self) -> list[dict[str, Any]]:
        """`blocked` tasks older than BLOCKED_LIST_AFTER_H that no open question is bound to: nothing in the system will
        move them. Oldest first."""
        bound = {tid for q in self.store.questions(["open"]) for tid in (q.get("blocks") or [])}
        out = []
        for t in self.store.tasks(["blocked"]):
            hist = t.get("history") or []
            since = parse_ts(hist[-1].get("ts")) if hist else parse_ts(t.get("created"))
            if t["id"] in bound or not since:
                continue
            since = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
            age_h = (_now() - since).total_seconds() / 3600
            if age_h >= BLOCKED_LIST_AFTER_H:
                out.append({"task_id": t["id"], "role": t.get("role"), "title": _short_text(t.get("title"), 90), "blocked_for_h": round(age_h, 1),
                            "why": _short_text(hist[-1].get("note") if hist else "", 240), "returned_before": int(t.get("review_asks") or 0)})
        return sorted(out, key=lambda x: -x["blocked_for_h"])[:BLOCKED_LIST_MAX]

    def proposed_block(self) -> str:
        """`cycle.queue.remind_parked`: `proposed` tasks nobody has promoted for PARKED_AFTER_H hours, as a block of the PO's
        prompt ("" = the switch is off or there are none). A proposed task leaves that state only by the PO's
        `promote_tasks` or `close_tasks`; without a reminder it lies there (ai-battles 27.11: T-0623, ten hours)."""
        if not self.p.queue_cfg["remind_parked"]:
            return ""
        items = parked_tasks(self.store, "proposed")
        if not items:
            return ""
        return ("# PROPOSED TASKS NOBODY HAS PROMOTED (they start only when you promote them)\n"
                "Decide each: `promote_tasks` [{task_id, hypothesis}] when it should be done now, `close_tasks` when it should not. "
                "Leaving one here is a decision too — say so in the digest in one line.\n" + prompts._y(items))

    def blocked_block(self) -> str:
        """The list above as a block of the PO's prompt ("" when nothing lies there)."""
        items = self.blocked_without_question()
        if not items:
            return ""
        return ("# BLOCKED TASKS NOBODY IS MOVING (no open question is bound to them: without you they lie there for good)\n"
                "Decide each one now: `return_tasks` [{task_id, what_to_fix}] puts it back to work with your instruction in the role's "
                f"prompt (at most {REVIEW_ASKS_MAX} times per task; after that the owner is asked); `close_tasks` drops it, with "
                "`replaced_by` when another task carries the work.\n" + prompts._y(items))

    def apply_task_returns(self, items: list[dict[str, Any]]) -> list[str]:
        """The PO's `return_tasks` (`cycle.escalation.review_exit`): a blocked task goes back to `ready` with what to fix on
        its card (`po_fix`, shown to the role). A task returned REVIEW_ASKS_MAX times already is not returned again: the
        owner gets a question bound to it. Returns the notes for the log."""
        notes: list[str] = []
        for it in items or []:
            tid, fix = str(it.get("task_id") or ""), " ".join(str(it.get("what_to_fix") or "").split())[:PO_FIX_CHARS]
            t = self.store.task(tid)
            if not t or t.get("state") != "blocked" or not fix:
                notes.append(f"{tid}: not returned ({'no such task' if not t else 'it is ' + str(t.get('state')) if t.get('state') != 'blocked' else 'what_to_fix is empty'})")
                continue
            asked = int(t.get("review_asks") or 0)
            if asked >= REVIEW_ASKS_MAX:
                self.store.ask(from_="po", to="owner", task_id=tid,
                               question=f"Task {tid} ({_short_text(t.get('title'), 80)}) was sent back to work {asked} times and is blocked again: "
                                        f"{_short_text((t.get('history') or [{}])[-1].get('note'), 240)}. The PO wants to return it once more with: {fix}. "
                                        "Return it, close it, or say what to change.")
                notes.append(f"{tid}: returned {asked} times already — the owner is asked")
                continue
            fixes = list(t.get("po_fix") or []) + [{"at": utcnow(), "what_to_fix": fix}]
            self.store.transition(tid, "ready", "po", f"returned to work by the PO: {fix}"[:500], force=True, blocked_by=None, assignee_run=None,
                                  review_asks=asked + 1, po_fix=fixes[-PO_FIX_MAX:])
            self.store.event("task.returned", tid, "po", {"what_to_fix": fix[:300], "n": asked + 1})
            notes.append(f"{tid}: returned to work ({asked + 1} of {REVIEW_ASKS_MAX})")
        return notes

    def record_failed_check(self, t: dict[str, Any], why: str) -> None:
        """L-06 (new version): a failed review is the task's `check` — the field every dependency reads — and, when its code is
        merged, the decision about a rollback is asked NOW, when the task is blocked by the failure, not when it is closed
        (until slice L-13 makes the automatic rollback, a question to the PO; once per merged commit)."""
        sha = str(t.get("released_sha") or "")
        with self.store.lock:
            cur = self.store.task(t["id"]) or t
            cur["check"] = {"verdict": "fail", "by": "reviewer", "sha": sha, "why": why[:300]}
            asked = cur.get("rollback_asked") == sha
            if sha and not asked:
                cur["rollback_asked"] = sha
            self.store.save_task(cur)
        if not sha or asked:
            return
        if self.code_fate_cfg()["mode"] == "keep":
            # the sixth check: in the race nothing reverts main — no «roll back or fix forward», the task is fixed forward
            self.store.event("task.rollback_not_asked", t["id"], "dispatcher", {"sha": sha, "why": "cycle.code_fate.mode: keep"})
            return
        below = [x["id"] for x in self.store.tasks() if t["id"] in [str(y) for y in (x.get("depends_on") or [])]
                 and x.get("state") not in ("done", "rejected")]
        self.store.ask(from_="dispatcher", to="po", task_id=None, question=(
            f"Task {t['id']} ({_short_text(t.get('title'), 80)}) failed its review after its code was merged ({sha[:10]}): {_short_text(why, 240)}. "
            + (f"Tasks standing on it wait now: {', '.join(below[:8])}. " if below else "")
            + f"Roll its commit back (a revert task for {sha[:10]}), or fix it forward in {t['id']} — say which."))
        self.store.event("task.rollback_asked", t["id"], "dispatcher", {"sha": sha, "waiting": below[:20]})

    def note_failed_support(self, t: dict[str, Any], why: str) -> int:
        """`cycle.dependencies.at_merge`: task `t` failed its review, and other tasks were started on it while it was merged
        and unreviewed. They are not touched — but each gets a line on its card (`support_failed`, shown to the role in its
        next run) and an event, so whoever works on it next knows the ground moved. Returns how many were told."""
        if self._dep_merged is None:
            return 0
        n = 0
        for d in self.store.tasks(list(SUPPORT_STARTED)):
            if t["id"] not in [str(x) for x in (d.get("depends_on") or [])] or d["id"] == t["id"]:
                continue
            cur = self.store.task(d["id"]) or d
            notes = list(cur.get("support_failed") or [])
            if any(x.get("task") == t["id"] and x.get("why") == why[:SUPPORT_WHY_CHARS] for x in notes):
                continue
            notes.append({"task": t["id"], "at": utcnow(), "why": why[:SUPPORT_WHY_CHARS]})
            cur["support_failed"] = notes[-SUPPORT_NOTES_MAX:]
            self.store.save_task(cur)
            self.store.event(SUPPORT_FAILED_EVENT, cur["id"], "dispatcher", {"support": t["id"], "state": cur.get("state"), "why": why[:200]})
            log.warning("%s: %s was started on %s, which has now failed its review: %s", self.p.slug, cur["id"], t["id"], why[:160])
            n += 1
        return n

    # three unproven reviews: back to work with a named reason (owner 26.11, rework slice 2b) ---------------------------

    def retry_review(self, t: dict[str, Any], reason: str, why: str) -> bool:
        """An unproven review whose reason is the environment's (the e2e lock, a server that did not start, the tooling):
        the task stays `released` and is reviewed again — `REVIEW_ENV_RETRIES` times per task. True = handled."""
        if not self.p.escalation_cfg["review_return"]:
            return False
        used = int(t.get("review_env_retries") or 0)
        if used >= REVIEW_ENV_RETRIES:
            return False
        t = self.store.task(t["id"]) or t
        t["review_env_retries"] = used + 1           # L-01: the count of the commit stays; the next «not checked» gives up
        t.setdefault("history", []).append({"ts": utcnow(), "actor": "dispatcher", "from": t.get("state"), "to": t.get("state"),
                                            "note": f"review retried ({used + 1} of {REVIEW_ENV_RETRIES}): unproven 3× [{reason}], the environment's: {why}"[:500]})
        self.store.save_task(t)
        self.store.event(REVIEW_RETRY_EVENT, t["id"], "dispatcher", {"reason": reason, "n": used + 1, "why": why[:200]})
        log.info("%s: %s: unproven 3× [%s] is the environment's — review retried (%d of %d)", self.p.slug, t["id"], reason, used + 1, REVIEW_ENV_RETRIES)
        return True

    def return_from_review(self, t: dict[str, Any], v: dict[str, Any], why: str) -> bool:
        """The third `inconclusive` of a released task, `cycle.escalation.review_return` on. The SAME task goes back to
        its role (`in_progress`, like a failed review) with the reason word and what to do about it — no block, no PO
        question, no new «proof» task. True = handled; False = the old rule applies (switch off, or the task was already
        returned `REVIEW_RETURN_MAX` times)."""
        if not self.p.escalation_cfg["review_return"]:
            return False
        reason = str(v.get("inconclusive_reason") or "other")
        if reason in REVIEW_RETRY_REASONS:
            return self.retry_review(t, reason, why)
        used = int(t.get("review_returns") or 0)
        if used >= REVIEW_RETURN_MAX:
            return False
        todo = REVIEW_RETURN_TODO.get(reason) or REVIEW_RETURN_TODO["other"]
        last = {**{k: v.get(k) for k in ("criteria", "summary")}, "verdict": "unproven", "return_reason": reason,
                "first_failure": f"NOT PROVEN, reason `{reason}`: three reviews could not confirm this task, so it is back with you. {todo} "
                                 f"The reviewer's words: {why}"}
        self.store.transition(t["id"], "in_progress", "reviewer", f"returned from review: unproven {INCONCLUSIVE_LIMIT}× [{reason}]: {why}"[:400],
                              force=True, review_returns=used + 1, last_review=last, assignee_run=None)
        self.store.event(REVIEW_RETURN_EVENT, t["id"], "reviewer", {"reason": reason, "n": used + 1, "why": why[:200]})
        log.info("%s: %s: unproven 3× [%s] → back to work (%d of %d)", self.p.slug, t["id"], reason, used + 1, REVIEW_RETURN_MAX)
        return True

    def review_tests_timeout(self) -> int:
        """product.yaml `review: {tests_timeout_s: N}`: how long one command of the tests before a review (and before a
        merge) may run. 27.11, ai-battles: `npm run build && npm test` was cut at 900 s twice on a server loaded to 28–31 on
        8 cores (Q-0260). A value outside REVIEW_TEST_TIMEOUT_RANGE or not a number: the default, with a warning."""
        raw = (self.p.raw.get("review") or {}) if isinstance(self.p.raw.get("review"), dict) else {}
        v = raw.get("tests_timeout_s")
        if v is None:
            return REVIEW_TEST_TIMEOUT_S
        lo, hi = REVIEW_TEST_TIMEOUT_RANGE
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            log.warning("%s: review.tests_timeout_s=%r is not a whole number in %d..%d — %d in use", self.p.slug, v, lo, hi, REVIEW_TEST_TIMEOUT_S)
            return REVIEW_TEST_TIMEOUT_S
        return v

    def playtest_due(self, t: dict[str, Any]) -> bool:
        """Game profile (owner 20.11, slice 4): a developer's or designer's change is accepted by the tester playing it; a
        document task (game-designer) and anything the task marks `playtest: false` stay with the reviewer."""
        return (self.p.profile == "game" and str(t.get("role") or "developer") in PLAYTEST_ROLES and t.get("playtest") is not False
                and not self.dry_run and self.runner is not None)

    def start_playtest(self, t: dict[str, Any], result: dict[str, Any] | None, sha: str, fallback_prompt: str, tests: str = "",
                       force_local: bool = False):
        """Start the server from the merged commit for the tester. Returns (server, prompt, tools, env); on failure
        (no Node, run_cmd missing, health never answered) returns (None, reviewer prompt + the reason, …) so the reviewer
        still judges what it can, and the PO gets one environment_error observation. `tests` is the dispatcher's unit-test
        run from the repo_only path (not repeated here)."""
        work = self.p.work_dir / self.cycle_id / f"playtest-{t['id']}"      # its own folder: the review checkout is read-only
        out_dir = self.p.dir / "reviews" / t["id"]
        out_dir.mkdir(parents=True, exist_ok=True)
        unit_log = out_dir / UNIT_LOG_NAME
        if not tests:
            try:
                tests = self.review_tests(t, sha, work / "tests-run", unit_log)
            except Exception as e:  # noqa: BLE001
                tests = f"(the dispatcher could not run the tests: {str(e)[:300]})"
        try:
            server = playtest.start(self.p, self.p.repo_dir, sha, work, lock=self.repo_lock, **({"force_local": True} if force_local else {}),
                                    **({"prepare": self.seed_node_modules} if self.p.node_cache_cfg["enabled"] else {}))
        except (playtest.PlaytestError, gitops.GitError, OSError) as exc:
            reason = str(exc)[:1500]
            log.warning("%s: play-test server for %s not started: %s", self.p.slug, t["id"], reason[:200])
            self.store.event("playtest.failed", t["id"], "dispatcher", {"reason": reason[:400]})
            self.store.add_observation({"title": f"Play-test server could not start for {t['id']}: {reason.splitlines()[0][:90]}",
                                        "classification": "environment_error", "source": "dispatcher", "task": t["id"], "url": self.p.site_base,
                                        "actual": reason[:400], "fingerprint": f"playtest-failed-{t['id']}", "run_id": f"{self.cycle_id}-review-{t['id']}"})
            prompt = fallback_prompt + f"\n# PLAY-TEST SERVER — NOT AVAILABLE\nThe dispatcher could not start the server from commit {sha}:\n{reason}\n" \
                                       "Judge what the checkout and the test run show; put the rest into `limits` as `not observable: server not started`.\n"
            return None, prompt, None, None
        hosts = self._allowed_hosts("tester").split(",") + [playtest.HOST]
        env = {"TEAM_PLAY_CWD": str(server.dest), "TEAM_PLAY_BASE_URL": server.base_url, "TEAM_PLAY_OUT": str(out_dir),
               "TEAM_PLAY_SERVER_LOG": str(server.log_path or ""), "TEAM_ALLOWED_HOSTS": ",".join(dict.fromkeys(h for h in hosts if h)),
               **({"TEAM_PLAY_UNIT_LOG": str(unit_log)} if unit_log.exists() else {}), **self.test_server_env(),
               **tester_bash_timeouts()}
        prompt = prompts.tester_prompt(self.p, t, result, sha, base_url=server.base_url, local=server.local, checkout=server.dest,
                                       out_dir=out_dir, tests=tests, server_notes=server.notes,
                                       test_flags=sorted(f for f in env.get("TEAM_PLAY_TEST_FLAGS", "").split(",") if f) if env.get("TEAM_PLAY_TEST_ENV") else None,
                                       unit_log=unit_log.exists())
        self.store.event("playtest.started", t["id"], "dispatcher", {"base_url": server.base_url, "local": server.local})
        return server, prompt, list(TESTER_TOOLS), env

    def test_server_env(self) -> dict[str, str]:
        """product.yaml `playtest: {test_env: {NAME: value}, test_flags: [NAME, …]}` (rework slice 6) for `team-play
        shots|screenshot --local`: the variables of a test server and the names the tester may set with `--env`. Empty
        when the product has no `test_env` — the tools then say that the local mode is not set up."""
        cfg = self.p.raw.get("playtest")
        cfg = cfg if isinstance(cfg, dict) else {}
        te = cfg.get("test_env")
        if not isinstance(te, dict) or not te or not self.p.run_cmd:
            return {}
        name = re.compile(r"^[A-Z][A-Z0-9_]{1,60}$")
        bad = [str(k) for k in te if not name.match(str(k))] + [str(f) for f in (cfg.get("test_flags") or []) if not name.match(str(f))]
        if bad:
            log.warning("%s: product.yaml playtest: %s is not a variable name (A-Z, 0-9, _) — dropped", self.p.slug, ", ".join(bad))
        return {"TEAM_PLAY_TEST_ENV": json.dumps({str(k): str(v) for k, v in te.items() if name.match(str(k))}),
                "TEAM_PLAY_TEST_FLAGS": ",".join(str(f) for f in (cfg.get("test_flags") or []) if name.match(str(f))),
                "TEAM_PLAY_RUN_CMD": self.p.run_cmd, "TEAM_PLAY_HEALTH_PATH": self.p.health_path or playtest.DEFAULT_HEALTH_PATH}

    def content_without_post(self, t: dict[str, Any]) -> bool:
        if str(t.get("role") or "") != "marketer":
            return False
        if is_plan_task(t):             # a marketing plan is accepted by its file, never by a post
            return not prompts.plan_path(self.p).exists()
        n = self.store.db.execute("SELECT COUNT(*) FROM posts WHERE task_id=?", (t["id"],)).fetchone()[0]
        return int(n or 0) == 0

    # triage: PO ------------------------------------------------------------------------------------

    DEV_IDLE_FILE = "dev-idle-po"         # products/<slug>/dev-idle-po: ISO time the PO was last woken for an idle developer

    def dev_idle_due(self, now: datetime | None = None) -> bool:
        """The developer has nothing ready: wake the PO for defect/quality work at most every `cycle.dev_idle_po_every_h`."""
        every = float(self.st.cycle.get("dev_idle_po_every_h", 12) or 0)
        if every <= 0:
            return False
        try:
            prev = datetime.fromisoformat((self.p.dir / self.DEV_IDLE_FILE).read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return True
        return (now or datetime.now(timezone.utc)) - prev >= timedelta(hours=every)

    def mark_dev_idle(self, now: datetime | None = None) -> None:
        (self.p.dir / self.DEV_IDLE_FILE).write_text((now or datetime.now(timezone.utc)).isoformat(timespec="seconds"), encoding="utf-8")
        log.info("%s: developer idle, PO woken for defect/quality work", self.p.slug)

    QUEUE_WAKE_FILE = "queue-wake-po"     # products/<slug>/queue-wake-po: ISO time the PO was last woken for a low ready queue

    def ready_queue(self) -> dict[str, tuple[int, int]]:
        """role → (ready tasks, seats) for the roles whose queue the PO keeps filled (`QUEUE_ROLES`: the developer — the
        other roles' work is cut from what the developer's tasks need, not kept in stock) and that have a seat
        (rework slice 9)."""
        slots = self.execute_slots()
        ready = self.store.tasks(["ready"])
        out = {}
        for r in QUEUE_ROLES:
            seats = int(slots.get(r) or slots.get("*") or 0)
            if seats > 0:
                out[r] = (sum(1 for t in ready if str(t.get("role") or "developer") == r), seats)
        return out

    def queue_wake_due(self, now: datetime | None = None) -> bool:
        """The PO was not woken for a low queue within `cycle.queue.wake_every_min`."""
        try:
            prev = datetime.fromisoformat((self.p.dir / self.QUEUE_WAKE_FILE).read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return True
        return (now or datetime.now(timezone.utc)) - prev >= timedelta(minutes=int(self.p.queue_cfg["wake_every_min"]))

    def mark_queue_wake(self, now: datetime | None = None) -> None:
        (self.p.dir / self.QUEUE_WAKE_FILE).write_text((now or datetime.now(timezone.utc)).isoformat(timespec="seconds"), encoding="utf-8")

    def create_standing_tasks(self) -> list[str]:
        """Standing directions (owner 21.11, team/standing.py): the dispatcher itself creates the next task of every
        direction that is due — none of its tasks open and `every_h` passed since the last one was created. No PO run is
        needed; the PO finds the task in its backlog in the same phase. Nothing is created in a dry run or while the
        product is stopped (STOP file, `paused`, onboarding not finished); a direction gated to a later stage waits."""
        stop = self.stopped()
        if stop:
            log.info("%s: standing directions skipped: stopped (%s)", self.p.slug, stop)
            return []
        created: list[str] = []
        for d, t in standing.stale_tasks(self.p, self.store, _now()):
            # L-12, Д4: the task stands longer than the direction's term — a new one is created below; the PO decides this one
            if self.dry_run or (t.get("standing_asked") or "") == str(t.get("state")):
                continue
            q = self.store.ask(from_="dispatcher", to="po", blocks=[], question=(
                f"Task {t['id']} of the standing direction «{d.id}» stands ({t.get('state')}) longer than the direction's {d.every_h:g} h. "
                "A new task of the direction is created now. Close this one, or unblock it if its work is still needed."))
            t["standing_asked"] = str(t.get("state"))
            self.store.save_task(t)
            self.store.event("standing.stale", t["id"], "dispatcher", {"direction": d.id, "state": t.get("state"), "question": q["id"]})
        for d in standing.due(self.p, self.store, _now()):
            if self.dry_run:
                log.info("[dry-run] %s: would create the standing task `%s` (%s, role %s)", self.p.slug, d.id, d.cadence, d.role)
                continue
            created.append(standing.create_task(self.p, self.store, d, cycle_id=self.cycle_id)["id"])
        return created

    CUT_MAX_PER_CYCLE = 2                 # `cycle.queue.cut_on_design`: PO runs inside one execute phase for merged documents

    def cut_after_design(self, t: dict[str, Any]) -> None:
        """`cycle.queue.cut_on_design` (27.11): a design document was merged inside the execute phase — the PO runs now, in
        this lane, instead of in the triage of the next cycle; what it cuts is `ready` at once and a seat with refill takes
        it in this cycle. At most CUT_MAX_PER_CYCLE such runs per cycle; never raises."""
        if not self.p.queue_cfg["cut_on_design"] or self.dry_run or self.draining():
            return
        if str(t.get("type") or "") != "design" and str(t.get("role") or "") not in ("game-designer", "designer"):
            return
        if t.get("state") not in ("released", "accepted"):
            return
        with self._seat_lock:
            if self._cuts >= self.CUT_MAX_PER_CYCLE:
                return
            self._cuts += 1
        try:
            before = {x["id"] for x in self.store.tasks()}
            self.phase_triage(cut_for=t)
            created = len({x["id"] for x in self.store.tasks()} - before)
            self.store.event("triage.cut", t["id"], "dispatcher", {"created": created})
            log.info("%s: %s (a design document) was merged: the PO ran at once and created %d task(s)", self.p.slug, t["id"], created)
        except Exception as exc:  # noqa: BLE001 — the next cycle's triage reads the same observations
            log.exception("%s: PO run after the merged document %s failed: %s", self.p.slug, t["id"], exc)

    def phase_triage(self, cut_for: dict[str, Any] | None = None) -> None:
        """The PO's run. `cut_for`: a design task merged a moment ago (`cut_after_design`) — the run is not skipped, the
        prompt names the document, and the steps that belong to the start of a cycle are left out. One PO run at a time."""
        with self._po_lock:
            self._triage(cut_for)

    PO_SESSION_MAX_AGE_S = 3000           # the prompt cache lives an hour from its last use; an older session is not continued

    def po_session(self) -> dict[str, Any] | None:
        """The PO's CLI session of this cycle that a step after a merged task may continue (`cycle.po_prompt.after_session`):
        {id, cost, at, mono}, or None — the key is off, no PO run of this cycle left one, or it is older than the cache."""
        sess = getattr(self, "_po_session", None)
        if not sess or not self.p.po_prompt_cfg.get("after_session") or self.dry_run:
            return None
        if time.monotonic() - float(sess["mono"]) > self.PO_SESSION_MAX_AGE_S:
            log.info("%s: the PO session %s is older than %d s: not continued", self.p.slug, sess["id"], self.PO_SESSION_MAX_AGE_S)
            return None
        return sess

    def _triage(self, cut_for: dict[str, Any] | None = None) -> None:
        from . import deputy
        if cut_for is None:
            try:
                self.create_standing_tasks()      # before the PO reads the backlog: it sees the new tasks, not a gap to fill
            except Exception as exc:  # noqa: BLE001 — a bad `standing:` entry must not cost the product its triage
                log.exception("%s: standing directions failed: %s", self.p.slug, exc)
                self.store.event("standing.error", self.p.slug, "dispatcher", str(exc)[:300])
            try:
                deputy.run_for_product(self)      # owner away: answer owner questions by mandate before the PO reads them
            except Exception as exc:  # noqa: BLE001
                log.exception("%s: deputy failed: %s", self.p.slug, exc)
        try:
            self.split_day_tasks()                # С-4: the owner's game day → the day's texts (engine) + the rebuild (developer)
        except Exception as exc:  # noqa: BLE001
            log.exception("%s: game day split failed: %s", self.p.slug, exc)
        try:
            self.check_writer_seat()              # 09.12: the engine with no seat for the writer is a configuration error, said aloud
            self.cut_build_texts()                # 09.12: the build's writer task, once per product
            self.answer_engine_questions()        # 09.12: «I may not start the engine» → wait for the writer task, not for the PO
        except Exception as exc:  # noqa: BLE001
            log.exception("%s: the build's texts failed: %s", self.p.slug, exc)
        with self.store.lock:                     # review lanes may be writing tasks beside the triage
            self.hand_over_readouts()
            self.settle_replans()
            self.settle_narrower()
        try:
            self.settle_code_fates()              # L-13: the merged code of a rejected task that failed its check
        except Exception as exc:  # noqa: BLE001 — a revert that fails must not cost the triage
            log.exception("%s: code fates failed: %s", self.p.slug, exc)
            self.store.event("code.error", self.p.slug, "dispatcher", str(exc)[:300])
        stuck_md = replan.prompt_block(self.store, self.replan_cfg())
        stuck_md = "\n\n".join(x for x in (stuck_md, self.blocked_block(), self.proposed_block(), self.role_persona_block()) if x)
        new_obs = self.store.observations("new")
        qs = [q for q in self.store.questions(["open"]) if q.get("to") == "po"]
        active = [x for x in self.store.tasks(["ready", "claimed", "in_progress", "review", "released"]) if not self.merge_wait_holds(x)]
        idle = not active                                # the ninth check (С2): a task waiting for a writer's merge is no work
        dev_idle = not any(str(t.get("role") or "") == "developer" for t in active)
        dev_wake = dev_idle and self.dev_idle_due()
        qcfg = self.p.queue_cfg                          # rework slice 9: the PO cuts tasks ahead (off by default)
        queue = self.ready_queue() if qcfg["ahead"] else {}
        low = {r: n for r, (n, seats) in queue.items() if n < int(qcfg["target_ready"])}
        queue_wake = bool(low) and not idle and self.queue_wake_due()
        # L-27: an answer to «the queue is empty — what next» (the owner's, or the deputy's after an hour) wakes the PO with it
        next_answers = [q for q in self.store.questions(["answered"]) if q.get("queue_empty") and not q.get("handed")] if cut_for is None else []
        # the third check: while «what next» waits for its answer, an idle team does not wake the PO every cycle
        idle_wake = idle and not any(q.get("queue_empty") for q in self.store.questions(["open"]))
        if cut_for is None and not new_obs and not qs and not idle_wake and not dev_wake and not stuck_md and not queue_wake and not next_answers:
            log.info("%s: triage skipped (nothing new, team busy)", self.p.slug)
            return
        max_ready = int(qcfg["max_per_run"]) if qcfg["ahead"] else int(self.st.cycle.get("max_ready", 3))
        queue_md = ""
        if qcfg["ahead"] and queue:
            queue_md = ("# READY QUEUE (the seats take the next task the moment one is finished)\n"
                        + "\n".join(f"- {r}: {n} ready, {seats} seat(s)" for r, (n, seats) in sorted(queue.items()))
                        + f"\nKeep at least {qcfg['target_ready']} ready tasks for every role above: cut the next tasks of the current milestone and "
                          f"of the owner's approved plan now, in the order they should be done — up to {max_ready} in this run. Each must be able to "
                          "run beside the others (different files or screens; name `depends_on` where the order matters). Do not invent work to "
                          "fill the queue: when nothing more is certainly needed, propose fewer and say so in the digest.")
        if cut_for is not None:
            changes = ", ".join(str(c) for c in ((cut_for.get("results") or [{}])[-1].get("changes") or [])[:8])
            queue_md = ((queue_md + "\n\n") if queue_md else "") + (
                f"# JUST MERGED\nThe design task {cut_for['id']} «{_short_text(cut_for.get('title'), 100)}» was merged a moment ago"
                + (f" ({changes})" if changes else "") + ". Its proposals are among NEW OBSERVATIONS. Cut the tasks it calls for NOW, in the "
                "order they depend on each other: the seats are working and take them in this cycle. Decide the other observations as usual.")
        if next_answers:
            queue_md = ((queue_md + "\n\n") if queue_md else "") + (
                "# WHAT NEXT — THE ANSWER TO «THE QUEUE IS EMPTY» (L-27)\nThe developer had nothing to do and you cut nothing, so the owner "
                "was asked what comes next. The answer:\n" + "\n".join(f"- {q['id']} ({q.get('answered_by')}): {_short_text(q.get('answer'), 900)}"
                                                                for q in next_answers)
                + "\nCut the tasks this answer calls for now, in order, as `ready_tasks`.")
        if self.p.dependencies_cfg["in_answers"]:
            queue_md = ((queue_md + "\n\n") if queue_md else "") + (
                "# WAIT FOR A TASK\nWhen your answer to a question is «wait until task T-… is merged or accepted», put that task's id "
                "into the answer's `wait_for` and leave `not_before` empty: the blocked task returns to ready with it as a dependency "
                "and starts the moment it is met. `not_before` is for a date or an hour the task itself names, never for a guess of "
                "when another task will be done.")
        if queue_wake and cut_for is None:
            self.mark_queue_wake()
            self.store.event("queue.low", self.cycle_id, "dispatcher", {"low": low, "target": qcfg["target_ready"]})
            log.info("%s: the ready queue is low (%s; target %s): the PO is woken to cut ahead", self.p.slug,
                     ", ".join(f"{r} {n}" for r, n in low.items()), qcfg["target_ready"])
        latest = self.p.dir / "metrics" / "latest.md"
        gsc_md = self.p.dir / "metrics" / "gsc.md"               # owner 10.11: Search Console next to the log metrics
        seen_upto = runprofile.last_event_id(self.store)         # what this prompt can include; reviews go on writing beside it
        built = utcnow()                                         # what a later step in the same session counts «changed since» from
        prompt = prompts.po_prompt(self.p, self.store, cycle_id=self.cycle_id, observations=new_obs[:25], questions=qs,
                                   metrics_md=(latest.read_text(encoding="utf-8") if latest.exists() else "")
                                   + ("\n\n" + gsc_md.read_text(encoding="utf-8")[:3000] if gsc_md.exists() else ""),
                                   spent_today=self.store.spent_today(), cap=self.p.daily_cap,
                                   max_ready=max_ready, idle=idle, dev_idle=dev_idle,
                                   channel_caps=self.channel_caps(), stuck_md=stuck_md, queue_md=queue_md, after=cut_for)
        if dev_wake:
            self.mark_dev_idle()
        work = self.p.work_dir / self.cycle_id / "po"
        po_schema = schema("po-decision")
        if writer_mod.engine_on(writer_mod.settings(self.p)):
            writer_mod.allow_writer(po_schema, "ready_tasks")    # the second trial run of B (09.12): the build's texts need a writer task
        if max_ready > int(po_schema["properties"]["ready_tasks"].get("maxItems") or 0):
            po_schema["properties"]["ready_tasks"]["maxItems"] = max_ready      # the schema's own limit is the default of three
        label = "po" if cut_for is None else f"po-after-{cut_for['id']}"
        rr = None
        sess = self.po_session() if cut_for is not None else None
        if sess:
            # `cycle.po_prompt.after_session`: the step after a merged task continues the PO's session of this cycle — it
            # gets what changed since, the rest is read from the prompt cache of the earlier run
            step = prompts.po_after_prompt(self.p, self.store, cycle_id=self.cycle_id, after=cut_for, since=sess["at"],
                                           observations=new_obs[:25], questions=qs, spent_today=self.store.spent_today(),
                                           cap=self.p.daily_cap, max_ready=max_ready, stuck_md=stuck_md, queue_md=queue_md)
            log.info("%s: %s continues the PO session %s of this cycle (%d chars instead of %d)", self.p.slug, label, sess["id"],
                     len(step), len(prompt))
            rr = self.role_run("po", step, "po-decision", cwd=work, label=label, cap=2.0, allowed_tools=[], max_turns=8,
                               schema_obj=po_schema, resume=(sess["id"], sess["cost"]))
            if rr is not None and rr.ok and rr.structured:
                self._po_session = {"id": rr.session_id or sess["id"], "cost": sess["cost"] + float(rr.cost_usd or 0.0), "at": built,
                                    "mono": time.monotonic()}
                self.store.event("po.session_step", self.cycle_id, "dispatcher", {"label": label, "session": sess["id"], "chars": len(step),
                                                                                 "full_chars": len(prompt), "cost_usd": rr.cost_usd})
            else:
                log.warning("%s: %s: the step in the PO session %s gave no decision (%s): the whole prompt goes in a run of its own",
                            self.p.slug, label, sess["id"], getattr(rr, "error", None) or "no run")
                self.store.event("po.session_lost", self.cycle_id, "dispatcher", {"label": label, "session": sess["id"],
                                                                                 "error": str(getattr(rr, "error", None) or "no run")[:300]})
                self._po_session = None
                rr, label = None, label + "-full"
        if rr is None:
            rr = self.role_run("po", prompt, "po-decision", cwd=work, label=label, cap=2.0, allowed_tools=[], max_turns=8, schema_obj=po_schema)
            if rr is not None and rr.ok and rr.structured and rr.session_id and self.p.po_prompt_cfg.get("after_session"):
                self._po_session = {"id": rr.session_id, "cost": float(rr.cost_usd or 0.0), "at": built, "mono": time.monotonic()}
        if rr is not None:                                       # a run profile written while the PO ran is shown to it next time
            self.store.event(runprofile.PO_SEEN_EVENT, self.cycle_id, "dispatcher", {"upto": seen_upto})
        if rr is None or not (rr.ok and rr.structured):
            return
        self.apply_po(rr.structured, new_obs)
        for q in next_answers:
            self.store.mark_question(q["id"], {"handed": utcnow()})
        if cut_for is None and dev_idle:
            self.ask_what_next()

    def ask_what_next(self) -> dict[str, Any] | None:
        """L-27 (owner 06.12: «уточнять вопросом, если будет нечего делать»): the developer had nothing and the PO cut nothing
        for it — one question to the owner «what next» (the deputy answers it after `deputy.after_h`, owner 08.12 «заместитель
        на все»); not a second while one is open. The answer wakes the PO in a later triage. None = nothing asked."""
        mine = [x for x in self.store.tasks(["ready", "claimed", "in_progress", "review", "released"]) if not self.merge_wait_holds(x)]
        if any(str(t.get("role") or "developer") == "developer" for t in mine):
            return None
        if any(q.get("queue_empty") for q in self.store.questions(["open"])):
            return None
        n = 1 + sum(1 for x in self.store.questions() if x.get("queue_empty"))
        q = self.store.ask(from_="dispatcher", to="owner", blocks=[], question=QUEUE_EMPTY_QUESTION.format(
            name=str(self.p.raw.get("name") or self.p.slug), n=n, at=utcnow()[:16]))
        self.store.mark_question(q["id"], {"queue_empty": True})
        self.store.event("queue.empty_asked", self.p.slug, "dispatcher", {"question": q["id"]})
        log.info("%s: the developer has nothing to do and the PO cut nothing — question %s to the owner «what next»", self.p.slug, q["id"])
        return q

    def apply_po(self, res: dict[str, Any], new_obs: list[dict[str, Any]]) -> None:
        """The PO's decisions → the store, in one piece: reviews of this cycle may still be running in their lanes."""
        with self.store.lock:
            self._apply_po(res, new_obs)

    def wait_for_tasks(self, q: dict[str, Any], wait_for: list[str]) -> None:
        """`cycle.dependencies.in_answers`: the PO answered «wait until T-… is done» — the tasks the question blocked get
        those tasks as dependencies (the ones that exist, never the task itself), with a line in their history."""
        for tid in q.get("blocks") or []:
            t = self.store.task(tid)
            if not t:
                continue
            new = [d for d in dict.fromkeys(wait_for) if d != tid and self.store.task(d) is not None and d not in (t.get("depends_on") or [])]
            unknown = [d for d in wait_for if d != tid and self.store.task(d) is None]
            if unknown:
                log.warning("%s: answer to %s names task(s) that do not exist: %s — not made dependencies of %s", self.p.slug, q.get("id"), unknown, tid)
            if not new:
                continue
            t["depends_on"] = list(t.get("depends_on") or []) + new
            t.pop("dead_deps_reported", None)
            t.setdefault("history", []).append({"ts": utcnow(), "actor": "po", "from": t.get("state"), "to": t.get("state"),
                                                "note": f"waits for {', '.join(new)} (answer to {q.get('id')})"})
            self.store.save_task(t)
            self.store.event("task.wait_for", tid, "po", {"question": q.get("id"), "wait_for": new})
            log.info("%s: %s waits for %s (the PO's answer to %s)", self.p.slug, tid, ", ".join(new), q.get("id"))

    def _apply_po(self, res: dict[str, Any], new_obs: list[dict[str, Any]]) -> None:
        ids = {o["id"] for o in new_obs}
        for d in res.get("decisions") or []:
            oid = str(d.get("observation_id"))
            if oid in ids:
                self.store.update_observation(oid, status="triaged", decision={**d, "cycle": self.cycle_id})
        for a in res.get("answers") or []:
            try:
                q = self.store.answer(str(a["question_id"]), str(a["answer"]), "po", not_before=a.get("not_before"))
            except FileNotFoundError:
                continue
            if self.p.dependencies_cfg["in_answers"] and a.get("wait_for"):
                self.wait_for_tasks(q, [str(x) for x in a.get("wait_for") or []])
        for rp in res.get("reprioritize") or []:
            t = self.store.task(str(rp.get("task_id")))
            if t and rp.get("priority") in PRIO and not self.is_held(t):
                t["priority"] = rp["priority"]
                t.setdefault("history", []).append({"ts": utcnow(), "actor": "po", "from": t["state"], "to": t["state"], "note": f"priority → {rp['priority']}: {rp.get('reason', '')[:200]}"})
                self.store.save_task(t)
        closed_now: dict[str, str] = {}               # task this answer closed → its `replaced_by` as the PO wrote it
        created_now: list[tuple[dict[str, Any], list[str]]] = []
        for c in res.get("close_tasks") or []:
            t = self.store.task(str(c.get("task_id")))
            if t and t.get("state") in CLOSABLE_BY_PO and not self.is_held(t):
                self.store.transition(t["id"], "rejected", "po", f"closed by PO: {c.get('reason', '')[:300]}", force=True)
                rep = c.get("replaced_by")
                closed_now[t["id"]] = [str(x).strip() for x in rep if str(x).strip()] if isinstance(rep, list) else str(rep or "").strip()
        for note in self.apply_task_returns(res.get("return_tasks") or []):
            log.info("%s: PO return_tasks: %s", self.p.slug, note)
        skipped, held = [], []
        task_notes: list[str] = []                    # `cycle.escalation.task_checks`: what the dispatcher read in a new task's text
        for pr in res.get("promote_tasks") or []:
            t = self.store.task(str(pr.get("task_id")))
            if not t or t.get("state") not in ("proposed", "ready", "deferred") or self.is_held(t):
                continue
            if (t.get("narrower") or {}).get("waiting"):
                # Н-6: a successor that drops criteria of a rejected task is the owner's to allow (L-11), not the PO's
                held.append(f"{t['id']} stays {t['state']}: narrower than {(t.get('narrower') or {}).get('of')} — the owner decides")
                self.store.event("task.promote_refused", t["id"], "po", {"why": "narrower successor", "question": (t.get("narrower") or {}).get("question")})
                continue
            t["hypothesis"] = pr.get("hypothesis")
            problems = self.hypothesis_problems(t)
            t.setdefault("history", []).append({"ts": utcnow(), "actor": "po", "from": t["state"], "to": t["state"],
                                                "note": "hypothesis set" + (f"; rule not met: {'; '.join(problems)}" if problems else "")})
            self.store.save_task(t)
            if problems:
                held.append(f"{t['id']} stays {t['state']}: {'; '.join(problems)[:160]}")
            elif t["state"] != "ready":
                self.store.transition(t["id"], "ready", "po", "hypothesis rule met", force=True)
        closed_check = self.p.duplicates_cfg["closed_check"]
        for rt in res.get("ready_tasks") or []:
            # rework slice 3: the same title as a task closed in the last days — finished work is not created again, a
            # rejected task's successor is linked to it (the chain of one goal, for the stuck-goal counter)
            twin = closed_twin(prompts.recently_closed(self.store, CLOSED_TWIN_DAYS, CLOSED_TWIN_STATES), rt) if closed_check else None
            if twin is not None and twin.get("state") != "rejected":
                self.store.event("task.duplicate_skipped", twin["id"], "po", {"title": str(rt.get("title"))[:140], "closed": twin.get("state")})
                skipped.append(f"{str(rt.get('title'))[:80]} → уже сделана: {twin['id']} ({twin.get('state')})")
                log.info("%s: PO task %r not created: the work is done as %s (%s)", self.p.slug, str(rt.get("title"))[:60], twin["id"], twin.get("state"))
                continue
            if self.p.visible_cfg["redesign_gate"] and rt.get("redesign") and not str(rt.get("new_function") or "").strip():
                # owner 26.11 «редизайн делаем только при новом функционале», and on asking him each time: «я не могу каждое
                # изменение смотреть, давай пока опираться на правило "не перерисовывать без необходимости"» — the task is
                # not created, nobody is asked, nothing waits
                self.store.event(REDESIGN_REFUSED_EVENT, self.cycle_id, "dispatcher", {"title": str(rt.get("title"))[:140]})
                held.append(f"«{str(rt.get('title'))[:80]}» не заведена: перекладка без новой функции (правило владельца 26.11)")
                log.info("%s: PO task %r not created: a redesign of an existing screen without a new function", self.p.slug, str(rt.get("title"))[:60])
                continue
            dup = duplicate_task(self.store.tasks(OPEN_TASK_STATES), rt)
            if not dup and str(rt.get("role") or "") == "writer" and writer_mod.engine_on(writer_mod.settings(self.p)):
                # 09.12: the current day has its writer task of the engine already (the build's, the split's; open or finished): one per day
                dup = self.day_texts_task(writer_mod.engine_day(writer_mod.settings(self.p) or {}, self.p.slug))
            sid = str(rt.get("standing") or "")
            if sid and not standing.known_id(self.p, sid):
                log.warning("%s: PO task %r names an unknown standing direction %r — field dropped", self.p.slug, rt["title"][:60], sid)
                sid = ""
            if sid and not dup:
                # one open task per standing direction (owner 21.11): the PO's task for a direction that has one open IS that task
                dup = next((t for t in standing.tasks_of(self.store.tasks(), sid) if standing.is_open(t)), None)
            if dup:
                # the PO re-proposed a task that is already open (same title, or the same role and start moment): one slot, one task
                self.store.event("task.duplicate_skipped", dup["id"], "po", {"title": rt["title"][:140], "not_before": rt.get("not_before")})
                skipped.append(f"{rt['title'][:80]} → already open as {dup['id']}")
                continue
            new = self.store.create_task(title=rt["title"], type_=self.task_type_for_stage(str(rt["type"])), problem=rt["problem"], scope=rt["scope"], acceptance=rt["acceptance"],
                                   negative_cases=rt.get("negative_cases"), goal=rt["goal"], priority=rt["priority"], size=rt["size"],
                                   role=rt["role"], observations=rt.get("observations"), links=rt.get("links"), created_by="po", state="ready",
                                   not_before=rt.get("not_before"), plan=bool(rt.get("plan")) and rt["role"] == "marketer",
                                   depends_on=[str(x) for x in (rt.get("depends_on") or [])])
            created_now.append((new, [str(x) for x in (rt.get("depends_on") or [])]))
            wcfg_new = writer_mod.settings(self.p) if new.get("role") == "writer" else None
            if writer_mod.engine_on(wcfg_new):
                # the second trial run of B (09.12): the PO's writer task is the engine's — fixed to the current game day now, as
                # a day's texts task of the split (Ч-6), and in the order of the days (`unmet_dependencies`)
                new["day"] = writer_mod.engine_day(wcfg_new, self.p.slug)
                new["day_of"] = new["id"]
                self.store.save_task(new)
                self.store.event("writer.day_task_by_po", new["id"], "po", {"day": new["day"]})
            marks = {k: rt[k] for k in TASK_MARKS if rt.get(k) not in (None, "", False)}
            if marks:                                 # rework slice 5: the PO's marks of a visible change stay on the task
                new.update(marks)
                self.store.save_task(new)
            if rt.get("continues"):                   # owner 11.11: the chain of one goal, for the stuck-goal counter
                new["continues"] = [str(x) for x in rt["continues"]][:5]
                self.store.save_task(new)
            if twin is not None:                      # the PO re-created a rejected task without naming it: the dispatcher links them
                new["continues"] = ([twin["id"]] + [x for x in (new.get("continues") or []) if x != twin["id"]])[:5]
                self.store.save_task(new)
                self.store.event("task.recreated", new["id"], "po", {"continues": twin["id"], "title": new["title"][:140]})
            if rt.get("repo_only"):                   # T-0015: reviewer gets the read-only checkout (task.schema.json)
                new["repo_only"] = True
                self.store.save_task(new)
            if self.p.escalation_cfg["task_checks"]:  # pack 2 (28.11): what the task's own text says about how it can be done
                later = taskcheck.after_deploy(new.get("acceptance"), self.p.host)
                if later and not new.get("repo_only"):
                    new["after_deploy"] = later
                    self.store.save_task(new)
                    task_notes.append(f"{new['id']}: {len(later)} критери(й/я) проверяются только после выкладки — их проверит ревьюер, исполнителю об этом сказано")
                    self.store.event("task.after_deploy", new["id"], "dispatcher", {"criteria": len(later)})
                warn = taskcheck.toolless_warning(str(new.get("role") or "developer"), new)
                if warn:
                    self.store.event("task.toolless", new["id"], "dispatcher", {"role": new.get("role")})
                    task_notes.append(f"{new['id']}: {warn[:220]}")
                    log.warning("%s: %s: %s", self.p.slug, new["id"], warn)
            if sid:                                   # owner 21.11: counted as the direction's task — no second one, the cadence restarts
                new[standing.TASK_FIELD] = sid
                docs = next((list(d.docs) for d in standing.directions(self.p) if d.id == sid and d.docs), None)
                if docs:
                    new["docs"] = docs
                self.store.save_task(new)
            if rt.get("hypothesis") or hypothesis.applies(new):
                new["hypothesis"] = rt.get("hypothesis")
                self.store.save_task(new)
                problems = self.hypothesis_problems(new)
                if problems:                          # owner 07.11: no real evidence → the feature waits as an idea
                    self.store.transition(new["id"], "proposed", "dispatcher", f"hypothesis rule: {'; '.join(problems)}"[:500], force=True)
                    held.append(f"{new['id']} → proposed: {'; '.join(problems)[:160]}")
        dep_notes = (self.apply_task_edits(res.get("edit_tasks") or []) + self.settle_dependencies(created_now, closed_now)
                     + self.hold_narrower_successors([t for t, _ in created_now]))
        for q in res.get("owner_questions") or []:
            self.store.ask(from_="po", to="owner", question=f"{q['question']} (why the owner: {q.get('why_owner', '')})", task_id=q.get("task_id"))
        replan_notes = self.apply_replans(res.get("replans") or [])
        digest = res.get("digest_md", "")
        if replan_notes:
            digest += "\n\n_Перепланирование застрявших целей: " + "; ".join(replan_notes) + "._"
        if dep_notes:
            digest += "\n\n_Зависимости задач: " + "; ".join(dep_notes) + "._"
        if skipped:
            digest += "\n\n_Диспетчер не создал дубли (задача уже открыта или уже сделана): " + "; ".join(skipped) + "._"
        if task_notes:
            digest += "\n\n_Проверка новых задач диспетчером: " + "; ".join(task_notes) + "._"
        if held:
            digest += "\n\n_Правило гипотез (фича без доказательств от живых людей ждёт в proposed): " + "; ".join(held) + "._"
        (self.p.dir / "digests" / f"{self.cycle_id}.md").write_text(f"# PO digest {self.cycle_id}\n\n{digest}\n", encoding="utf-8")

    # execute: one ready task → developer / marketer / analyst ------------------------------------

    def ensure_local_repo(self) -> bool:
        """Game profile without `repo.url` yet (owner 20.11: the owner creates GitHub repositories, the team must not wait):
        the dispatcher starts a local git repository under data/repos/<slug> so design and code tasks can begin; one
        observation asks the PO for the URL (the owner adds `repo.url`, then the local history is pushed by hand). A site
        product keeps the old behaviour (blocked: no repository configured)."""
        if self.p.profile != "game" or self.p.repo_url:
            return False
        repo = self.p.repo_dir
        with self.repo_lock:                      # the developer's and the game designer's lanes may both get here first
            if (repo / ".git").exists():
                return True
            gitops.init_local(repo, self.p.repo_branch)
            (repo / "README.md").write_text(f"# {self.p.raw.get('name') or self.p.slug}\n\nStarted by agent-team; no remote yet.\n", encoding="utf-8")
            gitops.git(repo, "add", "-A")
            gitops.git(repo, "commit", "-q", "-m", "init: local repository started by the dispatcher")
        self.store.event("repo.local_init", self.p.slug, "dispatcher", {"path": str(repo)})
        self.store.add_observation({"title": "Repository is local only: ask the owner for a GitHub URL (repo.url) and a host",
                                    "classification": "need_hypothesis", "source": "dispatcher", "url": self.p.site_base,
                                    "actual": f"work happens in {repo}; nothing is pushed until repo.url is set", "fingerprint": f"local-repo-{self.p.slug}"})
        return True

    def left_reason(self, t: dict[str, Any], slots: dict[str, int]) -> str:
        """Why a task that is `ready` at the end of the execute phase was not carried through — always some words."""
        if self.is_held(t):
            return f"the operator holds it ({t.get('held_by')}); `team task {self.p.slug} give --id {t['id']}` returns it"
        if self.is_engine_task(t) and not self.engine_pass:
            return "a writer task of the engine: it runs in the engine's own pass, beside the cycles"
        role = str(t.get("role") or "developer")
        key = self.seat_key(role, slots)
        if key is None:
            return f"role {role} has no seat in execute_slots"
        if role in PENDING_ROLES:
            return f"role {role} has no execute path yet"
        why = self.why_not_startable(t)
        if why:
            return why
        if self._budget_out:
            return self._budget_out
        if self.draining():
            return "a drain request stands: nothing new was started"
        if t["id"] in self._not_done:
            return "a lane of this cycle took it and did not carry it through (see its history)"
        if not self.flow.refill and self._exec_used.get(key, 0) >= slots.get(key, 0):
            return f"the {key} seat's {slots.get(key, 0)} place(s) of this cycle were used (cycle.flow.refill is off)"
        if self._refill_closed:
            return f"refill closed: {self._refill_closed}"[:200]
        return f"the {key} seat was at work until the phase ended"

    def record_left(self) -> int:
        """`cycle.guards.idle_reasons`: one event `execute.left` with every task still `ready` and its reason. Returns
        how many tasks it names (0 = off, a dry run, or nothing is left)."""
        if not self.p.guards_cfg["idle_reasons"] or self.dry_run:
            return 0
        slots = self._exec_slots or self.execute_slots()
        left = [{"task": t["id"], "role": str(t.get("role") or "developer"), "why": self.left_reason(t, slots)} for t in self.store.tasks(["ready"])]
        if left:
            self.store.event("execute.left", self.cycle_id, "dispatcher", {"n": len(left), "tasks": left[:LEFT_EVENT_MAX]})
            log.info("%s: %d task(s) still ready after the execute phase: %s", self.p.slug, len(left),
                     "; ".join(f"{x['task']}: {x['why']}" for x in left[:8])[:900])
        return len(left)

    def pending_role(self, t: dict[str, Any]) -> bool:
        """True for a task whose role has no execute path yet (PENDING_ROLES); the first time an event is written."""
        role = str(t.get("role") or "developer")
        if role not in PENDING_ROLES:
            return False
        if not t.get("role_pending_noted"):
            self.store.event("task.role_not_available", t["id"], "dispatcher", {"role": role})
            t["role_pending_noted"] = True
            self.store.save_task(t)
        return True

    def task_type_for_stage(self, type_: str) -> str:
        """Owner 20.11: a `milestone` task (the playable core, outside the hypothesis rule) exists only before stage M2; from
        M2 on the PO's `milestone` is a `feature` and the hypothesis rule applies as for any product."""
        if type_ == "milestone" and self.p.profile == "game" and stage_index(self.p.stage) >= stage_index(HYPOTHESIS_FROM_STAGE):
            return "feature"
        return type_

    def execute_slots(self) -> dict[str, int]:
        """How many tasks per role one cycle may start. `cycle.execute_slots` (team.yaml, overridable in product.yaml) —
        03.11: with a single `max_execute_per_cycle` the daily content task starved behind P1/P2 developer tasks
        (release-radar T-0009 missed its 06:30 slot); content and measurement now have their own seats."""
        slots = self.p.raw.get("execute_slots") or self.st.cycle.get("execute_slots")
        if isinstance(slots, dict) and slots:
            out = {str(k): int(v) for k, v in slots.items()}
            if self.p.profile == "game":              # owner 20.11: the design roles always have a seat on a game product
                for r, n in GAME_ROLE_SLOTS.items():
                    out.setdefault(r, n)
            return out
        return {"*": int(self.st.cycle.get("max_execute_per_cycle", 1))}

    def phase_execute(self) -> None:
        """The execute phase, then — `deploy.batch: true` — the one deploy of the cycle: every lane has merged what it
        had, the reviews are over, the live host is switched once to the last merged commit (`deploy_batch`)."""
        try:
            self._phase_execute()
        finally:
            self._cancel_batch_timer()
            if not self.n_executed and self._not_started and not self.dry_run:
                # one record per cycle that started nothing although tasks were ready: what each seat's task waited for
                try:
                    self.store.event("execute.idle", self.cycle_id, "dispatcher", {"not_started": self._not_started[:20]})
                    log.info("%s: execute started nothing: %s", self.p.slug, "; ".join(f"{x['task']} ({x['role']}): {x['why']}" for x in self._not_started[:10]))
                except Exception as exc:  # noqa: BLE001
                    log.warning("%s: execute.idle not recorded: %s", self.p.slug, str(exc)[:200])
            try:
                self.record_left()
            except Exception as exc:  # noqa: BLE001 — a record for the reader, never a reason to fail the phase
                log.warning("%s: execute.left not recorded: %s", self.p.slug, str(exc)[:200])
            try:
                self.deploy_batch("end of the execute phase")
            except Exception as exc:  # noqa: BLE001 — the merged tasks stay pending; the next cycle deploys them first
                log.exception("%s: batch deploy at the end of the execute phase failed: %s", self.p.slug, exc)
                self.store.event("phase.error", "execute", "dispatcher", f"batch deploy: {exc}"[:500])

    def execute_prepare(self) -> None:
        """What the execute phase does once before any seat starts: sweeps, the roles of the ready tasks, the refill
        window, the seats' shared counts. Called by an early start and by the phase itself; the second call is a no-op."""
        if self._exec_ready:
            return
        self._exec_ready = True
        try:
            self.release_orphans()
            self.stall_signal()
        except Exception as exc:  # noqa: BLE001 — housekeeping
            log.warning("%s: orphaned tasks not released: %s", self.p.slug, str(exc)[:300])
        try:
            self.reap_orphans()
        except Exception as exc:  # noqa: BLE001 — housekeeping
            log.warning("%s: orphaned processes not ended: %s", self.p.slug, str(exc)[:300])
        try:
            self.sweep_worktrees()
        except Exception as exc:  # noqa: BLE001 — housekeeping must not cost the product its execute phase
            log.warning("%s: worktree sweep failed: %s", self.p.slug, gitops.redact(str(exc))[:300])
        try:
            self.sweep_work_dirs()
        except Exception as exc:  # noqa: BLE001 — the same: a full disk is worse, but the tasks come first
            log.warning("%s: sweep of old cycle folders failed: %s", self.p.slug, gitops.redact(str(exc))[:300])
        try:
            self.normalize_roles()                    # `artist` → `designer`; a role without a seat is said aloud
        except Exception as exc:  # noqa: BLE001 — housekeeping must not cost the cycle its execute phase
            log.warning("%s: roles of the ready tasks not checked: %s", self.p.slug, str(exc)[:200])
        self._exec_slots = self.execute_slots()
        if self.lanes.parallel and self.flow.refill and not self.dry_run:
            # owner 25.11 (team/flow.py): a seat that finishes takes the next task until the phase is `refill_min` old
            self._refill_deadline = time.monotonic() + self.flow.refill_min * 60
            self._refill_last = time.monotonic() + self.flow.refill_max_min * 60
            self._refill_hard = time.monotonic() + self.flow.refill_idle_max_min * 60     # `refill_until_idle`: the only clock left
            log.info("%s: execute: refill is on — a freed seat takes the next task for %g min, up to %g min while reviews hold the cycle",
                     self.p.slug, self.flow.refill_min, self.flow.refill_max_min)

    def start_idle_seats(self) -> int:
        """`cycle.flow.fair_seats`: called by a seat lane between two tasks. A seat that has a startable task now and no
        lane (its first task of the cycle was created or became ready after the pass began — 27.11, T-0646: created 11:08,
        its seat started by the next pass at 11:48) gets its lane at once. Only while refill is open: the same window in
        which the working seats take new tasks. Returns the number of lanes started."""
        if not (self.flow.fair_seats and self.refill_open()):
            return 0
        if not self._start_lock.acquire(blocking=False):
            return 0                              # another lane is doing exactly this right now
        try:
            n = self.start_seat_lanes(-1)
        finally:
            self._start_lock.release()
        if n:
            self.store.event("flow.seat_started", self.cycle_id, "dispatcher", {"lanes": n})
        return n

    def start_seat_lanes(self, wave: int) -> int:
        """Start the seat lanes for what is startable now and return how many were started (nothing is joined here). A
        seat never gets more lanes than it has places, counting the lanes of an earlier call that are still at work."""
        if self.draining():
            return 0                              # a drain request: no new executor lane
        if self._budget_out:
            return 0
        slots, used, seen = self._exec_slots, self._exec_used, self._exec_seen
        with self._seat_lock:
            if not any(self._seat_lanes.values()):
                self._taken.clear()               # no seat lane is running: a task that waited for a dependency may be offered again
        groups: dict[str, list[dict[str, Any]]] = {}
        for t in self.execute_candidates():
            key = self.seat_key(str(t.get("role") or "developer"), slots)
            if key is None or (t["id"] in seen and not self.retake_ok(t)) or self.lanes.busy(t["id"]):
                continue
            with self._seat_lock:
                if t["id"] in self._taken:
                    continue
            if used.get(key, 0) >= slots[key] and not self.refill_open():
                continue        # the seat's places for this cycle are used (refill: «places at once», no such count)
            groups.setdefault(key, []).append(t)
        started = 0
        todo: list[tuple[int, str, str, _Feed]] = []      # (the lane's number in its seat, seat, label, feed)
        for key, tasks in groups.items():
            # one lane per seat: the tasks of a role run one after another; only a role named in
            # `cycle.parallel.overlap_roles` gets a lane per place of its seat
            with self._seat_lock:
                live = self._seat_lanes.get(key, 0)
                n = max(0, (min(slots[key], len(tasks)) if key in self.par.overlap_roles else 1) - live)
                self._seat_lanes[key] = live + n
            feed = _Feed(tasks)
            for i in range(n):
                todo.append((live + i, key, f"exec-{key}" + (f"-{live + i + 1}" if (live + n) > 1 else ""), feed))
            started += n
        if self.flow.fair_seats:
            # the run slots are handed out in the order the lanes are queued: the first lane of every seat before the second
            # lane of any (27.11: three developers and two game designers took the slots, the one designer waited behind them)
            todo.sort(key=lambda x: x[0])                 # stable: inside a round the seats keep the order of their tasks
        for _, key, label, feed in todo:
            self.lanes.submit("execute", LANE_EXECUTE, label, self.seat_lane_counted, key, feed, slots, used, seen)
        in_flight = self.lanes.pending()          # the new seat lanes and whatever `phase_review` started
        if wave < 0:                              # `start_idle_seats`, between two tasks of a lane: a line only when a seat was started
            if started:
                log.info("%s: execute, mid-cycle: %d seat lane(s) started for a seat that had none (%s)", self.p.slug, started,
                         ", ".join(sorted({k for _, k, _, _ in todo})))
            return started
        log.log(logging.INFO if in_flight else logging.DEBUG, "%s: execute pass %d: %d seat lane(s) (%s), %d lane(s) in flight with the reviews",
                self.p.slug, wave, started, ", ".join(f"{k}: {len(v)} task(s)" for k, v in groups.items()) or "nothing to start", in_flight)
        return started

    def seat_lane_counted(self, key: str, *args: Any) -> None:
        """`seat_lane`, counted as a live lane of its seat for as long as it runs."""
        try:
            self.seat_lane(key, *args)
        finally:
            with self._seat_lock:
                self._seat_lanes[key] = max(0, self._seat_lanes.get(key, 0) - 1)

    def start_early_execute(self) -> int:
        """`cycle.flow.early_execute` (27.11): at the very start of the cycle the seats take the tasks that are ready
        already — beside collect and the PO's triage, which used to keep them empty for the first 8 minutes. Only in a
        parallel cycle with refill (a seat then goes on to what the PO cuts meanwhile); never in a dry run. The stale
        leases are released first, as collect would do. The execute phase later starts whatever seat is still free and
        joins everything. Returns the number of lanes started."""
        if not (self.flow.early_execute and self.flow.refill and self.lanes.parallel) or self.dry_run:
            return 0
        if self.draining():
            return 0
        self.release_stale_claims()
        self.execute_prepare()
        n = self.start_seat_lanes(0)
        self._early_lanes = n
        if n:
            self.store.event("execute.early", self.cycle_id, "dispatcher", {"lanes": n})
            log.info("%s: execute started early: %d seat lane(s) work beside collect and triage", self.p.slug, n)
        return n

    def release_stale_claims(self) -> None:
        """A task whose lease expired goes back to `ready` (the first step of collect; also before an early start)."""
        for c in self.store.stale_claims():
            t = self.store.task(c["task_id"])
            if t and t.get("state") in ("claimed", "in_progress"):
                self.store.transition(t["id"], "ready", "dispatcher", f"lease of {c['run_id']} expired", force=True)

    def _phase_execute(self) -> None:
        """Start the tasks of this cycle — one per seat, picked exactly as before — and wait for everything in flight.

        Sequential cycle (`cycle.parallel.enabled: false`): the loop below visits the candidates in order and runs each
        task before it looks at the next one. Parallel cycle: the same candidates in the same order, split by seat —
        every seat is a lane that works through its own tasks one after another, so the seats overlap each other and
        the reviews started by `phase_review`; then everything is joined. A later pass starts what became startable
        meanwhile and still has a free seat: a task the review of this cycle sent back, a task whose `depends_on` was
        finished by another lane."""
        self.execute_prepare()
        if not self._early_lanes:                     # no early start in this cycle: the phase counts from nothing, as it always did
            self._exec_used, self._exec_seen = {}, set()
        self._early_lanes = 0                         # … and so does a later call of the phase on the same cycle
        slots, used = self._exec_slots, self._exec_used
        if not self.lanes.parallel:
            for t in self.execute_candidates():
                if all(used.get(k, 0) >= v for k, v in slots.items()):
                    break
                if self.pending_role(t):
                    continue        # a role the cycle cannot run yet (tester: slice 4): the task waits in ready, noted once
                key = self.seat_key(str(t.get("role") or "developer"), slots)
                if key is None or used.get(key, 0) >= slots[key]:
                    continue        # this role's seat for the cycle is taken
                if not self.startable(t):
                    continue
                if self.execute_task(t):
                    used[key] = used.get(key, 0) + 1
                    self.n_executed += 1
                else:
                    self._not_done.add(t["id"])
            return
        for wave in range(1, EXECUTE_WAVES_MAX + 1):
            if wave > 1 and self.flow.no_late_pass and self.flow.refill and self._refill_closed:
                # refill is over: a seat seated now would hold the cycle for a whole run while the seats that used their
                # places may take nothing — the next cycle starts at once and seats everybody
                log.info("%s: execute: no further pass — refill has closed (%s); what is startable is the next cycle's", self.p.slug,
                         str(self._refill_closed)[:120])
                break
            self.start_seat_lanes(wave)
            in_flight = self.lanes.pending()
            self.finish_lanes()
            if not in_flight:
                break               # nothing ran in this pass, so nothing can have become startable

    def is_held(self, t: dict[str, Any]) -> bool:
        """`cycle.escalation.operator_hold`: the operator took this task (`team task <product> take`) — seats, reviews,
        replans, closings and the PO's actions leave it alone until `give` (28.11, pokerbr К8: a task the operator moved
        by hand was reviewed and replanned all the same)."""
        return bool(t.get("held_by")) and self.p.escalation_cfg["operator_hold"]

    def not_held(self, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [t for t in tasks if not self.is_held(t)]

    def ping_owner_questions(self) -> int:
        """`cycle.escalation.owner_ping`: one line to the owner's channel for every open question to the owner that was
        not told yet (28.11, pokerbr К7: a question lay in the store and reached the owner only through the digest).
        Once per question (`told` on it), at most OWNER_PING_MAX lines per look. Never raises. Returns the lines sent."""
        try:
            if not self.p.escalation_cfg["owner_ping"]:
                return 0
            fresh = [q for q in self.store.questions(["open"]) if q.get("to") == "owner" and not q.get("told")]
            fresh.sort(key=lambda q: str(q.get("created") or ""))
            for i, q in enumerate(fresh[:OWNER_PING_MAX]):
                task = f" (задача {q['task']})" if q.get("task") else ""
                more = f" Ещё вопросов без ответа: {len(fresh) - OWNER_PING_MAX}." if i == OWNER_PING_MAX - 1 and len(fresh) > OWNER_PING_MAX else ""
                self.tell_owner(f"{self.p.slug}: вопрос владельцу {q['id']}{task} от {q.get('from')}: {_short_text(q.get('question'), OWNER_PING_CHARS)} "
                                f"Ответить: team answer {self.p.slug} {q['id']} --text «…».{more}")
                self.store.mark_question(q["id"], {"told": utcnow()})
                log.info("%s: question %s to the owner sent to the owner's channel", self.p.slug, q["id"])
            return min(len(fresh), OWNER_PING_MAX)
        except Exception as exc:  # noqa: BLE001 — a notice must never cost a cycle
            log.warning("%s: questions to the owner not sent: %s", self.p.slug, str(exc)[:200])
            return 0

    def execute_candidates(self) -> list[dict[str, Any]]:
        """Tasks the execute phase looks at, in its order: in_progress (a failed review or a partial result) before
        new ones, then by priority, then by age. A task the operator holds is not among them. The writer's tasks of the
        outside engine are not a cycle's (09.12): they run in the engine's own pass (`run_engine_pass`), which takes
        only them — a cycle never waits for the engine."""
        tasks = [t for t in self.not_held(self.store.tasks(["in_progress", "ready"])) if self.is_engine_task(t) == self.engine_pass]
        return sorted(tasks, key=lambda x: (PRIO.get(x.get("priority"), 9), x["state"] != "in_progress", x.get("created", "")))   # L-17: the priority first

    def is_engine_task(self, t: dict[str, Any]) -> bool:
        """A writer task run by the outside engine (`writer.engine_cmd`)."""
        if str(t.get("role") or "") != "writer":
            return False
        if not hasattr(self, "_engine_on"):
            self._engine_on = writer_mod.engine_on(writer_mod.settings(self.p))
        return bool(self._engine_on)

    def engine_relaunch_due(self, t: dict[str, Any]) -> bool:
        """The plan session's decision of 09.12 (the second trial run of B: two texts a cycle, half the time the engine stood):
        a run of the engine that ended with exit 10 (more due) and brought new texts is followed at once — the next fast tick —
        by the next run. A fresh task too. A run with no new texts, a failed one, an infrastructure abort wait for the
        product's next cycle, as before."""
        if t.get("state") == "ready":
            return True
        last = (t.get("results") or [{}])[-1]
        return t.get("state") == "in_progress" and last.get("status") == "partial" and int(last.get("engine_texts") or 0) > 0

    def run_engine_pass(self, after_cycle: bool) -> str | None:
        """The engine's own pass (09.12): one writer task of the engine — the first in the order of the days that may start —
        run beside the cycles, never inside one, so the other roles never wait for the engine. Called by `team cycle` after
        the product's cycle (`after_cycle`: any startable engine task) and on every fast tick (only a task whose last run
        brought texts and wants more, or a fresh one). Not when the product stops, the day's budget is spent, the writer
        has no seat, or another pass is running. Returns the task id that ran, or None."""
        if self.dry_run or self.stopped() or not writer_mod.engine_on(writer_mod.settings(self.p)):
            return None
        slots = self.execute_slots()
        if self.seat_key("writer", slots) is None:
            self.check_writer_seat()
            return None
        if self.store.spent_today() >= self.p.daily_cap:
            log.info("%s: the engine's pass: the day's budget is spent ($%.2f of $%.0f) — nothing started", self.p.slug,
                     self.store.spent_today(), self.p.daily_cap)
            return None
        import fcntl
        fh = open(self.p.dir / ENGINE_PASS_LOCK_FILE, "a+")
        try:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                log.info("%s: the engine's pass: another pass is running — nothing started", self.p.slug)
                return None
            self._exec_slots = slots
            for t in self.execute_candidates():
                if not after_cycle and not self.engine_relaunch_due(t):
                    continue
                if not self.startable(t):
                    continue
                self.store.event("writer.engine_pass", t["id"], "dispatcher", {"after_cycle": after_cycle, "state": t.get("state")})
                log.info("%s: the engine's pass: %s (%s)", self.p.slug, t["id"], "after the cycle" if after_cycle else "fast tick")
                self.execute_task(t)
                return str(t["id"])
            return None
        finally:
            try:
                fcntl.flock(fh, fcntl.LOCK_UN)
            finally:
                fh.close()

    @staticmethod
    def seat_key(role: str, slots: dict[str, int]) -> str | None:
        """The seat a role's task takes: its own entry of `execute_slots`, else the shared `*`, else none."""
        return role if role in slots else ("*" if "*" in slots else None)

    def why_not_startable(self, t: dict[str, Any]) -> str:
        """One line for the log: why `startable` refused this task without recording anything itself ("" when it is not
        one of those quiet cases — the other refusals write a transition, an observation or a question)."""
        if t.get("state") == "in_progress" and t.get("assignee_run") and not t.get("last_review") and not (t.get("results") or [{}])[-1].get("status") == "partial":
            return f"a run holds it ({t.get('assignee_run')})"
        if t.get("state") == "ready" and self.open_question_blocks(t):
            return f"its question {t.get('blocked_by')} is still open"
        nb = parse_ts(t.get("not_before"))
        if nb and _now() < nb:
            return f"scheduled for {nb.isoformat(timespec='minutes')} (`not_before`)"
        if t.get("state") == "ready" and unmet_dependencies(self.store, t, self._dep_merged):
            dead = dead_dependencies(self.store, t)
            return (f"waits for {', '.join(str(d) for d in unmet_dependencies(self.store, t, self._dep_merged))[:120]} (`depends_on`)"
                    + (f" — {', '.join(dead)} rejected or missing: it can never be met" if dead else ""))
        return ""

    def owner_wait_due(self, t: dict[str, Any]) -> list[tuple[str, dict[str, Any], datetime]]:
        """The dependencies of `t` that wait for the owner longer than OWNER_WAIT_H and were not put to the PO for `t` yet."""
        asked = dict(t.get("owner_wait_asked") or {})
        out = []
        for d in [str(x) for x in t.get("depends_on") or []]:
            if d in asked:
                continue
            dep = self.store.task(d)
            if not dep or dep.get("state") != "waiting_owner":
                continue
            since = next((parse_ts(h.get("ts")) for h in reversed(dep.get("history") or []) if h.get("to") == "waiting_owner"), None)
            if since is not None and _now() - since >= timedelta(hours=OWNER_WAIT_H):
                out.append((d, dep, since))
        return out

    def report_owner_wait(self, t: dict[str, Any]) -> None:
        """L-08 (new version): a dependency that waits for the owner longer than OWNER_WAIT_H does not hold this task in
        silence — the PO gets one question per pair (dependent, dependency): rebuild the dependencies or wait. The task
        itself is not blocked; the question is asked once per pair."""
        for d, dep, since in self.owner_wait_due(t):
            hours = int((_now() - since).total_seconds() // 3600)
            log.warning("%s: %s waits for %s, which has waited for the owner for %d h — the PO is asked", self.p.slug, t["id"], d, hours)
            if self.dry_run:
                continue
            with self.store.lock:
                cur = self.store.task(t["id"]) or t
                cur.setdefault("owner_wait_asked", {})[d] = utcnow()
                self.store.save_task(cur)
                t["owner_wait_asked"] = cur["owner_wait_asked"]
                self.store.event(OWNER_WAIT_EVENT, t["id"], "dispatcher", {"dependency": d, "hours": hours})
                self.store.ask(from_="dispatcher", to="po", task_id=None, question=(
                    f"Task {t['id']} ({_short_text(t.get('title'), 80)}) waits for {d} ({_short_text(dep.get('title'), 80)}), which has waited "
                    f"for the owner's answer for {hours} h. Rebuild the dependencies of {t['id']} — `edit_tasks`: "
                    f"[{{task_id: {t['id']}, depends_on: [<ids or nothing>]}}] — or answer «wait» and it keeps waiting for {d}."))

    def report_dead_dependency(self, t: dict[str, Any], dead: list[str]) -> None:
        """`depends_on` names a task that was rejected (with nothing in its place) or does not exist: the task can never
        start. Said aloud every cycle in the log; recorded and put to the PO once per set of dead ids."""
        wide = self.p.dependencies_cfg["report_stuck"]
        states = {d: (dead_reason(self.store, t, d, wide) or (self.store.task(d) or {}).get("state") or "missing") for d in dead}
        what = ", ".join(f"{d} ({st})" for d, st in states.items())
        log.warning("%s: %s cannot start: its dependency %s can never be met", self.p.slug, t["id"], what)
        if self.dry_run or sorted(t.get("dead_deps_reported") or []) == sorted(dead):
            return
        with self.store.lock:
            cur = self.store.task(t["id"]) or t
            cur["dead_deps_reported"] = list(dead)
            self.store.save_task(cur)
            self.store.event(DEAD_DEPENDENCY_EVENT, t["id"], "dispatcher", {"dead": list(dead), "states": states})
            self.store.ask(from_="dispatcher", to="po", task_id=None, question=(
                f"Task {t['id']} ({_short_text(t.get('title'), 80)}) is ready but waits for {what}: that can never be met, so it will "
                f"never start. Point the dependency at the task that replaced it or remove it — `edit_tasks`: "
                f"[{{task_id: {t['id']}, depends_on: [<ids or nothing>]}}] — or close {t['id']} with `close_tasks`."))

    def hold_narrower_successors(self, created: list[dict[str, Any]]) -> list[str]:
        """L-11 (new version; audit В5): the criteria of a task do not change after `ready` — a successor of a rejected task
        that drops some of its criteria is the same work made easier, and that is the owner's to allow. It stays `proposed`
        with a question to the owner (the deputy answers it after an hour: owner 08.12, «заместитель на все»). Cutting a task into parts that together keep every
        criterion is not a successor: those parts stay `ready`, nobody is asked."""
        notes: list[str] = []
        by_pred: dict[str, list[dict[str, Any]]] = {}
        for t in created:
            for pid in (self.store.task(t["id"]) or t).get("continues") or []:
                by_pred.setdefault(str(pid), []).append(t)
        for pid, parts in by_pred.items():
            pred = self.store.task(pid)
            if not pred or pred.get("state") != "rejected" or not pred.get("acceptance"):
                continue
            union = [c for t in parts for c in (t.get("acceptance") or [])]
            lost = [c for c in pred["acceptance"] if not criterion_kept(c, union)]
            if not lost:
                continue                          # every criterion is kept: a re-creation or a split, nothing to ask
            prole = str(pred.get("role") or "developer")
            if len(parts) == 1 and str((self.store.task(parts[0]["id"]) or parts[0]).get("role") or "developer") != prole:
                # the second trial run of B (09.12, T-0001 → T-0009): the PO gave a task rejected for its ROLE to another role in
                # its own words, one criterion short — the developer's chain waited an hour for the deputy. A change of role is the
                # same work, not an easier one: the lost criteria go into the new task word for word (the answer «keep» of L-11,
                # given at once — nothing is narrowed, so nobody is asked); the PO sees a line
                t = self.store.task(parts[0]["id"]) or parts[0]
                t["acceptance"] = list(t.get("acceptance") or []) + list(lost)
                t["narrower_carried"] = {"of": pid, "criteria": [c[:160] for c in lost[:6]], "from_role": prole}
                self.store.save_task(t)
                self.store.event("task.narrower_carried", t["id"], "dispatcher", {"of": pid, "from_role": prole, "to_role": t.get("role"),
                                                                                 "criteria": [c[:160] for c in lost[:6]]})
                notes.append(f"{t['id']}: другая роль вместо {pid} — его критерии перенесены дословно: "
                             + "; ".join(f"«{_short_text(c, 80)}»" for c in lost[:3]))
                continue
            for t in parts:
                if (self.store.task(t["id"]) or {}).get("state") != "ready":
                    continue
                self.store.transition(t["id"], "proposed", "dispatcher", f"narrower than {pid}: drops {len(lost)} criterion(s) — the owner decides",
                                      force=True)
                q = self.store.ask(from_="dispatcher", to="owner", task_id=None, options=list(NARROWER_OPTIONS), question=(
                    f"Task {t['id']} ({_short_text(t.get('title'), 80)}) replaces the rejected {pid} but drops its criteria: "
                    + "; ".join(f"«{_short_text(c, 120)}»" for c in lost[:4])
                    + f". Allow the narrower task (answer «allow») or keep the criteria (answer «keep» — they go back into {t['id']}, word for word)."))
                # owner 08.12 «заместитель на все»: the deputy answers it after `deputy.after_h`, by its mandate
                self.store.mark_question(q["id"], {"about": t["id"], "aliases": NARROWER_ALIASES})
                held = self.store.task(t["id"]) or t                   # Н-6: the hold is on the task, so the PO cannot promote it
                held["narrower"] = {"of": pid, "question": q["id"], "waiting": True, "lost": [c[:160] for c in lost[:6]]}
                self.store.save_task(held)
                self.store.event("task.narrower_successor", t["id"], "dispatcher", {"of": pid, "lost": [c[:160] for c in lost[:6]], "question": q["id"]})
                notes.append(f"{t['id']}: уже критериев {pid} — ждёт владельца ({q['id']})")
        return notes

    def _keep_criteria(self, t: dict[str, Any], nw: dict[str, Any], q: dict[str, Any], by: str) -> str:
        """«keep» means «the criteria stay» (the plan session 09.12, after the second trial run of B: the successor was rejected
        and the developer's whole chain hung on it until the PO re-cut it, another round for nothing). The dispatcher returns the
        lost criteria into the successor word for word and lets it go `ready`, with an event and a line for the PO. When a
        returned criterion contradicts one of the successor's own (the same words, one negated, or other numbers), the
        successor stays `proposed` and goes back to the PO with the pair named. Returns the verdict recorded."""
        pid = str(nw.get("of") or "")
        pred = self.store.task(pid) or {}
        cur = self.store.task(t["id"]) or t
        own = list(cur.get("acceptance") or [])
        lost = [c for c in pred.get("acceptance") or [] if not criterion_kept(c, own)] or list(nw.get("lost") or [])
        clash = [(c, x) for c in lost for x in own if criteria_conflict(c, x)]
        if clash:
            c, x = clash[0]
            cur["narrower"] = {**(cur.get("narrower") or {}), "verdict": "keep_conflict"}
            self.store.save_task(cur)
            self.store.ask(from_="dispatcher", to="po", task_id=None, blocks=[], question=(
                f"«keep» on {t['id']} ({q['id']}): the criteria of {pid} stay, but one of them contradicts the task's own — "
                f"«{_short_text(c, 140)}» against «{_short_text(x, 140)}». Re-cut {t['id']} so its criteria agree (`close_tasks` and a new "
                f"task), or say which one holds."))
            self.store.event("task.narrower_keep_conflict", t["id"], "dispatcher", {"of": pid, "returned": c[:160], "own": x[:160]})
            return "keep_conflict"
        cur["acceptance"] = own + lost
        cur["narrower_carried"] = {"of": pid, "criteria": [c[:160] for c in lost[:6]], "via": q["id"]}
        self.store.save_task(cur)
        self.store.transition(t["id"], "ready", by, f"the criteria of {pid} stay ({q['id']}): returned into the task, word for word", force=True)
        self.store.event("task.narrower_carried", t["id"], "dispatcher", {"of": pid, "via": q["id"], "criteria": [c[:160] for c in lost[:6]]})
        self.store.add_observation({
            "title": f"{t['id']}: «keep» — the criteria of {pid} were returned into it, word for word"[:140],
            "classification": "need_hypothesis", "source": "dispatcher", "run_id": f"{self.cycle_id}-narrower",
            "expected": f"{t['id']} keeps every criterion of {pid}", "actual": "; ".join(f"«{_short_text(c, 100)}»" for c in lost[:4])[:300],
            "url": "", "fingerprint": fingerprint(t["id"], "keep_carried", pid, "")})
        return "keep"

    def ask_again(self, q: dict[str, Any]) -> dict[str, Any]:
        """С-5: the answer to a question with options picked none of them — the same question again, with that answer quoted,
        so nothing hangs on an unreadable answer. After ASK_AGAIN_MAX such rounds the question is the owner's alone."""
        from . import deputy
        n = int(q.get("asked_again_n") or 0) + 1
        opts = list(q.get("options") or [])
        new = self.store.ask(from_="dispatcher", to=str(q.get("to") or "owner"), blocks=list(q.get("blocks") or []), options=opts, question=(
            f"{_short_text(q.get('question'), 900)} — The answer «{_short_text(q.get('answer'), 300)}» ({q.get('answered_by')}) picked none of: "
            f"{', '.join(opts)}. Answer with exactly one of them (round {n + 1})."))
        extra = {k: q[k] for k in ("about", "about_step", "aliases") if q.get(k)}
        self.store.mark_question(new["id"], {**extra, "asked_again_n": n, "asked_again_of": q["id"],
                                             **(({"choose_yourself": f"{n} answers picked no option: put exactly one of them into `decision` — nobody else will answer"}
                                                 if deputy.owner_away(self.st) else {"deputy_left": {"why": f"{n} answers picked no option"}})
                                                if n >= ASK_AGAIN_MAX else {})})
        self.store.event("question.asked_again_unclear", new["id"], "dispatcher", {"of": q["id"], "round": n})
        log.info("%s: %s picked no option (%r) — asked again as %s", self.p.slug, q["id"], _short_text(q.get("answer"), 80), new["id"])
        return new

    def stop_role_engine(self, t: dict[str, Any], repo: Path, wcfg: dict[str, Any] | None, began: float | None = None) -> bool:
        """The fourth check of 08.12: refusing `write-due` to a role rests on the words of the command (`python3.12 -m …`,
        `bash -c …` pass). Whatever way a role started the engine, its busy files in the task's checkout
        (`writer.engine_busy_files`) make the dispatcher call the engine's own stop there right after the run. True = stopped."""
        if not wcfg or not str(wcfg.get("engine_cmd") or "").strip():
            return False
        # the fifth and sixth checks (П5-2, Н6-2): only an UNTRACKED busy file changed since this run began is a sign of an engine
        # the run started — not a file of the base, not one the role committed, not one it copied from another checkout
        tracked = set(gitops.git(Path(repo), "ls-files", check=False).splitlines())
        busy = [str(f) for f in wcfg.get("engine_busy_files") or [] if str(f) not in tracked and _changed_since(Path(repo) / str(f), began)
                and not self._in_base(Path(repo), str(f))]
        stop = str(wcfg.get("engine_stop_cmd") or "").strip()
        if not busy or not stop:
            return False
        mine = self._dispatcher_engine_pids()
        named = self._busy_pids(Path(repo), busy)
        if mine & named:
            # never the dispatcher's own engine (a role that copied the writer's reviews/ carries its pid)
            self.store.event("writer.engine_stop_refused", t["id"], "dispatcher", {"busy": busy, "pids": sorted(named)})
            log.warning("%s: %s — its busy files name the dispatcher's own engine (%s): not stopped", self.p.slug, t["id"], sorted(mine & named))
            return False
        # the race package (08.12, its unified thread): `stop` acts on the engine of ITS folder only (pid and group from
        # reviews/.race-run.json, alive and a race_pack process) — the writer's engine in another checkout is never touched,
        # and a stop with no live engine does nothing
        env = runner_mod.role_env(dict(os.environ), self.st.raw.get("claude", {}).get("role_env") or ())
        rc, out = run_group(["bash", "-c", stop], cwd=Path(repo), env=env, timeout_s=ENGINE_STOP_TIMEOUT_S)
        self.store.event("writer.engine_stopped_role", t["id"], "dispatcher", {"busy": busy, "stop_rc": rc})
        log.warning("%s: %s — a role left the article engine running in its checkout (%s): stopped (rc %s): %s", self.p.slug, t["id"],
                    ", ".join(busy), rc, " ".join(secretscan.redact(out, env).split())[-160:])
        return True

    def _branch_files(self, src: Path) -> list[str]:
        """Files the task's checkout adds or changes against the base, untracked ones included."""
        out = [f for f in gitops.git(src, "diff", "--name-only", self.p.repo_branch, check=False).splitlines() if f.strip()]
        out += [f for f in gitops.git(src, "ls-files", "--others", "--exclude-standard").splitlines() if f.strip()]
        return list(dict.fromkeys(out))

    def never_merge_files(self, repo: Path | None, wcfg: dict[str, Any]) -> list[str]:
        """П5-2: files of `writer.never_merge` (the race: the engine's lock, run file and temp folder) the branch carries."""
        globs = [str(g) for g in (wcfg or {}).get("never_merge") or []]
        if not globs:
            return []
        src = Path(repo) if repo is not None and Path(repo).exists() else self.p.repo_dir
        try:
            return [f for f in self._branch_files(src) if writer_mod.matches(f, globs)]
        except gitops.GitError:
            return []

    def drop_from_branch(self, t: dict[str, Any], repo: Path | None, files: list[str]) -> list[str]:
        """Take `files` out of the task's checkout before its merge (a commit «dropped …»); the rest of the work is merged.
        Only in a checkout of its own (the worktree); without one nothing is dropped and the merge goes as before."""
        files = list(dict.fromkeys(files))
        if not files or repo is None or not Path(repo).exists():
            return []
        src = Path(repo)
        tracked = set(gitops.git(src, "ls-files", check=False).splitlines())
        for f in files:
            if f in tracked:
                gitops.git(src, "rm", "-q", "-f", "--", f, check=False)
            else:
                (src / f).unlink(missing_ok=True)
        if gitops.git(src, "diff", "--cached", "--name-only", check=False).strip():
            gitops.git(src, "commit", "-q", "-m", f"{t['id']}: dropped what never goes to the base ({', '.join(files[:4])})")
        self.store.event("writer.dropped_from_branch", t["id"], "dispatcher", {"files": files[:20]})
        log.warning("%s: %s — dropped from its branch before the merge: %s", self.p.slug, t["id"], ", ".join(files[:6]))
        return files

    def _dispatcher_engine_pids(self) -> set[int]:
        try:
            return {int(x) for x in (self.p.dir / ENGINE_PID_FILE).read_text(encoding="utf-8").split() if x.strip().isdigit()}
        except OSError:
            return set()

    @staticmethod
    def _busy_pids(repo: Path, busy: list[str]) -> set[int]:
        """The pid and the process group a busy file names (reviews/.race-run.json: {pid, pgid}; a lock file: a bare pid)."""
        out: set[int] = set()
        for f in busy:
            text = _read_text(repo / f)
            try:
                d = json.loads(text)
                out |= {int(d[k]) for k in ("pid", "pgid") if isinstance(d, dict) and str(d.get(k) or "").isdigit()}
            except (ValueError, TypeError):
                out |= {int(x) for x in text.split() if x.isdigit()}
        return out

    def _in_base(self, repo: Path, path: str) -> bool:
        cp = subprocess.run(["git", "cat-file", "-e", f"{self.p.repo_branch}:{path}"], cwd=str(repo), capture_output=True, timeout=60)
        return cp.returncode == 0

    def restore_stray_texts(self, t: dict[str, Any], repo: Path | None, files: list[str]) -> list[str]:
        """The sixth and seventh checks (Н6-1, Н7-1): a text of the engine on a branch that is not the writer route's goes back
        to the base's version, or is not brought at all — no other branch lends it a version (a rejected writer's branch, a
        developer's, one the role made itself, an unreviewed writer's: all four reached main that way). The writer's own text
        reaches the base with the writer's own merge only — a branch that carries unmerged writer commits waits for it
        (`merge_wait`, the eighth check). A text already as in the base is left alone. Returns the files changed; an
        observation tells the PO."""
        if not files or repo is None or not Path(repo).exists():
            return []
        src = Path(repo)
        changed: list[str] = []
        for f in files:
            cur = _read_text(src / f) if (src / f).exists() else None
            cp = subprocess.run(["git", "show", f"{self.p.repo_branch}:{f}"], cwd=str(src), capture_output=True, timeout=60)
            target = cp.stdout.decode("utf-8", errors="replace") if cp.returncode == 0 else None
            if target == cur:
                continue
            if target is None:
                gitops.git(src, "rm", "-q", "-f", "--cached", "--", f, check=False)
                (src / f).unlink(missing_ok=True)
            else:
                (src / f).write_text(target, encoding="utf-8")
                gitops.git(src, "add", "--", f, check=False)
            changed.append(f)
        if changed:
            if gitops.git(src, "diff", "--cached", "--name-only", check=False).strip():
                gitops.git(src, "commit", "-q", "-m", f"{t['id']}: the engine's texts back to the base's version ({', '.join(changed[:4])})")
            self.store.event("writer.dropped_from_branch", t["id"], "dispatcher", {"files": changed[:20], "kind": "engine texts"})
            self.store.add_observation({
                "title": f"{t['id']}: its branch carried texts of the article engine — not merged from it ({', '.join(changed[:3])})"[:140],
                "classification": "ux_friction", "source": "dispatcher", "run_id": f"{self.cycle_id}-stray-texts", "url": "",
                "expected": "the texts are written by the engine on a writer task (one route) and merged with it",
                "actual": f"{t['id']} ({t.get('role')}) brought {len(changed)} text(s); they went back to the base's version",
                "fingerprint": fingerprint(t["id"], "stray_texts", "", "")})
            log.warning("%s: %s — engine texts on its branch went back to the base's version: %s", self.p.slug, t["id"], ", ".join(changed[:6]))
        return changed

    def branch_checkout(self, t: dict[str, Any]) -> Path | None:
        """A checkout of the task's own branch `task/<id>` as it is (no base merged in), for a merge whose checkout is gone —
        so the guards before the merge read and fix the branch itself. None when the branch does not exist."""
        br = f"task/{t['id']}"
        clone = self.p.repo_dir
        try:
            if not (clone / ".git").exists() or subprocess.run(["git", "rev-parse", "--verify", "-q", br], cwd=str(clone),
                                                                capture_output=True).returncode != 0:
                return None
        except OSError:
            return None
        wt = self.p.worktree_dir(t["id"])
        with self.repo_lock:
            gitops.git(clone, "worktree", "prune", check=False)
            if wt.exists():
                shutil.rmtree(wt, ignore_errors=True)
            wt.parent.mkdir(parents=True, exist_ok=True)
            gitops.git(clone, "worktree", "add", "-q", str(wt), br)
        log.info("%s: %s — a checkout of %s made for its merge", self.p.slug, t["id"], br)
        return wt

    def merge_wait_on(self, t: dict[str, Any], repo: Path | None, role: str, wcfg: dict[str, Any]) -> str | None:
        """The eighth check of 08.12 (Н6-1 by waiting): the id of a writer task — not rejected, not done, its branch not in the
        base yet — whose commits this non-writer task's branch carries (it merged that branch, or `continue_branch` did).
        Such a task is not merged before the writer: the dispatcher never writes, deletes or resolves anything in the base
        itself. Only a non-writer task waits, and only on a writer task, so the wait makes no circle."""
        if role == "writer" or not str(wcfg.get("engine_cmd") or "").strip():
            return None
        src = Path(repo) if repo is not None and Path(repo).exists() else self.p.repo_dir
        head = "HEAD" if src != self.p.repo_dir else f"task/{t['id']}"
        mine = set(gitops.git(src, "rev-list", head, f"^{self.p.repo_branch}", check=False).split())
        if not mine:
            return None
        for w in self.store.tasks():
            if w["id"] == t["id"] or str(w.get("role") or "") != "writer" or w.get("state") in ("rejected", "done"):
                continue
            if self.writer_commits(src, str(w["id"]), wcfg) & mine:
                return str(w["id"])
        return None

    def writer_commits(self, src: Path, wid: str, wcfg: dict[str, Any]) -> set[str]:
        """The writer task's own commits not in the base: those of its branch that touch its texts (the ninth check, С1 —
        a commit of another unmerged task both branches stand on is no reason to wait). Empty when the branch is gone."""
        specs = [f":(glob){g}" for g in (wcfg.get("texts") or [])]
        return set(gitops.git(src, "rev-list", f"task/{wid}", f"^{self.p.repo_branch}", "--", *specs, check=False).split()) if specs else set()

    def hold_for_writer(self, t: dict[str, Any], repo: Path | None, wid: str, reviewed: str = "") -> None:
        """Park the task until the writer task `wid` is merged or closed: `review` with its commit on its branch (as a review
        before the merge), `merge_waits` on it, an event and a line for the PO. A pass it already had is kept for the merge."""
        cur = self.store.task(t["id"]) or t
        mw = {"on": wid, "since": utcnow(), "reviewed": reviewed or str((cur.get("merge_waits") or {}).get("reviewed") or "")}
        if repo is not None and Path(repo).exists() and gitops.dirty(Path(repo)):
            gitops.commit_leftovers(Path(repo), t["id"])
        sha = gitops.head(Path(repo)) if repo is not None and Path(repo).exists() else str(cur.get("released_sha") or "")
        first = not (cur.get("merge_waits") or {}).get("on")
        mw["told_at"] = utcnow()
        self.store.transition(t["id"], "review", "dispatcher", f"waits for the merge of {wid}: its branch carries {wid}'s commits", force=True,
                              released_sha=sha, assignee_run=None, merge_waits=mw, **{PRE_MERGE: True})
        if first:
            self.store.event("task.merge_waits", t["id"], "dispatcher", {"on": wid, "sha": sha[:12]})
            self.tell_po_waiting(t, wid)
            log.info("%s: %s waits for the merge of %s (its branch carries %s's commits)", self.p.slug, t["id"], wid, wid)

    def tell_po_waiting(self, t: dict[str, Any], wid: str) -> None:
        """A line for the PO (an observation; a repeat of a live one counts on it): `t` waits for the merge of `wid`."""
        self.store.add_observation({
            "title": f"{t['id']} waits for the merge of {wid}: its branch carries {wid}'s commits (texts of the engine)"[:140],
            "classification": "ux_friction", "source": "dispatcher", "run_id": f"{self.cycle_id}-merge-wait", "url": "",
            "expected": f"{t['id']} is merged after {wid}", "actual": f"{wid} is not merged yet — merge it, or close it to let {t['id']} go",
            "fingerprint": fingerprint(t["id"], "merge_waits", wid, "")})

    def merge_wait_holds(self, t: dict[str, Any]) -> bool:
        """The wait goes on while its writer task is neither merged nor closed AND this task's branch still carries the
        writer's own commits (the ninth check, С1 — not the writer's state alone)."""
        on = str((t.get("merge_waits") or {}).get("on") or "")
        if not on:
            return False
        w = self.store.task(on)
        if not w or w.get("state") in ("rejected", "done") or task_state.merged(w):
            return False
        wcfg = writer_mod.settings(self.p) or {}
        src = self.p.worktree_dir(t["id"]) if self.p.worktree_dir(t["id"]).exists() else self.p.repo_dir
        head = "HEAD" if src != self.p.repo_dir else f"task/{t['id']}"
        mine = set(gitops.git(src, "rev-list", head, f"^{self.p.repo_branch}", check=False).split())
        return bool(self.writer_commits(src, on, wcfg) & mine)

    def settle_merge_waits(self) -> list[str]:
        """The writer a task waited for is merged or closed: the wait ends. A pass the task already had merges it now;
        otherwise it is reviewed before its merge, as any task in `review` with `pre_merge`. Returns the ids let go."""
        out = []
        for t in self.store.tasks(["review"]):
            mw = t.get("merge_waits") or {}
            if not mw.get("on"):
                continue
            if self.merge_wait_holds(t):
                told = parse_ts(mw.get("told_at") or mw.get("since"))
                if told and _now() - told >= timedelta(hours=MERGE_WAIT_TELL_H):
                    # the ninth check (С1): a long wait — the PO is told again every MERGE_WAIT_TELL_H hours
                    t["merge_waits"] = {**mw, "told_at": utcnow()}
                    self.store.save_task(t)
                    self.tell_po_waiting(t, str(mw["on"]))
                continue
            w = self.store.task(str(mw["on"])) or {}
            dropped = w.get("state") not in ("rejected", "done") and not task_state.merged(w)
            t["merge_waits"] = {**mw, "on": None, "ended": utcnow()}
            self.store.save_task(t)
            self.store.event("task.merge_wait_ended", t["id"], "dispatcher", {"on": mw.get("on"), "dropped": dropped})
            out.append(t["id"])
            if dropped:
                # the writer's branch is gone (dropped after a conflict): what this task built from its texts is not to be merged —
                # back to work, to rebuild from the base's texts (the PO's-fix field the role is shown)
                self.store.transition(t["id"], "in_progress", "dispatcher", f"the writer's branch {mw['on']} it built from was dropped: rebuild",
                                      force=True, assignee_run=None, **{PRE_MERGE: None},
                                      po_fix=(list(t.get("po_fix") or []) + [{"at": utcnow(), "what_to_fix": (
                                          f"The branch of {mw['on']} you merged was dropped (its texts were not merged): rebuild public/ from "
                                          f"the texts in {self.p.repo_branch}, without those of {mw['on']}.")}])[-PO_FIX_MAX:])   # the tenth check: the form the prompt reads
                continue
            if mw.get("reviewed"):
                self.merge_task(t, self.p.worktree_dir(t["id"]), str(t.get("role") or "developer"), f"{self.cycle_id}-wait-{t['id']}",
                                reviewed=str(mw["reviewed"]))
        return out

    def stray_engine_texts(self, t: dict[str, Any], repo: Path | None, role: str, wcfg: dict[str, Any]) -> list[str]:
        """New texts with the engine's mark on the branch of a task that is not the writer route's (the fourth check)."""
        if role == "writer" or not str(wcfg.get("engine_cmd") or "").strip() or not wcfg.get("texts"):
            return []
        mark = str(wcfg.get("engine_text_mark") or "")
        src = Path(repo) if repo is not None and Path(repo).exists() else self.p.repo_dir
        try:
            added = [f for f in gitops.git(src, "diff", "--name-only", "--diff-filter=AM", self.p.repo_branch, check=False).splitlines() if f.strip()]
            added += [f for f in gitops.git(src, "ls-files", "--others", "--exclude-standard").splitlines() if f.strip()]
        except gitops.GitError:
            return []
        added = [f for f in added if (src / f).exists()]
        return [f for f in dict.fromkeys(added) if writer_mod.matches(f, wcfg["texts"]) and (not mark or engine_marked(src / f, mark))]

    def split_day_tasks(self) -> list[str]:
        """С-4 (the third check of 08.12): the owner's «Игровой день N» comes without a role, and what to do with it is the
        framework's. With the outside engine (`writer.engine_cmd`) and `writer.day_task.match` (a regex on the title), the
        dispatcher splits such a task once: the day's texts become ONE writer task (the engine's route, its priority), and
        the owner's task becomes the developer's rebuild of the site, waiting for it. Returns the ids of the writer tasks."""
        wcfg = writer_mod.settings(self.p) or {}
        rx = str((wcfg.get("day_task") or {}).get("match") or "")
        prio = str((wcfg.get("day_task") or {}).get("priority") or "")       # the race: P1 — before the personas' stories (С-2)
        if not rx or not str(wcfg.get("engine_cmd") or "").strip() or self.dry_run:
            return []
        made: list[str] = []
        for t in self.store.tasks(["proposed", "ready"]):
            if t.get("day_split") or t.get("day_of") or str(t.get("role") or "") == "writer" or not re.search(rx, str(t.get("title") or "")):
                # a writer task named after the game day (the PO's, 09.12) is already the day's texts: not split again
                continue
            day = writer_mod.engine_day(wcfg, self.p.slug)      # Ч-6: the day the texts are for, fixed now — not when the task runs
            w = self.day_texts_task(day)
            if w is not None:
                # 09.12: the day already has its writer task (the build's, cut after the approval, or the PO's) — one, not two
                self.store.event("day.split_reused", t["id"], "dispatcher", {"writer": w["id"], "day": day})
            else:
                w = self.store.create_task(
                    title=DAY_WRITER_TITLE.format(title=_short_text(t.get("title"), 100)), type_="content",
                    problem=f"The texts due for the game day of {t['id']}.", scope="Every text the article engine has due for the current game day.",
                    acceptance=["the engine has written every text due for the day (nothing remaining)"], goal=str(t.get("goal") or "G1"),
                    created_by="dispatcher", priority=prio or str(t.get("priority") or "P2"), role="writer", state="ready", note=f"split from {t['id']}")
                w = self.store.task(w["id"]) or w
                w["day_of"] = t["id"]
                if wcfg.get("day_file"):
                    w["day"] = day
                self.store.save_task(w)
                made.append(w["id"])
            t = self.store.task(t["id"]) or t
            if prio:
                t["priority"] = prio
            t.update(role="developer", day_split=w["id"], depends_on=list(dict.fromkeys(list(t.get("depends_on") or []) + [w["id"]])),
                     scope=(str(t.get("scope") or "") + DAY_REBUILD_NOTE.format(wid=w["id"])).strip())
            if not t.get("acceptance"):
                t["acceptance"] = [f"public/ is rebuilt with the day's data and the texts of {w['id']}"]
            self.store.save_task(t)
            self.store.event("day.split", t["id"], "dispatcher", {"writer": w["id"]})
            log.info("%s: game day %s split: the day's texts %s (engine), the rebuild stays %s (developer)", self.p.slug, t["id"], w["id"], t["id"])
        return made

    def day_texts_task(self, day: str) -> dict[str, Any] | None:
        """The writer task of the engine for `day` that is not rejected (any other state, closed ones too), or None."""
        if not day:
            return None
        return next((x for x in self.store.tasks() if _day_texts(x) and str(x.get("day")) == day and x.get("state") != "rejected"), None)

    def check_writer_seat(self) -> bool:
        """The second trial run of B (09.12): with `writer.engine_cmd` the writer's tasks run on a seat like any task — the race
        had none (team.yaml's seats, no `writer`), the day's texts never started and nothing said why but the PO's question
        to the owner. A configuration error: an ERROR in the log, an event every cycle and one observation for the PO.
        True = the seat is there (or there is no engine)."""
        if not writer_mod.engine_on(writer_mod.settings(self.p)):
            return True
        slots = self.execute_slots()
        if self.seat_key("writer", slots) is not None:
            return True
        log.error("%s: the article engine is set (writer.engine_cmd) but the writer has no seat in cycle.execute_slots (%s): "
                  "no writer task will ever start — give it one seat", self.p.slug, ", ".join(sorted(slots)))
        if not self.dry_run:
            self.store.event("config.writer_no_seat", self.p.slug, "dispatcher", {"seats": sorted(slots)})
            self.store.add_observation({"title": "The article engine is set, but the writer has no seat: no text will ever be written",
                                        "classification": "environment_error", "source": "dispatcher", "url": self.p.site_base,
                                        "actual": f"cycle.execute_slots has {', '.join(sorted(slots))} — no `writer`. Configuration: one seat "
                                                  "for the writer (the race: deploy/profiles/race.yaml). Not a task for a role.",
                                        "fingerprint": "config-writer-no-seat", "run_id": f"{self.cycle_id}-triage"})
        return False

    def cut_build_texts(self) -> str | None:
        """The second trial run of B (09.12): with the engine nobody cut the writer task of the build (day 0: 20 reviews and 30
        previews) — the harness posts only «Игровой день 1…7», and the PO may be late or never do it. With `writer.engine_cmd`
        and a readable `writer.day_file` the dispatcher cuts ONE writer task for the current day in the first triage after the
        approval — once per product: never again when it was cut once, or a writer task of the engine for this day exists
        in any state (a posted «Игровой день 0» is split onto it, not beside it). P1 (`writer.day_task.priority`), in the order of the days."""
        wcfg = writer_mod.settings(self.p) or {}
        if not writer_mod.engine_on(wcfg) or self.dry_run:
            return None
        day = writer_mod.engine_day(wcfg, self.p.slug)
        if not day:
            return None
        if any(x.get("build_texts") or (_day_texts(x) and str(x["day"]) == day) for x in self.store.tasks()):
            return None                           # cut once; or the current day has its writer task already, in any state
        prio = str((wcfg.get("day_task") or {}).get("priority") or "P1")
        w = self.store.create_task(
            title=BUILD_WRITER_TITLE.format(day=day), type_="content",
            problem=f"The texts the article engine has due for {day} — before the first game day, the build's texts — and no task has them.",
            scope="Every text the article engine has due for the current game day.",
            acceptance=["the engine has written every text due for the day (nothing remaining)"], goal="G1",
            created_by="dispatcher", priority=prio, role="writer", state="ready", note="the build's texts: cut by the dispatcher (09.12)")
        w = self.store.task(w["id"]) or w
        w.update(day=day, build_texts=True, day_of=w["id"])       # in the order of the days (`unmet_dependencies`)
        self.store.save_task(w)
        self.store.event("writer.build_task", w["id"], "dispatcher", {"day": day})
        log.info("%s: the writer task of the engine for %s cut: %s", self.p.slug, day, w["id"])
        return str(w["id"])

    def engine_words(self, wcfg: dict[str, Any]) -> list[str]:
        """The words of `writer.engine_cmd` a question about starting the engine names (the module, the subcommand)."""
        words = [w for w in str(wcfg.get("engine_cmd") or "").split() if len(w) >= 6 and "/" not in w and "{" not in w and not w.startswith("-")]
        return words + list(ENGINE_QUESTION_WORDS)

    def answer_engine_questions(self) -> list[str]:
        """The second trial run of B (09.12, Q-0003): a developer refused the engine opened a question to the PO and stood
        blocked — nobody answered for an hour. When the writer task of the current day exists, the dispatcher answers such a
        question itself: the asking task depends on the writer task and goes back to ready (it waits for the texts and then
        builds them into the pages). Returns the ids of the answered questions."""
        wcfg = writer_mod.settings(self.p) or {}
        if not writer_mod.engine_on(wcfg) or self.dry_run:
            return []
        w = self.day_texts_task(writer_mod.engine_day(wcfg, self.p.slug))
        if w is None:
            return []
        words = [x.lower() for x in self.engine_words(wcfg)]
        done: list[str] = []
        for q in self.store.questions(["open"]):
            text = str(q.get("question") or "").lower()
            asking = [self.store.task(tid) for tid in (q.get("blocks") or ([q["task_id"]] if q.get("task_id") else []))]
            asking = [t for t in asking if t and t["id"] != w["id"] and str(t.get("role") or "developer") != "writer"]
            if q.get("to") not in ("po", "owner") or not asking or not any(x in text for x in words):
                continue
            for t in asking:
                t["depends_on"] = list(dict.fromkeys(list(t.get("depends_on") or []) + [w["id"]]))
                self.store.save_task(t)
            self.store.answer(q["id"], ENGINE_ANSWER.format(wid=w["id"]), by="dispatcher")
            self.store.event("writer.engine_question_answered", q["id"], "dispatcher", {"writer": w["id"], "tasks": [t["id"] for t in asking]})
            log.info("%s: %s (the engine for %s) answered by the dispatcher: it waits for %s", self.p.slug, q["id"],
                     ", ".join(t["id"] for t in asking), w["id"])
            done.append(str(q["id"]))
        return done

    def code_fate_cfg(self) -> dict[str, Any]:
        """`cycle.code_fate.mode` (team.yaml, the profile, then the product) — what happens to a rejected task's merged code
        that did not pass a check: `keep` — nothing changes main, an event and a line for the PO «fix it with a task» (the
        race, the fifth check of 08.12); `ask` (default) — the PO is asked «revert or keep», a «revert» meets the checks of
        the auto revert; `auto` — the dispatcher reverts by itself when the checks allow (Р9-б). The old `auto_revert: true`
        is `auto`."""
        out = {"mode": "ask"}
        for src in (self.st.cycle.get("code_fate"), (self.p.raw.get("cycle") or {}).get("code_fate")):
            if not isinstance(src, dict):
                continue
            if src.get("auto_revert") is True:
                out["mode"] = "auto"
            if str(src.get("mode") or "") in CODE_FATE_MODES:
                out["mode"] = str(src["mode"])
        out["auto_revert"] = out["mode"] == "auto"
        return out

    def settle_code_fates(self) -> list[str]:
        """L-13 (new version; owner's Р9-б; the fourth check of 08.12): a task closed as `rejected` with its code merged.
        - its check FAILED: with `cycle.code_fate.auto_revert` on and nothing standing on the code (no later commit on the
          base touched the files of any of its merges, no open or merged task `depends_on` it) — every merge of the task is
          reverted, newest first; otherwise one question to the PO, «revert or keep» (options; the deputy answers after an hour);
        - no verdict at all (the review never ran): never reverted by itself — the same question;
        - its check passed: the code stays.
        A revert that fails is a question to the PO too, never silent. The answers are read here. Returns notes."""
        notes: list[str] = []
        answered = {q["id"]: q for q in self.store.questions(["answered"])}
        mode = self.code_fate_cfg()["mode"]
        auto = mode == "auto"
        for t in self.store.tasks(["rejected"]):
            code = t.get("code") or {}
            if code.get("state") == CODE_DECISION:
                q = answered.get(str(code.get("question") or ""))
                if not q:
                    continue
                verdict = decision_of(q)                     # С-5
                if verdict == "keep":
                    t["code"] = {**code, "state": CODE_KEPT, "by": q.get("answered_by")}
                    self.store.save_task(t)
                    self.store.event("task.code_kept", t["id"], str(q.get("answered_by") or "po"), {"sha": code.get("sha")})
                    notes.append(f"{t['id']}: код оставлен ({q.get('answered_by')})")
                elif verdict == "revert":
                    # the fifth check (П5-1): the answer meets the same checks as the auto revert — a dependent's code, a later change
                    why = "" if mode == "keep" else self._why_not_auto(t, code)
                    if mode == "keep":
                        why = "nothing reverts main in this product (`cycle.code_fate.mode: keep`)"
                    if why:
                        t["code"] = {**code, "state": CODE_KEPT, "why": why, "by": q.get("answered_by")}
                        self.store.save_task(t)
                        self.store.event("task.code_revert_refused", t["id"], str(q.get("answered_by") or "po"), {"why": why[:200]})
                        self._tell_po_code_left(t, f"the revert was refused: {why}")
                        notes.append(f"{t['id']}: откат отклонён — {why[:80]}")
                    else:
                        notes += self._revert_code(t, code, by=str(q.get("answered_by") or "po"))
                else:
                    again = self.ask_again(q)
                    t["code"] = {**code, "question": again["id"]}
                    self.store.save_task(t)
                continue
            if code.get("state") != CODE_MERGED or not code.get("sha"):
                continue
            verdict = (t.get("check") or {}).get("verdict")
            if verdict == "pass":
                continue
            if mode == "keep":
                # the race (the fifth check, П5-1): no revert at all — the code stays, the PO is told, nobody is asked
                t["code"] = {**code, "state": CODE_KEPT, "why": "cycle.code_fate.mode: keep"}
                self.store.save_task(t)
                self.store.event("task.code_left", t["id"], "dispatcher", {"merges": self._merges_of(code), "verdict": verdict})
                self._tell_po_code_left(t, "its check " + ("failed" if verdict == "fail" else "never ran"))
                notes.append(f"{t['id']}: код остался в {self.p.repo_branch}")
                continue
            why = self._why_not_auto(t, code) if verdict == "fail" else "its code was never checked (no verdict of a review)"
            if auto and not why:
                notes += self._revert_code(t, code, by="dispatcher")
            else:
                notes += self._ask_code_fate(t, code, why or "the automatic revert is off (`cycle.code_fate.auto_revert`)")
        return notes

    def _tell_po_code_left(self, t: dict[str, Any], why: str) -> None:
        """A line for the PO's triage (an observation): the rejected task's code stayed in the base — fix it with a task."""
        self.store.add_observation({
            "title": f"{t['id']}: rejected, its merged code stayed in {self.p.repo_branch} — fix what is wrong with a new task"[:140],
            "classification": "reproducible_defect", "source": "dispatcher", "run_id": f"{self.cycle_id}-code-fate",
            "expected": f"the code of {t['id']} ({_short_text(t.get('title'), 80)}) passes its check or is replaced", "actual": why[:300],
            "url": "", "fingerprint": fingerprint(t["id"], "code_left", "", "")})

    def _merges_of(self, code: dict[str, Any]) -> list[str]:
        return [str(x) for x in (code.get("merges") or [code.get("sha")]) if x]

    def _why_not_auto(self, t: dict[str, Any], code: dict[str, Any]) -> str:
        """Why the code may not be reverted by the dispatcher itself ("" = it may): something stands on it (Ч-2)."""
        holders = [x["id"] for x in self.store.tasks() if t["id"] in (x.get("depends_on") or [])
                   and x.get("state") not in ("rejected", "proposed", "deferred")]
        if holders:
            return f"tasks stand on its code: {', '.join(holders[:5])}"
        try:
            touched = sorted({f for sha in self._merges_of(code) for f in gitops.touched_after(self.p.repo_dir, sha, self.p.repo_branch)})
        except gitops.GitError as exc:
            return f"the history cannot be read: {gitops.redact(str(exc))[:160]}"
        if touched:
            return f"later commits changed the same files ({', '.join(touched[:5])})"
        return ""

    def _ask_code_fate(self, t: dict[str, Any], code: dict[str, Any], why: str) -> list[str]:
        merges = self._merges_of(code)
        q = self.store.ask(from_="dispatcher", to="po", blocks=[], options=list(CODE_OPTIONS), question=(
            f"Task {t['id']} ({_short_text(t.get('title'), 80)}) is rejected, but its merged code ({', '.join(m[:10] for m in merges)}) "
            f"is still in {self.p.repo_branch} and did not pass a check. It is not reverted by itself: {why}. Answer «revert» "
            "(every merge of the task is reverted) or «keep»."))
        self.store.mark_question(q["id"], {"aliases": CODE_ALIASES})
        t["code"] = {**code, "state": CODE_DECISION, "question": q["id"], "why": why[:300]}
        self.store.save_task(t)
        self.store.event("task.code_decision", t["id"], "dispatcher", {"merges": merges, "why": why[:200], "question": q["id"]})
        log.info("%s: %s — merged code not reverted (%s): question %s to the PO", self.p.slug, t["id"], why[:120], q["id"])
        return [f"{t['id']}: откат кода — решает PO ({q['id']})"]

    def _revert_code(self, t: dict[str, Any], code: dict[str, Any], *, by: str) -> list[str]:
        """Every merge of the task, newest first (Ч-3); a failure undoes the local reverts and asks the PO."""
        merges = self._merges_of(code)
        done: list[str] = []
        with self.repo_lock:
            try:
                for sha in reversed(merges):
                    done.append(gitops.revert_merge(self.p.repo_dir, sha, self.p.repo_branch))
            except gitops.GitError as exc:
                err = gitops.redact(str(exc))[:300]
                gitops.git(self.p.repo_dir, "revert", "--abort", check=False)
                q = self.store.ask(from_="dispatcher", to="po", blocks=[], question=(
                    f"The revert of task {t['id']}'s merged code failed: {err}. Its code is still in {self.p.repo_branch}"
                    + (f" (reverted before the failure: {', '.join(d[:10] for d in done)})" if done else "")
                    + ". Cut a task that removes it, or say it stays."))
                t["code"] = {**code, "state": CODE_REVERT_FAILED, "error": err, "question": q["id"], "reverted": done}
                self.store.save_task(t)
                self.store.event("task.code_revert_failed", t["id"], by, {"merges": merges, "error": err, "question": q["id"]})
                log.error("%s: %s — revert failed: %s (question %s)", self.p.slug, t["id"], err[:200], q["id"])
                return [f"{t['id']}: откат кода не удался — вопрос PO ({q['id']})"]
            new = done[-1]
            t["code"] = {"state": CODE_REVERTED, "sha": new, "merged": merges, "reverts": done, "by": by}
            self.store.save_task(t)
            self.store.event("task.code_reverted", t["id"], by, {"merged": merges, "reverts": done})
            log.info("%s: %s — its merged code %s reverted (%s)", self.p.slug, t["id"], ", ".join(m[:10] for m in merges), ", ".join(d[:10] for d in done))
            try:
                self.deploy_after_merge(t, new)
            except Exception as exc:  # noqa: BLE001 — the revert is in the base; the deploy has its own retries
                log.warning("%s: %s — deploy after the revert failed: %s", self.p.slug, t["id"], exc)
        return [f"{t['id']}: код откачен ({new[:10]})"]

    def settle_narrower(self) -> list[str]:
        """Н-6: the answer to a held successor's question decides it — «allow» → `ready` (the answerer's decision, a new
        epoch), «keep» → the criteria of the rejected task go back into the successor and it is `ready` (09.12; a contradiction
        between them → it stays `proposed`, back to the PO). Any other
        answer leaves it waiting and is said in the log. Returns notes for the digest."""
        notes: list[str] = []
        qs = {q["id"]: q for q in self.store.questions(["answered"])}
        for t in self.store.tasks(["proposed"]):
            nw = t.get("narrower") or {}
            q = qs.get(str(nw.get("question") or "")) if nw.get("waiting") else None
            if not q:
                continue
            by = str(q.get("answered_by") or "owner")
            verdict = decision_of(q)                         # С-5: the decision field, or a text that starts with an option
            if verdict is None:
                again = self.ask_again(q)
                t["narrower"] = {**nw, "question": again["id"]}
                self.store.save_task(t)
                continue
            t["narrower"] = {**nw, "waiting": False, "verdict": verdict, "by": by}
            self.store.save_task(t)
            if verdict == "allow":
                self.store.transition(t["id"], "ready", by, f"narrower successor of {nw.get('of')} allowed ({q['id']})", force=True)
            else:
                verdict = self._keep_criteria(t, nw, q, by)
            self.store.event("task.narrower_decided", t["id"], by, {"verdict": verdict, "question": q["id"]})
            log.info("%s: %s narrower successor of %s — %s by %s", self.p.slug, t["id"], nw.get("of"), verdict, by)
            notes.append(f"{t['id']}: {verdict} ({by})")
        return notes

    def apply_task_edits(self, items: list[dict[str, Any]]) -> list[str]:
        """The PO's `edit_tasks`: change `depends_on` of an open task without closing it and making a new one (the only
        way it had until 26.11, and how the dead dependencies of hittheline were made). Returns notes for the digest."""
        notes = []
        for e in items or []:
            t = self.store.task(str(e.get("task_id")))
            if not t or t.get("state") in ("done", "rejected"):
                continue
            if str(e.get("scope") or "").strip() and str(e["scope"]).strip() != str(t.get("scope") or "").strip():
                # L-09 (new version): the PO changes the text of the task in place — the same id, the same branch; the edit is a
                # decision on the task and opens a new epoch (the failures before it are answered by it). Criteria stay
                from .store import open_epoch
                old_scope = str(t.get("scope") or "")
                t["scope"] = str(e["scope"]).strip()[:3000]
                open_epoch(t, "po", f"scope edited: {str(e.get('reason') or '')[:150]}")
                t.setdefault("history", []).append({"ts": utcnow(), "actor": "po", "from": t["state"], "to": t["state"],
                                                    "note": f"scope edited (was: {_short_text(old_scope, 200)}): {str(e.get('reason') or '')[:200]}"})
                self.store.save_task(t)
                self.store.event("task.edited", t["id"], "po", {"scope": t["scope"][:200], "reason": str(e.get("reason") or "")[:200]})
                notes.append(f"{t['id']}: текст задачи изменён ({str(e.get('reason') or 'без причины')[:80]})")
            if isinstance(e.get("story"), dict) and str(e["story"].get("role") or "").strip():
                # R-3: the PO names the role and the step of an owner's or an operator's task when it cuts it
                t["story"] = {k: str(e["story"].get(k) or "")[:300] for k in ("role", "step", "text")}
                self.store.save_task(t)
                self.store.event("task.edited", t["id"], "po", {"story": t["story"]})
                notes.append(f"{t['id']}: роль {t['story']['role']}, шаг {t['story']['step']}")
            if isinstance(e.get("verify"), list):
                # L-22 (new version): the PO adds verification commands without changing the criteria
                ver = [{"criterion": str(v.get("criterion") or "")[:300], "cmd": str(v.get("cmd") or "")[:500]}
                       for v in e["verify"] if isinstance(v, dict) and str(v.get("cmd") or "").strip()][:6]
                t["verify"] = ver
                t.setdefault("history", []).append({"ts": utcnow(), "actor": "po", "from": t["state"], "to": t["state"],
                                                    "note": f"verify: {len(ver)} command(s): {str(e.get('reason') or '')[:200]}"})
                self.store.save_task(t)
                self.store.event("task.edited", t["id"], "po", {"verify": [v["cmd"][:120] for v in ver]})
                notes.append(f"{t['id']}: команды проверки — {len(ver)}")
            if "depends_on" not in e:
                continue
            new = [str(x) for x in (e.get("depends_on") or []) if self.store.task(str(x))]
            old = [str(x) for x in t.get("depends_on") or []]
            if new == old:
                continue
            t["depends_on"] = new
            t.pop("dead_deps_reported", None)
            t.setdefault("history", []).append({"ts": utcnow(), "actor": "po", "from": t["state"], "to": t["state"],
                                                "note": f"depends_on {old or '[]'} → {new or '[]'}: {str(e.get('reason') or '')[:200]}"})
            self.store.save_task(t)
            self.store.event("task.edited", t["id"], "po", {"depends_on": new, "was": old})
            notes.append(f"{t['id']}: зависимости {', '.join(old) or 'нет'} → {', '.join(new) or 'нет'}")
        return notes

    def settle_dependencies(self, created: list[tuple[dict[str, Any], list[str]]], closed: dict[str, str]) -> list[str]:
        """After one PO answer is applied. `created`: (new task, its `depends_on` as the PO wrote it); `closed`: task id →
        `replaced_by` as the PO wrote it ("" when none). A dependency may be the TITLE of a task of the same answer; a
        closed task's `replaced_by` may be such a title too. Every dependency on a rejected task is moved to its
        replacement, or dropped when there is none — never kept as a dead end. Open tasks that waited for a task this
        answer closed are treated the same. Returns notes for the digest."""
        notes: list[str] = []
        by_title = {_norm_title(t.get("title")): t["id"] for t, _ in created}
        for cid, rep in closed.items():               # the replacement of each closed task: an id, or a title of this answer
            reps = rep if isinstance(rep, list) else [rep]           # L-04: several tasks may replace it
            rids = [r for r in (by_title.get(_norm_title(x)) or (x if x and self.store.task(x) else "") for x in reps) if r and r != cid]
            if rids:
                c = self.store.task(cid)
                if c:
                    c["replaced_by"] = rids if len(rids) > 1 else rids[0]
                    self.store.save_task(c)

        def settle(t: dict[str, Any], deps: list[str]) -> None:
            out: list[str] = []
            for dep in deps:
                dep = by_title.get(_norm_title(dep)) or str(dep)
                d = self.store.task(dep)
                if d is not None and d.get("state") != "rejected":
                    out.append(dep)
                    continue
                every = resolve_all(self.store, dep) if d is not None else [None]
                live = [r for r in every if r is not None and r.get("state") != "rejected" and r["id"] != t["id"]]
                if live and len(live) == len(every):          # L-04: moved to every replacement
                    out.extend(r["id"] for r in live)
                    self.store.event("task.dependency_moved", t["id"], "dispatcher", {"from": dep, "to": [r["id"] for r in live]})
                    notes.append(f"{t['id']} «{t['title'][:50]}»: зависимость с закрытой {dep} переведена на {', '.join(r['id'] for r in live)}")
                else:
                    self.store.event("task.dependency_dropped", t["id"], "dispatcher", {"dep": dep, "why": "rejected" if d else "no such task"})
                    notes.append(f"{t['id']} «{t['title'][:50]}»: зависимость на {dep} снята ({'задача закрыта без замены' if d else 'такой задачи нет'})")
            out = list(dict.fromkeys(out))
            if out != [str(x) for x in t.get("depends_on") or []]:
                cur = self.store.task(t["id"]) or t
                cur["depends_on"] = out
                self.store.save_task(cur)

        for t, deps in created:
            settle(t, deps)
        if closed:
            made = {t["id"] for t, _ in created}
            for t in self.store.tasks(["proposed", "ready", "deferred", "blocked", "waiting_owner", "in_progress"]):
                if t["id"] not in made and any(str(d) in closed for d in t.get("depends_on") or []):
                    settle(t, [str(d) for d in t.get("depends_on") or []])
            if self.p.dependencies_cfg["gate_notice"]:
                for t in self.store.tasks(["proposed", "ready", "deferred", "blocked", "waiting_owner", "in_progress"]):
                    for g in [str(x) for x in t.get("after_accepted") or [] if str(x) in closed]:
                        r = resolve_dependency(self.store, g)
                        to = r["id"] if r is not None and r.get("state") != "rejected" and r["id"] != g else None
                        if self.gate_notice(t, g, to):
                            notes.append(f"{t['id']} «{t['title'][:50]}»: after_accepted ждёт закрытую {g} — " +
                                         (f"теперь ждёт её замену {to}; проверь, вся ли это замена" if to else
                                          "замены нет, задача не стартует; поправь team task sched --after-accepted"))
        return notes

    def gate_notice(self, t: dict[str, Any], gate: str, to: str | None) -> bool:
        """`cycle.dependencies.gate_notice`: a task of `after_accepted` (set by the operator: `team task sched
        --after-accepted`) was closed. `to`: the replacement the gate now follows through `replaced_by`; None = dead —
        nothing replaced it, the task never starts. A WARNING every time; once per task and gate: an event and an
        observation that names the command to fix it. The operator's list itself is never rewritten. True = said now."""
        what = f"its gate {gate} was closed and now follows the replacement {to}" if to else \
            f"its gate {gate} was closed with nothing in its place (or does not exist): it can never be met"
        log.warning("%s: %s (after_accepted %s): %s", self.p.slug, t["id"], t.get("after_accepted"), what)
        if self.dry_run:
            return False
        with self.store.lock:
            cur = self.store.task(t["id"]) or t
            said = cur.get("gate_notices") or []
            if gate in said:
                return False
            cur["gate_notices"] = [*said, gate]
            self.store.save_task(cur)
            self.store.event("task.gate_moved" if to else "task.gate_dead", t["id"], "dispatcher", {"gate": gate, "to": to})
            rest = [str(x) for x in cur.get("after_accepted") or [] if str(x) != gate]
            fix = ",".join([*rest, *([to] if to else [])]) or "none"
            self.store.add_observation({
                "title": (f"{t['id']} waits (after_accepted) for {gate}, which was closed" + (f": now for {to}" if to else ": never starts"))[:140],
                "classification": "need_hypothesis", "source": "dispatcher", "task": t["id"], "fingerprint": f"gate-{t['id']}-{gate}",
                "run_id": f"{self.cycle_id}-gate",
                "detail": (f"{t['id']} ({_short_text(t.get('title'), 80)}) {what}. If {gate} was split into several tasks, "
                           f"list all of them: `team task {self.p.slug} sched --id {t['id']} --after-accepted {fix}` "
                           f"(none clears the gate).")})
            if not to:
                # L-04 (new version; ai-battles T-0450, a P0 that waited from the morning of 04.12 for a closed gate): a dead
                # gate is put to the PO as a question, not left to wait in silence
                self.store.ask(from_="dispatcher", to="po", task_id=None, question=(
                    f"Task {t['id']} ({_short_text(t.get('title'), 80)}) waits (after_accepted) for {gate}, which was closed with nothing "
                    f"in its place: it can never start. Say what it waits for now — the task(s) that carry {gate}'s work — or that it waits "
                    f"for nothing."))
        return True

    def normalize_roles(self) -> None:
        """Before the seats are filled: a ready task whose role is a product's word for a role (`artist`) gets the role's
        name, and a task for a role nobody can run is said aloud — a warning and one observation for the PO. Until 26.11
        such a task simply never got a seat (ai-battles T-0531, set by the owner, waited in silence)."""
        slots = self.execute_slots()
        for t in self.store.tasks(["ready", "in_progress"]):
            role = str(t.get("role") or "developer")
            canon = canonical_role(role)
            if canon != role:
                t["role"] = canon
                t.setdefault("history", []).append({"ts": utcnow(), "actor": "dispatcher", "from": t.get("state"), "to": t.get("state"),
                                                    "note": f"role `{role}` is the `{canon}` role: renamed so the task gets its seat"})
                self.store.save_task(t)
                log.info("%s: %s: role `%s` → `%s`", self.p.slug, t["id"], role, canon)
                role = canon
            if role not in EXEC_ROLES or self.seat_key(role, slots) is None:
                log.warning("%s: %s is ready for the role `%s`, which has no seat in execute_slots or cannot be run: it will not start", self.p.slug, t["id"], role)
                if not self.dry_run:
                    self.store.add_observation({"title": f"{t['id']} is ready for the role `{role}`, which has no seat: it will never start"[:140],
                                                "classification": "environment_error", "source": "dispatcher", "task": t["id"], "url": self.p.site_base,
                                                "actual": f"Roles that can run: {', '.join(EXEC_ROLES)}; seats: {', '.join(sorted(slots))}. Set the task's role to one of them or close it.",
                                                "fingerprint": f"no-seat-{t['id']}-{role}", "run_id": f"{self.cycle_id}-execute"})

    def startable(self, t: dict[str, Any]) -> bool | None:
        """May the execute phase start this task now? False = no (some of the checks record why: a transition, an
        observation, a question); None = not yet — a dependency is not finished, which another lane of this cycle may
        still change."""
        if t.get("state") == "in_progress" and t.get("assignee_run") and not t.get("last_review") and not (t.get("results") or [{}])[-1].get("status") == "partial":
            return False        # a run is on it (lease alive); stale leases are handled in collect
        if t.get("state") == "ready" and self.open_question_blocks(t):
            return False        # T-0091: re-opened while its question is still unanswered: not leased again
        nb = parse_ts(t.get("not_before"))
        if nb and _now() < nb:
            return False        # scheduled for later (daily posts): the PO set not_before
        if t.get("state") == "ready" and unmet_dependencies(self.store, t, self._dep_merged):
            dead = dead_dependencies(self.store, t, self.p.dependencies_cfg["report_stuck"])
            if dead:
                self.report_dead_dependency(t, dead)
            self.report_owner_wait(t)
            if self.p.dependencies_cfg["gate_notice"]:
                for g in dead_gates(self.store, t):
                    self.gate_notice(t, g, None)
            return None         # `depends_on`: a dependency is not done yet or its result is a stub
        if t.get("state") == "ready" and hypothesis.applies(t):
            problems = self.hypothesis_problems(t)
            if problems:        # owner 07.11: a feature without real evidence does not start; the PO promotes it with one
                self.store.transition(t["id"], "proposed", "dispatcher", f"hypothesis rule: {'; '.join(problems)}"[:500], force=True)
                return False
        if t.get("state") == "ready" and not t.get("not_before") and future_dated_title(str(t.get("title", "")), _now()):
            self.store.add_observation({
                "title": f"Task {t['id']} names a future date in its title but has no not_before; not started: {t.get('title', '')}"[:140],
                "classification": "need_hypothesis", "source": "dispatcher", "task": t["id"],
                "fingerprint": f"future-dated-{t['id']}", "run_id": f"{self.cycle_id}-execute",
                "detail": "PO: set not_before on this task (or fix the title)."})
            return False
        if self.guard_runs(t) or self.guard_replan(t) or self.guard_no_commit_loop(t):
            return False
        return True

    def seat_lane(self, key: str, feed: "_Feed", slots: dict[str, int], used: dict[str, int], seen: set[str]) -> None:
        """One execute lane: the tasks of seat `key`, in order, one after another, until the seat's places for this cycle
        are used — the body of the sequential loop for one seat. Several lanes of one seat (`overlap_roles`) share the
        feed and the count; a task being executed holds a place, so the seat is never over-filled."""
        healthy = True                            # refill: this lane's last task was carried through and its run went well
        first = True
        worked = False                            # the task this lane took last was started (not refused)
        while True:
            if self._budget_out:
                return                            # the day's budget is used up: taking a task would only walk it to in_progress and back
            if self.draining():
                return                            # a drain request: this lane takes nothing more (it may not have taken anything yet)
            # Only after a task this lane really worked on. After a refusal («waits for …», a question still open) the lane
            # goes straight to the next task: 28.11 04:21–04:29 three developer lanes each met a waiting task first, gave
            # their slots away and came back 260 s later for the next one — which waited, too.
            if not first and worked:
                self.reviews_in_cycle("a seat finished a task")      # `cycle.flow.review_in_cycle`: what may be reviewed now is queued now
            if self.flow.fair_seats and not first and worked:
                # between two tasks: a seat without a lane gets one, and a lane that waits for a run slot gets this one
                try:
                    self.start_idle_seats()
                except Exception as exc:  # noqa: BLE001 — this lane's own work goes on
                    log.warning("%s: starting the idle seats failed: %s", self.p.slug, exc)
                self.lanes.yield_slot(LANE_EXECUTE)
            first = False
            with self._seat_lock:
                # Refill (`cycle.flow.refill`, team/flow.py): the seat's count of tasks per cycle does not end the lane
                # while the refill window is open — the number of lanes of the seat is what bounds the work at once.
                extra = used.get(key, 0) + self._seat_running.get(key, 0) >= slots[key]
                if extra and not (healthy and self.refill_open()):
                    return
                if healthy and self.refill_open():
                    # the feed is the list made at the start of the pass; with refill the backlog is read again for every
                    # pick — what was added, sent back or moved meanwhile is seen, in the usual order
                    t = self.next_for_seat(key, slots, seen)
                else:
                    t = feed.next()
                    while t is not None and t["id"] in self._taken:      # a refill pick took it before its turn in the feed
                        t = feed.next()
                if t is None:
                    return
                self._taken.add(t["id"])
                self.picks[t["id"]] = self.picks.get(t["id"], 0) + 1      # for the tests' invariants and the canary: how often a lane took it
                self._seat_running[key] = self._seat_running.get(key, 0) + 1
            worked = False
            ok, verdict = False, False            # an exception below counts as «dealt with»: the task is not offered again this cycle
            self._tl.run_ok = None                # no run of this task yet (`role_run` sets it)
            self._tl.run_error = None
            try:
                if self.lanes.busy(t["id"]):
                    # another lane of this cycle holds it — its review, queued inside the cycle, or its merge. Not an error
                    # (28.11: `task T-0767 is already in lane review-T-0767` failed the execute phase): the task is left
                    # alone and stays taken until the next pass
                    log.info("%s: %s not started: another lane of this cycle is working on it", self.p.slug, t["id"])
                    verdict = None
                elif not self.pending_role(t):
                    # The mark first, then the task read again: whatever another process (`team task move`) or a lane wrote
                    # since the pass listed it is seen here, and from the mark on that process leaves the task alone.
                    with self.lanes.working(t["id"]):
                        now = self.store.task(t["id"])
                        if now is None or now.get("state") not in ("ready", "in_progress"):
                            log.info("%s: %s is not started: it is %s now, not %s as when the pass listed it", self.p.slug, t["id"],
                                     (now or {}).get("state") or "gone", t.get("state"))
                        else:
                            t = now
                            verdict = self.startable(t)
                            if verdict:
                                worked = True
                                ok = bool(self.execute_task(t))
                                if ok:
                                    self.cut_after_design(self.store.task(t["id"]) or t)
                            else:
                                why = self.why_not_startable(t)
                                if why:           # the quiet refusals: until 26.11 the lane ended here without a word
                                    log.info("%s: %s not started: %s", self.p.slug, t["id"], why)
                                    self._not_started.append({"task": t["id"], "role": str(t.get("role") or "developer"), "why": why})
            finally:
                run_ok = getattr(self._tl, "run_ok", None)
                if verdict:                       # a task that was not startable says nothing about the health of the runs
                    healthy = ok and run_ok is not False
                with self._seat_lock:
                    self._seat_running[key] -= 1
                    if ok:
                        used[key] = used.get(key, 0) + 1
                        self.n_executed += 1
                        self.n_refilled += 1 if extra else 0
                    if not (ok and verdict):
                        self._not_done.add(t["id"])
                    if verdict is not None:      # None = waits for a dependency: a later pass of this cycle may start it
                        seen.add(t["id"])
                    if verdict and run_ok is not None:   # handled = a run was made; «no run (budget)» is not something to take again for
                        self._handled[t["id"]] = self._handled.get(t["id"], 0) + 1
                    if self.flow.retake and verdict and run_ok is not None:
                        # (`run_ok is None`: no run was made at all — the budget said no; such a task is not offered again
                        # in this pass either, or it walks ready → in_progress → ready for nothing)
                        # it RAN and no lane holds it now; `seen` and `retake_ok` decide whether it may run again. A task that
                        # was refused (it waits for a dependency or a question) stays taken until the next pass, as before
                        # the switch: 27.11, T-0572 and T-0669 were picked and refused once a minute by lanes with no work
                        self._taken.discard(t["id"])
                if verdict and not healthy:
                    raised = sys.exc_info()[1]
                    if raised is not None and self.flow.refill_keep_on_failure:
                        # the lifecycle table's F-11 (28.11): the dispatcher's own code raised on THIS task. That says nothing
                        # about the next task or the other seats — and with no error text it was read as an outage, which
                        # closed refill for every seat. Counted like a run that failed for its own reason; the exception
                        # itself goes on to the lane's handler (no `continue` here: in a `finally` it would swallow it).
                        with self._seat_lock:
                            self._refill_failures += 1
                            n_fail = self._refill_failures
                        self.store.event("flow.run_failed", self.cycle_id, "dispatcher", {"task": t["id"], "error": f"raised: {str(raised)[:180]}", "n": n_fail})
                        if n_fail >= self.REFILL_FAILURES_MAX:
                            self.close_refill(f"{n_fail} failed runs in this cycle (last: {t['id']})")
                    else:
                        started = run_ok is not None
                        err = getattr(self._tl, "run_error", None)
                        if self.flow.refill_keep_on_failure and not is_outage(err, started):
                            # 27.11: the run failed for its own reason (its cap, the time limit, no answer) — that says nothing
                            # about the next task or the other seats. Refill stays open and this seat goes on; an outage, a run
                            # that did not start, or REFILL_FAILURES_MAX failures in the cycle still close it.
                            with self._seat_lock:
                                self._refill_failures += 1
                                n_fail = self._refill_failures
                            self.store.event("flow.run_failed", self.cycle_id, "dispatcher", {"task": t["id"], "error": str(err or "")[:200], "n": n_fail})
                            log.info("%s: %s: the run failed (%s) — refill stays open (%d of %d failures of this cycle)", self.p.slug, t["id"],
                                     str(err or "?")[:80], n_fail, self.REFILL_FAILURES_MAX)
                            if n_fail >= self.REFILL_FAILURES_MAX:
                                self.close_refill(f"{n_fail} failed runs in this cycle (last: {t['id']})")
                            else:
                                healthy = True
                            continue
                        # a run that failed or did not start (budget, limits, an outage): the next task would meet the same —
                        # nothing more is taken beyond the seat's places in this cycle, by any lane
                        kind = "an outage: " if self.flow.refill_keep_on_failure else ""
                        self.close_refill(f"{t['id']}: {kind}the run {'failed' if run_ok is False and ok else 'did not finish'}")

    # the checkouts of the repository roles: one worktree per task (owner 21.11) ---------------------------------------

    def sweep_worktrees(self) -> list[str]:
        """Remove the checkouts nobody will work in again: the task is finished, closed or gone (a merged task loses its
        checkout at the merge already), or it has been blocked / deferred / waiting for the owner for longer than
        `cycle.parallel.worktree_keep_h`. Only the directory goes — `task/<id>` and its commits stay in the clone, and
        a task that comes back gets a new checkout of that branch. Returns the ids whose checkout was removed."""
        root = self.p.worktrees_dir
        if self.dry_run or not root.is_dir() or not (self.p.repo_dir / ".git").exists():
            return []
        removed: list[str] = []
        for d in sorted(x for x in root.iterdir() if x.is_dir()):
            t = self.store.task(d.name)
            state = str((t or {}).get("state") or "gone")
            if state in WORKTREE_LIVE_STATES or self.lanes.busy(d.name) or ((t or {}).get("merge_waits") or {}).get("on"):
                # the ninth check (В1): a task waiting for a writer's merge keeps its checkout — it is merged from it
                continue
            if state in WORKTREE_PARKED_STATES:
                upd = parse_ts((t or {}).get("updated"))
                age_h = (_now() - upd).total_seconds() / 3600 if upd else None
                if age_h is None or age_h < self.par.worktree_keep_h:
                    continue
            with self.repo_lock:
                gitops.remove_task_worktree(self.p.repo_dir, d)
            log.info("%s: checkout of %s removed (task is %s); branch task/%s stays", self.p.slug, d.name, state, d.name)
            self.store.event("worktree.removed", d.name, "dispatcher", {"state": state, "path": str(d)})
            removed.append(d.name)
        return removed

    def sweep_work_dirs(self) -> list[str]:
        """Free the folders of finished cycles: in every data/work/<slug>/<cycle> whose newest entry is older than
        `cycle.parallel.workdir_keep_h` hours, remove the clones made for one run (`<label>/checkout`, `<label>/tests-run`)
        and every node_modules. The folder itself stays with its logs (`server.log`, `deploy-*.log`) and the files the
        runs wrote. Never touched: the folder of this cycle, `wt` (the task checkouts, `sweep_worktrees`), `deploy`,
        `onboarding`. A swept folder gets the mark `.swept` and is skipped from then on. One sweep works for at most
        WORKDIR_SWEEP_MAX_S; what is left waits for the next cycle. Returns the names of the folders swept."""
        root = self.p.work_dir
        if self.dry_run or not root.is_dir():
            return []
        keep_s = self.par.workdir_keep_h * 3600
        started, now = time.monotonic(), time.time()
        swept: list[str] = []
        removed = 0
        free_before = shutil.disk_usage(root).free
        for d in sorted(x for x in root.iterdir() if x.is_dir() and not x.is_symlink()):
            if d.name in WORKDIR_KEEP or d.name == self.cycle_id or (d / WORKDIR_SWEPT_MARK).exists():
                continue
            subs = [x for x in d.iterdir() if x.is_dir() and not x.is_symlink()]
            newest = max(x.lstat().st_mtime for x in [d, *subs])
            if now - newest < keep_s:
                continue
            if time.monotonic() - started > WORKDIR_SWEEP_MAX_S:
                log.info("%s: sweep of old cycle folders stopped after %.0fs; the rest waits for the next cycle", self.p.slug, WORKDIR_SWEEP_MAX_S)
                break
            gone = [sub / h for sub in subs for h in WORKDIR_HEAVY_DIRS if remove_tree(sub / h)]
            gone += remove_named_dirs(d)
            (d / WORKDIR_SWEPT_MARK).write_text(f"{utcnow()} {len(gone)} director{'y' if len(gone) == 1 else 'ies'} removed\n", encoding="utf-8")
            log.info("%s: cycle folder %s (%.0f h old): %d working director%s removed", self.p.slug, d.name, (now - newest) / 3600,
                     len(gone), "y" if len(gone) == 1 else "ies")
            swept.append(d.name)
            removed += len(gone)
        if swept:
            freed_mb = max(0, shutil.disk_usage(root).free - free_before) / 1e6
            log.info("%s: %d old cycle folder(s) swept, %d director%s removed, about %.0f MB freed", self.p.slug, len(swept), removed,
                     "y" if removed == 1 else "ies", freed_mb)
            self.store.event("workdir.swept", self.p.slug, "dispatcher", {"folders": len(swept), "removed": removed, "freed_mb": round(freed_mb)})
        return swept

    def seed_node_modules(self, checkout: Path) -> bool:
        """`cycle.node_cache.enabled`: give the checkout the node_modules of its lock file from the cache (built on the first
        use: `repo.install_cmd`, else `npm ci`). True = it is there and the commands may skip their install. Never raises."""
        if not self.p.node_cache_cfg["enabled"] or self.dry_run:
            return False
        env = {k: v for k, v in os.environ.items() if not k.startswith(SECRET_ENV_PREFIXES)}
        return nodecache.seed(self.st.data_dir / "cache" / "node_modules", self.p.slug, Path(checkout),
                              str((self.p.raw.get("repo") or {}).get("install_cmd") or ""), env)

    def task_checkout(self, t: dict[str, Any], start_point: str | None = None) -> tuple[Path, str]:
        """The task's own checkout and its branch (created, reused, or taken over from the layout before 21.11, where
        `task/<id>` was checked out in the clone itself). Under the repository lock: it fetches and may move the clone."""
        wt = self.p.worktree_dir(t["id"])
        inherit: list[str] = []
        if start_point is None and self.p.escalation_cfg["continue_branch"]:
            # 01.12 (ai-battles T-1146): the PO cut a stuck task into slices that «continue the branch», yet each slice
            # started from main with nothing ahead, and the PO wrote «git merge task/T-1146» into its scope by hand
            inherit = [f"task/{x}" for x in replan.predecessors(t)]
        merged: list[str] = []
        with self.repo_lock:
            fresh = not wt.exists()
            branch = gitops.start_task_worktree(self.p.repo_dir, wt, t["id"], self.p.repo_branch, start_point=start_point,
                                                inherit=inherit, inherited=merged)
        self.seed_node_modules(wt)                    # 27.11: a ready node_modules instead of the role's own `npm ci` (no-op when off or present)
        if fresh:
            self.store.event("worktree.created", t["id"], "dispatcher", {"path": str(wt), "branch": branch,
                                                                         "ahead": gitops.commits_ahead(wt, self.p.repo_branch),
                                                                         **({"inherited": merged} if inherit else {})})
        return wt, branch

    def merge_conflict_back(self, t: dict[str, Any], exc: gitops.MergeConflict, role: str, run_id: str, *, rerun: bool = False,
                            dropped: bool = False) -> None:
        """The task's branch does not merge into the base branch: another lane merged a change of the same lines first.
        Nothing was merged and the cycle goes on. The task returns to its author with the conflict text — `in_progress`
        (the next run starts with the base merged into its branch and a MERGE CONFLICT block in the prompt), or `ready`
        with `rerun` (a role that returns whole files simply writes them again on the new base) — and one observation
        is recorded. After `cycle.parallel.max_merge_conflicts` conflicts in a row the task is blocked for the PO."""
        prev = t.get(MERGE_CONFLICT) if isinstance(t.get(MERGE_CONFLICT), dict) else {}
        n = int((prev or {}).get("count") or 0) + 1
        files = exc.files[:gitops.CONFLICT_FILES_MAX]
        rec = {"at": utcnow(), "base": self.p.repo_branch, "files": files, "text": exc.text[:CONFLICT_PROMPT_CHARS], "count": n, "run": run_id}
        note = f"merge conflict with {self.p.repo_branch} in {_short_text(', '.join(files), CONFLICT_NOTE_CHARS)} (nothing merged)"
        log.warning("%s: %s (%s) %s — conflict %d of %d", self.p.slug, t["id"], role, note, n, self.par.max_merge_conflicts)
        self.store.event("merge.conflict", t["id"], "dispatcher", {"role": role, "files": files, "count": n, "base": self.p.repo_branch})
        self.store.add_observation({"title": f"Merge conflict: {t['id']} ({role}) and {self.p.repo_branch} changed the same lines in {', '.join(files)}"[:140],
                                    "classification": "environment_error", "source": "dispatcher", "task": t["id"], "url": self.p.site_base,
                                    "actual": exc.text[:400], "expected": "tasks that run in the same cycle touch different files, or one depends_on the other",
                                    "fingerprint": f"merge-conflict-{t['id']}", "run_id": run_id})
        if n >= self.par.max_merge_conflicts:
            # the question first: it moves the task to `blocked` and sets `blocked_by`; then the note that says why
            self.store.ask(from_="dispatcher", to="po", question=f"Task {t['id']} ({_short_text(t.get('title'), 80)}) conflicted with "
                           f"{self.p.repo_branch} {n} times in a row in {_short_text(', '.join(files), 200)}: another task keeps changing the same "
                           + (f"lines. Its branch was dropped and it ran again from {self.p.repo_branch} each time (the engine's route). "
                              if dropped else f"lines. Its work is on the local branch task/{t['id']}. ")
                           + "Order the two tasks with `depends_on`, narrow one of them, or close it.",
                           task_id=t["id"], blocks=[t["id"]])
            self.store.transition(t["id"], "blocked", "dispatcher", f"{note}; {n} conflict(s) in a row: the PO decides", force=True,
                                  assignee_run=None, **{MERGE_CONFLICT: rec})
            return
        if rerun:
            self.store.transition(t["id"], "ready", "dispatcher", f"{note}: runs again on the new {self.p.repo_branch}", force=True,
                                  assignee_run=None, **{MERGE_CONFLICT: rec})
        else:
            self.store.transition(t["id"], "in_progress", "dispatcher", f"{note}: back to the {role} to reconcile", force=True,
                                  assignee_run=None, last_review=None, **{MERGE_CONFLICT: rec})

    # stuck goals: replan with 3 alternatives, probe them, then the owner (owner 11.11, team/replan.py) ----------------

    def replan_cfg(self) -> dict[str, Any]:
        return replan.settings(self.st.raw.get("replan"))

    def guard_runs(self, t: dict[str, Any]) -> bool:
        """L-03 (new version): True = the task was stopped before its next run, by the rules of `team/rules.py`:
        `TASK_RUN_LIMIT` runs in this epoch (aborts and continuations included) → the PO; `ABORT_STREAK` infrastructure aborts
        of one kind in a row → a question to the PO, no failure counted; `FAIL_THRESHOLD` runs without progress of a role
        other than the developer (the developer's goes to `guard_replan`) → the PO. When the epoch before this one also
        ended without progress, the question goes to the owner: two decisions in a row did not move the task."""
        if t.get("state") not in ("ready", "in_progress") or replan.is_probe(t):
            return False
        what = rules.decide(t)
        role = str(t.get("role") or "developer")
        if what is None or (what == "stuck" and role == "developer"):
            return False
        res = rules.epoch_results(t)
        stale = int((t.get("epoch") or {}).get("still") or 0) >= 1 and what in ("stuck", "run_limit")
        to = "owner" if stale else "po"
        last = _short_text((res[-1] if res else {}).get("summary"), 240)
        if what == "run_limit":
            why = f"{len(res)} runs in this epoch (limit {rules.TASK_RUN_LIMIT}) without reaching done"
            ask = f"Task {t['id']} ({_short_text(t.get('title'), 100)}) used {len(res)} runs since the last decision on it. Last: {last} Re-scope it, split it, or close it."
        elif what == "aborts":
            kind, n = rules.abort_streak(t)
            why = f"{n} runs in a row aborted by the infrastructure ({kind}); not a failure of the task"
            ask = (f"Task {t['id']} ({_short_text(t.get('title'), 100)}): its last {n} runs were aborted by the infrastructure ({kind}), not by the work. "
                   "Retry it later, or say what to change.")
        else:
            why = f"{rules.failures(t)} runs without progress in this epoch"
            ask = f"Task {t['id']} ({_short_text(t.get('title'), 100)}) made no progress in {rules.failures(t)} runs. Last: {last} Re-scope it, give it to another role, or close it."
        if stale:
            ask += " The epoch before this one also ended without progress: two decisions in a row did not move it."
        log.warning("%s: %s stopped before its next run: %s — question to the %s", self.p.slug, t["id"], why, to)
        self.store.transition(t["id"], "blocked", "dispatcher", f"stuck: {why}", force=True, assignee_run=None)
        self.store.ask(from_="dispatcher", to=to, question=ask, task_id=t["id"], blocks=[t["id"]])
        self.store.event({"run_limit": "task.run_limit", "aborts": "task.aborts_in_a_row"}.get(what, "task.stuck"), t["id"], "dispatcher",
                         {"why": why, "to": to, "runs": len(res)})
        return True

    def guard_replan(self, t: dict[str, Any]) -> bool:
        """True = the task was stopped before a run: its goal failed `replan.threshold` times over the task chain, so the
        PO replans it (first time) or the owner gets it (stuck again after a replan)."""
        rp = t.get("replan") or {}
        if rp.get("state") == "exhausted" and t.get("state") == "ready":
            # the owner (or the deputy) answered: the developer gets the answer and no further automatic replan
            q = self.store.questions()
            ans = next((x for x in q if x.get("id") == rp.get("question")), None)
            t["replan"] = {**rp, "state": "owner"}
            if ans and ans.get("answer"):
                t["scope"] = f"{t.get('scope') or ''}\n\nOWNER'S ANSWER ({ans.get('answered_by')}) after the replan: {ans['answer']}"[:3000]
            self.store.save_task(t)
            return False
        cfg = self.replan_cfg()
        what = replan.needs_attention(self.store, t, int(cfg["threshold"]))   # L-08: counted inside the epoch
        if what is None:
            return False
        n = replan.chain_failures(self.store, t)
        if what == "replan":
            self.store.transition(t["id"], "blocked", "dispatcher", f"stuck: {n} failed attempts on this goal; the PO replans it with 3 alternatives",
                                  force=True, assignee_run=None, replan={"state": "asked", "at": utcnow(), "failures": n})
            self.store.event("task.replan_asked", t["id"], "dispatcher", {"failures": n})
        else:
            hand = ""
            if replan.is_framework_fix(t):
                hand = f"; framework-fix task: hand-apply the change to the file named in its scope ({_short_text(t.get('scope'), 160)})"
            self.escalate_stuck(t, f"stuck again after a replan on this chain ({n} failed attempts){hand}", n)
        return True

    def escalate_stuck(self, t: dict[str, Any], why: str, n: int, probes: list[dict[str, Any]] | None = None) -> None:
        rp = dict(t.get("replan") or {})
        lines = "\n".join(f"- {x}" for x in replan.tried(self.store, t, int(self.replan_cfg()["tried_max"])))
        ptxt = "\n".join(f"- {p['id']} {p.get('title')}: {_short_text((p.get('results') or [{}])[-1].get('summary'), 200)}" for p in probes or [])
        question = (f"Task {t['id']} ({_short_text(t.get('title'), 120)}) is stuck: {why}. "
                    + (f"PO diagnosis: {_short_text(rp.get('diagnosis'), 300)} " if rp.get("diagnosis") else "")
                    + (f"Probes that did not work:\n{ptxt}\n" if ptxt else "")
                    + f"Tried:\n{lines}\nDecide: a direction for the developer, a different source, or close the goal.")
        t = self.store.transition(t["id"], "blocked", "dispatcher", f"stuck: {why}", force=True, assignee_run=None,
                                  replan={**rp, "state": "exhausted", "failures": n, "at": utcnow()})
        q = self.store.ask(from_="dispatcher", to="owner", question=question, task_id=t["id"])
        t = self.store.task(t["id"]) or t
        t["replan"] = {**t.get("replan", {}), "question": q["id"]}
        self.store.save_task(t)
        self.store.event("task.replan_exhausted", t["id"], "dispatcher", {"question": q["id"]})

    def apply_replans(self, items: list[dict[str, Any]]) -> list[str]:
        """The PO's `replans`: three alternatives per stuck task become three probe tasks (developer, no commit)."""
        cfg, notes = self.replan_cfg(), []
        for rp in items or []:
            t = self.store.task(str(rp.get("task_id")))
            if not t or (t.get("replan") or {}).get("state") != "asked":
                continue
            problems = replan.validate(rp)
            if problems:
                notes.append(f"{t['id']}: замена не принята ({'; '.join(problems)})")
                continue
            ids = []
            for i, a in enumerate(rp["alternatives"][:3]):
                pt = self.store.create_task(
                    title=f"Probe {i + 1}/3 for {t['id']}: {a.get('title') or a.get('approach')}"[:140], type_="research",
                    problem=f"Stuck goal {t['id']}: {_short_text(t.get('problem'), 400)}\nPO diagnosis: {_short_text(rp.get('diagnosis'), 300)}",
                    scope=(f"PROBE, not an implementation. Approach: {_short_text(a.get('approach'), 400)}\nHow it differs from what was tried: "
                           f"{_short_text(a.get('differs_from_tried'), 300)}\nRun the check, do not change or commit product code."),
                    acceptance=[f"The check answers whether this approach gives what {t['id']} needs: {_short_text(a.get('probe_check'), 240)}",
                                "Evidence: the exact command or URL and the output that decides it"],
                    goal=str(t.get("goal") or ""), created_by="po", priority=str(t.get("priority") or "P1"), size="XS", role="developer",
                    state="ready", budget_usd=float(cfg["probe_budget_usd"]), links=[t["id"]], note=f"replan probe for {t['id']}")
                pt["probe_of"] = t["id"]
                self.store.save_task(pt)
                ids.append(pt["id"])
            t["replan"] = {**t["replan"], "state": "probing", "diagnosis": _short_text(rp.get("diagnosis"), 600),
                           "alternatives": rp["alternatives"][:3], "probes": ids}
            self.store.save_task(t)
            self.store.event("task.replan_probing", t["id"], "po", {"probes": ids})
            notes.append(f"{t['id']} застряла → пробы {', '.join(ids)}")
        return notes

    def finish_probe(self, t: dict[str, Any], res: dict[str, Any]) -> bool:
        """L-02 (new version): a probe that reports done goes to the reviewer on its own branch head (it is never merged);
        only the reviewer's pass makes it «works». A probe that did not report done does not work."""
        if not replan.probe_verdict(res):
            self.store.transition(t["id"], "done", "dispatcher", f"probe does not work: {_short_text(res.get('summary'), 300)}",
                                  force=True, assignee_run=None, probe_works=False)
            return True
        sha = str(res.get("commit") or res.get("head_after") or "")
        self.store.transition(t["id"], "review", "dispatcher", f"probe reports done — the reviewer judges it: {_short_text(res.get('summary'), 240)}",
                              force=True, assignee_run=None, released_at=utcnow(), released_sha=sha, last_review=None)
        return True

    def settle_replans(self) -> None:
        """Stuck tasks whose probes all finished: a working probe → the PO creates the implementation task; none → the owner."""
        for t in self.not_held(self.store.tasks(["blocked", "waiting_owner"])):
            rp = t.get("replan") or {}
            if rp.get("state") != "probing":
                continue
            probes = [p for p in (self.store.task(i) for i in rp.get("probes") or []) if p]
            if any(p.get("state") not in ("done", "rejected", "accepted", "blocked", "waiting_owner") for p in probes):
                continue
            works = [p for p in probes if p.get("probe_works")]
            if not works:
                self.escalate_stuck(t, "none of the 3 probes of the PO's replan worked", int(rp.get("failures") or 0), probes)
                continue
            best = works[0]
            ev = _short_text((best.get("results") or [{}])[-1].get("summary"), 500)
            t["replan"] = {**rp, "state": "done", "winner": best["id"]}
            self.store.save_task(t)
            self.store.transition(t["id"], "rejected", "dispatcher", f"replanned: probe {best['id']} works; the PO creates the implementation task", force=True)
            self.store.ask(from_="dispatcher", to="po", question=(
                f"Stuck goal {t['id']} ({_short_text(t.get('title'), 120)}): probe {best['id']} worked — {_short_text(best.get('scope'), 300)} "
                f"Evidence: {ev} Create ONE implementation task (role developer) for this approach with `continues: [\"{t['id']}\"]`, "
                f"keeping the original acceptance: {'; '.join(_short_text(a, 120) for a in t.get('acceptance') or [])}"))
            self.store.event("task.replan_done", t["id"], "dispatcher", {"winner": best["id"]})
    def open_question_blocks(self, t: dict[str, Any]) -> bool:
        """T-0091: True while the question the task was blocked on (`blocked_by`) is still open."""
        qid = str(t.get("blocked_by") or "")
        return qid.startswith("Q-") and any(q["id"] == qid for q in self.store.questions(["open"]))

    def guard_no_commit_loop(self, t: dict[str, Any]) -> bool:
        """T-0046: the single check for «never run the developer on a task with ≥2 no-commit records», whatever state (ready,
        in_progress, claimed) or missing role the task was re-readied to. True = the task was stopped and must not be executed."""
        if (t.get("role") or "developer") == "developer" and no_commit_count(t) >= 2:
            self.stop_no_commit_loop(t)
            return True
        return False

    def stop_no_commit_loop(self, t: dict[str, Any]) -> None:
        """T-0043: a developer task that already came back with no commit twice (counted over its whole history) and was re-readied
        is not started again: a title `Check: …` becomes a `check` task for the analyst, anything else goes back to `blocked`."""
        if str(t.get("title") or "").lstrip().lower().startswith("check:"):
            t["type"], t["role"] = "check", "analyst"
            self.store.save_task(t)
            self.store.transition(t["id"], "ready", "dispatcher", "title starts with 'Check:' after repeated no-commit runs: routed to the analyst as type check", force=True)
            return
        self.store.transition(t["id"], "blocked", "dispatcher", "re-readied after repeated developer runs that committed nothing: not started; name the file to change or close it", force=True, assignee_run=None)
        self.store.ask(from_="dispatcher", to="po", question=f"Task {t['id']} returned 'done' without a commit {no_commit_count(t)} times and was re-readied. "
                       "Name the file the developer must change, or make it a check task for the analyst, or close it.", task_id=t["id"], blocks=[t["id"]])

    def execute_task(self, t: dict[str, Any]) -> bool:
        if self.guard_runs(t) or self.guard_replan(t) or self.guard_no_commit_loop(t):
            return False
        role = str(t.get("role") or "developer")
        if self.pending_role(t):
            return False
        run_id = f"{self.cycle_id}-exec-{t['id']}"
        if not self.store.claim(t["id"], str(t.get("role")), run_id):
            return False
        if t["state"] == "ready":
            self.store.transition(t["id"], "claimed", "dispatcher", run_id, assignee_run=run_id)
            self.store.transition(t["id"], "in_progress", "dispatcher", "started", assignee_run=run_id)
        else:
            t["assignee_run"] = run_id
            self.store.save_task(t)
        try:
            if role == "developer":
                return self.exec_developer(t, run_id)
            if role == "designer":                    # owner 20.11: same path as the developer, its own card and model
                return self.exec_developer(t, run_id, role="designer")
            if role == "writer":                      # owner 30.11: the developer's path, its own card, and the editor (team/writer.py)
                if writer_mod.settings(self.p) is None:
                    self.store.transition(t["id"], "blocked", "dispatcher", "no writer: this product has no `writer:` block in product.yaml",
                                          force=True, assignee_run=None)
                    self.store.ask(from_="dispatcher", to="po", question=f"Task {t['id']} is for the writer, and this product has no writer "
                                   "(no `writer:` block in product.yaml). Give the task to another role, or ask the operator to add the "
                                   "writer with its guide and glossary.", task_id=t["id"], blocks=[t["id"]])
                    return True
                return self.exec_developer(t, run_id, role="writer")
            if role == "game-designer":
                return self.exec_game_designer(t, run_id)
            if role == "tester":                      # slice 6: a load task — the tester plays N clients against a threshold
                if t.get("type") == cjm_mod.TASK_TYPE:   # owner 02.12: the daily check of the player journeys
                    return self.exec_cjm(t, run_id)
                if self.p.guards_cfg["tester_load_only"] and t.get("type") != "load":
                    # the tester's only execute path is the load run; any other task of its was sent into it all the same
                    self.store.transition(t["id"], "blocked", "dispatcher", f"a tester task of type `{t.get('type')}`: the tester executes "
                                          "only `load` tasks", force=True, assignee_run=None)
                    self.store.ask(from_="dispatcher", to="po", task_id=t["id"], blocks=[t["id"]],
                                   question=f"Task {t['id']} is given to the tester but is of type `{t.get('type')}`. The tester executes only "
                                            "`load` tasks (N clients against a threshold); it plays a change in a browser when it reviews a "
                                            "developer's task. Give this work to a developer or a designer, make it a `load` task, or close it.")
                    self.store.event("task.tester_not_load", t["id"], "dispatcher", {"type": t.get("type")})
                    log.warning("%s: %s is a tester task of type %s — not sent into a load run; question to the PO", self.p.slug, t["id"], t.get("type"))
                    return True
                return self.exec_tester(t, run_id)
            if role == "marketer":
                return self.exec_marketer(t, run_id)
            if role == "analyst":
                return self.exec_analyst_task(t, run_id)
            self.store.transition(t["id"], "blocked", "dispatcher", f"unknown role {role}", force=True)
            return True
        except BaseException as exc:
            self.crash_release(t["id"], run_id, exc)
            raise
        finally:
            self.store.release(t["id"])

    def release_orphans(self) -> int:
        """`cycle.guards.crash_release`, the other half: a task that is `in_progress` (or `claimed`) for a run of a cycle
        that is gone — its process was killed, or the cycle was cut short — with no lease left. `startable` answers «a run
        holds it» for such a task for ever (27.11, T-0572). Before any seat starts: back to `ready`, with an event. The
        caller holds the product lock, so no other cycle can be the run in question. Returns how many were released."""
        if not self.p.guards_cfg["crash_release"] or self.dry_run:
            return 0
        # 04.12 (ai-battles: the cycle 1920 died on a full disk; five tasks stayed held by its runs' 2-hour leases and every
        # later cycle said «a run holds it» — T-1595, the last task before the CrazyGames build, among them): the caller
        # holds the product lock, so a lease of a run of ANOTHER cycle this product has started (the `cycles` table) is a
        # dead run's — finished or killed — and goes now, with an event. A lease of an unknown run is left to its expiry.
        over = [str(r[0]) for r in self.store.db.execute("SELECT cycle_id FROM cycles WHERE cycle_id != ?", (self.cycle_id,)).fetchall()]
        for task_id, run in self.store.db.execute("SELECT task_id, run_id FROM claims").fetchall():
            if run and any(str(run).startswith(f"{cid}-") for cid in over) and not self.lanes.busy(task_id):
                self.store.release(task_id)
                self.store.event("task.lease_dead", task_id, "dispatcher", {"run": run})
                log.warning("%s: %s: the lease of %s, a run of a cycle that is over, removed", self.p.slug, task_id, run)
        held = {r[0] for r in self.store.db.execute("SELECT task_id FROM claims").fetchall()}
        n = 0
        for t in self.not_held(self.store.tasks(["claimed", "in_progress"])):
            run = str(t.get("assignee_run") or "")
            if not run or t["id"] in held or run.startswith(f"{self.cycle_id}-") or self.lanes.busy(t["id"]):
                continue
            if t.get("state") == "in_progress" and (t.get("last_review") or (t.get("results") or [{}])[-1].get("status") == "partial"):
                continue                           # it is startable as it is: a review sent it back, or its run was cut and continues
            self.store.transition(t["id"], "ready", "dispatcher", f"its run {run} is gone (the cycle ended without it) and holds no lease"[:300],
                                  force=True, assignee_run=None)
            self.store.event("task.run_orphaned", t["id"], "dispatcher", {"run": run})
            log.warning("%s: %s was held by %s, a run that is gone — back to ready", self.p.slug, t["id"], run)
            n += 1
        return n

    def stall_signal(self) -> int:
        """`cycle.guards.stall_signal` (04.12): after `release_orphans`, a task still `in_progress` for a run that is gone —
        not of this cycle, no lease, no lane — whose last change is older than `stall_min`, is said to the owner in one line,
        once per run (`crash_release` off, or it did not take it). Returns how many were said."""
        g = self.p.guards_cfg
        if not g["stall_signal"] or self.dry_run:
            return 0
        held = {r[0] for r in self.store.db.execute("SELECT task_id FROM claims").fetchall()}
        said = {(e.get("subject"), (e.get("detail") or {}).get("run")) for e in self.store.events() if e.get("kind") == "task.stall_signal"}
        cutoff = _now() - timedelta(minutes=int(g["stall_min"]))
        n = 0
        for t in self.store.tasks(["in_progress"]):
            run = str(t.get("assignee_run") or "")
            if not run or t["id"] in held or run.startswith(f"{self.cycle_id}-") or self.lanes.busy(t["id"]) or (t["id"], run) in said:
                continue
            last = parse_ts(((t.get("history") or [{}])[-1]).get("ts"))
            if not last or last > cutoff:
                continue
            mins = int((_now() - last).total_seconds() // 60)
            self.store.event("task.stall_signal", t["id"], "dispatcher", {"run": run, "minutes": mins})
            self.tell_owner(f"agent-team {self.p.slug} {t['id']}: в работе {mins} мин без живого прогона ({run} кончился); "
                            f"crash_release {'не вернул её' if g['crash_release'] else 'выключен'} — верните в ready или посмотрите прогон")
            log.warning("%s: %s in_progress %d min for a run that is gone (%s) — said to the owner", self.p.slug, t["id"], mins, run)
            n += 1
        return n

    def crash_release(self, tid: str, run_id: str, exc: BaseException) -> None:
        """`cycle.guards.crash_release`: the code that carried this task raised. Without the switch the task stays
        `in_progress` with `assignee_run` set and no lease — and every later cycle answers «a run holds it» (`startable`),
        for ever and without an event. With it: back to `ready`; after CRASHES_MAX such returns the PO is asked, with the
        question bound to the task, so his answer puts it back to work."""
        try:
            if not self.p.guards_cfg["crash_release"]:
                return
            now = self.store.task(tid)
            if not now or now.get("state") != "in_progress" or now.get("assignee_run") != run_id:
                return                             # the code got far enough to move the task itself
            n = int(now.get("crashes") or 0) + 1
            note = f"the dispatcher's code raised while carrying it ({type(exc).__name__}: {str(exc)[:200]})"
            self.store.event("task.run_crashed", tid, "dispatcher", {"run": run_id, "error": f"{type(exc).__name__}: {exc}"[:300], "n": n})
            log.warning("%s: %s: %s — crash %d of %d", self.p.slug, tid, note, n, CRASHES_MAX)
            if n >= CRASHES_MAX:
                now["crashes"], now["assignee_run"] = n, None
                self.store.save_task(now)
                self.store.ask(from_="dispatcher", to="po", task_id=tid,
                               question=f"{tid} was started {n} times and each time {note}. Close it, re-cut it, or answer «retry» to try again.")
            else:
                # not again in this cycle: the same code would most likely raise again a minute later
                later = (_now() + timedelta(minutes=CRASH_RETRY_MIN)).isoformat(timespec="seconds") if CRASH_RETRY_MIN else now.get("not_before")
                self.store.transition(tid, "ready", "dispatcher", note[:300], force=True, assignee_run=None, crashes=n, not_before=later)
        except Exception as exc2:  # noqa: BLE001 — the original exception is what must reach the caller
            log.warning("%s: %s: crash_release failed: %s", self.p.slug, tid, exc2)

    # a role without what the task needs: a question to the PO instead of a guess (owner 26.11, rework slice 2a) -------

    def context_result(self, res: dict[str, Any]) -> dict[str, Any]:
        """One meaning for «I cannot go on without …», whichever way the role said it. With `cycle.escalation.needs_context`
        on: `needs_context`, and the old `blocked` + `question`, both become `needs_context` with the list `missing`. Off:
        `needs_context` becomes the old `blocked` + `question`, so the result is handled exactly as before."""
        status = str(res.get("status") or "")
        missing = [" ".join(str(m).split())[:300] for m in (res.get("missing") or []) if str(m).strip()][:NEEDS_CONTEXT_ITEMS]
        if self.p.escalation_cfg["needs_context"]:
            if status == NEEDS_CONTEXT or (status == "blocked" and (missing or str(res.get("question") or "").strip())):
                return {**res, "status": NEEDS_CONTEXT,
                        "missing": missing or [" ".join(str(res.get("question") or res.get("summary") or "").split())[:300]]}
            return res
        if status == NEEDS_CONTEXT:
            return {**res, "status": "blocked", "question": str(res.get("question") or "; ".join(missing) or res.get("summary") or "")[:800]}
        return res

    def ask_for_context(self, t: dict[str, Any], role: str, res: dict[str, Any]) -> dict[str, Any]:
        """The role's `missing` list → ONE question to the PO that blocks the task until it is answered. The attempt is
        not a failure: nothing is added to `attempts`, and `needs_context` is not among `replan.FAILED_STATUSES`."""
        missing = [str(m) for m in (res.get("missing") or [])][:NEEDS_CONTEXT_ITEMS]
        question = (f"Task {t['id']} ({_short_text(t.get('title'), 100)}): the {role} stopped without guessing. It lacks:\n"
                    + "\n".join(f"- {m}" for m in missing)
                    + "\nAnswer every point from VISION, the design documents and the owner's recorded decisions: your answer is "
                      f"shown to the {role} when the task runs again. A point only the owner can decide goes into `owner_questions` "
                      f"with `task_id: {t['id']}` (the task then waits for the owner); never answer such a point with a guess.")
        q = self.store.ask(from_=role, to="po", question=question[:1500], task_id=t["id"], blocks=[t["id"]])
        self.store.event(NEEDS_CONTEXT_EVENT, t["id"], role, {"question": q["id"], "missing": missing})
        log.info("%s: %s: %s needs context (%d point(s)) → %s to the PO, the task waits", self.p.slug, t["id"], role, len(missing), q["id"])
        return q

    def ask_after_failures(self, t: dict[str, Any], role: str, n: int, error: Any) -> None:
        """`cycle.escalation.failed_asks`, the lifecycle table's F-05: the task was just blocked because its runs failed.
        Without a question that blocks it nobody is asked and nothing brings it back (hittheline T-0443, T-0444 on 03.12
        after three runs refused at the login). One question to the PO, unless an open one already blocks the task."""
        tid = t["id"]
        if any(tid in (q.get("blocks") or []) for q in self.store.questions(states=("open",))):
            return
        what = "review runs" if role == "review" else f"{role} runs"
        q = self.store.ask(from_="dispatcher", to="po", task_id=tid, blocks=[tid], question=(
            f"Task {tid} ({_short_text(t.get('title'), 80)}) is blocked: {n} {what} in a row ended without an answer "
            f"(last: {_short_text(error, 160)}). If the cause was the environment and is gone, answer «retry» and set it ready; "
            "if the task is too big or unclear, narrow it in your answer; or close it."))
        self.store.event("task.failed_ask", tid, "dispatcher", {"role": role, "failures": n, "question": q.get("id") if isinstance(q, dict) else q})
        log.info("%s: %s blocked after %d failed %s — %s to the PO", self.p.slug, tid, n, what, q.get("id") if isinstance(q, dict) else q)

    def budget_split(self, t: dict[str, Any], role: str, rr: RunResult, run_id: str) -> bool:
        """`cycle.escalation.budget_split` (27.11): a run that ended at its budget (`error_max_budget_usd`) will end
        there again with the same task — ai-battles T-0610 did, three times, before the attempts ran out. After the
        FIRST such run the task is blocked with a question to the PO, as after «the same partial twice»: split it or
        narrow it. It is not started again until the PO answers. True = handled."""
        if not self.p.escalation_cfg["budget_split"] or not over_budget(rr):
            return False
        cost = rr.cost_usd if rr.cost_usd is not None else 0.0
        self.store.add_result(t["id"], {"run_id": run_id, "status": "error", "summary": f"run failed: {rr.error} after ${cost:.2f}"[:400]})
        self.store.ask(from_="dispatcher", to="po", task_id=t["id"], blocks=[t["id"]], question=(
            f"Task {t['id']} ({_short_text(t.get('title'), 80)}) hit the run budget on its first {role} run: ${cost:.2f} spent and no result. "
            "The same task with the same scope will not fit a second run either. Split it into parts that each fit one run — name the "
            "document or the files each part writes, in the order they depend on each other — or narrow its scope; then close this one "
            "(`close_tasks` with `replaced_by`). Do not answer «try again»."))
        self.store.transition(t["id"], "blocked", "dispatcher", f"hit the run budget (${cost:.2f}, {rr.error}): the PO splits it", force=True,
                              assignee_run=None)
        self.store.event("task.budget_split", t["id"], "dispatcher", {"role": role, "cost": round(cost, 2), "run": run_id})
        log.warning("%s: %s hit the run budget ($%.2f) on its first %s run: blocked, the PO splits it", self.p.slug, t["id"], cost, role)
        return True

    def task_refs_block(self, t: dict[str, Any]) -> str:
        """`cycle.escalation.references`: the text of the observations and questions the task names, for its role's prompt."""
        if not self.p.escalation_cfg["references"]:
            return ""
        try:
            return prompts.references_block(self.store, t)
        except Exception as exc:  # noqa: BLE001 — a card that does not read must not cost the task its run
            log.warning("%s: %s: references not attached: %s", self.p.slug, t.get("id"), str(exc)[:200])
            return ""

    def task_answers(self, t: dict[str, Any]) -> list[dict[str, Any]]:
        """Answered questions this task was stopped on, oldest first — for the role's prompt. Empty while the switch is off."""
        # L-10: `review_exit` is gone (always on), so the answered questions always reach the role
        qs = [q for q in self.store.questions(["answered"]) if (t["id"] in (q.get("blocks") or []) or q.get("task") == t["id"])
              and not q.get("revoked")]                  # 01.12: a split answer the owner rolled back (team/unsplit.py) is no decision
        return sorted(qs, key=lambda q: str(q.get("answered") or ""))

    def exec_developer(self, t: dict[str, Any], run_id: str, role: str = "developer") -> bool:
        clone = self.p.repo_dir
        try:
            with self.repo_lock:
                if self.p.repo_url:
                    gitops.ensure_clone(clone, self.p.repo_url, self.p.repo_branch)
                elif not (clone / ".git").exists():
                    if not self.ensure_local_repo():
                        self.store.transition(t["id"], "blocked", "dispatcher", "no repository configured", force=True)
                        return True
                # the task's own checkout (owner 21.11): the developer and the designer of one product work at the same time,
                # each in a worktree of its task; the clone itself stays on the base branch for the merges
                repo, branch = self.task_checkout(t)
        except gitops.GitError as exc:
            # L-03: the dispatcher could not prepare the checkout (hittheline 04.12, T-0443: «git fetch: Connection reset») —
            # an infrastructure abort: recorded, not a failure of the task; three in a row put a question to the PO
            why = gitops.redact(str(exc))[:300]
            log.warning("%s: %s — the checkout was not prepared (%s): an infrastructure abort", self.p.slug, t["id"], why)
            self.store.add_result(t["id"], {"run_id": run_id, "role": role, "status": "error", "abort": "git_fetch", "summary": f"git: {why}"})
            self.store.event("task.run_aborted", t["id"], "dispatcher", {"kind": "git_fetch", "why": why[:200]})
            self.store.transition(t["id"], "ready", "dispatcher", f"infrastructure abort (git): {why[:200]}", force=True, assignee_run=None,
                                  not_before=(_now() + timedelta(minutes=ABORT_RETRY_MIN)).isoformat(timespec="seconds"))
            return True
        conflict = t.get(MERGE_CONFLICT) if isinstance(t.get(MERGE_CONFLICT), dict) else None
        # a service repository: two roles may each start the server in their own checkout at the same moment — each run is
        # told a port of its own (TEAM_PORT; not PORT itself, which would silently move a server the repository's own
        # test configuration expects elsewhere)
        port = playtest.free_port() if (self.p.repo_kind == "service" or self.p.profile == "game") else None
        prompt = prompts.developer_prompt(self.p, t, repo, branch, t.get("results") or [], t.get("last_review"), role=role,
                                          budget_s=int(self.p.run_limits(role)["timeout_s"]), continuation=self.continuation_context(t, repo),
                                          conflict=conflict, base=self.p.repo_branch, port=port, answers=self.task_answers(t), refs=self.task_refs_block(t))
        prompt += taskcheck.developer_note(t.get("after_deploy") or [])       # set only with `cycle.escalation.task_checks` (pack 2)
        wcfg = writer_mod.settings(self.p) if role == "writer" else None
        wvoice = ""
        if wcfg is not None:
            many = writer_mod.per_draft(t, wcfg)                                    # 04.12: several drafts → a voice per draft
            wvoice = "" if many else writer_mod.pick_voice(wcfg, writer_mod.text_key(t, wcfg))   # `writer.voices` (03.12); "" = none
            if wvoice:
                log.info("%s: %s: the writer's voice: %s (by %s)", self.p.slug, t["id"], wvoice, writer_mod.text_key(t, wcfg))
                self.store.event("writer.voice", t["id"], "dispatcher", {"voice": writer_mod.voice_name(wvoice), "file": wvoice,
                                                                         "key": writer_mod.text_key(t, wcfg)})
            elif many:
                self.store.event("writer.voice", t["id"], "dispatcher", {"voice": "per draft", "named": writer_mod.task_texts(t, wcfg)[:20]})
            prompt += writer_mod.prompt_block(self.p, repo, wcfg, voice=wvoice, task=t)
        cap = float(t.get("budget_usd") or self.st.budget["max_usd_per_run"])
        try:
            head_before = gitops.head(repo)           # L-03: did the run itself move the branch (team/rules.py `progress`)
        except gitops.GitError:
            head_before = ""
        if role == "writer" and wcfg and str(wcfg.get("engine_cmd") or "").strip():
            rr = self.run_engine(t, repo, run_id, wcfg)          # the race: the shared engine writes the texts, not the role
        else:
            run_began = time.time()
            rr = self.role_run(role, prompt, "task-result", cwd=repo, label=f"{'dev' if role == 'developer' else role}-{t['id']}", cap=cap,
                               allowed_tools=["Bash", "Read", "Edit", "Write", "Glob", "Grep"],
                               env_extra={RUN_PORT_ENV: str(port)} if port else None)
            self.stop_role_engine(t, repo, writer_mod.settings(self.p), began=run_began)
        if rr is None:
            self.store.transition(t["id"], "ready", "dispatcher", "no run (budget or dry-run)", force=True, assignee_run=None)
            return False
        if not (rr.ok and rr.structured):
            if self.continue_interrupted(t, rr, run_id, repo, role, head_before):
                return True                                 # owner 21.11: stopped by a limit → wip commit, the next cycle continues
            if self.budget_split(t, role, rr, run_id):
                return True                                 # 27.11: over its budget once → the PO splits it, no second identical run
            kind = rules.abort_kind({"status": "error", "summary": str(rr.error or "")})
            if kind:
                # L-03: the run was cut by the infrastructure (the plan window, a refused login, the network) — recorded,
                # not an attempt of the task; the limit of runs in the epoch and three aborts in a row still bound it
                why = str(rr.error or "")[:300]
                self.store.add_result(t["id"], {"run_id": run_id, "role": role, "status": "error", "abort": kind, "summary": f"aborted: {why}",
                                                "head_before": head_before})
                self.store.event("task.run_aborted", t["id"], "dispatcher", {"kind": kind, "why": why[:200]})
                self.store.transition(t["id"], "ready", "dispatcher", f"infrastructure abort ({kind}): {why[:200]}", force=True, assignee_run=None,
                                      not_before=(_now() + timedelta(minutes=ABORT_RETRY_MIN)).isoformat(timespec="seconds"))
                return True
            attempts = int(t.get("attempts") or 0) + 1
            note = f"run failed: {rr.error}"
            self.store.add_result(t["id"], {"run_id": run_id, "status": "error", "summary": note[:400]})
            if attempts >= 3:
                self.store.transition(t["id"], "blocked", "dispatcher", note[:300], force=True, attempts=attempts)
                self.ask_after_failures(t, role, attempts, rr.error)
            else:
                self.store.transition(t["id"], "ready", "dispatcher", note[:300], force=True, attempts=attempts, assignee_run=None)
            return True
        res = self.context_result(rr.structured)
        res["run_id"] = run_id
        if wvoice:
            res["voice"] = writer_mod.voice_name(wvoice)
        elif wcfg is not None and writer_mod.per_draft(t, wcfg):
            res["voice"] = "per draft"
        try:                                            # L-03: the head the role left, before the dispatcher's own `wip:` commit
            res["head_before"], res["head_after"] = head_before, gitops.head(repo)
            if head_before and res["head_after"] != head_before:     # Н-5: an empty / whitespace-only commit is not progress
                res["head_lines"] = gitops.substantive_lines(repo, head_before, res["head_after"])
        except gitops.GitError:
            pass
        if res.get("status") == "partial" and not replan.is_probe(t):
            try:                                        # uncommitted work of a partial result survives the next attempt's reset
                wip = self.save_wip(t, repo, "partial", run_id)
            except gitops.GitError as exc:
                log.warning("%s: %s partial result — uncommitted work not saved: %s", self.p.slug, t["id"], gitops.redact(str(exc))[:300])
                wip = None
            if wip:
                res["wip_commit"], res["wip_files"] = wip["commit"], wip["files"]
        res["commit"] = gitops.head(repo)
        res["wip"] = bool(res.get("wip_commit"))
        if head_before and res["commit"] == head_before and not res.get("wip_commit"):
            res["no_new_commit"] = True               # the run left the branch exactly where it found it
        self.store.add_result(t["id"], res)
        if replan.is_probe(t):
            return self.finish_probe(t, res)            # a probe never merges: its answer goes to the stuck task
        for pr in res.get("proposals") or []:
            self.store.add_observation({"title": str(pr)[:140], "classification": "need_hypothesis", "source": "developer", "task": t["id"],
                                        "actual": str(pr)[:400], "url": self.p.site_base, "fingerprint": fingerprint("dev", "proposal", "", str(pr))})
        if res.get("status") == NEEDS_CONTEXT:
            self.ask_for_context(t, role, res)
            return True
        if res.get("status") == "blocked":
            self.store.ask(from_="developer", to="po", question=str(res.get("question") or res.get("summary"))[:1200], task_id=t["id"])
            return True
        if res.get("status") == "partial":
            # L-03: no check of the words of a partial result (the same summary, the same unmet criteria, N partials in a row):
            # before its next run the task goes through `guard_runs` — runs without progress, the limit of runs in the epoch
            self.store.transition(t["id"], "in_progress", "dispatcher", "partial — continues next cycle", force=True, last_review=None)
            return True
        ahead = gitops.commits_ahead(repo, self.p.repo_branch) or (1 if gitops.dirty(repo) else 0)
        if ahead == 0 and str(res.get("no_change_reason") or "").strip() and any(
                isinstance(c, dict) and c.get("met") and str(c.get("evidence") or "").strip() for c in res.get("self_check") or []):
            # T-0041: «already satisfied» with a reason and evidence is a result, not a failed run: no no_commit record
            reason = _short_text(res.get("no_change_reason"), 300)
            sha = gitops.head(repo)
            # L-02 (new version): a check task «nothing to change» goes to the review as any other — the role's self-check is
            # not a verdict (before: accepted on its own word)
            self.store.transition(t["id"], "review", "dispatcher", f"no change needed: {reason}", force=True, released_at=utcnow(),
                                  released_sha=sha, last_review=None, assignee_run=None)
            return True
        if ahead == 0:
            attempts = int(t.get("attempts") or 0) + 1
            checks = "; ".join(f"{'✓' if c.get('met') else '✗'} {_short_text(c.get('criterion'), 60)}: {_short_text(c.get('evidence'), 80)}"
                               for c in (res.get("self_check") or [])[:3] if isinstance(c, dict))
            note = f"developer reported done but committed nothing — summary: {_short_text(res.get('summary'), 300)}" + (f" | self_check: {checks}" if checks else "")
            if previous_no_commit(t):
                # the second no-commit in a row = the task cannot be finished as written (F-0103..F-0109): stop, ask the PO to re-scope
                self.store.transition(t["id"], "blocked", "dispatcher", note, force=True, attempts=attempts, assignee_run=None)
                self.store.ask(from_="developer", to="po", question=f"Task {t['id']} came back 'done' twice without a single commit. "
                               f"Last summary: {_short_text(res.get('summary'), 300)} Re-scope it, split it, or close it.", task_id=t["id"], blocks=[t["id"]])
                return True
            self.store.transition(t["id"], "ready", "dispatcher", note, force=True, attempts=attempts, assignee_run=None)
            return True
        if wcfg is not None and not self.writer_gate(t, repo, branch, run_id, wcfg, port):
            return True                                 # the editor sent it to the PO, or the writer stepped outside its files
        if wcfg is None and self.p.guards_cfg.get("texts_are_writers"):
            # 05.12 (Hit the Line, T-0544: a developer edited 10 live articles in docs/reviews/drafts directly — no fact-check,
            # the reports' hash no longer matched and the site hid all ten): the texts the writer gate checks change only
            # through the writer, the mirror of «the writer may not touch code»
            wall = writer_mod.settings(self.p)
            if wall is not None and wall.get("factcheck"):
                touched = [f for f in writer_mod.texts(gitops.changed_files(repo, self.p.repo_branch), wall["check"])
                           if not factcheck_mod.is_report(f)]
                if touched:
                    note = f"a {role} changed the writer's texts: {', '.join(touched[:5])} (nothing merged)"
                    self.store.event("writer.texts_by_other_role", t["id"], "dispatcher", {"role": role, "files": touched[:20]})
                    self.store.transition(t["id"], "blocked", "dispatcher", note[:300], force=True, assignee_run=None)
                    self.store.ask(from_="dispatcher", to="po", task_id=t["id"], blocks=[t["id"]], question=(
                        f"Task {t['id']} ({role}) changed texts that only the writer changes — they go through the fact-check and "
                        f"the editor, and the site hides a text whose check no longer matches: " + ", ".join(touched[:20])
                        + ". Nothing was merged. Give this change to the writer (role writer, the same texts), keep only the "
                        "non-text part of this task, or close it."))
                    return True
        if wcfg is None and self.p.guards_cfg.get("checker_regress"):
            self.checker_regress(t, repo, role)
        if self.p.repo_mode == "pr":
            return self.release_as_pull_request(t, repo, res)
        if self.review_first(t, repo):
            return self.hold_for_review(t, repo)
        self.merge_task(t, repo, role, run_id)
        return True

    def writer_gate(self, t: dict[str, Any], repo: Path, branch: str, run_id: str, cfg: dict[str, Any], port: int | None) -> bool:
        """`_writer_gate`, then: a draft whose old approval this run removed and that did not get one back goes out unpublished —
        05.12 (Hit the Line: 11 clean articles vanished, two of them from the site); the PO gets their list."""
        self._wg_cleared: set[str] = set()
        ok = self._writer_gate(t, repo, branch, run_id, cfg, port)
        left = sorted(n for n in self._wg_cleared if (repo / n).is_file() and not writer_mod.is_approved((repo / n).read_text(encoding="utf-8")))
        if ok and left:
            q = self.store.ask(from_="dispatcher", to="po", question=(
                f"Task {t['id']}: the writer changed {len(left)} draft(s) that were approved before; their approval was removed and "
                f"they did not get a new one in this run, so the site does not show them now: " + ", ".join(left[:20])
                + ". Give the writer or the editor a task for them, or restore the earlier text."))
            self.store.event("writer.unapproved_left", t["id"], "dispatcher", {"texts": left[:20], "question": q.get("id") if isinstance(q, dict) else q})
        return ok

    def writer_done(self, t: dict[str, Any], repo: Path, run_id: str, line: str) -> None:
        """The task's closing result after the gate: the writer's own report (its list, counts, voices) with the dispatcher's
        line added — 05.12 (Hit the Line, T-0456: the line replaced the report, the reviewer failed the task 4 times)."""
        res: dict[str, Any] = {}
        mine = [r for r in (self.store.task(t["id"]) or t).get("results") or [] if str(r.get("run_id") or "").startswith(run_id) and r.get("status") == "done"]
        first = [r for r in mine if r.get("run_id") == run_id]            # the writer's full report, not a revision's note
        if first or mine:
            res = dict((first or mine)[-1])
            revs = [str(r.get("summary") or "").strip() for r in mine if r.get("run_id") != run_id and r.get("summary")]
            if revs:
                res["summary"] = str(res.get("summary") or "").rstrip() + "\n\nRevision: " + " | ".join(revs)[:1500]
        res.update({"run_id": run_id, "status": "done", "commit": gitops.head(repo),
                    "summary": (str(res.get("summary") or "").rstrip() + "\n\n" + line).strip()})
        self.store.add_result(t["id"], res)

    def _writer_gate(self, t: dict[str, Any], repo: Path, branch: str, run_id: str, cfg: dict[str, Any], port: int | None) -> bool:
        """The writer's texts before the review (owner 30.11, team/writer.py). True: go on to the review and the merge.
        False: the task was given to the PO (files outside `writer.texts`, the editor rejected, a revision failed) or put
        back to ready (an editor or a revision run that gave nothing)."""
        def to_po(note: str, question: str) -> bool:
            self.store.transition(t["id"], "blocked", "dispatcher", note[:300], force=True, assignee_run=None)
            self.store.ask(from_="writer", to="po", question=question[:1200], task_id=t["id"], blocks=[t["id"]])
            return False

        def back(note: str) -> bool:
            self.store.transition(t["id"], "ready", "dispatcher", note[:300], force=True, assignee_run=None)
            return False

        guide = writer_mod._read(repo, str(cfg.get("guide") or ""), writer_mod.GUIDE_CHARS)
        prev: list[str] | None = None
        rounds = int(cfg["rounds"])
        dirty: set[str] = set()                              # `writer.factcheck.partial`: texts the editor leaves alone
        edited = False                                       # `writer.editor_once`: the editor's issues are in, no second reading
        def revise(issues: list[str], round_no: int, who: str) -> str:
            """One more run of the writer with exactly `issues`; "" when it reported done, else the reason."""
            wprompt = prompts.developer_prompt(self.p, t, repo, branch, t.get("results") or [], None, role="writer",
                                               budget_s=int(self.p.run_limits("writer")["timeout_s"]), base=self.p.repo_branch, port=port,
                                               answers=self.task_answers(t), refs=self.task_refs_block(t))
            wprompt += writer_mod.prompt_block(self.p, repo, cfg, editor_issues=issues, voice=wvoice, task=t)
            rr2 = self.role_run("writer", wprompt, "task-result", cwd=repo, label=f"writer-{t['id']}-rev{round_no}",
                                cap=float(t.get("budget_usd") or self.st.budget["max_usd_per_run"]),
                                allowed_tools=["Bash", "Read", "Edit", "Write", "Glob", "Grep"], env_extra={RUN_PORT_ENV: str(port)} if port else None)
            if rr2 is None or not (rr2.ok and rr2.structured):
                return f"the writer's revision after {who} gave no result: {getattr(rr2, 'error', None) or 'no run'}"
            res2 = self.context_result(rr2.structured)
            res2["run_id"] = f"{run_id}-rev{round_no}"
            res2["commit"] = gitops.head(repo)
            self.store.add_result(t["id"], res2)
            if res2.get("status") != "done":
                return f"the writer's revision after {who} came back {res2.get('status')}: {_short_text(res2.get('summary'), 200)}"
            return ""

        many = writer_mod.per_draft(t, cfg)                 # 04.12: each draft is stamped with the voice of its own stem
        wvoice = "" if many else writer_mod.pick_voice(cfg, writer_mod.text_key(t, cfg))
        for round_no in range(1, rounds + (2 if cfg["editor_once"] else 1)):   # editor_once: one round after the editor's revise
            files = gitops.changed_files(repo, self.p.repo_branch)
            if cfg.get("factcheck"):                  # the fact-check reports are the dispatcher's, not the writer's
                files = [f for f in files if not factcheck_mod.is_report(f)]
            out = writer_mod.outside(files, cfg["texts"])
            if not out:                                # 04.12: an old approval does not survive the writer's change
                cleared = []
                for n in [f for f in writer_mod.texts(files, cfg["check"]) if (repo / f).is_file() and f.endswith(".md")]:
                    p = repo / n
                    old_text = p.read_text(encoding="utf-8")
                    new_text = writer_mod.unapprove(old_text)
                    if new_text != old_text:
                        p.write_text(new_text, encoding="utf-8")
                        cleared.append(n)
                if cleared:
                    self._wg_cleared |= set(cleared)
                    gitops.git(repo, "add", "--", *cleared)
                    gitops.git(repo, "commit", "-q", "-m", f"{t['id']}: an older approval removed from {len(cleared)} changed text(s)")
                    self.store.event("writer.unapproved", t["id"], "dispatcher", {"texts": cleared[:20]})
            if (wvoice or many) and not out:           # `writer.voices`: the voice the text was written in, in its front matter
                stamped = []
                for n in [f for f in writer_mod.texts(files, cfg["check"]) if (repo / f).is_file() and f.endswith(".md")]:
                    p = repo / n
                    old_text = p.read_text(encoding="utf-8")
                    own = writer_mod.pick_voice(cfg, Path(n).stem) if many else wvoice
                    new_text = writer_mod.set_front(old_text, "voice", writer_mod.voice_name(own))
                    if new_text != old_text:
                        p.write_text(new_text, encoding="utf-8")
                        stamped.append(n)
                if stamped:
                    gitops.git(repo, "add", "--", *stamped)
                    gitops.git(repo, "commit", "-q", "-m", f"{t['id']}: voice " + ("per draft" if many else writer_mod.voice_name(wvoice)) + " in the front matter")
            if out:
                log.warning("%s: %s: the writer changed files outside writer.texts: %s", self.p.slug, t["id"], out[:8])
                self.store.event("writer.outside", t["id"], "dispatcher", {"files": out[:20], "texts": cfg["texts"]})
                return to_po(f"the writer changed files outside writer.texts: {', '.join(out[:5])}",
                             f"Task {t['id']}: the writer changed files that are not texts ({', '.join(out[:8])}); the writer may change "
                             f"only {', '.join(cfg['texts'])}. Give the code part to the developer, or widen `writer.texts` in product.yaml.")
            if cfg.get("check_cmd"):
                # 04.12 (Hit the Line, T-0455: three drafts approved and fact-checked clean that the site's own gate hides —
                # scripts/review_check.py: digits per 1000 characters, length): the product's check of a draft, before the
                # fact-check; what it prints goes back to the writer in this round, like the editor's issues
                chk = self.writer_check(t, repo, [f for f in writer_mod.texts(files, cfg["check"]) if (repo / f).is_file() and f not in dirty],
                                        cfg["check_cmd"])
                if chk and edited:
                    # editor_once: no more revisions after the editor's — the failing drafts go out unpublished (the
                    # site's gate hides them), the PO gets what the check printed, the clean ones go on
                    dirty |= set(chk)
                    q = self.store.ask(from_="dispatcher", to="po", question=(
                        f"Task {t['id']}: {len(chk)} text(s) fail the product's check after the editor's one revision and go out "
                        f"unapproved: " + "; ".join(f"{n} — {o[:240]}" for n, o in chk.items())
                        + ". The clean ones go on. Give the writer a task for these drafts, or close them."))
                    self.store.event("writer.check_partial", t["id"], "dispatcher", {"dirty": list(chk)[:20],
                                                                                     "question": q.get("id") if isinstance(q, dict) else q})
                elif chk:
                    if round_no >= rounds:
                        return to_po(f"the product's check of the texts still fails after {rounds} round(s): {', '.join(chk)}"[:300],
                                     f"Task {t['id']}: `{cfg['check_cmd']}` still fails on: " + "; ".join(f"{n} — {o}" for n, o in chk.items())[:1500]
                                     + " Narrow the texts or change the task.")
                    err = revise([f"{n}: {o}" for n, o in chk.items()], round_no, "the product's check")
                    if err:
                        return back(err)
                    continue
            if cfg.get("factcheck"):
                fc_all = [f for f in writer_mod.texts(files, cfg["check"]) if (repo / f).is_file() and f not in dirty]
                fc_names = fc_all[: factcheck_mod.CHECK_MAX]
                over = [f for f in fc_all[factcheck_mod.CHECK_MAX:] if f not in dirty]
                if over:
                    # 05.12 (Hit the Line, T-0457: 34 changed texts, the fact-check read 20; 14 went out with no report and the
                    # site hid them, nobody told): the rest is not approved here and the PO gets its list
                    dirty |= set(over)
                    q = self.store.ask(from_="dispatcher", to="po", question=(
                        f"Task {t['id']}: the writer changed {len(fc_all)} texts; the fact-check reads {factcheck_mod.CHECK_MAX} per run, "
                        f"so {len(over)} were not checked and the site will not show them: " + ", ".join(over[:30])
                        + ". Give the writer a task for these texts (at most {factcheck_mod.CHECK_MAX} per task)."))
                    self.store.event("writer.factcheck_over_limit", t["id"], "dispatcher", {"unchecked": over[:40], "changed": len(fc_all),
                                                                                           "question": q.get("id") if isinstance(q, dict) else q})
                    log.warning("%s: %s: %d of %d changed texts over the fact-check limit — not approved, told to the PO", self.p.slug, t["id"],
                                len(over), len(fc_all))
                before = {n: (repo / n).read_bytes() for n in fc_names}
                bad = self.factcheck_texts(t, repo, fc_names, cfg["factcheck"], run_id, round_no)
                if bad is None:
                    return back(f"a fact-check run gave nothing (round {round_no})")
                fixed = [n for n in fc_names if (repo / n).is_file() and (repo / n).read_bytes() != before[n] and n not in (bad or [])]
                if bad and cfg["factcheck"]["partial"] and len(bad) < len(fc_names):
                    # 04.12 (Hit the Line, T-0454): one draft of eight held the seven clean ones. The dirty ones are merged with
                    # their `clean: false` report — the site's gate does not show them — and the PO gets their findings
                    dirty |= set(bad)
                    # L-26 (new version): each dirty text goes back to the writer as a task of its own (was: a question to the PO)
                    q = self.text_back_to_writer(t, list(bad), {n: f"fact errors after {cfg['factcheck']['rounds']} fix(es): {self._fc_last.get(n, '')[:400]}"
                                                                for n in bad}, "the fact-check")
                    self.store.event("writer.factcheck_partial", t["id"], "dispatcher", {"dirty": bad, "checked": len(fc_names), "tasks": q})
                    log.warning("%s: %s: %d of %d texts not clean — the task goes on without them (%s)", self.p.slug, t["id"], len(bad),
                                len(fc_names), ", ".join(bad))
                elif bad:
                    return to_po(f"the fact-check found errors left after {cfg['factcheck']['rounds']} fix(es): {', '.join(bad)}"[:300],
                                 f"Task {t['id']}: the fact-checker still finds errors in {', '.join(bad)} after "
                                 f"{cfg['factcheck']['rounds']} fix(es) — the findings are in "
                                 f"{', '.join(factcheck_mod.report_path(n) for n in bad)} on branch task/{t['id']}: "
                                 + "; ".join(self._fc_last.get(n, "")[:300] for n in bad)
                                 + " Give the writer other data, narrow the text, or close the task.")
                if cfg.get("check_cmd") and fixed:
                    # 04.12 (Hit the Line, T-0456: two drafts passed the product's check, the fact fix made them 1395 and 1380
                    # characters, they were approved and the site hid them): the check again on what the fact fix changed;
                    # a failing draft goes out unapproved, like a dirty one, and the PO is asked
                    chk2 = self.writer_check(t, repo, fixed, cfg["check_cmd"])
                    if chk2:
                        dirty |= set(chk2)
                        q = self.text_back_to_writer(t, list(chk2), {n: f"fails the product's check after the fact fix: {o[:400]}" for n, o in chk2.items()},
                                                     "the product's check")
                        self.store.event("writer.check_after_factfix", t["id"], "dispatcher", {"dirty": list(chk2)[:20], "tasks": q})
            if not cfg["editor"]:
                return True
            names = [f for f in writer_mod.texts(files, cfg["check"]) if (repo / f).is_file() and f not in dirty][: factcheck_mod.CHECK_MAX]
            if not names:
                log.info("%s: %s: the writer's branch changes no text the editor reads", self.p.slug, t["id"])
                return True
            if edited:
                # editor_once (04.12, Hit the Line): the writer revised by the editor's issues once; the check and the
                # fact-check above are clean on these drafts — the dispatcher approves them without a second reading
                for n in names:
                    p = repo / n
                    p.write_text(writer_mod.set_front(writer_mod.mark_approved(p.read_text(encoding="utf-8")), "approved_by",
                                                      writer_mod.APPROVED_BY_DISPATCHER), encoding="utf-8")
                gitops.git(repo, "add", "--", *names)
                if gitops.dirty_tracked(repo):
                    gitops.git(repo, "commit", "-q", "-m", f"{t['id']}: {len(names)} text(s) approved by the dispatcher after editor round 1")
                self.store.event("writer.approved_without_reread", t["id"], "dispatcher", {"texts": names[:20], "dirty": sorted(dirty)[:20]})
                log.info("%s: %s: %d text(s) approved after the editor's one round (no second reading; %d dirty)", self.p.slug, t["id"],
                         len(names), len(dirty))
                self.writer_done(t, repo, run_id, f"{len(names)} text(s) approved by the dispatcher after editor round 1 (no second reading)")
                return True
            verdicts: dict[str, Any] = {}
            summaries: list[str] = []
            for i in range(0, len(names), writer_mod.TEXTS_MAX):   # 04.12: every text, TEXTS_MAX at a time (was: the first six only)
                chunk = names[i:i + writer_mod.TEXTS_MAX]
                drafts = [(f, writer_mod._read(repo, f, writer_mod.TEXT_CHARS)) for f in chunk]
                prompt = writer_mod.editor_prompt(self.p, t, drafts, guide, writer_mod.read_lessons(self.p), round_no, rounds, prev)
                part = "" if i == 0 else f"-{i // writer_mod.TEXTS_MAX + 1}"
                work = self.p.work_dir / self.cycle_id / f"writer-editor-{t['id']}-{round_no}{part}"
                rr = self.role_run("editor", prompt, "editor-review", cwd=work, label=f"editor-{t['id']}-{round_no}{part}",
                                   cap=float(cfg["editor_cap"]), max_turns=16, model=str(cfg.get("editor_model") or "") or None)
                if rr is None or not (rr.ok and rr.structured):
                    log.warning("%s: %s: the editor run gave no review in round %d", self.p.slug, t["id"], round_no)
                    return back(f"the editor run gave no review in round {round_no}: {getattr(rr, 'error', None) or 'no run'}")
                verdicts.update({str(r.get("draft")): r for r in rr.structured.get("reviews") or []})
                summaries.append(str(rr.structured.get("summary") or ""))
            rr_summary = " ".join(summaries)
            lessons = [ls for r in verdicts.values() for ls in (r.get("lessons") or [])][: writer_mod.MAX_LESSONS_PER_REVIEW]
            if lessons:
                writer_mod.add_lessons(self.p, lessons, "editor")
            from . import editorial
            for name in names:
                r = verdicts.get(name) or {}
                editorial.record_score(self.st, {"product": self.p.slug, "task": t["id"], "channel": "site", "round": round_no, "role": "writer",
                                                 "verdict": r.get("verdict") or "none", "scores": r.get("scores") or {},
                                                 "mean": editorial.mean_score(r.get("scores") or {}), "issues": r.get("issues") or []})
            got = {n: str((verdicts.get(n) or {}).get("verdict") or "none") for n in names}
            self.store.event("writer.editor", t["id"], "editor", {"round": round_no, "verdicts": got, "summary": rr_summary[:300]})
            issues = [f"{n}: {i}" for n in names for i in ((verdicts.get(n) or {}).get("issues") or [])]
            rejected = [n for n, v in got.items() if v not in ("approve", "revise")]
            if rejected and len(rejected) < len(got):
                # L-26 (new version; Hit the Line T-0455, T-0454): the editor's «reject» of some texts does not hold the others.
                # The rejected ones are left out — merged without the approval mark, as a text the fact-check left dirty — and
                # each goes back to the writer as a task of its own; the rest go on through this round
                why = {n: "; ".join(str(i) for i in ((verdicts.get(n) or {}).get("issues") or []))[:600] or "rejected by the editor" for n in rejected}
                self.text_back_to_writer(t, rejected, why, "the editor")
                dirty |= set(rejected)
                names = [n for n in names if n not in rejected]
                got = {n: v for n, v in got.items() if n not in rejected}
                issues = [x for x in issues if not any(x.startswith(f"{n}: ") for n in rejected)]
            if all(v == "approve" for v in got.values()):
                for n in names:
                    p = repo / n
                    p.write_text(writer_mod.mark_approved(p.read_text(encoding="utf-8")), encoding="utf-8")
                gitops.git(repo, "add", "--", *names)
                if gitops.dirty_tracked(repo):
                    gitops.git(repo, "commit", "-q", "-m", f"{t['id']}: editor approved {len(names)} text(s) (round {round_no})")
                log.info("%s: %s: the editor approved %d text(s) in round %d", self.p.slug, t["id"], len(names), round_no)
                self.writer_done(t, repo, run_id, f"editor approved {len(names)} text(s) in round {round_no}")
                return True
            if any(v not in ("approve", "revise") for v in got.values()) or (round_no >= rounds and not cfg["editor_once"]):
                return to_po(f"the editor did not approve the writer's texts (round {round_no}): {', '.join(f'{n} {v}' for n, v in got.items())}"[:300],
                             f"Task {t['id']}: the editor did not approve the writer's texts in round {round_no} of {rounds} "
                             f"({', '.join(f'{n}: {v}' for n, v in got.items())}). The editor's issues: " + "; ".join(issues[:8])
                             + " Re-scope the task (other data, another angle) or close it.")
            # revise: one more run of the writer with exactly these issues, in the same checkout
            prev = issues
            err = revise(issues, round_no, "the editor")
            if err:
                return back(err)
            edited = bool(cfg["editor_once"])
        return False

    def text_back_to_writer(self, t: dict[str, Any], names: list[str], why: dict[str, str], source: str) -> list[str]:
        """L-26: each text that `source` (the editor, the fact-check) left out of the task's release becomes a task of its own
        for the writer, ready, continuing this one. Returns the new ids."""
        out = []
        for n in names:
            new = self.store.create_task(
                title=f"Rework {n} ({source}) — {_short_text(t.get('title'), 60)}", type_=str(t.get("type") or "content"),
                problem=f"{source.capitalize()} left this text out of {t['id']}: {why.get(n) or 'not approved'}", scope=n,
                acceptance=[f"{n} is approved by the editor and passes the fact-check"], goal=str(t.get("goal") or ""),
                created_by="dispatcher", role="writer", state="ready")
            cur = self.store.task(new["id"]) or new
            cur["continues"] = [t["id"]]
            self.store.save_task(cur)
            out.append(new["id"])
        self.store.event("writer.texts_returned", t["id"], "dispatcher", {"source": source, "texts": names[:20], "tasks": out})
        log.info("%s: %s: %d text(s) left out by %s, back to the writer as %s", self.p.slug, t["id"], len(names), source, ", ".join(out))
        return out

    def checker_regress(self, t: dict[str, Any], repo: Path, role: str) -> list[str]:
        """`cycle.guards.checker_regress` (05.12, Hit the Line T-0497: a stricter scripts/review_check.py was merged and a
        published retro stopped passing it — the site hid it, nobody was told): when the branch changes a repository file
        that `writer.check_cmd` names, the command runs from the branch over every approved text; the ones that no longer
        pass are named to the PO before the merge (the merge goes on: the checker may be right). Returns those texts."""
        import shlex
        wall = writer_mod.settings(self.p)
        cmd = str((wall or {}).get("check_cmd") or "")
        if not cmd:
            return []
        try:
            words = shlex.split(cmd.replace("{draft}", "DRAFT"))
        except ValueError:
            words = cmd.split()
        files = set(gitops.changed_files(repo, self.p.repo_branch))
        named = [w for w in words if w in files]
        if not named:
            return []
        texts = [f for f in sorted(gitops.git(repo, "ls-files").splitlines()) if f in set(writer_mod.texts([f], wall["check"]))
                 and f.endswith(".md") and (repo / f).is_file() and writer_mod.is_approved((repo / f).read_text(encoding="utf-8"))]
        bad = self.writer_check(t, repo, texts, cmd) if texts else {}
        self.store.event("writer.checker_changed", t["id"], "dispatcher", {"role": role, "files": named, "approved": len(texts),
                                                                          "fail_now": sorted(bad)[:40]})
        if bad:
            self.store.ask(from_="dispatcher", to="po", question=(
                f"Task {t['id']} ({role}) changes the texts' check ({', '.join(named)}); with it {len(bad)} of {len(texts)} approved "
                f"text(s) no longer pass and will leave the site after this merge: "
                + "; ".join(f"{n} — {o[:160]}" for n, o in list(bad.items())[:15])
                + ". Give the writer a task to bring them to the new check, or relax the check."))
            log.warning("%s: %s changes the texts' check: %d approved text(s) fail it now", self.p.slug, t["id"], len(bad))
        return sorted(bad)

    def writer_check(self, t: dict[str, Any], repo: Path, names: list[str], cmd: str) -> dict[str, str]:
        """`writer.check_cmd` over every changed text: {text: what the check printed} for each that failed — a non-zero exit
        (a clean text may still print, e.g. `[]`). `{draft}` in the command is the text's path (quoted); without it the path
        is appended."""
        import shlex
        bad: dict[str, str] = {}
        for n in names:
            line = cmd.replace("{draft}", shlex.quote(n)) if "{draft}" in cmd else f"{cmd} {shlex.quote(n)}"
            try:
                cp = subprocess.run(line, shell=True, cwd=str(repo), capture_output=True, text=True, timeout=120)
                out, rc = ((cp.stdout or "") + (cp.stderr or "")).strip(), cp.returncode
            except (OSError, subprocess.TimeoutExpired) as exc:
                out, rc = f"{type(exc).__name__}: {exc}", 124
            if rc:
                bad[n] = (out or f"exit {rc}")[-600:]
        self.store.event("writer.check", t["id"], "dispatcher", {"checked": len(names), "failed": list(bad)[:20]})
        if bad:
            log.info("%s: %s: the product's check fails on %d text(s): %s", self.p.slug, t["id"], len(bad), ", ".join(bad))
        return bad

    def factcheck_texts(self, t: dict[str, Any], repo: Path, names: list[str], fc: dict[str, Any], run_id: str,
                        gate_round: int = 1) -> list[str] | None:
        """`writer.factcheck` (owner 02.12, team/factcheck.py): check → fix the flagged sentences → check, at most
        `rounds` fixes per text; each check is written to `<stem>.factcheck.json` and committed. Returns the texts that are
        still not clean ([] = all clean), or None when a run gave nothing."""
        instr = factcheck_mod._read(repo, fc["prompt"], factcheck_mod.PROMPT_CHARS)
        fix_instr = factcheck_mod._read(repo, fc["fix_prompt"], factcheck_mod.PROMPT_CHARS)
        model = fc["model"] or None
        self._fc_last = getattr(self, "_fc_last", {})
        still: list[str] = []
        for idx, name in enumerate(names, 1):
            path = repo / name
            tag = f"-t{idx}" if len(names) > 1 else ""         # 04.12: each text's runs have their own label (and run folder)
            if fc["section"] and factcheck_mod.section_span(path.read_text(encoding="utf-8"), fc["section"]) is None:
                # 04.12 (Hit the Line, T-0488: four previews without «## Review text» were checked whole and written clean: true;
                # the site's gate found no section and hid them): no section = not clean, with the reason, and no check run
                why = f"the text has no section «{fc['section']}» — the part the fact-check and the site read"
                rel = factcheck_mod.write_report(repo, name, {"findings": [{"quote": fc["section"], "verdict": "UNSUPPORTED", "why": why,
                                                                            "data": ""}], "summary": {}},
                                                 round_no=1, source="none", task_id=t["id"], cfg=fc)
                gitops.git(repo, "add", "--", rel)
                if gitops.dirty_tracked(repo):
                    gitops.git(repo, "commit", "-q", "-m", f"{t['id']}: fact-check of {name}: no section {fc['section']}")
                self._fc_last[name] = why
                self.store.event("writer.factcheck", t["id"], "dispatcher", {"text": name, "check": 1, "findings": 1, "no_section": fc["section"]})
                still.append(name)
                continue
            for k in range(fc["rounds"] + 1):
                text = path.read_text(encoding="utf-8")
                part = factcheck_mod.checked_part(text, fc)[: factcheck_mod.TEXT_CHARS]
                dossier, source = factcheck_mod.dossier_for(repo, name, text, fc)
                work = self.p.work_dir / self.cycle_id / f"factcheck-{t['id']}-{gate_round}{tag}-{k + 1}"
                rr = self.role_run("factchecker", factcheck_mod.check_prompt(self.p, t, name, part, dossier, source, instr, k + 1),
                                   "factcheck-report", cwd=work, label=f"factcheck-{t['id']}-{gate_round}{tag}-{k + 1}", cap=fc["cap"],
                                   max_turns=factcheck_mod.MAX_TURNS, model=model, allowed_tools=["Read"])
                if rr is None or not (rr.ok and rr.structured):
                    log.warning("%s: %s: the fact-check run of %s gave nothing: %s", self.p.slug, t["id"], name, getattr(rr, "error", None))
                    return None
                bad = factcheck_mod.bad_findings(rr.structured)
                rel = factcheck_mod.write_report(repo, name, rr.structured, round_no=k + 1, source=source, task_id=t["id"], cfg=fc)
                gitops.git(repo, "add", "--", rel)
                if gitops.dirty_tracked(repo):
                    gitops.git(repo, "commit", "-q", "-m", f"{t['id']}: fact-check {k + 1} of {name}: {len(bad)} finding(s)")
                self.store.event("writer.factcheck", t["id"], "factchecker", {"text": name, "check": k + 1, "findings": len(bad),
                                                                               "dossier": source})
                log.info("%s: %s: fact-check %d of %s: %d finding(s) (data: %s)", self.p.slug, t["id"], k + 1, name, len(bad), source)
                if not bad:
                    break
                self._fc_last[name] = "; ".join(f"{f['verdict']}: «{_short_text(f.get('quote'), 120)}»" for f in bad[:4])
                if k >= fc["rounds"]:
                    still.append(name)
                    log.warning("%s: %s: %s still has %d finding(s) after %d fix(es)", self.p.slug, t["id"], name, len(bad), fc["rounds"])
                    break
                fx = self.role_run("factfix", factcheck_mod.fix_prompt(self.p, t, name, part, dossier, source, fix_instr, bad, k + 1),
                                   "factfix-result", cwd=work, label=f"factfix-{t['id']}-{gate_round}{tag}-{k + 1}", cap=fc["cap"],
                                   max_turns=factcheck_mod.MAX_TURNS, model=model, allowed_tools=["Read"])
                if fx is None or not (fx.ok and fx.structured) or not str(fx.structured.get("text") or "").strip():
                    log.warning("%s: %s: the fact fix of %s gave nothing: %s", self.p.slug, t["id"], name, getattr(fx, "error", None))
                    return None
                new_part, put_back = factcheck_mod.keep_lead(part, str(fx.structured["text"]), bad)
                if put_back:
                    log.warning("%s: %s: the fixer changed the lead of %s with no finding on it — put back: %s", self.p.slug, t["id"], name, put_back)
                path.write_text(factcheck_mod.put_part(text, new_part, fc), encoding="utf-8")
                gitops.git(repo, "add", "--", name)
                if gitops.dirty_tracked(repo):
                    gitops.git(repo, "commit", "-q", "-m", f"{t['id']}: fact fix {k + 1} of {name}: {len(fx.structured.get('changes') or [])} change(s)")
                self.store.event("writer.factfix", t["id"], "factfix", {"text": name, "fix": k + 1, "changes": len(fx.structured.get("changes") or []),
                                                                         "rejected": len(fx.structured.get("rejected") or []), "lead_put_back": len(put_back)})
        return still

    def merge_task(self, t: dict[str, Any], repo: Path | None, role: str, run_id: str, *, reviewed: str = "") -> bool:
        """task/<id> → the base branch, push, deploy. `reviewed` (rework slice 5): the task passed its review BEFORE the
        merge — it becomes `accepted` here (with the reviewer's words) instead of `released`. True = merged."""
        clone = self.p.repo_dir
        if repo is None or not Path(repo).exists():
            repo = self.branch_checkout(t) or repo        # the ninth check (В1): the guards work on the branch, checkout or not
        # merge → push → deploy is ONE critical section of the product (team/lanes.py invariant 5): two lanes that finish
        # together merge one after the other, and the host always ends on the last merged commit
        with self.repo_lock:
            try:
                wcfg = writer_mod.settings(self.p) or {}
                wins = (factcheck_mod.REPORT_SUFFIX,) if (wcfg.get("factcheck") or {}).get("report_wins") else ()
                # the fifth check (П5-2, П5-3): what never belongs to the base is dropped from the branch, the rest is merged — the
                # engine's own files from any branch, the engine's texts from a branch that is not the writer route's
                wid = self.merge_wait_on(t, repo, role, wcfg)
                if wid:
                    self.hold_for_writer(t, repo, wid, reviewed)    # the eighth check: wait, never write into the base
                    return False
                self.drop_from_branch(t, repo, self.never_merge_files(repo, wcfg))
                self.restore_stray_texts(t, repo, self.stray_engine_texts(t, repo, role, wcfg))
                sha = gitops.merge_and_push(clone, t["id"], self.p.repo_branch, worktree=repo if repo is not None and Path(repo).exists() else None,
                                            branch_wins=wins)
            except gitops.MergeConflict as exc:
                if role == "writer" and str(wcfg.get("engine_cmd") or "").strip():
                    # the plan session's decision of 08.12: the engine cannot reconcile a conflict — its old branch is dropped
                    # and it runs again on a fresh branch from the current base (nothing is written into the base)
                    gitops.drop_task_branch(clone, t["id"], repo if repo is not None and Path(repo).exists() else None)
                    self.store.event("writer.branch_dropped", t["id"], "dispatcher", {"files": exc.files[:10]})
                    self.merge_conflict_back(t, exc, role, run_id, rerun=True, dropped=True)
                else:
                    self.merge_conflict_back(t, exc, role, run_id)
                return False
            except gitops.GitError as exc:
                self.store.transition(t["id"], "blocked", "dispatcher", f"merge/push failed: {gitops.redact(str(exc))[:300]}", force=True)
                return False
            clear = {MERGE_CONFLICT: None} if t.get(MERGE_CONFLICT) else {}
            if reviewed:
                self.store.transition(t["id"], "accepted", "reviewer", f"reviewed before the merge, merged {sha[:10]}: {reviewed}"[:300], force=True,
                                      released_at=utcnow(), released_sha=sha, accepted_at=utcnow(), last_review=None, **{PRE_MERGE: None}, **clear,
                                      code=merged_code(t, sha))                                       # L-13
            else:
                self.store.transition(t["id"], "released", "dispatcher", f"merged {sha[:10]}", force=True, released_at=utcnow(), released_sha=sha,
                                      last_review=None, check=None, code=merged_code(t, sha), **clear)   # L-06: a new merge is checked anew; L-13
            self.store.event("worktree.removed", t["id"], "dispatcher", {"state": "accepted" if reviewed else "released", "path": str(repo)})
            self.note_visible_without_role(t, sha)
            self.deploy_after_merge(t, sha)
        return True

    # a visible change is reviewed before it is merged and deployed (owner 26.11, rework slice 5) -----------------------

    def review_first(self, t: dict[str, Any], repo: Path | None = None) -> bool:
        """`cycle.visible.review_before_merge` and the task carries the PO's mark `visible`: its commit stays on the task
        branch until a review passes it. Only where the dispatcher merges itself (`repo.mode: merge`); never a probe.
        04.12 (owner «Да, до слияния»): with `cycle.design_review.build_cmd`, a task whose branch changes a file a visitor sees
        is held the same way — the designer judges the site built from the branch before anything is merged."""
        if self.p.repo_mode == "pr" or replan.is_probe(t):
            return False
        if self.p.visible_cfg["review_before_merge"] and t.get("visible"):
            return True
        dr = self.p.design_review_cfg
        if not (dr["build_cmd"] and dr["paths"]):
            return False
        if t.get("visible"):
            return True
        files = self.branch_files(repo) if repo is not None else []
        return any(writer_mod.matches(f, dr["paths"]) for f in files)

    def branch_files(self, repo: Path) -> list[str]:
        """Files the task's branch changes against the base branch ([] on any git error)."""
        try:
            ref = f"origin/{self.p.repo_branch}" if gitops.has_remote(repo) else self.p.repo_branch
            return [ln.strip() for ln in gitops.git(repo, "diff", "--name-only", f"{ref}...HEAD").splitlines() if ln.strip()]
        except (gitops.GitError, OSError):
            return []

    def hold_for_review(self, t: dict[str, Any], repo: Path) -> bool:
        """The author reported done: nothing is merged. Leftovers are committed, the task goes to `review` with
        `released_sha` = the head of task/<id> and the mark `pre_merge`; the review phase plays that commit on a server it
        starts locally (`review_task`), a pass merges it (`merge_task(reviewed=…)`), a fail returns it to the author."""
        with self.repo_lock:
            if gitops.dirty(repo):
                gitops.commit_leftovers(repo, t["id"])
            sha = gitops.head(repo)
        self.store.transition(t["id"], "review", "dispatcher", f"visible change: reviewed before the merge ({sha[:10]} on task/{t['id']})", force=True,
                              released_at=utcnow(), released_sha=sha, last_review=None, assignee_run=None, **{PRE_MERGE: True})
        self.store.event(REVIEW_BEFORE_MERGE_EVENT, t["id"], "dispatcher", {"sha": sha, "branch": f"task/{t['id']}"})
        log.info("%s: %s is a visible change: not merged, waits for its review on %s", self.p.slug, t["id"], sha[:10])
        return True

    # run continuation: a run stopped by the time limit is continued, not restarted (owner 21.11, frictions F23/F30) ------

    def save_wip(self, t: dict[str, Any], repo: Path, reason: str, run_id: str) -> dict[str, Any] | None:
        """Commit whatever the run left in the working tree of the task's checkout `repo` to `task/<id>` as a service
        commit and record `run.wip_saved`. Returns `{commit, files, stat}`; None when the tree was clean. The commit
        stays on the task branch, and the checkout (the task's worktree) is kept as it is — the next run continues in it:
        nothing is pushed, merged or deployed here — only a later normal run releases the task.
        Raises gitops.GitError when the work could not be saved (wrong branch, git failure)."""
        wip = gitops.save_wip(repo, t["id"], WIP_WHY.get(reason, f"{reason}, continues next cycle"))
        if wip:
            self.store.event("run.wip_saved", t["id"], "dispatcher", {"run": run_id, "files": wip["files"], "commit": wip["commit"],
                                                                      "branch": f"task/{t['id']}", "reason": reason})
        return wip

    def run_engine(self, t: dict[str, Any], repo: Path, run_id: str, wcfg: dict[str, Any]) -> RunResult:
        """New version (the race of three, owner 07.12: «каждый участник сам пишет статьи на движке»): a writer task run by the
        outside engine instead of the writer role. The command (`writer.engine_cmd`, {day} = the line of `writer.day_file`)
        runs in the task's checkout with the role's environment (the engine calls Claude Code itself); what it writes is
        committed. Exit 0 with new texts = done; exit 0 with nothing new = done «nothing due»; non-zero = a failed run."""
        day = str(t.get("day") or "")              # Ч-6: a day's texts task carries its day
        if not day and wcfg.get("day_file"):
            try:
                day = Path(str(wcfg["day_file"])).read_text(encoding="utf-8").strip()
            except OSError as exc:
                return RunResult(False, None, None, 0.0, 0, f"the day file {wcfg['day_file']} cannot be read: {exc}")
        cmd = str(wcfg["engine_cmd"]).replace("{day}", day).replace("{task}", str(t["id"]))
        env = runner_mod.role_env(dict(os.environ), self.st.raw.get("claude", {}).get("role_env") or ())
        t0 = time.monotonic()
        log.info("%s: %s — the engine writes the texts: %s", self.p.slug, t["id"], cmd)
        import fcntl
        lock = open(self.p.dir / ENGINE_LOCK_FILE, "a+")           # С-4: one engine of a product at a time, whatever the lanes
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            log.info("%s: %s — another engine run of this product is going: not started", self.p.slug, t["id"])
            return RunResult(False, None, None, 0.0, 0, "the engine was not started: another run of the engine is going, its lock is held",
                             duration_s=0.0)
        try:
            rc, out = run_group(["bash", "-c", cmd], cwd=repo, env=env, timeout_s=int(wcfg.get("engine_timeout_s") or 3600),
                                pidfile=self.p.dir / ENGINE_PID_FILE)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()
        if rc == ENGINE_STOPPED:
            # Н-2: the whole process group is gone; the engine's own stop clears what it keeps (its lock, a detached run)
            out = f"(stopped by the dispatcher after {wcfg.get('engine_timeout_s')} s) " + out[-400:]
            stop = str(wcfg.get("engine_stop_cmd") or "").strip()
            if stop:
                src, sout = run_group(["bash", "-c", stop], cwd=repo, env=env, timeout_s=ENGINE_STOP_TIMEOUT_S)
                log.warning("%s: %s — the engine was stopped after %s s; its stop command exited %s: %s", self.p.slug, t["id"],
                            wcfg.get("engine_timeout_s"), src, " ".join(secretscan.redact(sout, env).split())[-200:])
                self.store.event("writer.engine_stopped", t["id"], "dispatcher", {"stop_rc": src})
        secs = time.monotonic() - t0
        out = secretscan.redact(out, env)                # whatever the engine printed, a secret's value stays out of the task's results
        self.store.event("writer.engine", t["id"], "dispatcher", {"cmd": cmd[:200], "rc": rc, "day": day, "duration_s": round(secs)})
        tail = " ".join(out.strip().split())[-600:]
        if rc == ENGINE_NO_LOGIN:
            # the race package's contract (07.12): 20 = no login to the model, a dry run — the infrastructure, not the task
            return RunResult(False, None, None, 0.0, 0, f"the engine exited 20: dry-run, refused by the login (no model): {tail}", duration_s=secs)
        if rc == ENGINE_BUSY:
            # the wording matches rules._ABORT_TEXT «lock»: an infrastructure abort, the task is tried again after a pause
            return RunResult(False, None, None, 0.0, 0, f"the engine exited 11: another run of the engine is going, its lock is held: {tail}",
                             duration_s=secs)
        if rc not in (0, ENGINE_MORE_DUE):
            return RunResult(False, None, None, 0.0, 0, f"the engine exited {rc}: {tail}", duration_s=secs)
        untracked = [f for f in gitops.git(repo, "ls-files", "--others", "--exclude-standard").splitlines() if f.strip()]
        changed = [f for f in gitops.git(repo, "diff", "--name-only", "HEAD").splitlines() if f.strip()] + untracked
        was_first = {f: _first_line(gitops.git(repo, "show", f"HEAD:{f}", check=False)) for f in changed if f not in set(untracked)}   # before the commit below
        # the engine's own state (reviews/.race-state.json, .race-run.*, .race-lock, .race-tmp/) is not the site's — never committed
        changed = [f for f in changed if not any(part.startswith(".race-") for part in Path(f).parts)]
        if changed:
            gitops.git(repo, "add", "--", *changed)
            gitops.git(repo, "commit", "-q", "-m", f"{t['id']}: texts of {day or 'the day'} by the engine")
        texts = [f for f in changed if writer_mod.matches(f, wcfg["texts"])]
        # Н-4 (owner 08.12 «А, без текстов»): new finished texts, read from the files themselves — with the engine's mark when one
        # is set — are what keeps such a run out of the limit of runs of an epoch (team/rules.py `counted_runs`)
        mark = str(wcfg.get("engine_text_mark") or "")
        # a new text (the fourth check, Ч-5): a new file with the mark, or the review of a played match written over its preview
        # — `kind=preview` → `kind=retro` of the same stem, once per stem of the task (the race engine, 08.12). Any other change of
        # the mark line (a day, a time, retro → preview) is a rewrite and counts in the limit of five runs
        new_files = set(untracked)
        retros_before = {s for r in (t.get("results") or []) for s in (r.get("engine_retro_stems") or [])}
        fresh, retro_stems = [], []
        for f in texts:
            if not engine_marked(repo / f, mark):
                continue
            if f in new_files:
                fresh.append(f)
                continue
            old, cur = mark_fields(was_first.get(f, "")), mark_fields(_first_line(_read_text(repo / f)))
            stem = cur.get("stem") or f
            if old.get("kind") == "preview" and cur.get("kind") == "retro" and old.get("stem", stem) == stem and stem not in retros_before:
                fresh.append(f)
                retro_stems.append(stem)
        more = rc == ENGINE_MORE_DUE                     # 10 = it wrote what fitted, more texts are due: call it again
        summary = (f"the engine wrote {len(texts)} text(s) for {day or 'the day'}" if texts else f"the engine had nothing due for {day or 'the day'}") \
            + ("; more are due — the next run continues" if more else "") + f": {tail[-300:]}"
        structured = {"status": "partial" if more else "done", "summary": summary, "changes": changed[:40], "how_to_verify": texts[:10],
                      "engine_texts": len(fresh), "engine_retro_stems": retro_stems,
                      "self_check": [{"criterion": c, "met": True, "evidence": f"engine exit 0; {len(texts)} text(s)"} for c in (t.get("acceptance") or [])][:6],
                      **({} if changed else {"no_change_reason": f"nothing due for {day or 'the day'}"})}
        return RunResult(True, structured, None, 0.0, 0, None, duration_s=secs)

    def continue_interrupted(self, t: dict[str, Any], rr: RunResult, run_id: str, repo: Path, role: str, head_before: str = "") -> bool:
        """A repository role's run that the dispatcher stopped (hard time limit or inactivity watchdog): the unfinished work
        is saved as a wip commit on the task branch and the task stays `in_progress`, so the next cycle CONTINUES it (the
        prompt names the commit and the run profile and forbids starting over). In the live framework, after `cycle.max_continuations`
        continuations the task is blocked with a question to the PO that carries the profiles of the stopped runs, so
        the PO splits it instead of burning more runs. Returns False when this is not such a run or the work could not be
        saved — the caller then handles it as any failed run.

        New version (L-03): there is no separate limit of continuations — a continuation is an ordinary run, counted by
        the limit of runs in the epoch; the result records the head of the branch before the run and before the `wip:`
        commit, so a run that left only the dispatcher's commit is a run without progress (`team/rules.py`)."""
        kind = killed_kind(rr)
        if kind is None or role not in CONTINUE_ROLES:
            return False
        try:
            head_role = gitops.head(repo)
        except gitops.GitError:
            head_role = ""
        try:
            wip = self.save_wip(t, repo, kind, run_id)
        except (gitops.GitError, OSError, subprocess.SubprocessError) as exc:
            log.error("%s: %s — unfinished work of run %s NOT saved: %s", self.p.slug, t["id"], run_id, gitops.redact(str(exc))[:300])
            self.store.event("run.wip_failed", t["id"], "dispatcher", {"run": run_id, "error": gitops.redact(str(exc))[:300]})
            return False
        prof = self.last_profile
        secs = int(round(rr.duration_s or 0))
        limit_s = int(self.p.run_limits(role)["timeout_s"])
        what = runprofile.KILLED_TEXT.get(kind, kind).replace("killed by", "stopped by")
        summary = (f"run {what} after {secs} s; "
                   + (f"{wip['files']} file(s) of unfinished work saved on task/{t['id']} as wip commit {wip['commit'][:10]}" if wip
                      else "the working tree was clean, nothing uncommitted to save"))
        result = {"run_id": run_id, "role": role, "status": INTERRUPTED, "killed": kind, "summary": summary, "duration_s": secs, "limit_s": limit_s,
                  "stopped": kind, "head_before": head_before, "head_after": head_role, "wip": bool(wip)}
        if head_before and head_role and head_role != head_before:
            try:                                                      # Н-5: what the role's own commits changed
                result["head_lines"] = gitops.substantive_lines(repo, head_before, head_role)
            except gitops.GitError:
                pass
        if wip:
            result.update(wip_commit=wip["commit"], wip_files=wip["files"])
        if prof:
            result.update(profile_line=runprofile.line(prof, role=role, task=t["id"]), profile_md=runprofile.render(prof))
        self.store.add_result(t["id"], result)
        used = int(t.get("continuations") or 0)
        log.info("%s: %s %s — continuation %d next cycle", self.p.slug, t["id"], summary, used + 1)
        self.store.transition(t["id"], "in_progress", "dispatcher", f"{summary} — continues next cycle (continuation {used + 1})",
                              force=True, continuations=used + 1, assignee_run=None)
        return True

    def split_question(self, task_id: str, limit_s: int) -> str:
        """The question that blocks a task after its last allowed continuation: what the stopped runs spent their time on."""
        t = self.store.task(task_id) or {"id": task_id}
        stopped = [r for r in t.get("results") or [] if r.get("status") == INTERRUPTED]
        shown = stopped[-QUESTION_PROFILES_MAX:]
        ahead = gitops.git(self.p.repo_dir, "rev-list", "--count", f"{self.p.repo_branch}..task/{task_id}", check=False) or "?"
        head = (f"Task {task_id} ({_short_text(t.get('title'), 80)}) was stopped by the run time limit {len(stopped)} times "
                f"(limit {limit_s} s per run) and is not finished: it is too big for one run. Split it into smaller tasks or cut its "
                f"scope, then close it; do not re-ready it unchanged. The unfinished work is on the local branch task/{task_id} "
                f"({ahead} commit(s) ahead of {self.p.repo_branch}): a successor names it in `continues` and its scope starts with "
                f"«run `git merge task/{task_id}` first». Where the time went ("
                + (f"last {len(shown)} of {len(stopped)} stopped runs; " if len(stopped) > len(shown) else "")
                + f"full profiles: `team task {self.p.slug} show --id {task_id}`):")
        per_line = max(60, min(QUESTION_PROFILE_CHARS, (QUESTION_MAX_CHARS - len(head)) // max(1, len(shown)) - 3))   # the lines must fit
        return head + "".join(f"\n- {_short_text(r.get('profile_line') or r.get('summary'), per_line)}" for r in shown)

    def continuation_context(self, t: dict[str, Any], repo: Path) -> dict[str, Any] | None:
        """What the next prompt of a continued task says about the earlier run: the wip commit and its `--stat`, the run
        profile, how many continuations are left. None when the task's latest attempt was not cut short."""
        last = None
        for r in reversed(t.get("results") or []):
            if r.get("status") == "done":
                break                                   # a normal run came after: nothing to continue
            if r.get("status") == INTERRUPTED or r.get("wip_commit"):
                last = r
                break
        if last is None:
            return None
        sha = str(last.get("wip_commit") or "")
        held = bool(sha) and gitops.is_ancestor(repo, sha)
        if sha and not held:
            log.warning("%s: %s wip commit %s is not on the task branch any more", self.p.slug, t["id"], sha[:10])
        return {"checkout": str(repo),
                "reason": str(last.get("killed") or last.get("status") or ""), "duration_s": last.get("duration_s"), "limit_s": last.get("limit_s"),
                "wip_commit": sha if held else "", "wip_lost": bool(sha) and not held, "wip_files": last.get("wip_files"),
                "stat": gitops.commit_stat(repo, sha) if held else "", "profile_md": str(last.get("profile_md") or ""),
                "used": len(rules.epoch_results(t)), "max": rules.TASK_RUN_LIMIT,     # L-03: the runs of the epoch, not a separate limit
                "ahead": gitops.commits_ahead(repo, self.p.repo_branch), "base": self.p.repo_branch}

    def exec_tester(self, t: dict[str, Any], run_id: str) -> bool:
        """A tester task (type `load`, slice 6): the dispatcher starts the server from the repository's HEAD (or uses the
        deployed host), the tester runs the repository's load script through `team-play load`, reads metrics and the log,
        and returns a `test-report`. pass → `accepted` (the numbers are in the result); fail → `done` with the first missed
        threshold and the tester's observations for the PO; inconclusive or no server → `blocked` with a PO question."""
        repo = self.p.repo_dir
        with self.repo_lock:
            if self.p.repo_url:
                gitops.ensure_clone(repo, self.p.repo_url, self.p.repo_branch)
            has_repo = (repo / ".git").exists()
            if has_repo:
                gitops.park_on_base(repo, self.p.repo_branch)      # the base branch is what is load-tested, never a task branch
                sha = gitops.head(repo)
        if not has_repo:
            self.store.transition(t["id"], "blocked", "dispatcher", "no repository to load-test", force=True)
            self.store.ask(from_="tester", to="po", question=f"Task {t['id']}: there is no repository yet, nothing to load-test. Defer it until the server exists.",
                           task_id=t["id"], blocks=[t["id"]])
            return True
        work = self.p.work_dir / self.cycle_id / f"load-{t['id']}"
        out_dir = self.p.dir / "reviews" / t["id"]
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            server = playtest.start(self.p, repo, sha, work, lock=self.repo_lock)
        except (playtest.PlaytestError, gitops.GitError, OSError) as exc:
            reason = str(exc)[:1200]
            self.store.event("playtest.failed", t["id"], "dispatcher", {"reason": reason[:400], "load": True})
            self.store.add_observation({"title": f"Server could not start for load task {t['id']}: {reason.splitlines()[0][:90]}",
                                        "classification": "environment_error", "source": "dispatcher", "task": t["id"], "url": self.p.site_base,
                                        "actual": reason[:400], "fingerprint": f"load-failed-{t['id']}", "run_id": run_id})
            self.store.transition(t["id"], "blocked", "dispatcher", f"server not started: {reason.splitlines()[0][:200]}", force=True, assignee_run=None)
            self.store.ask(from_="tester", to="po", question=f"Load task {t['id']}: the dispatcher could not start the server from {sha[:10]}: "
                           f"{reason.splitlines()[0][:300]}. Fix the run_cmd/health (developer task) or defer the load test.", task_id=t["id"], blocks=[t["id"]])
            return True
        hosts = self._allowed_hosts("tester").split(",") + [playtest.HOST]
        env = {"TEAM_PLAY_CWD": str(server.dest), "TEAM_PLAY_BASE_URL": server.base_url, "TEAM_PLAY_OUT": str(out_dir),
               "TEAM_PLAY_SERVER_LOG": str(server.log_path or ""), "TEAM_ALLOWED_HOSTS": ",".join(dict.fromkeys(h for h in hosts if h))}
        prompt = prompts.load_prompt(self.p, t, sha, base_url=server.base_url, local=server.local, checkout=server.dest, out_dir=out_dir,
                                     server_notes=server.notes)
        self.store.event("playtest.started", t["id"], "dispatcher", {"base_url": server.base_url, "local": server.local, "load": True})
        cap = float(t.get("budget_usd") or TESTER_CAP_USD)
        try:
            with self.lanes.host.shared(not server.local):      # no deploy switches the live host under the load test
                rr = self.role_run("tester", prompt, "test-report", cwd=work, label=f"load-{t['id']}", cap=cap, max_turns=TESTER_MAX_TURNS,
                                   allowed_tools=list(TESTER_TOOLS), env_extra=env)
        finally:
            playtest.stop(server)
            self.drop_review_dirs(t["id"], labels=("load",))
        if rr is None:
            self.store.transition(t["id"], "ready", "dispatcher", "no run (budget or dry-run)", force=True, assignee_run=None)
            return False
        if not (rr.ok and rr.structured):
            attempts = int(t.get("attempts") or 0) + 1
            self.store.add_result(t["id"], {"run_id": run_id, "status": "error", "summary": f"run failed: {rr.error}"[:400]})
            extra: dict[str, Any] = {}
            if per_run:
                if "timeout" in str(rr.error or ""):
                    prog["batch"] = max(1, len(part_list) // 2)      # the part did not fit the run: half as many next time
                    log.warning("%s: %s — part of %d journeys hit the time limit; next part: %d", self.p.slug, t["id"], len(part_list), prog["batch"])
                extra["cjm_progress"] = {**prog, "played": played}
            self.store.transition(t["id"], "blocked" if attempts >= 3 else "ready", "dispatcher", f"run failed: {rr.error}"[:300], force=True,
                                  attempts=attempts, assignee_run=None, **extra)
            if per_run and attempts >= 3:          # T-1390: blocked with no question was a dead end
                self.store.ask(from_="tester", to="po", task_id=t["id"], blocks=[t["id"]], question=(
                    f"CJM check {t['id']} failed {attempts} runs in a row (last: {_short_text(rr.error, 120)}); {len(played)} of "
                    f"{len(journeys)} journeys are played, the last part had {len(part_list)}. Narrow it (devices, journeys) in your "
                    f"answer and set it ready, or close it."))
            elif attempts >= 3:
                self.ask_after_failures(t, "tester", attempts, rr.error)
            return True
        rep = rr.structured
        verdict = str(rep.get("verdict") or "inconclusive")
        for o in rep.get("observations") or []:
            self.store.add_observation({**o, "source": "tester", "task": t["id"], "run_id": run_id,
                                        "fingerprint": fingerprint("tester", o.get("classification", ""), o.get("url", ""), o.get("title", ""))})
        self.store.add_result(t["id"], {"run_id": run_id, "status": "done" if verdict != "inconclusive" else "blocked", "verdict": verdict,
                                        "summary": str(rep.get("summary") or "")[:1200], "latency_ms": rep.get("latency_ms") or {},
                                        "scenarios": rep.get("scenarios") or [], "criteria": rep.get("criteria") or [],
                                        "first_failure": rep.get("first_failure") or "", "limits": rep.get("limits") or "", "commit": sha,
                                        "friction": rep.get("friction") or []})
        (out_dir / f"load-report-{run_id}.yaml").write_text(yaml.safe_dump(rep, allow_unicode=True, sort_keys=False), encoding="utf-8")
        lat = rep.get("latency_ms") or {}
        note = f"load {verdict}: p50 {lat.get('p50', '?')} p95 {lat.get('p95', '?')} ms — {_short_text(rep.get('summary'), 200)}"
        if verdict == "pass":
            self.store.transition(t["id"], "accepted", "tester", note, force=True, accepted_at=utcnow(), released_sha=sha, assignee_run=None)
        elif verdict == "fail":
            self.store.transition(t["id"], "done", "tester", f"{note} | first failure: {_short_text(rep.get('first_failure'), 200)}", force=True, assignee_run=None)
        else:
            self.store.transition(t["id"], "blocked", "tester", note, force=True, assignee_run=None)
            self.store.ask(from_="tester", to="po", question=f"Load task {t['id']} is inconclusive: {_short_text(rep.get('summary'), 300)} "
                           f"Limits: {_short_text(rep.get('limits'), 200)}. Add the load script (developer task) or re-state the thresholds.",
                           task_id=t["id"], blocks=[t["id"]])
        return True

    def exec_cjm(self, t: dict[str, Any], run_id: str) -> bool:
        """`cycle.cjm.chain_parts` N > 1 (04.12, ai-battles T-1469: a part ended at 02:12, the next started at 03:30 with
        the next cycle — 4 of 19 journeys by 03:33 with a build due in the morning): after a part that left journeys for
        later, the next part runs at once in the same seat, up to N parts, unless a drain stands or the part failed."""
        n = max(1, int(self.p.cjm_cfg.get("chain_parts") or 1))
        ok = self.exec_cjm_part(t, run_id, 1)
        for k in range(2, n + 1):
            now = self.store.task(t["id"]) or {}
            prog = now.get("cjm_progress") or {}
            if (now.get("state") != "ready" or prog.get("finished") or not prog or int(now.get("attempts") or 0)
                    or self.draining() or self._budget_out):
                break
            self.store.transition(t["id"], "in_progress", "dispatcher", f"cjm: the next part at once ({k} of up to {n})", force=True,
                                  assignee_run=run_id)
            log.info("%s: %s — cjm: part %d of up to %d in the same seat", self.p.slug, t["id"], k, n)
            ok = self.exec_cjm_part(self.store.task(t["id"]) or now, run_id, k) or ok
        return ok

    def exec_cjm_part(self, t: dict[str, Any], run_id: str, part_no: int = 1) -> bool:
        """The daily CJM check (owner 02.12, team/cjm.py): the tester plays every journey of the journeys file on the live
        site (a local server of the base branch when there is no live host), phone and desktop, and returns a
        `test-report` with one criterion per journey. The check task ends `done`; every failed journey becomes a task."""
        cfg = self.p.cjm_cfg
        repo = self.p.repo_dir
        with self.repo_lock:
            if self.p.repo_url:
                gitops.ensure_clone(repo, self.p.repo_url, self.p.repo_branch)
            has_repo = (repo / ".git").exists()
            if has_repo:
                gitops.park_on_base(repo, self.p.repo_branch)
                sha = gitops.head(repo)
        journeys, err = cjm_mod.load(repo / cfg["file"]) if has_repo and cfg["file"] else ([], "off or no repository")
        if not journeys:
            self.store.transition(t["id"], "rejected", "dispatcher", f"no journeys to play: {err}"[:300], force=True, assignee_run=None)
            log.warning("%s: %s — no journeys to play (%s)", self.p.slug, t["id"], err)
            return True
        per_run = int(cfg.get("per_run") or 0)
        prog: dict[str, Any] = dict(t.get("cjm_progress") or {}) if per_run else {}
        played: dict[str, dict[str, Any]] = dict(prog.get("played") or {})
        batch_n = max(1, int(prog.get("batch") or per_run)) if per_run else 0
        todo = [j for j in journeys if j["id"] not in played]
        if per_run and prog.get("local"):          # 03.12 (T-1469): a journey waiting for its second try goes last, it does not hold the part
            todo = [j for j in todo if j["id"] not in prog["local"]] + [j for j in todo if j["id"] in prog["local"]]
        if per_run and prog.get("retry"):          # L-21: a journey that failed once is replayed first, in the very next part
            todo = [j for j in todo if j["id"] in prog["retry"]] + [j for j in todo if j["id"] not in prog["retry"]]
        part_list = todo[:batch_n] if per_run else journeys
        if per_run and cfg["part_s"]:              # 03.12 (T-1466): the part by the journeys' measured time, not their number
            part_list = cjm_mod.part_by_time(todo, cfg["devices"], prog.get("dur") or {}, max(1, cfg["parallel"]), cfg["part_s"], batch_n)
        if per_run and not part_list:              # everything played already (a crash after the last part): finish
            return self.finish_cjm(t, run_id, journeys, played, sha)
        part = (f"Journeys {len(played) + 1}–{len(played) + len(part_list)} of {len(journeys)}: play only the {len(part_list)} below "
                f"({len(played)} of {len(journeys)} already played in earlier parts; the next run takes the rest). "
                "Stop at the last one; a run that hits the time limit keeps nothing. A journey you do not get to: `met: false` with "
                "«not run» in its evidence — it goes to the next part, it is not a failure of the site.") if per_run else ""
        work = self.p.work_dir / self.cycle_id / f"cjm-{t['id']}"
        out_dir = self.p.dir / "reviews" / t["id"]
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            server = playtest.start(self.p, repo, sha, work, lock=self.repo_lock)
        except (playtest.PlaytestError, gitops.GitError, OSError) as exc:
            reason = str(exc)[:1200]
            self.store.event("playtest.failed", t["id"], "dispatcher", {"reason": reason[:400], "cjm": True})
            self.store.transition(t["id"], "blocked", "dispatcher", f"server not started: {reason.splitlines()[0][:200]}", force=True, assignee_run=None)
            self.store.ask(from_="tester", to="po", question=f"CJM check {t['id']}: the dispatcher could not reach or start the server "
                           f"({reason.splitlines()[0][:300]}). Fix the deploy or the run command (developer task), then set the check ready.",
                           task_id=t["id"], blocks=[t["id"]])
            return True
        hosts = self._allowed_hosts("tester").split(",") + [playtest.HOST]
        env = {"TEAM_PLAY_CWD": str(server.dest), "TEAM_PLAY_BASE_URL": server.base_url, "TEAM_PLAY_OUT": str(out_dir),
               "TEAM_PLAY_SERVER_LOG": str(server.log_path or ""), "TEAM_ALLOWED_HOSTS": ",".join(dict.fromkeys(h for h in hosts if h))}
        # 03.12 (T-1466): a product that HAS a live host but was played on a local server has no pass of the live site;
        # a product with no live host at all is played locally by design, and its passes count as before
        local_server = bool(server.local) and bool(playtest.live_base_url(self.p))
        # 04.12 (T-1539): journeys with no spec in the checkout at all — the CJM's own spec task is open for them
        no_spec = {j["id"] for j in part_list if not (j["spec"] and (Path(server.dest) / j["spec"]).is_file())} if per_run else set()
        self.store.event("playtest.started", t["id"], "dispatcher", {"base_url": server.base_url, "local": server.local, "cjm": True,
                                                                     "journeys": len(journeys)})
        cap = float(t.get("budget_usd") or TESTER_CAP_USD)
        rr = None
        res: dict[str, list[dict[str, Any]]] = {}
        try:
            with self.lanes.host.shared(not server.local):      # no deploy switches the live host under the check
                pre = ""
                if cfg["parallel"] and not server.local and not self.dry_run:
                    # 03.12 (T-1466): the specs of the part, N browsers at once on the deployed host, before the tester
                    res = cjm_mod.prerun(part_list, cfg["devices"], checkout=server.dest, base_url=server.base_url, out_dir=out_dir,
                                         parallel=cfg["parallel"], play_bin=str(self.st.root / "bin" / "team-play"), env={**os.environ, **env})
                    dur = prog.setdefault("dur", {})
                    for jid, rs in res.items():
                        for r in rs:
                            dur.setdefault(jid, {})[r["device"]] = r["seconds"]
                    self.store.event("cjm.prerun", t["id"], "dispatcher", {"journeys": len(res), "parallel": cfg["parallel"],
                                                                         "seconds": max([r["seconds"] for rs in res.values() for r in rs] or [0])})
                    pre = cjm_mod.prerun_block(res)
                prompt = cjm_mod.tester_prompt(self.p, t, part_list, base_url=server.base_url, local=server.local, checkout=server.dest,
                                               out_dir=out_dir, sha=sha, part=part, note=cjm_mod.po_note(t) if per_run else "", pre=pre)
                rr = self.role_run("tester", prompt, "test-report", cwd=work, label=f"cjm-{t['id']}" + (f"-p{part_no}" if part_no > 1 else ""), cap=cap, max_turns=TESTER_MAX_TURNS,
                                   allowed_tools=list(TESTER_TOOLS), env_extra=env)
        finally:
            playtest.stop(server)
            self.drop_review_dirs(t["id"], labels=("cjm",))
        if rr is None:
            self.store.transition(t["id"], "ready", "dispatcher", "no run (budget or dry-run)", force=True, assignee_run=None)
            return False
        if not (rr.ok and rr.structured):
            attempts = int(t.get("attempts") or 0) + 1
            self.store.add_result(t["id"], {"run_id": run_id, "status": "error", "summary": f"run failed: {rr.error}"[:400]})
            extra: dict[str, Any] = {}
            if per_run:
                if "timeout" in str(rr.error or ""):
                    prog["batch"] = max(1, len(part_list) // 2)      # the part did not fit the run: half as many next time
                    log.warning("%s: %s — part of %d journeys hit the time limit; next part: %d", self.p.slug, t["id"], len(part_list), prog["batch"])
                extra["cjm_progress"] = {**prog, "played": played}
            self.store.transition(t["id"], "blocked" if attempts >= 3 else "ready", "dispatcher", f"run failed: {rr.error}"[:300], force=True,
                                  attempts=attempts, assignee_run=None, **extra)
            if per_run and attempts >= 3:          # T-1390: blocked with no question was a dead end
                self.store.ask(from_="tester", to="po", task_id=t["id"], blocks=[t["id"]], question=(
                    f"CJM check {t['id']} failed {attempts} runs in a row (last: {_short_text(rr.error, 120)}); {len(played)} of "
                    f"{len(journeys)} journeys are played, the last part had {len(part_list)}. Narrow it (devices, journeys) in your "
                    f"answer and set it ready, or close it."))
            elif attempts >= 3:
                self.ask_after_failures(t, "tester", attempts, rr.error)
            return True
        rep = rr.structured
        verdict = str(rep.get("verdict") or "inconclusive")
        (out_dir / f"cjm-report-{run_id}.yaml").write_text(yaml.safe_dump(rep, allow_unicode=True, sort_keys=False), encoding="utf-8")
        self.store.add_result(t["id"], {"run_id": run_id, "status": "done", "verdict": verdict, "summary": str(rep.get("summary") or "")[:1200],
                                        "criteria": rep.get("criteria") or [], "scenarios": rep.get("scenarios") or [],
                                        "screenshots": rep.get("screenshots") or [], "limits": rep.get("limits") or "", "commit": sha,
                                        "friction": rep.get("friction") or []})
        no_live = {jid for jid, rs in res.items() if rs and all(r["reason"] in ("no_tests_live", "no_tests") for r in rs)}
        if cfg["parallel"] and not server.local:   # with the prerun: a journey without any spec cannot be played on the live site either
            no_live |= no_spec
        all_no_live = bool(per_run and part_list and all(j["id"] in no_live for j in part_list))
        # 04.12 (T-1469): a part of journeys whose specs have no @live test, which the tester called inconclusive, is not a
        # dead end for the PO — it goes the «local only» way below (a later try, then a @live spec task)
        if verdict == "inconclusive" and not any(c.get("met") for c in rep.get("criteria") or []) and not all_no_live:
            self.store.transition(t["id"], "blocked", "tester", f"cjm inconclusive: {_short_text(rep.get('summary'), 250)}", force=True, assignee_run=None)
            self.store.ask(from_="tester", to="po", question=f"CJM check {t['id']} could not play the site: {_short_text(rep.get('summary'), 300)} "
                           f"Limits: {_short_text(rep.get('limits'), 200)}.", task_id=t["id"], blocks=[t["id"]])
            return True
        if per_run:
            res_by = cjm_mod.journey_results(rep, part_list, live=not local_server)
            got = 0
            loc = prog.setdefault("local", {})
            for j in part_list:
                state, ev = res_by[j["id"]]
                if j["id"] in no_live and state in ("unplayed", "failed", "local"):
                    # 03.12 (T-1469): the spec has no @live test — the tester cannot click by screenshots; not a defect of
                    # the site, not playable on it either: the «local only» path (a later try, then a @live spec task)
                    why = (f"no spec in the checkout ({j['spec'] or 'not named'}) — its spec task is open" if j["id"] in no_spec
                           else f"the spec {j['spec']} has no @live test for the deployed host (team-play: no_tests_live)")
                    state, ev = "local", f"{why}; {ev}"[:600]
                if state == "failed" and cjm_mod.infra_failure(ev):
                    # L-21: a time limit, the test guest's limit, the network — an abort of the infrastructure: the journey
                    # waits for the next part; a failure it had before stays as it was (the series is neither broken nor added to)
                    self.store.event("cjm.infra_fail", t["id"], "dispatcher", {"journey": j["id"], "evidence": ev[:300]})
                    continue
                retry = prog.setdefault("retry", {})
                if state == "failed" and j["id"] not in retry:
                    # L-21 (ai-battles 03–05.12: 63 defects filed, 57 rejected): the first failure of a live test is not a defect
                    # yet — the journey is replayed at the head of the next part of this check; a second failure in a row is one
                    retry[j["id"]] = {"evidence": ev[:600], "run": run_id}
                    self.store.event("cjm.retry", t["id"], "dispatcher", {"journey": j["id"], "evidence": ev[:300]})
                    got += 1
                    continue
                if j["id"] in retry and state == "passed":
                    self.store.event("cjm.flaky", t["id"], "dispatcher", {"journey": j["id"], "first": str(retry[j["id"]].get("evidence"))[:300]})
                if state in ("passed", "failed"):
                    retry.pop(j["id"], None)
                if state == "unplayed":            # 03.12 (T-1390): not played is not a failure — it waits for the next part
                    continue
                if state == "local":               # 03.12 (T-1466): a pass on a local server is not one of the live site
                    n = int((loc.get(j["id"]) or {}).get("n") or 0) + 1
                    loc[j["id"]] = {"n": n, "evidence": (ev or state)[:600], "run": run_id, "sha": sha[:12]}
                    got += 1
                    if n < cjm_mod.LOCAL_MAX:
                        continue                   # once more in a later part, on the live site
                    played[j["id"]] = {"met": False, "local": True, "evidence": (ev or state)[:600], "run": run_id, "sha": sha[:12],
                                       **({"no_spec": True} if j["id"] in no_spec else {})}
                    continue
                played[j["id"]] = {"met": state == "passed", "evidence": (ev or state)[:600], "run": run_id, "sha": sha[:12]}
                got += 1
            if not got:                            # the part played nothing: a failed attempt, the next part is smaller
                attempts = int(t.get("attempts") or 0) + 1
                prog["batch"] = max(1, len(part_list) // 2)
                note = f"cjm part played none of its {len(part_list)} journeys: {_short_text(rep.get('limits') or rep.get('summary'), 200)}"
                self.store.transition(t["id"], "blocked" if attempts >= 3 else "ready", "tester", note, force=True, assignee_run=None,
                                      attempts=attempts, cjm_progress={**prog, "played": played})
                if attempts >= 3:
                    self.store.ask(from_="tester", to="po", task_id=t["id"], blocks=[t["id"]], question=(
                        f"CJM check {t['id']}: {attempts} parts in a row played no journey ({note}). Narrow it (devices, journeys) "
                        f"in your answer and set it ready, or close it."))
                log.warning("%s: %s — %s", self.p.slug, t["id"], note)
                return True
            left = len(journeys) - len([j for j in journeys if j["id"] in played])
            if left:
                if per_run and int(prog.get("batch") or per_run) < per_run:   # 04.12 (T-1469): a part that fitted lets the next grow back
                    prog["batch"] = min(per_run, max(1, len(part_list)) * 2)
                self.store.transition(t["id"], "ready", "tester", f"cjm part: {len(journeys) - left}/{len(journeys)} journeys played, "
                                      f"{left} left for the next run", force=True, assignee_run=None, attempts=0,
                                      cjm_progress={**prog, "played": played})
                log.info("%s: %s — cjm part done: %d of %d journeys played", self.p.slug, t["id"], len(journeys) - left, len(journeys))
                return True
            return self.finish_cjm(t, run_id, journeys, played, sha)
        made = cjm_mod.file_failures(self.p, self.store, t, rep, journeys)
        failed = len(cjm_mod.failed_journeys(rep, journeys))
        note = f"cjm {verdict}: {len(journeys) - failed}/{len(journeys)} journeys passed" + (f"; new tasks {', '.join(made)}" if made else "")
        self.store.transition(t["id"], "done", "tester", note, force=True, assignee_run=None)
        log.info("%s: %s — %s", self.p.slug, t["id"], note)
        return True

    def finish_cjm(self, t: dict[str, Any], run_id: str, journeys: list[dict[str, Any]], played: dict[str, dict[str, Any]], sha: str) -> bool:
        """`cycle.cjm.per_run`: every journey is played — one report from the parts, a task per failed journey, the check done."""
        rep = cjm_mod.merged_report(played, journeys)
        local = {jid: str(x.get("evidence") or "") for jid, x in played.items() if x.get("local")}
        live_spec_wanted = {jid: ev for jid, ev in local.items() if not played[jid].get("no_spec")}   # no spec: its own task is open
        made = cjm_mod.file_failures(self.p, self.store, t, rep, journeys, skip=set(local))
        made += cjm_mod.file_live_specs(self.p, self.store, t, live_spec_wanted, journeys)
        note = f"cjm {rep['verdict']}: {rep['summary']}" + (f"; new tasks {', '.join(made)}" if made else "")
        self.store.add_result(t["id"], {"run_id": run_id, "status": "done", "verdict": rep["verdict"], "summary": rep["summary"],
                                        "criteria": rep["criteria"], "commit": sha})
        self.store.transition(t["id"], "done", "tester", note, force=True, assignee_run=None, cjm_progress={"played": played, "finished": True})
        log.info("%s: %s — %s", self.p.slug, t["id"], note)
        return True

    def deploy_after_merge(self, t: dict[str, Any], sha: str) -> bool:
        """Slice 5 (owner 20.11): a game product with `deploy.mode: service` gets the merged commit deployed at once
        (deploy-service.sh on the droplet: release, health, nginx switch, rollback on failure). Success → the task stays
        `released` and the tester plays the deployed host. Failure → the live release is untouched (the script never
        switches before health), the task is `blocked` with a PO question and one environment_error observation; the
        deploy log is kept under data/work. `pending` / `git_pull` / dry run deploy nothing. Returns True when deployed.

        With `deploy.batch: true` (owner 25.11) nothing is deployed here: the task is marked `deploy_pending` and the
        batch (`deploy_batch`) takes it — at the end of the execute phase, or earlier when the oldest merged commit has
        waited `deploy.batch_max_wait_min`. Called under `repo_lock`, right after the merge."""
        if self.dry_run or not servicedeploy.enabled(self.p):
            return False
        if self.p.deploy_batch:
            now = utcnow()
            with self.store.lock:
                t = self.store.task(t["id"]) or t
                t[DEPLOY_PENDING], t["deploy_failures"] = now, 0
                self.store.save_task(t)
            self.store.event("deploy.queued", t["id"], "dispatcher", {"sha": sha[:12], "max_wait_min": self.p.deploy_batch_max_wait_min})
            waited = self.deploy_waiting_s()
            if waited >= self.p.deploy_batch_max_wait_min * 60:
                return self.deploy_batch(f"a merged commit waited {waited / 60:.0f} min (deploy.batch_max_wait_min)")
            self._arm_batch_timer(self.p.deploy_batch_max_wait_min * 60 - waited)
            return False
        log_path = self.p.work_dir / self.cycle_id / f"deploy-{t['id']}.log"
        with self.lanes.host.exclusive():         # waits for the play-tests on the live host; none starts while it switches
            res = servicedeploy.run(self.p, sha=sha, log_path=log_path)
        return self._deploy_outcome(t, sha, res, log_path)

    def _deploy_outcome(self, t: dict[str, Any], sha: str, res: "servicedeploy.DeployResult", log_path: Path, extra: dict[str, Any] | None = None) -> bool:
        """What one task's deploy means for the task: live (`deployed_sha`) or blocked with a PO question."""
        if res.ok or res.skipped:
            self.store.event("deploy.ok", t["id"], "dispatcher", {"sha": sha[:12], "url": res.url, "port": res.port, "colour": res.colour,
                                                                  "skipped": res.skipped, "duration_s": round(res.duration_s, 1), **(extra or {})})
            self._mark_deployed(t, sha, res.url)
            return True
        self.store.event("deploy.failed", t["id"], "dispatcher", {"sha": sha[:12], "exit": res.exit_code, "error": res.error[:300], "log": str(log_path), **(extra or {})})
        self.store.add_observation({**servicedeploy.result_card(self.p, t, res), "run_id": f"{self.cycle_id}-deploy",
                                    "fingerprint": fingerprint("deploy", "failed", "", t["id"])})
        self.store.transition(t["id"], "blocked", "dispatcher", f"deploy failed: {res.summary()[:260]}", force=True, **{DEPLOY_PENDING: None})
        self.store.ask(from_="developer", to="po", question=f"Task {t['id']} merged ({sha[:10]}) but did not deploy: {res.summary()[:500]} "
                       f"The previous release stays live. Re-open the task for the developer (build or health path), or ask the owner if the host is the problem "
                       f"(log: {log_path}).", task_id=t["id"], blocks=[t["id"]])
        return False

    def _mark_deployed(self, t: dict[str, Any], sha: str, url: str) -> None:
        with self.store.lock:
            t = self.store.task(t["id"]) or t
            t["deployed_sha"], t["deployed_url"] = sha, url or self.p.site_base
            if t.get(DEPLOY_PENDING):
                t["deployed_at"] = utcnow()
            t.pop(DEPLOY_PENDING, None)
            t.pop("deploy_failures", None)
            self.store.save_task(t)

    # the batch deploy: one switch of the live host per cycle (owner 25.11; team/lanes.py invariant 5) --------------------

    def deploy_pending_tasks(self) -> list[dict[str, Any]]:
        """Merged tasks that wait for the batch deploy, oldest merge first — whatever their state is by now."""
        return sorted((t for t in self.store.tasks() if t.get(DEPLOY_PENDING)), key=lambda t: (str(t.get(DEPLOY_PENDING)), t["id"]))

    def deploy_waiting_s(self) -> float:
        """How long the oldest merged, not yet deployed commit has waited (0 when nothing waits)."""
        stamps = [parse_ts(str(t.get(DEPLOY_PENDING))) for t in self.deploy_pending_tasks()]
        stamps = [s for s in stamps if s]
        return max(0.0, (_now() - min(stamps)).total_seconds()) if stamps else 0.0

    def _arm_batch_timer(self, in_s: float) -> None:
        """The upper bound of the wait holds even when nothing else is merged in a long cycle: one timer per cycle, set
        by the first merge that waits, fires `deploy_batch` in its own thread. The end of the execute phase cancels it."""
        with self._budget_lock:
            if self._batch_timer is not None:
                return

            def fire() -> None:
                lanes_mod._ctx.label = "deploy-batch"
                try:
                    self.deploy_batch("a merged commit waited deploy.batch_max_wait_min")
                except Exception as exc:  # noqa: BLE001 — the end of the execute phase tries again
                    log.exception("%s: batch deploy from the timer failed: %s", self.p.slug, exc)
                finally:
                    self.store.close_thread()
            self._batch_timer = threading.Timer(max(1.0, in_s), fire)
            self._batch_timer.daemon = True
            self._batch_timer.name = f"deploy-batch-{self.p.slug}"
            self._batch_timer.start()
        log.info("%s: batch deploy at the end of the execute phase, or in %.0f min at the latest", self.p.slug, in_s / 60)

    def _cancel_batch_timer(self) -> None:
        with self._budget_lock:
            timer, self._batch_timer = self._batch_timer, None
        if timer is not None:
            timer.cancel()

    def deploy_batch(self, why: str) -> bool:
        """`_deploy_batch`, and — `cycle.flow.review_in_cycle` — the reviews of what it made live, queued at once (outside
        the repository lock: a review lane takes that lock for its checkout)."""
        ok = self._deploy_batch(why)
        if ok:
            self.reviews_in_cycle("the batch is live")
        return ok

    def _deploy_batch(self, why: str) -> bool:
        """`deploy.batch: true`: deploy the last merged commit once for every task merged since the last deploy.

        Under `repo_lock`, so no merge moves the branch meanwhile: at the moment of the deploy the commit that goes live
        IS the last merged one (team/lanes.py invariant 5), and it holds the work of every waiting task. Success → all of
        them are marked `deployed_sha`; only then are they reviewed (the tester plays the live host). Failure of the host
        or the transport (push, ssh, nginx, timeout) → nothing is blamed: the tasks stay pending and the next batch tries
        again, `DEPLOY_ENV_RETRIES` times. Any other failure, or the retries used up → the existing per-task path finds
        the culprit: every waiting task's own merge commit is deployed in merge order, the ones that go live are live,
        the first that does not is blocked with a PO question exactly as without the batch (the script never switches
        the host before health, so the last good release stays live). Returns True when the host is on the last merge."""
        if self.dry_run or not (servicedeploy.enabled(self.p) and self.p.deploy_batch):
            return False
        with self.repo_lock:
            pending = self.deploy_pending_tasks()
            if not pending:
                return False
            if self.p.deploy_keep_newer:
                # 29.11 16:25, ai-battles: the operator had pushed and deployed a hotfix; the clone did not have it, and
                # the batch timer deployed the clone's head — an ANCESTOR of what was live. The clone takes origin first.
                try:
                    gitops.take_origin(self.p.repo_dir, self.p.repo_branch)
                except gitops.GitError as exc:
                    log.warning("%s: batch deploy: the product's origin was not taken into the clone: %s", self.p.slug, gitops.redact(str(exc))[:300])
            try:
                sha = gitops.git(self.p.repo_dir, "rev-parse", f"refs/heads/{self.p.repo_branch}").strip()
            except gitops.GitError as exc:
                log.error("%s: batch deploy: the last merged commit cannot be read: %s", self.p.slug, gitops.redact(str(exc))[:300])
                return False
            ids = [t["id"] for t in pending]
            waited = self.deploy_waiting_s()
            log_path = self.p.work_dir / self.cycle_id / f"deploy-batch-{datetime.now(timezone.utc).strftime('%H%M%S')}.log"
            log.info("%s: batch deploy of %s for %d task(s) (%s): %s; the oldest merge waited %.0f min", self.p.slug, sha[:12], len(ids),
                     ", ".join(ids), why, waited / 60)
            t0 = time.monotonic()
            with self.lanes.host.exclusive():     # waits for the play-tests on the live host; none starts while it switches
                host_wait = time.monotonic() - t0
                res = servicedeploy.run(self.p, sha=sha, log_path=log_path)
            extra = {"batch": len(ids), "tasks": ids, "waited_s": round(waited), "host_wait_s": round(host_wait, 1), "why": why[:120]}
            if res.ok or res.skipped:
                self.store.event("deploy.ok", self.cycle_id, "dispatcher", {"sha": sha[:12], "url": res.url, "port": res.port, "colour": res.colour,
                                                                           "skipped": res.skipped, "duration_s": round(res.duration_s, 1), **extra})
                for t in pending:
                    self._mark_deployed(t, sha, res.url)
                return True
            tries = 1 + max(int(t.get("deploy_failures") or 0) for t in pending)
            env = res.exit_code in DEPLOY_ENV_EXITS
            self.store.event("deploy.failed", self.cycle_id, "dispatcher", {"sha": sha[:12], "exit": res.exit_code, "error": res.error[:300], "log": str(log_path),
                                                                           "tries": tries, "blamed": not env or tries >= DEPLOY_ENV_RETRIES, **extra})
            if env and tries < DEPLOY_ENV_RETRIES:
                # the host or the way to it, not a commit: the release that is live stays live, the batch waits for the next try
                with self.store.lock:
                    for t in pending:
                        t = self.store.task(t["id"]) or t
                        t["deploy_failures"] = tries
                        self.store.save_task(t)
                self.store.add_observation({**servicedeploy.result_card(self.p, {"id": f"batch of {len(ids)} task(s)"}, res), "task": None,
                                            "run_id": f"{self.cycle_id}-deploy", "fingerprint": fingerprint("deploy", "batch-env", "", self.p.slug),
                                            "detail": f"Tasks waiting for the deploy: {', '.join(ids)}. Try {tries} of {DEPLOY_ENV_RETRIES}; the next cycle tries again."})
                return False
            ok_all = True
            for i, t in enumerate(pending):       # which commit breaks the release: each task's own merge, in merge order
                own = str(t.get("released_sha") or sha)
                one_log = self.p.work_dir / self.cycle_id / f"deploy-{t['id']}.log"
                if own == sha:
                    one, one_log = res, log_path  # this is the commit that just failed: not deployed twice
                else:
                    with self.lanes.host.exclusive():
                        one = servicedeploy.run(self.p, sha=own, log_path=one_log)
                ok_all = self._deploy_outcome(t, own, one, one_log, {"batch": len(ids), "after_failed_batch": sha[:12]}) and ok_all
            return ok_all

    def exec_game_designer(self, t: dict[str, Any], run_id: str) -> bool:
        """Game designer (owner 20.11, game profile): writes GAME-DESIGN.md and balance tables as a `design-spec`; the
        dispatcher commits the files to the repository on the task branch and merges them (released, repo_only → the reviewer
        reads the checkout), or into the product folder when there is no repository yet (accepted). Proposed tasks become
        observations for the PO; questions outside VISION go to the owner."""
        repo = self.p.repo_dir
        with self.repo_lock:                         # the documents are read while no other lane is merging into the clone
            if self.p.repo_url:
                gitops.ensure_clone(repo, self.p.repo_url, self.p.repo_branch)
            has_repo = (repo / ".git").exists() or self.ensure_local_repo()
            if has_repo:
                gitops.park_on_base(repo, self.p.repo_branch)
            gdd_dir = repo if has_repo else self.p.dir
            read_sha = gitops.head(repo) if has_repo else None     # the base commit whose documents the role is shown
            prompt = prompts.game_designer_prompt(self.p, t, gdd_dir, self.store, answers=self.task_answers(t), refs=self.task_refs_block(t))
            partial = prompts.truncated_design_docs(self.p, gdd_dir, t)     # F18: never overwrite a document the role saw only in part
        cap = float(t.get("budget_usd") or self.st.budget["max_usd_per_run"])
        work = self.p.work_dir / self.cycle_id / f"gd-{t['id']}"
        cwd, tools, turns = work, [], 8
        if has_repo and read_sha and self.p.game_designer_cfg["checkout"] and not self.dry_run:
            # Rework slice 12: the role was shown GAME-DESIGN.md, the balance tables and a standing direction's documents, and
            # nothing else of the repository — a task about any other file (design/gdd/22-3-sources.md, ai-battles T-0483,
            # T-0495, T-0501) ended in `needs_context`. A read-only copy of the commit it was shown is its working folder.
            try:
                with self.repo_lock:                     # the clone is copied while no lane is merging into it
                    cwd = gitops.readonly_checkout(repo, read_sha, work / "checkout")
                tools, turns = list(GD_CHECKOUT_TOOLS), GD_CHECKOUT_TURNS
                named = [f for f in prompts.task_files(t) if (cwd / f).is_file()]
                prompt += GD_CHECKOUT_PROMPT.format(sha=read_sha[:10], named=", ".join(f"`{f}`" for f in named) or "(none of the paths the task names exists here)")
            except (gitops.GitError, OSError) as exc:    # no copy → the old run, with the reason in the log
                log.warning("%s: %s: read-only checkout for the game designer failed: %s", self.p.slug, t["id"], gitops.redact(str(exc))[:300])
                cwd, tools, turns = work, [], 8
        try:
            rr = self.role_run("game-designer", prompt, "design-spec", cwd=cwd, label=f"gd-{t['id']}", cap=cap, allowed_tools=tools, max_turns=turns)
        finally:
            if cwd != work:
                remove_tree(work / "checkout")           # the documents come back in `files`; the copy is not kept
        if rr is None:
            self.store.transition(t["id"], "ready", "dispatcher", "no run (budget or dry-run)", force=True, assignee_run=None)
            return False
        if not (rr.ok and rr.structured):
            if self.budget_split(t, "game-designer", rr, run_id):
                return True
            attempts = int(t.get("attempts") or 0) + 1
            self.store.add_result(t["id"], {"run_id": run_id, "status": "error", "summary": f"run failed: {rr.error}"[:400]})
            self.store.transition(t["id"], "blocked" if attempts >= 3 else "ready", "dispatcher", f"run failed: {rr.error}"[:300], force=True,
                                  attempts=attempts, assignee_run=None)
            if attempts >= 3:
                self.ask_after_failures(t, "game-designer", attempts, rr.error)
            return True
        res = rr.structured
        files = [f for f in (res.get("files") or []) if isinstance(f, dict) and f.get("path") and prompts.safe_rel_path(str(f["path"]))]
        refused = [str(f["path"]) for f in files if str(f["path"]) in partial]
        if refused:
            files = [f for f in files if str(f["path"]) not in partial]
            log.warning("%s: %s: game designer's rewrite of %s refused (the prompt carried a truncated copy)", self.p.slug, t["id"], refused)
            self.store.event("design.rewrite_refused", t["id"], "dispatcher", {"paths": refused})
        for q in res.get("open_questions") or []:
            self.store.ask(from_="game-designer", to="owner", question=f"{q.get('question', '')} (why the owner: {q.get('why_owner', '')})"[:1500], task_id=None)
        for pt in res.get("proposed_tasks") or []:
            title = str(pt.get("title") or "")[:140]
            self.store.add_observation({"title": title, "classification": "need_hypothesis", "source": "game-designer", "task": t["id"],
                                        "actual": _y_short(pt), "url": self.p.site_base, "fingerprint": fingerprint("gd", "proposal", "", title)})
        result = {"run_id": run_id, "status": "done" if files else "blocked", "summary": str(res.get("summary") or "")[:1200],
                  "changes": [f["path"] for f in files], "how_to_verify": [], "self_check": [],
                  "balance_changes": res.get("balance_changes") or [], "friction": res.get("friction") or []}
        if not files and self.p.escalation_cfg["needs_context"] and [m for m in (res.get("missing") or []) if str(m).strip()]:
            result = self.context_result({**result, "status": NEEDS_CONTEXT, "missing": res.get("missing")})
            self.store.add_result(t["id"], result)
            self.ask_for_context(t, "game-designer", result)
            return True
        if not files:
            self.store.add_result(t["id"], result)
            self.store.ask(from_="game-designer", to="po", question=f"Task {t['id']}: the game designer returned no files "
                           f"({_short_text(res.get('summary'), 200)}). Re-state what document or table it must produce, or close the task.",
                           task_id=t["id"], blocks=[t["id"]])
            return True
        if has_repo:
            # The files are whole documents written from the base the role READ (`read_sha`): they are committed on a branch
            # that starts there and merged like any task, so a change another lane merged meanwhile is merged with them —
            # or conflicts and the task runs again on the new documents — instead of being silently overwritten.
            with self.repo_lock:
                wt, branch = self.task_checkout(t, start_point=read_sha)
                for f in files:
                    p = wt / f["path"]
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(str(f.get("content") or ""), encoding="utf-8")
                gitops.git(wt, "add", "-A")
                gitops.git(wt, "commit", "-q", "-m", f"{t['id']}: game design — {', '.join(f['path'] for f in files)[:120]}")
                result["branch"], result["commit"] = branch, gitops.head(wt)
                self.store.add_result(t["id"], result)
            # Owner 22.11 (ai-battles day review): the role writes balance tables without running anything and the dispatcher
            # merged them at once — three windows of a red base branch in one day (2 h 20 min), T-0119 turned rockets into
            # bullets. A change of a data file is tested before the merge, outside the repository lock (the tests take
            # minutes); documents (.md) are merged as before.
            data = [str(f["path"]) for f in files if str(f["path"]).lower().endswith(DESIGN_TEST_SUFFIXES)]
            if data and self.p.test_cmd and not self.dry_run:
                report = run_tests_for_review(repo, result["commit"], work / "tests-pre-merge", self.p.test_cmd, lock=self.repo_lock, prepare=self.seed_node_modules, timeout_s=self.review_tests_timeout())
                if not tests_passed(report):
                    tail = _short_text(report[-DESIGN_TESTS_TAIL_CHARS:], DESIGN_TESTS_TAIL_CHARS)
                    log.warning("%s: %s: tests fail with the game designer's data change %s: not merged", self.p.slug, t["id"], data)
                    with self.repo_lock:
                        gitops.remove_task_worktree(repo, wt, t["id"], delete_branch=True)     # the files are written again after the fix
                    self.store.event(DESIGN_TESTS_EVENT, t["id"], "dispatcher", {"paths": data, "tail": tail[-400:]})
                    self.store.add_result(t["id"], {"run_id": run_id, "status": "blocked", "changes": [],
                                                    "summary": f"NOT merged: the repository tests fail with this data change ({', '.join(data)[:200]}). {tail}"[:1200]})
                    self.store.ask(from_="dispatcher", to="po", task_id=t["id"], blocks=[t["id"]],
                                   question=f"Task {t['id']}: the game designer's data change ({', '.join(data)[:200]}) breaks the repository tests, so it "
                                            f"was NOT merged. Test output: {tail[-600:]} Create the developer task that makes the code or the tests ready "
                                            "for this data (it lands first), then answer this question to run the designer's task again; or re-state the task.")
                    return True
            with self.repo_lock:
                try:
                    sha = gitops.merge_and_push(repo, t["id"], self.p.repo_branch, worktree=wt)
                except gitops.MergeConflict as exc:
                    gitops.remove_task_worktree(repo, wt, t["id"], delete_branch=True)     # the files are written again on the new base
                    self.merge_conflict_back(t, exc, "game-designer", run_id, rerun=True)
                    return True
                except gitops.GitError as exc:
                    self.store.transition(t["id"], "blocked", "dispatcher", f"merge/push failed: {gitops.redact(str(exc))[:300]}", force=True)
                    return True
                t = self.store.task(t["id"]) or t
                t["repo_only"] = True                    # the deliverable is a document in the repository: the reviewer reads the checkout
                t.pop(MERGE_CONFLICT, None)
                self.store.save_task(t)
                self.store.transition(t["id"], "released", "dispatcher", f"merged {sha[:10]}", force=True, released_at=utcnow(), released_sha=sha, last_review=None)
            return True
        for f in files:                              # no repository yet: the documents live in the product folder until one exists
            p = self.p.dir / f["path"]
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(str(f.get("content") or ""), encoding="utf-8")
        self.store.add_result(t["id"], result)
        self.store.transition(t["id"], "accepted", "dispatcher", f"design files written to the product folder: {', '.join(f['path'] for f in files)[:200]}",
                              force=True, accepted_at=utcnow())
        return True

    def release_as_pull_request(self, t: dict[str, Any], repo: Path, res: dict[str, Any]) -> bool:
        """repo.mode: pr — the tests of the repository are the reviewer; a green branch becomes a pull request the owner merges
        (waiting_owner → accepted once merged). Used for the framework's own repository: nothing lands there without a human."""
        test_output: str | None = None
        if self.p.test_cmd:
            # the test suite never gets the dispatcher's secrets: a test that posts would post for real (Demo $25, 02.11)
            test_env = {k: v for k, v in os.environ.items() if not k.startswith(SECRET_ENV_PREFIXES)}
            test_env["TEAM_PUBLISH_DRY_RUN"] = "1"
            try:
                cp = subprocess.run(self.p.test_cmd, shell=True, cwd=str(repo), capture_output=True, text=True, timeout=900, env=test_env)
            except subprocess.TimeoutExpired:
                cp = None
            test_output = (cp.stdout + "\n" + cp.stderr) if cp else None
            if cp is None or cp.returncode != 0:
                tail = (cp.stdout + cp.stderr)[-600:] if cp else "tests timed out"
                attempts = int(t.get("attempts") or 0) + 1
                self.store.add_result(t["id"], {"run_id": res.get("run_id"), "status": "tests_failed", "summary": tail})
                self.store.transition(t["id"], "blocked" if attempts >= 2 else "ready", "dispatcher", f"tests failed: {tail[:300]}", force=True,
                                      attempts=attempts, assignee_run=None)
                return True
        fw = dict(self.st.raw.get("framework") or {})
        touched = gitops.changed_files(repo, self.p.repo_branch)
        protected = [f for f in touched if any(f == pp or f.startswith(pp.rstrip("/") + "/") for pp in fw.get("protected_paths") or [])]
        from . import instructions as instructions_mod
        inst_cfg = instructions_mod.settings(self.st)      # rework slice 8: instructions change only through the owner
        inst_files = instructions_mod.protected(touched, inst_cfg["paths"]) if inst_cfg["owner_only"] else []
        tests_changed = gitops.tests_modified_or_deleted(repo, self.p.repo_branch)
        try:
            with self.repo_lock:                    # the push writes refs of the clone the other lanes fetch into
                gitops.push_branch(repo, t["id"])
            # the diff is the truth (T-0132): if `changes` names a file absent from it, the recorded list is the diff; a log note only
            new_changes, absent = prfacts.changes_from_diff(res.get("changes"), touched)
            if absent:
                log.warning("%s: developer `changes` named files absent from the git diff (%s); recorded the diff list instead", t["id"], "; ".join(absent[:8]))
                res = {**res, "changes": new_changes}
            facts, _ = prfacts.build(gitops.diff_stat(repo, self.p.repo_branch), touched, test_output, res, scope=t.get("scope"))
            extra_files = prfacts.out_of_scope(t.get("scope"), touched)
            if extra_files:   # T-0167: warn-only, never blocks the merge or the canary
                try:
                    self.store.event("pr.out_of_scope", self.p.slug, "dispatcher", {"text": "; ".join(extra_files[:12]), "task": t["id"]})
                except Exception as exc:
                    log.warning("could not record pr.out_of_scope: %s", exc)
            body = (f"{res.get('summary', '')}\n\n**Changes:** " + "; ".join(res.get("changes") or []) +
                    "\n\n**Self-check:**\n" + "\n".join(f"- {'✓' if c.get('met') else '✗'} {c.get('criterion')} — {c.get('evidence')}" for c in res.get("self_check") or []) +
                    "\n\n" + "\n".join(f"Evidence: {l}" for l in t.get("links") or []) +
                    "".join("\n" + l for l in gitops.closes_lines(t.get("links"), self.p.repo_url)) +
                    "\n\n" + facts +
                    "\n\n_Opened by the agent-team dispatcher for task " + t["id"] + "; tests passed on the branch. A human merges._")
            url = gitops.open_pull_request(self.p.repo_url, t["id"], self.p.repo_branch, f"{t['id']}: {t.get('title', '')}", body)
        except gitops.GitError as exc:
            if gitops.is_transient(exc):
                # GitHub 5xx after the retries (F-0100): the commit is intact, so the task goes back to ready, not blocked;
                # but only MAX_TRANSIENT times in a row, then a persistent outage blocks it instead of looping forever
                n = int(t.get("transient_failures") or 0) + 1
                self.store.event("pr.transient_failure", t["id"], "dispatcher", {"error": gitops.redact(str(exc))[:300], "consecutive": n})
                if n >= gitops.MAX_TRANSIENT:
                    self.store.transition(t["id"], "blocked", "dispatcher", f"push/PR failed on GitHub 5xx {n} times in a row, giving up: {gitops.redact(str(exc))[:200]}",
                                          force=True, transient_failures=n, assignee_run=None)
                    return True
                self.store.transition(t["id"], "ready", "dispatcher", f"push/PR failed on GitHub 5xx after {gitops.RETRIES} tries ({n}/{gitops.MAX_TRANSIENT}), will retry: {gitops.redact(str(exc))[:200]}",
                                      force=True, transient_failures=n, assignee_run=None)
                return True
            self.store.transition(t["id"], "blocked", "dispatcher", f"push/PR failed: {gitops.redact(str(exc))[:300]}", force=True)
            return True
        no_reason = bool(tests_changed) and not gitops.has_tests_change_reason(body)
        if inst_files:
            # the change is kept as «было → стало» for the owner's weekly list; the pull request stays open and is not merged
            for f in inst_files:
                was, becomes = self.instruction_diff(repo, f)
                instructions_mod.propose(self.st, source=str(t.get("role") or "developer"), file=f, was=was, becomes=becomes,
                                         why=f"{t['id']} {t.get('title', '')}: {_short_text(res.get('summary'), 300)}", product=self.p.slug, ref=url)
            self.store.transition(t["id"], "waiting_owner", "dispatcher", f"pull request {url} (instructions change only through the owner: "
                                  f"{', '.join(inst_files[:5])}; kept as a proposal for his weekly list)", force=True, pr_url=url, assignee_run=None)
            self.store.event("instructions.proposed", t["id"], "dispatcher", {"files": inst_files[:10], "pr": url})
            return True
        guard = canary_mod.guard_settings(fw)                          # rework slice 7: off by default
        strict = self.tests_guard(repo, tests_changed) if guard["tests_strict"] and fw.get("auto_merge") and not protected else ""
        if not fw.get("auto_merge") or protected or no_reason or strict:
            why = (f"protected files {', '.join(protected[:5])}" if protected else strict if strict else
                   f"tests edited/deleted without a 'tests-change-reason: F-xxxx' line: {', '.join(tests_changed[:5])}" if no_reason else "auto_merge off")
            self.store.transition(t["id"], "waiting_owner", "dispatcher", f"pull request {url} ({why})", force=True, pr_url=url, assignee_run=None)
            if strict:
                self.tell_owner(f"agent-team {t['id']}: PR {url} ждёт вас, само не сольётся — {strict}")
            return True
        self.canary_report, self.canary_started = None, utcnow()
        ok, note = self.canary(repo, str(fw.get("canary_product") or ""))
        if ok and guard["canary_report"] and str(fw.get("canary_product") or ""):
            # the verdict is read back from the report the dispatcher wrote: none, unparsable, another revision, older than
            # this run, failed or empty → no merge (an empty report is not «all is well»)
            ok, why_rep = canary_mod.check_report(self.canary_report, gitops.head(repo), self.canary_started)
            note = why_rep if not ok else f"{note}; {why_rep}"
            if not ok:
                self.store.event("canary.report_refused", t["id"], "dispatcher", {"text": why_rep[:300], "pr": url})
                self.tell_owner(f"agent-team {t['id']}: PR {url} не слит — {why_rep}")
        try:
            gitops.update_pull_request_body(url, prfacts.with_canary(body, ("passed" if ok else "FAILED") + f": {note[:200]}"))
        except gitops.GitError as exc:
            log.warning("could not write the canary result into %s: %s", url, gitops.redact(str(exc)))
        if not ok:
            self.store.transition(t["id"], "waiting_owner", "dispatcher", f"pull request {url}; canary failed: {note[:200]}", force=True, pr_url=url, assignee_run=None)
            gitops.comment_pull_request(url, f"Canary cycle failed, left for a human:\n\n```\n{note[:1500]}\n```")
            return True
        try:
            sha = gitops.merge_pull_request(url, auto=True)
            self.update_own_code(t, sha)
        except gitops.GitError as exc:
            self.store.transition(t["id"], "waiting_owner", "dispatcher", f"pull request {url}; merge failed: {gitops.redact(str(exc))[:200]}", force=True, pr_url=url, assignee_run=None)
            return True
        self.store.transition(t["id"], "accepted", "dispatcher", f"canary passed ({note[:120]}); merged {sha[:10]}", force=True, pr_url=url, accepted_at=utcnow(), released_sha=sha)
        self.store.transition(t["id"], "done", "dispatcher", "framework change live; the watchdog rolls back if the next cycles fail", force=True)
        self.store.event("framework.merged", t["id"], "dispatcher", {"sha": sha, "pr": url, "files": touched[:20]})
        return True

    def update_own_code(self, t: dict[str, Any], sha: str) -> None:
        """Fast-forward the dispatcher's own checkout after a self-merge, alone on the code (friction F17): the gate is
        closed for new cycles and the running cycles of the other products are waited for (team.yaml
        `locks.code_update_wait_s`). If one of them outlives the wait the update is made anyway — the merge is already on
        GitHub, and a checkout left behind would be the worse state — and the event `code.update_not_exclusive` says so."""
        from . import locks
        with locks.code_update(self.st) as alone:
            if not alone:
                wait_s = locks.cfg(self.st)["code_update_wait_s"]
                log.warning("%s: %s merged as %s; another cycle was still running after %.0fs, the checkout is updated under it", self.p.slug, t["id"], sha[:10], wait_s)
                self.store.event("code.update_not_exclusive", t["id"], "dispatcher", {"sha": sha, "waited_s": wait_s})
            head = gitops.update_running_checkout(self.st.root, self.p.repo_branch)
            log.info("%s: dispatcher checkout %s after the merge of %s (exclusive=%s)", self.p.slug, (head or "not updated")[:10], t["id"], alone)

    def canary(self, repo: Path, product: str) -> tuple[bool, str]:
        """A dry-run cycle of one product on the candidate code, on a COPY of the product's state: every phase must
        finish and none may error. Returns (passed, note).

        03.11: the first version ran a REAL cycle on the live state — it claimed and executed real tasks on the candidate
        code (release-radar T-0009 was published by the 08:07 canary, T-0019 merged), doubling the product's work and
        letting untested code touch live state. Now the canary gets its own root (copied team.yaml, DEPUTY.md and the
        product directory with its store), no .env, publishing forced to dry-run, `--dry-run` for the roles: it proves
        the candidate's phases run end to end on real data without doing anything to the world."""
        if not product:
            return True, "no canary product configured"
        ok, note, facts = self._canary_run(repo, product)
        try:                                        # the report the merge gate reads back (team/canary.py); written by THIS code, not the candidate
            self.canary_report = canary_mod.report_path(self.st.data_dir, f"{self.cycle_id}-canary")
            canary_mod.write_report(self.canary_report, cycle=f"{self.cycle_id}-canary", product=product, sha=gitops.head(repo),
                                    started=getattr(self, "canary_started", None) or facts["started"], ok=ok, note=note,
                                    artefacts=facts.get("artefacts") or [], phases=facts.get("phases") or [], rc=facts.get("rc"))
        except Exception as exc:  # noqa: BLE001 — without a report the gate (when on) refuses the merge; the verdict itself stands
            log.warning("canary report not written: %s", exc)
            self.canary_report = None
        return ok, note

    def _canary_run(self, repo: Path, product: str) -> tuple[bool, str, dict[str, Any]]:
        """The canary cycle itself: (passed, note, facts for the report: started, rc, phases, artefacts)."""
        facts: dict[str, Any] = {"started": utcnow(), "rc": None, "phases": [], "artefacts": []}
        cyc = f"{self.cycle_id}-canary"
        root = self.st.data_dir / "canary" / cyc
        try:
            src = next(p for p in self.st.product_dirs() if p.name == product)
        except StopIteration:
            return False, f"canary product {product!r} not found", facts
        if root.exists():
            shutil.rmtree(root)
        (root / "products").mkdir(parents=True)
        (root / "data").mkdir()
        from . import locks
        # the state is copied while the canary product's own cycle is not writing it (it may run in another process, F17)
        own = product == self.p.slug                # then this very cycle holds the lock
        with locks.product_cycle(self.st, product, note=f"canary state copy {cyc}", wait_s=0.0 if own else locks.cfg(self.st)["canary_state_wait_s"]) as quiet:
            if not quiet and not own:
                log.warning("canary: the cycle of %s is still running; its state is copied as it is", product)
            shutil.copytree(src, root / "products" / product, ignore=shutil.ignore_patterns("*.lock", "work", "runs"))
        before = _canary_snapshot(root / "products" / product)
        for name in ("team.yaml", "DEPUTY.md"):
            if (self.st.root / name).exists():
                shutil.copy2(self.st.root / name, root / name)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TELEGRAM_", "BLUESKY_", "DEVTO_", "MASTODON_", "THREADS_", "X_"))}
        env.update({"PYTHONPATH": str(repo), "TEAM_ROOT": str(root), "TEAM_CONFIG": str(root / "team.yaml"), "TEAM_PUBLISH_DRY_RUN": "1"})
        try:
            cp = subprocess.run([sys.executable, "-m", "team.cli", "cycle", "--product", product, "--cycle", cyc, "--dry-run"], cwd=str(repo),
                                env=env, capture_output=True, text=True, timeout=600)
        except subprocess.TimeoutExpired:
            shutil.rmtree(root, ignore_errors=True)
            return False, "canary timed out", facts
        try:
            artefacts = self._canary_artefacts(root / "products" / product, before)
        finally:
            shutil.rmtree(root, ignore_errors=True)
        out = (cp.stdout + cp.stderr)
        facts.update(rc=cp.returncode, artefacts=artefacts)
        if cp.returncode != 0 or "Traceback" in out:
            return False, f"rc={cp.returncode} " + out[-800:], facts
        m = re.search(r"phases \[([^\]]*)\]", out)
        phases = [x.strip(" '") for x in m.group(1).split(",")] if m else []
        facts["phases"] = phases
        missing = [ph for ph in PHASES if ph not in phases]
        if missing:
            return False, f"phases missing: {missing}; " + out[-500:], facts
        # only a real phase failure counts: the event the cycle writes, or the log line of a phase that raised.
        # (12:07: a dry-run warning "deputy run failed: no run" matched the old substring check and failed PR #32 falsely)
        if "phase.error" in out or re.search(r"phase \w+ failed", out):
            return False, "phase error: " + out[-800:], facts
        # T-0165 (voice:2026-11-18:P1): a cycle that merely ended is not enough; it must have produced a real result
        if not artefacts:
            note = f"{CANARY_EMPTY_REASON}: cycle {cyc} of {product} ended, but wrote no non-empty report or task result"
            try:
                self.store.event("canary.empty", product, "dispatcher", {"text": note})
            except Exception as exc:  # recording must never mask the verdict
                log.warning("could not record canary.empty: %s", exc)
            return False, note, facts
        return True, f"dry-run cycle {cyc} of {product} on a state copy: all phases, {len(artefacts)} result artefact(s)", facts

    def instruction_diff(self, repo: Path, path: str) -> tuple[str, str]:
        """(«было», «стало») of an instruction file the candidate branch changes: the removed and the added lines of its
        diff against the base branch (the whole new file when it did not exist)."""
        ref = f"origin/{self.p.repo_branch}" if gitops.has_remote(repo) else self.p.repo_branch
        diff = gitops.git(repo, "diff", "-U0", f"{ref}...HEAD", "--", path, check=False)
        was = [ln[1:] for ln in diff.splitlines() if ln.startswith("-") and not ln.startswith("---")]
        becomes = [ln[1:] for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
        return "\n".join(was), "\n".join(becomes)

    def keep_lessons(self, lessons: list[str]) -> None:
        """The editor's lessons. `framework.instructions.owner_only` (rework slice 8): a lesson is an instruction the role
        writes for itself, so it is kept as a proposal for the owner's weekly list and does not take effect; off — it is
        appended to the product's editorial-lessons.md, as before."""
        from . import editorial, instructions as instructions_mod
        if not instructions_mod.settings(self.st)["owner_only"]:
            editorial.add_lessons(self.p, lessons, "editor")
            return
        for ls in lessons:
            if str(ls).strip() and not editorial.is_label_lesson(str(ls)):
                instructions_mod.propose(self.st, source="editor", file=f"products/{self.p.slug}/{editorial.LESSONS_FILE}", was="",
                                         becomes=str(ls).strip(), why="the editor's lesson after a review", product=self.p.slug)

    def protected_functions_touched(self, repo: Path) -> list[str]:
        """`path:function` of the protected functions (the canary, the merge gate: team/canary.py PROTECTED_FUNCTIONS,
        team.yaml `framework.protected_functions`) whose text the candidate branch changes against the base branch."""
        fw = dict(self.st.raw.get("framework") or {})
        prot = fw.get("protected_functions") if isinstance(fw.get("protected_functions"), dict) else canary_mod.PROTECTED_FUNCTIONS
        ref = f"origin/{self.p.repo_branch}" if gitops.has_remote(repo) else self.p.repo_branch
        base_ref = gitops.git(repo, "merge-base", ref, "HEAD", check=False).strip() or ref

        def text(rev: str, path: str) -> str | None:
            try:
                return gitops.git(repo, "show", f"{rev}:{path}")
            except gitops.GitError:
                return None
        return canary_mod.protected_functions_changed({p: text(base_ref, p) for p in prot}, {p: text("HEAD", p) for p in prot}, prot)

    def tests_guard(self, repo: Path, tests_changed: list[str]) -> str:
        """`framework.guard.tests_strict` (owner 26.11: «новые тесты сливаются сами; изменение и удаление существующих тестов
        и кода пробного прогона ждёт владельца»): "" when the change only adds — new files, new lines under tests/ — else
        one line saying what waits for the owner. A `tests-change-reason` line does not replace him here."""
        if tests_changed:
            return f"existing tests changed or deleted: {', '.join(tests_changed[:5])}"
        funcs = self.protected_functions_touched(repo)
        if funcs:
            return f"canary code changed: {', '.join(funcs[:5])}"
        return ""

    def tell_owner(self, text: str) -> None:
        """One line to the owner's ops chat (the bot of the 12-hour report); never raises, silent without its settings."""
        line = " ".join(str(text).split())[:600]
        try:
            from . import billing
            if not self.dry_run:
                billing.owner_notify()(line)
            self.store.event("owner.told", self.p.slug, "dispatcher", {"text": line[:300]})
        except Exception as exc:  # noqa: BLE001
            log.warning("%s: could not tell the owner: %s", self.p.slug, str(exc)[:200])

    @staticmethod
    def _canary_artefacts(pdir: Path, before: dict[str, str]) -> list[str]:
        """Non-empty report / task-result files that the canary cycle created or changed in the state copy."""
        return [k for k, v in _canary_snapshot(pdir).items() if before.get(k) != v]

    def check_pull_requests(self) -> None:
        for t in self.store.tasks(["waiting_owner"]):
            url = t.get("pr_url")
            if not url or self.dry_run:
                continue
            try:
                state = gitops.pull_request_state(url)
            except gitops.GitError as exc:
                log.warning("%s: PR state of %s: %s", self.p.slug, url, exc)
                continue
            if state == "merged":
                self.store.transition(t["id"], "accepted", "owner", f"pull request merged {url}", force=True, accepted_at=utcnow())
                self.store.transition(t["id"], "done", "dispatcher", "merged by the owner; framework tasks are not measured", force=True)
            elif state == "closed":
                self.store.transition(t["id"], "rejected", "owner", f"pull request closed without merge {url}", force=True)

    def exec_marketer(self, t: dict[str, Any], run_id: str) -> bool:
        channels = self.p.raw.get("channels") or {}
        if not channels:
            self.store.transition(t["id"], "blocked", "dispatcher", "no channels configured in product.yaml", force=True)
            return True
        work = self.p.work_dir / self.cycle_id / f"mkt-{t['id']}"
        if work.exists():
            shutil.rmtree(work)
        work.mkdir(parents=True)
        ledger = self.run_dir / f"mkt-{t['id']}" / "ledger.jsonl"
        from . import editorial
        lessons = editorial.read_lessons(self.p)
        memory = prompts.marketing_memory(self.p, self.store, caps=self.channel_caps())      # posts of the week, visits by channel, feedback, the plan
        if is_plan_task(t):
            return self.exec_marketing_plan(t, run_id, work, channels, lessons, memory)
        series = editorial.series_mode(self.st, t)                 # owner 04.11: the daily series is edited very critically
        if series:
            lessons = [f"SERIES RUBRIC (binding, the editor rejects any draft that breaks it):\n{series['rubric']}"] + lessons
        prompt = prompts.marketer_prompt(self.p, t, channels, t.get("results") or [], lessons=lessons, memory=memory)
        disc = self.st.publish.get("disclosure", "")
        disc_map = disc if isinstance(disc, dict) else {"default": str(disc)}
        drafts_dir = work / "drafts"
        env = {"TEAM_PUBLISH_LEDGER": str(ledger), "TEAM_PUBLISH_DISCLOSURES": json.dumps(disc_map, ensure_ascii=False),
               "TEAM_PUBLISH_MAX_PER_DAY": str(self.st.publish.get("max_posts_per_channel_per_day", 2)),
               "TEAM_PUBLISH_PRODUCT": self.p.slug, "TEAM_PUBLISH_COUNTS": json.dumps({c: self.store.posts_today(c) for c in channels}),
               "TEAM_PUBLISH_CAPS": json.dumps(self.channel_caps() or {}),
               "TEAM_PUBLISH_COUNTS_WEEK": json.dumps({c: publish.week_count(self.store, c) for c in channels}),
               "TEAM_PUBLISH_REPLY_COUNTS": json.dumps({c: self.store.posts_today(c + publish.REPLY_SUFFIX) for c in channels}),
               "TEAM_PUBLISH_DRAFT_DIR": str(drafts_dir),
               **({"TEAM_PUBLISH_DRY_RUN": "1"} if self.st.publish.get("dry_run") else {})}
        mkt_tools = ["Bash(team-publish *)", "Bash(team-publish:*)", "Bash(team-fetch *)", "Bash(team-fetch:*)", "Read", "Write"]
        rr = self.role_run("marketer", prompt, "task-result", cwd=work, label=f"mkt-{t['id']}", cap=float(series["marketer_cap"]) if series else 1.0,
                           env_extra=env, allowed_tools=mkt_tools, model=series["marketer_model"] if series else None)
        posted, editor_summary = 0, ""
        if rr is not None and rr.ok and rr.structured and self.runner is not None:
            posted, editor_summary = self.editorial_loop(t, work, drafts_dir, channels, env, mkt_tools, lessons)
        if rr is None or not (rr.ok and rr.structured):
            self.store.transition(t["id"], "ready" if posted == 0 else "accepted", "dispatcher", f"run failed: {rr.error if rr else 'no run'}; posted {posted}", force=True, assignee_run=None)
            return True
        res = rr.structured
        res["run_id"] = run_id
        res["posted"] = posted
        if editor_summary:
            res["editor"] = editor_summary[:600]
        self.store.add_result(t["id"], res)
        if res.get("status") in ("blocked", NEEDS_CONTEXT) or posted == 0:
            why = str(res.get("question") or f"nothing was posted: {res.get('summary', '')}")
            if editor_summary:
                why = f"editor: {editor_summary} / marketer: {res.get('summary', '')}"
            self.store.ask(from_="marketer", to="po", question=why[:1200], task_id=t["id"])
            return True
        self.store.transition(t["id"], "accepted", "dispatcher", f"posted {posted} (editor-approved)", force=True, accepted_at=utcnow())
        return True

    def channel_caps(self) -> dict:
        """Owner's per-channel caps: `publish.channel_caps` in team.yaml, overridden per channel by the product's own
        `channel_caps` (e.g. Luz promises a daily Telegram post on its site, so its Telegram is not capped weekly)."""
        caps = {k: dict(v or {}) for k, v in (self.st.publish.get("channel_caps") or {}).items()}
        for k, v in (self.p.raw.get("channel_caps") or {}).items():
            caps[k] = dict(v or {})
        return caps

    def exec_marketing_plan(self, t: dict[str, Any], run_id: str, work: Path, channels: dict[str, Any], lessons: list[str],
                            memory: dict[str, Any]) -> bool:
        """A `plan: true` marketing task (03.11: the marketer was reactive — one task, one post, no memory, no plan): the
        marketer writes `marketing-plan.md` (7 days of slots per channel, rubrics, goals, what to drop) in its work
        directory; the dispatcher copies it to products/<slug>/ and accepts the task by the file. No post is expected,
        so `posted == 0` is the norm here and the PO is asked only when no plan was written."""
        prompt = prompts.marketing_plan_prompt(self.p, t, channels, lessons=lessons, memory=memory)
        tools = ["Bash(team-fetch *)", "Bash(team-fetch:*)", "Read", "Write"]
        rr = self.role_run("marketer", prompt, "task-result", cwd=work, label=f"plan-{t['id']}", cap=1.0, allowed_tools=tools, max_turns=30)
        if rr is None or not (rr.ok and rr.structured):
            self.store.transition(t["id"], "ready", "dispatcher", f"run failed: {rr.error if rr else 'no run'}", force=True, assignee_run=None)
            return True
        res = rr.structured
        res["run_id"] = run_id
        res["posted"] = 0
        src = work / prompts.MARKETING_PLAN
        body = src.read_text(encoding="utf-8").strip() if src.exists() else ""
        if res.get("status") in ("blocked", NEEDS_CONTEXT) or len(body) < MIN_PLAN_CHARS:
            self.store.add_result(t["id"], res)
            why = str(res.get("question") or f"no usable {prompts.MARKETING_PLAN} written ({len(body)} chars): {res.get('summary', '')}")
            self.store.ask(from_="marketer", to="po", question=why[:1200], task_id=t["id"])
            return True
        dst = prompts.plan_path(self.p)
        dst.write_text(f"<!-- marketing plan · task {t['id']} · written {utcnow()} by the marketer; the PO cuts it into post tasks "
                       f"with not_before; a new plan task replaces it after {prompts.PLAN_MAX_AGE_DAYS} days -->\n{body}\n", encoding="utf-8")
        res["plan_file"] = str(dst)
        self.store.add_result(t["id"], res)
        self.store.event("marketing.plan", t["id"], "marketer", {"chars": len(body), "file": dst.name})
        self.store.transition(t["id"], "accepted", "dispatcher", f"marketing plan written ({len(body)} chars); no post expected",
                              force=True, accepted_at=utcnow())
        return True

    def editorial_loop(self, t: dict[str, Any], work: Path, drafts_dir: Path, channels: dict[str, Any], env: dict[str, str],
                       mkt_tools: list[str], lessons: list[str]) -> tuple[int, str]:
        """draft → editor → (one revision by the marketer) → editor → publish approved. Returns (posted, editor summary)."""
        from . import editorial
        drafts = self._load_drafts(drafts_dir)
        if not drafts:
            return 0, ""
        _, _, recent_issues = editorial.rolling(self.st, self.p.slug)
        verdicts: dict[str, dict[str, Any]] = {}
        summary = ""
        prev_issues: list[str] = []
        series = editorial.series_mode(self.st, t)
        max_rounds = int(series["rounds"]) if series else 2
        for round_no in range(1, max_rounds + 1):
            prompt = editorial.editor_prompt(self.p, t, drafts, lessons, recent_issues, round_no, prev_issues or None, series=series)
            ework = work / f"editor-{round_no}"
            ework.mkdir(parents=True, exist_ok=True)
            rr = self.role_run("editor", prompt, "editor-review", cwd=ework, label=f"editor-{t['id']}-{round_no}",
                               cap=float(series["editor_cap"]) if series else 0.5, max_turns=30 if series else 16,
                               model=series["editor_model"] if series else None)
            if rr is None or not (rr.ok and rr.structured):
                log.warning("%s: editor run failed in round %d; drafts not published", self.p.slug, round_no)
                return 0, f"editor run failed in round {round_no}"
            rev = rr.structured
            summary = str(rev.get("summary") or "")
            verdicts = {str(r.get("draft")): r for r in rev.get("reviews") or []}
            if series:                                            # the bar is enforced in code, not only asked for
                verdicts = {n: editorial.enforce_series_bar(r, series, last_round=round_no == max_rounds) for n, r in verdicts.items()}
            new_lessons = [ls for r in verdicts.values() for ls in (r.get("lessons") or [])][: editorial.MAX_LESSONS_PER_REVIEW]
            if new_lessons:
                self.keep_lessons(new_lessons)
            revise = [(n, r) for n, r in verdicts.items() if r.get("verdict") == "revise"]
            final = round_no == max_rounds or not revise
            for name, d in drafts:
                r = verdicts.get(name) or {"verdict": "reject", "scores": {}, "issues": ["no verdict from the editor"]}
                editorial.record_score(self.st, {"product": self.p.slug, "task": t["id"], "channel": d.get("channel"), "round": round_no,
                                                 "verdict": r.get("verdict"), "scores": r.get("scores") or {}, "mean": editorial.mean_score(r.get("scores") or {}),
                                                 "issues": r.get("issues") or [], "final": final or r.get("verdict") != "revise"})
            self.store.event("editorial", t["id"], "editor", {"round": round_no, "verdicts": {n: r.get("verdict") for n, r in verdicts.items()}, "summary": summary[:200]})
            if final:
                break
            prev_issues = [i for _, r in revise for i in (r.get("issues") or [])]
            notes = [{"draft": n, "issues": r.get("issues"), "scores": r.get("scores")} for n, r in revise]
            drafts_dir2 = work / f"drafts-{round_no + 1}"
            prompt2 = prompts.marketer_prompt(self.p, t, channels, [], lessons=lessons if series else editorial.read_lessons(self.p),
                                              editor_notes=notes, memory=prompts.marketing_memory(self.p, self.store, caps=self.channel_caps()))
            rr2 = self.role_run("marketer", prompt2, "task-result", cwd=work, label=f"mkt-{t['id']}-rev{round_no}",
                                cap=float(series["marketer_cap"]) if series else 1.0,
                                env_extra={**env, "TEAM_PUBLISH_DRAFT_DIR": str(drafts_dir2)}, allowed_tools=mkt_tools,
                                model=series["marketer_model"] if series else None)
            drafts2 = self._load_drafts(drafts_dir2) if rr2 is not None else []
            if not drafts2:
                return 0, summary or "marketer produced no revised drafts"
            approved_r1 = [(n, d) for n, d in drafts if (verdicts.get(n) or {}).get("verdict") == "approve"]
            drafts = approved_r1 + drafts2 if approved_r1 else drafts2
        posted, errors = 0, []
        for name, d in drafts:
            r = verdicts.get(name) or {}
            if r.get("verdict") != "approve":
                continue
            text = str(r.get("final_text") or "").strip() or None
            res = publish.publish_draft(Path(d["_path"]), text=text, dry_run=bool(self.st.publish.get("dry_run")))
            if res.ok and not res.dry_run:
                self.store.record_post(str(res.channel) + (publish.REPLY_SUFFIX if d.get("reply_to") else ""), str(res.post_id or ""), str(res.url or ""), t["id"], text=text or str(d.get("text") or ""))
                posted += 1
            elif not res.ok:
                self.store.event("post.error", t["id"], "dispatcher", {"channel": d.get("channel"), "error": str(res.error)[:200]})
                errors.append(f"{d.get('channel')}: {str(res.error)[:160]}")
        if editorial.degrading(self.st, self.p.slug):
            m, n, top = editorial.rolling(self.st, self.p.slug)
            self.store.add_observation({"title": f"Editorial quality falling: mean {m}/5 over the last {n} posts", "classification": "need_hypothesis",
                                        "source": "editor", "url": self.p.site_base, "actual": "; ".join(top)[:400], "expected": f"≥ {editorial.DEGRADE_BELOW}",
                                        "fingerprint": fingerprint("editor", "degrading", self.p.slug, _now().strftime("%Y-%m-%d"))})
        if errors:  # 07.11 T-0057: the PO saw only the marketer's "dry-run" and closed the task; the real send errors go first
            summary = f"publish failed on the real send (not dry-run): {'; '.join(errors)} / {summary}"
        return posted, summary

    @staticmethod
    def _load_drafts(dir_: Path) -> list[tuple[str, dict[str, Any]]]:
        out = []
        for p in sorted(dir_.glob("*.json")) if dir_.exists() else []:
            try:
                d = publish.load_draft(p)
            except (json.JSONDecodeError, OSError):
                continue
            d["_path"] = str(p)
            out.append((p.name, d))
        return out

    def exec_analyst_task(self, t: dict[str, Any], run_id: str) -> bool:
        """An analyst task. Owner 28.11: a task may carry a `data_request` (phrases × locations, competitor domains) — the
        dispatcher fetches it from DataForSEO / Bing itself (team/keywords.py, the role never sees a key or the network)
        and gives the tables to the analyst; the analyst may answer with a `data_request` of its own, fetched and run
        again (`keywords.max_rounds`). `files` it returns under `keywords.outputs` are committed to the repository.
        A report that says the work was not done (status, the usual words, or no file the task names) is not `done`:
        the task is blocked with a question (27.11: T-0068, T-0084, T-0085, T-0087 were closed without data)."""
        kw = keywords.settings(self.p.raw)
        rounds, data_md, fetched = 0, "", None
        question = f"Task {t['id']}: {t.get('problem')}\nScope: {t.get('scope')}"
        if t.get("acceptance"):
            question += "\nAcceptance:\n" + "\n".join(f"- {a}" for a in t.get("acceptance") or [])
        while True:
            if t.get("data_request") and kw["enabled"]:
                fetched = self.fetch_task_data(t, kw)
                if fetched.get("refused") and not keywords.has_data(fetched):
                    reason = str(fetched["refused"])
                    self.store.add_result(t["id"], {"run_id": run_id, "status": "blocked", "summary": f"keyword data not fetched: {reason}"[:1200]})
                    self.store.transition(t["id"], "blocked", "dispatcher", f"keyword data refused: {reason}"[:300], force=True, assignee_run=None)
                    self.store.ask(from_="dispatcher", to="owner", task_id=t["id"], blocks=[t["id"]],
                                   question=f"Task {t['id']}: the dispatcher did not buy its keyword data: {reason}. Raise "
                                            "keywords.dataforseo_cap_usd in product.yaml (or top up the account), or narrow the task's "
                                            "data_request, then answer this question."[:1500])
                    return True
                data_md = (self.p.dir / "metrics" / "keywords" / f"{t['id']}-{fetched['key']}.md").read_text(encoding="utf-8")
            extra = prompts.analyst_task_block(t, kw, data_md=data_md, rounds_left=int(kw["max_rounds"]) - rounds,
                                               spent=self.store.api_spent("dataforseo"))
            label = f"an-{t['id']}" if not rounds else f"an-{t['id']}-r{rounds}"
            rr = self.analyst_run(label=label, question=question + extra, cap=float(kw["analyst_cap_usd"]))
            if rr is None or not (rr.ok and rr.structured):
                self.store.transition(t["id"], "ready", "dispatcher", "analyst run failed", force=True, assignee_run=None)
                return True
            rep = rr.structured
            new_req = rep.get("data_request")
            if new_req and kw["enabled"] and rounds < int(kw["max_rounds"]):
                norm, _ = keywords.normalize(new_req, kw)
                cur = keywords.normalize(t.get("data_request"), kw)[0] if t.get("data_request") else None
                if norm != cur and (norm["keywords"] or norm["competitors"]):
                    t = self.store.task(t["id"]) or t
                    t["data_request"] = new_req
                    self.store.save_task(t)
                    self.store.event("analyst.data_request", t["id"], "analyst", {"keywords": len(norm["keywords"]), "locations": norm["locations"],
                                                                                 "sources": norm["sources"], "competitors": norm["competitors"]})
                    rounds += 1
                    continue
            break
        summary = str(rep.get("summary_md", ""))
        files, refused = analyst_files(rep, kw)
        if refused:
            self.store.event("analyst.files_refused", t["id"], "dispatcher", {"paths": refused, "allowed": kw["outputs"]})
        why = analyst_not_done(rep, t, kw, files, kw_enabled=kw["enabled"])
        if why is None and is_stub_result(summary) and not files:
            # a stub ("duplicate call; see the previous report") must not close the task (release-radar T-0029, 03.11)
            self.store.add_result(t["id"], {"run_id": run_id, "status": "blocked", "summary": summary[:1200]})
            self.store.transition(t["id"], "blocked", "dispatcher", "analyst returned a stub, not a measurement", force=True, assignee_run=None)
            self.store.ask(from_="analyst", to="po", question=f"Task {t['id']}: the analyst returned a stub instead of a measurement "
                           f"({_short_text(summary, 160)}). Re-state the question with the data field it needs, or close the task.",
                           task_id=t["id"], blocks=[t["id"]])
            return True
        if why is not None:
            self.store.add_result(t["id"], {"run_id": run_id, "status": "blocked", "summary": summary[:1200],
                                            "missing": [str(m)[:300] for m in rep.get("missing") or []][:8]})
            self.store.transition(t["id"], "blocked", "dispatcher", f"analyst did not deliver: {why}"[:300], force=True, assignee_run=None)
            hint = ("Keyword data is off for this product (product.yaml `keywords.enabled`): the owner turns it on, or re-state the task "
                    "without it." if not kw["enabled"] else
                    "Answer what it lacks, or give the task a `data_request` (phrases × locations, or competitor domains), or close it.")
            self.store.ask(from_="analyst", to="po", task_id=t["id"], blocks=[t["id"]],
                           question=f"Task {t['id']}: the analyst did not deliver — {why}. {hint}"[:1500])
            return True
        result = {"run_id": run_id, "status": "done", "summary": summary[:1200], "changes": [f["path"] for f in files]}
        if fetched:
            result["data"] = {"key": fetched["key"], "spent_usd": fetched.get("spent_usd", 0.0), "errors": len(fetched.get("errors") or [])}
        if not files:
            self.store.add_result(t["id"], result)
            self.store.transition(t["id"], "done", "dispatcher", "measurement delivered", force=True)
            return True
        return self.land_analyst_files(t, files, result, run_id)

    def fetch_task_data(self, t: dict[str, Any], kw: dict[str, Any]) -> dict[str, Any]:
        """The task's `data_request`, fetched by the dispatcher (team/keywords.py); traced on the task as `data`."""
        req, notes = keywords.normalize(t.get("data_request"), kw)
        for n in notes:
            log.info("%s: %s data request: %s", self.p.slug, t["id"], n)
        res = keywords.fetch(req, kw, out_dir=self.p.dir / "metrics" / "keywords", store=self.store, task_id=t["id"])
        res["errors"] = [{"what": "request", "error": n} for n in notes] + list(res.get("errors") or [])
        if notes:
            (self.p.dir / "metrics" / "keywords" / f"{t['id']}-{res['key']}.md").write_text(keywords.to_md(res, kw), encoding="utf-8")
        self.store.event("keywords.fetched", t["id"], "dispatcher", {"key": res["key"], "spent_usd": res.get("spent_usd"),
                                                                     "errors": len(res["errors"]), "refused": res.get("refused")})
        t2 = self.store.task(t["id"]) or t
        t2["data"] = {"key": res["key"], "file": f"metrics/keywords/{t['id']}-{res['key']}.md", "spent_usd": res.get("spent_usd"),
                      "refused": res.get("refused"), "fetched": res["generated"]}
        self.store.save_task(t2)
        t.update(data=t2["data"])
        return res

    def land_analyst_files(self, t: dict[str, Any], files: list[dict[str, Any]], result: dict[str, Any], run_id: str) -> bool:
        """The analyst's documents (`keywords.outputs`, e.g. seo/keyword-map.md) on the task branch, merged like the game
        designer's; without a repository they go to the product folder. The task is `done` once they landed."""
        repo = self.p.repo_dir
        with self.repo_lock:
            if self.p.repo_url:
                gitops.ensure_clone(repo, self.p.repo_url, self.p.repo_branch)
            has_repo = (repo / ".git").exists() or self.ensure_local_repo()
        names = ", ".join(f["path"] for f in files)[:200]
        if not has_repo:
            for f in files:
                p = self.p.dir / f["path"]
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(str(f.get("content") or ""), encoding="utf-8")
            self.store.add_result(t["id"], result)
            self.store.transition(t["id"], "done", "dispatcher", f"analyst files written to the product folder: {names}", force=True)
            return True
        with self.repo_lock:
            gitops.park_on_base(repo, self.p.repo_branch)
            wt, branch = self.task_checkout(t)
            for f in files:
                p = wt / f["path"]
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(str(f.get("content") or ""), encoding="utf-8")
            gitops.git(wt, "add", "-A")
            gitops.git(wt, "commit", "-q", "--allow-empty", "-m", f"{t['id']}: analyst — {names[:120]}")
            result["branch"] = branch
            try:
                sha = gitops.merge_and_push(repo, t["id"], self.p.repo_branch, worktree=wt)
            except gitops.MergeConflict as exc:
                gitops.remove_task_worktree(repo, wt, t["id"], delete_branch=True)
                self.store.add_result(t["id"], {**result, "status": "error"})
                self.merge_conflict_back(t, exc, "analyst", run_id, rerun=True)
                return True
            except gitops.GitError as exc:
                self.store.add_result(t["id"], {**result, "status": "error"})
                self.store.transition(t["id"], "blocked", "dispatcher", f"merge/push failed: {gitops.redact(str(exc))[:300]}", force=True)
                return True
        self.store.add_result(t["id"], {**result, "commit": sha})
        self.store.transition(t["id"], "done", "dispatcher", f"measurement delivered; {names} merged {sha[:10]}", force=True,
                              released_sha=sha, released_at=utcnow())
        return True

    # measure: daily analyst ---------------------------------------------------------------------------

    def balance_check(self) -> list[str]:
        """Automatic balance reading (owner 21.11, team/balance.py): every option of the metrics' optional `balance` block
        whose win rate left the product's band with enough picks becomes ONE observation of class `balance` for the PO. The
        same option of the same tables version is not raised again for `balance.reraise_h` hours. No block → nothing."""
        data = prompts.latest_metrics(self.p)
        days = (data or {}).get("days") or {}
        if not balance.has_block(days):
            log.debug("%s: balance check skipped: the metrics carry no balance block", self.p.slug)
            return []
        cfg = balance.settings(self.p.raw)
        found = balance.findings(days, cfg)
        cards = balance.observation_cards(found, self.store.observations(), cfg, now=_now(), url=self.p.site_base,
                                          run_id=f"{self.cycle_id}-balance")
        log.info("%s: balance check: band %s, min picks %d — %d option(s) out of band, %d new observation(s)%s", self.p.slug, cfg.band,
                 cfg.min_picks, len(found), len(cards), " [dry-run: not written]" if self.dry_run and cards else "")
        if self.dry_run:
            return []
        return [self.store.add_observation(c)["id"] for c in cards]

    def phase_measure(self) -> None:
        try:
            self.balance_check()                  # every cycle, no model run: an overpowered option does not wait for the analyst's slot
        except Exception as exc:  # noqa: BLE001 — a malformed balance block must not cost the product its measure phase
            log.exception("%s: balance check failed: %s", self.p.slug, exc)
        by_day = self.p.measure_cfg["by_day"]           # rework slice 11: off by default
        try:
            self.measure_with_analyst(by_day)
        finally:
            if by_day:
                self.close_unmeasured()               # whatever happened to the analyst above; after it, so its effects are kept

    def measure_with_analyst(self, by_day: bool) -> None:
        """The analyst's run of this window and what it says about the accepted tasks."""
        day = _now().strftime("%Y-%m-%d")
        every = self.cycle_hours("measure_every_h", 24)
        slot = _now().hour // max(1, every)
        marker = self.p.dir / "digests" / (f"analyst-{day}.md" if every >= 24 else f"analyst-{day}-{slot:02d}.md")
        if marker.exists():
            return
        if not list((self.p.dir / "metrics").glob("*.json")):
            return
        if by_day and not self.analyst_due():
            return                                    # this window's run already failed: the next window tries once more
        rr = self.analyst_run(label="analyst")
        if rr is None or not (rr.ok and rr.structured):
            if by_day and rr is not None:
                self.analyst_failed_marker().write_text(utcnow(), encoding="utf-8")
                self.store.event(ANALYST_FAILED_EVENT, self.cycle_id, "dispatcher", {"error": str(rr.error or "")[:200], "cost": rr.cost_usd})
                log.warning("%s: the analyst's run failed (%s): not repeated in this window (every %d h)", self.p.slug, rr.error, every)
            return
        res = rr.structured
        marker.write_text(f"# Analyst {day}\n\n{res.get('summary_md', '')}\n\n```yaml\n{yaml.safe_dump({k: res.get(k) for k in ('task_effects', 'goal_status') if res.get(k)}, allow_unicode=True, sort_keys=False)}```\n", encoding="utf-8")
        for o in res.get("observations") or []:
            self.store.add_observation({**o, "source": "analyst", "run_id": f"{self.cycle_id}-analyst",
                                        "fingerprint": fingerprint("analyst", o.get("classification", ""), o.get("url", ""), o.get("title", ""))})
        effects = {e.get("task_id"): e for e in res.get("task_effects") or []}      # optional; not asked for with `by_day`
        after = timedelta(hours=self.cycle_hours("measure_after_h", 24))
        for t in self.not_held(self.store.tasks(["accepted"])):
            acc = accepted_moment(t)
            # by day: only a task the analyst did name is closed here with its effect; the rest is `close_unmeasured`'s
            if (t["id"] in effects) if by_day else (acc and _now() - acc >= after):
                e = effects.get(t["id"], {})
                self.store.transition(t["id"], "measured", "analyst", f"effect: {e.get('effect', 'insufficient_data')} — {str(e.get('evidence') or '')[:200]}", effect=e.get("effect", "insufficient_data"))
                self.store.transition(t["id"], "done", "dispatcher", "measured")

    def cycle_hours(self, key: str, default: int) -> int:
        """A whole number of hours from `cycle.<key>`: this product's product.yaml first, then team.yaml (before 26.11 only
        team.yaml was read, so a product could not have its own measure cadence)."""
        own = self.p.raw.get("cycle")
        for src in (own if isinstance(own, dict) else {}, self.st.cycle):
            v = src.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
                return int(v)
        return int(default)

    def analyst_failed_marker(self) -> Path:
        every = self.cycle_hours("measure_every_h", 24)
        return self.p.dir / "digests" / f".analyst-failed-{_now().strftime('%Y-%m-%d')}-{_now().hour // max(1, every):02d}"

    def analyst_due(self, now: datetime | None = None) -> bool:
        """`cycle.measure.by_day`: False when the analyst's run of this window (`measure_every_h`) already failed — a run
        that ends at its cap would otherwise burn the cap in every cycle (ai-battles 26.11: four times in a row)."""
        if now is None:
            return not self.analyst_failed_marker().exists()
        every = self.cycle_hours("measure_every_h", 24)
        return not (self.p.dir / "digests" / f".analyst-failed-{now.strftime('%Y-%m-%d')}-{now.hour // max(1, every):02d}").exists()

    def close_unmeasured(self) -> list[str]:
        """`cycle.measure.by_day`: closing a task does not depend on the analyst. A task with no user metric of its own
        (`needs_measure`) goes `accepted → done` at once, effect `not_applicable`; any other task accepted more than
        `measure_after_h` ago goes to `done` with `not_measured` (it runs after the analyst of the cycle, so an
        effect the analyst did name is kept). A task that waits for its deploy is left alone. Returns the ids closed."""
        after = timedelta(hours=self.cycle_hours("measure_after_h", 24))
        closed: list[str] = []
        for t in self.not_held(self.store.tasks(["accepted"])):
            if t.get(DEPLOY_PENDING) or self.lanes.busy(t["id"]):
                continue
            acc = accepted_moment(t)
            if not needs_measure(t):
                effect, note = "not_applicable", "no user metric of its own: closed without a measurement"
            elif acc and _now() - acc >= after:
                effect, note = "not_measured", f"accepted more than {int(after.total_seconds() // 3600)} h ago and no measurement named it"
            else:
                continue
            self.store.transition(t["id"], "done", "dispatcher", note, force=True, effect=effect)
            closed.append(t["id"])
        if closed:
            self.store.event(UNMEASURED_CLOSED_EVENT, self.cycle_id, "dispatcher", {"n": len(closed), "ids": closed[:40]})
            log.info("%s: %d accepted task(s) closed without waiting for the analyst", self.p.slug, len(closed))
        return closed

    # geo: weekly control questions to AI search -------------------------------------------------

    def phase_geo(self) -> None:
        if not self.p.gate_open("geo"):
            return
        every_h = int(self.st.cycle.get("geo_every_h", 168))
        if every_h <= 0:
            return                                # 0 = off, as `voice_every_h: 0` (after the race: the trial run of B, 08.12)
        last = sorted((self.p.dir / "metrics").glob("geo-*.json"))
        if last:
            prev = parse_ts(json.loads(last[-1].read_text(encoding="utf-8")).get("generated") or "")
            if prev and _now() - prev < timedelta(hours=every_h):
                return
        qs = geo.queries_for(self.p.raw)
        if not qs:
            return
        prompt = geo.build_prompt(str(self.p.raw.get("name") or self.p.slug), self.p.site_base, qs, geo.audience_section(self.p.vision()))
        rr = self.role_run("geo-probe", prompt, "geo-report", cwd=self.p.work_dir / self.cycle_id / "geo", label="geo", cap=1.5,
                           allowed_tools=["WebSearch", "WebFetch"], max_turns=40)
        if rr is None or not (rr.ok and rr.structured):
            return
        day = _now().strftime("%Y-%m-%d")
        m = geo.to_metrics(rr.structured, day)
        m["generated"] = utcnow()
        (self.p.dir / "metrics" / f"geo-{day}.json").write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
        (self.p.dir / "digests" / f"geo-{day}.md").write_text(
            f"# GEO probe {day}\n\n{rr.structured.get('summary_md', '')}\n\n```yaml\n{yaml.safe_dump(m, allow_unicode=True, sort_keys=False)}```\n", encoding="utf-8")
        for card in geo.to_observations(rr.structured, self.p.slug):
            self.store.add_observation({**card, "run_id": f"{self.cycle_id}-geo"})

    # voice: weekly voice-of-user research ---------------------------------------------------------

    def phase_voice(self) -> None:
        if not self.p.gate_open("voice"):
            return
        if not voice.due(self.p.dir, int(self.st.cycle.get("voice_every_h", voice.EVERY_H_DEFAULT)), _now()):
            return
        if self.runner is None or self.dry_run or not voice.claim_cycle(self.st.data_dir, self.cycle_id):
            return
        voice.mark_attempt(self.p.dir, _now())
        prompt = voice.build_prompt(str(self.p.raw.get("name") or self.p.slug), self.p.site_base, self.p.vision(),
                                    voice.topics_for(self.p.raw), voice.latest(self.p.dir))
        rr = self.role_run(voice.ROLE, prompt, voice.SCHEMA, cwd=self.p.work_dir / self.cycle_id / "voice", label="voice",
                           cap=float(self.st.cycle.get("voice_cap_usd", 3.0)), allowed_tools=["WebSearch", "WebFetch"], max_turns=60)
        if rr is None or not (rr.ok and rr.structured):
            return
        day = _now().strftime("%Y-%m-%d")
        voice.save(self.p.dir, rr.structured, day, utcnow())
        for card in voice.to_observations(rr.structured, self.p.slug, day):
            self.store.add_observation({**card, "run_id": f"{self.cycle_id}-voice"})

    def hypothesis_problems(self, t: dict[str, Any]) -> list[str]:
        obs = {o["id"]: o for o in self.store.observations()}
        return hypothesis.check(t, voice_ids=voice.known_evidence_ids(self.p.dir), observations=obs, site_bases=[self.p.site_base],
                                today=_now().date())

    def hand_over_readouts(self) -> None:
        """A finished feature whose hypothesis is due gets one readout card for the PO (confirmed / refuted / too few people)."""
        for t in hypothesis.readouts_due(self.store.tasks(list(hypothesis.READ_STATES)), _now().date()):
            self.store.add_observation({**hypothesis.readout_card(t, self.p.slug), "run_id": f"{self.cycle_id}-triage"})
            t["hypothesis_readout"] = utcnow()
            self.store.save_task(t)

    def analyst_run(self, *, label: str, question: str | None = None, cap: float = 1.0) -> RunResult | None:
        files = sorted((self.p.dir / "metrics").glob("????-??-??.json"), reverse=True)[:4]
        metrics = [("digest", prompts.metrics_digest(files, balance_cfg=balance.settings(self.p.raw)))]     # ops 04.11: compact per-day view, not cut raw files
        gsc_md = self.p.dir / "metrics" / "gsc.md"
        if gsc_md.exists():
            metrics.append(("Google Search Console (team gsc, daily)", gsc_md.read_text(encoding="utf-8")))
        since = (_now() - timedelta(hours=72)).isoformat()
        accepted = [t for t in self.store.tasks(["accepted", "measured", "done", "released"]) if (t.get("accepted_at") or t.get("released_at") or "") >= since]
        posts = [{"day": r[0], "channel": r[1], "url": r[3], "ts": r[5]} for r in self.store.db.execute("SELECT * FROM posts ORDER BY ts DESC LIMIT 20")]
        prompt = prompts.analyst_prompt(self.p, self.store, metrics=metrics, accepted=accepted, posts=posts)
        if question:
            prompt += f"\n\n# QUESTION TO ANSWER\n{question}\n"
        return self.role_run("analyst", prompt, "analyst-report", cwd=self.p.work_dir / self.cycle_id / label, label=label, cap=cap, allowed_tools=[], max_turns=6)

    # digest: once a day to the owner's channel ----------------------------------------------------

    def phase_digest(self) -> None:
        day = _now().strftime("%Y-%m-%d")
        hours = sorted(int(h) for h in (self.st.cycle.get("digest_hours_utc") or [self.st.cycle.get("digest_hour_utc", 7)]))
        due = [h for h in hours if _now().hour >= h]
        if not due:
            return
        out = self.p.dir / "digests" / f"daily-{day}-{due[-1]:02d}.md"
        if out.exists():
            return
        text = daily_digest(self.p, self.store, day)
        if self.p.guards_cfg["parity_signal"]:           # 04.12 (Hit the Line): protections the reference has on and this product off
            try:
                from . import parity
                from .config import load_products
                ref = parity.reference_for(self.st, load_products(self.st))
                lines = parity.diff(self.p, ref)
                if lines:
                    text += "\n\n## Отличия от эталона (" + (ref.slug if ref else "—") + ")\n" + "\n".join(f"- {x}" for x in lines) + "\n"
                    self.store.event("parity.diff", self.p.slug, "dispatcher", {"n": len(lines), "lines": lines[:40]})
            except Exception as exc:  # noqa: BLE001 — the digest goes out all the same
                log.warning("%s: parity check failed: %s", self.p.slug, exc)
        out.write_text(text, encoding="utf-8")
        chat = os.environ.get("TELEGRAM_OPS_CHAT_ID")
        if chat and os.environ.get("TELEGRAM_BOT_TOKEN") and not self.dry_run and os.environ.get("TEAM_PUBLISH_DRY_RUN") != "1":
            r = publish.post("telegram", text[:3500], target=chat, disclosure=" ", dry_run=False)
            self.store.event("digest.sent", day, "dispatcher", {"ok": r.ok, "error": r.error})


# ------------------------------------------------------------------ helpers

STUB_MARKERS = ("дубликат вызова", "duplicate call", "см. предыдущий отчёт", "see the previous report", "see previous report",
                "no new data", "нет новых данных", "placeholder", "заглушка")
MIN_RESULT_CHARS = 120


def _friction_items(v: Any) -> list[Any]:
    """A result's `friction` as a list: a role may return one string or one object instead of the list the contract asks for."""
    if v is None or v == "":
        return []
    return list(v) if isinstance(v, (list, tuple)) else [v]


def _friction_text(f: Any) -> str:
    """Comparable text of one friction item, whatever its shape ({kind, what} or a bare string — ai-battles 21.11)."""
    return str((f.get("what") if isinstance(f, dict) else None) or f)[:120]


def _short_text(s: Any, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


# Words for an inconclusive review whose reviewer gave no `inconclusive_reason` (older prompts, a model that skipped the
# field): the first pattern found in first_failure / limits / summary wins. Order matters: a lock wait before a timeout.
INCONCLUSIVE_PATTERNS = (
    ("lock_timeout", r"no e2e host lock within|lock_timeout|waited for the (e2e host )?lock \d{3,}"),
    ("run_timeout", r"timed out after|run_timeout|ran \d+s after the lock|limit \d+ ?s|time limit"),
    ("no_tests_live", r"no_tests_live|no test for the deployed host|no @live|not @live|live host.*(no tests|0 tests)"),
    ("no_tests", r"no tests found|no_tests|0 tests in 0 files"),
    ("server_not_started", r"server not started|server_not_started|could not start|did not answer"),
    ("test_tooling", r"no json report|test_tooling|not installed|unknown --project|cannot find module"),
    ("no_test_for_criterion", r"no (e2e )?(test|spec|scenario) (covers|for)|no_test_for_criterion"),
    ("not_observable", r"not observable|not_observable|cannot be seen|could not observe"),
)


def fail_reason(v: dict[str, Any]) -> str:
    """The reason word of a `fail` verdict when it is the owner's rule «no redesign without a new function»: the
    reviewer's own `fail_reason`, else read from its `first_failure`; "" for every other failure."""
    if str(v.get("fail_reason") or "") == FAIL_REDESIGN:
        return FAIL_REDESIGN
    return FAIL_REDESIGN if re.search(r"redesign without a new function|redesign_without_function", str(v.get("first_failure") or "").lower()) else ""


def inconclusive_reason(v: dict[str, Any]) -> str:
    """The fixed word for an inconclusive verdict (team/play.py INCONCLUSIVE_REASONS): the reviewer's own if it is one of
    the words, else read from its text, else `other`."""
    from .play import INCONCLUSIVE_REASONS
    own = str(v.get("inconclusive_reason") or "").strip()
    if own in INCONCLUSIVE_REASONS:
        return own
    text = " ".join(str(v.get(k) or "") for k in ("first_failure", "limits", "summary")).lower()
    for word, pat in INCONCLUSIVE_PATTERNS:
        if re.search(pat, text):
            return word
    return "other"


def is_stub_result(summary: str) -> bool:
    """A result that says nothing: shorter than MIN_RESULT_CHARS or a known 'duplicate / see previous' phrase."""
    low = " ".join(str(summary or "").lower().split())
    return len(low) < MIN_RESULT_CHARS or any(m in low for m in STUB_MARKERS)


# Owner 28.11: «нет инструмента / нет данных» closed four hittheline tasks as done. Words that say the work was not done.
NOT_DONE_MARKERS = ("не делал", "не сделал", "не выполн", "не могу выполн", "нет сети", "нечем снять", "нет инструмента",
                    "задача нужна исполнителю", "no network", "no tool to", "no tool for", "not done", "did not do", "could not do", "cannot do",
                    "can't do", "unable to do", "no access to the", "without network")
ANALYST_STATUSES_NOT_DONE = ("blocked", "needs_data")


def analyst_files(rep: dict[str, Any], kw: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """The analyst's `files` the dispatcher may commit: safe relative paths under `keywords.outputs`. (kept, refused paths)"""
    keep, refused = [], []
    prefixes = [str(x) for x in kw.get("outputs") or []]
    for f in rep.get("files") or []:
        if not isinstance(f, dict) or not str(f.get("content") or "").strip():
            continue
        path = str(f.get("path") or "").strip()
        if prompts.safe_rel_path(path) and any(path.startswith(px) for px in prefixes):
            keep.append({"path": path, "content": str(f["content"])})
        else:
            refused.append(path)
    return keep, refused


def required_outputs(t: dict[str, Any], kw: dict[str, Any]) -> list[str]:
    """Paths under `keywords.outputs` the task's scope or acceptance names (T-0068: `seo/keyword-map.md`)."""
    text = " ".join([str(t.get("scope") or "")] + [str(a) for a in t.get("acceptance") or []])
    out: list[str] = []
    for px in kw.get("outputs") or []:
        for m in re.finditer(r"(?<![\w-])" + re.escape(str(px)) + r"[\w./-]*\w", text):
            if m.group(0) not in out:
                out.append(m.group(0))
    return out


def analyst_not_done(rep: dict[str, Any], t: dict[str, Any], kw: dict[str, Any], files: list[dict[str, Any]], *,
                     kw_enabled: bool) -> str | None:
    """Why an analyst task report is not a delivery, or None. Its own `task_status` first; without one, the words of
    NOT_DONE_MARKERS in the summary; then a file the task names under `keywords.outputs` that did not come back."""
    status = str(rep.get("task_status") or "").strip()
    missing = "; ".join(str(m) for m in rep.get("missing") or [] if str(m).strip())
    if status in ANALYST_STATUSES_NOT_DONE:
        return f"status {status}" + (f": {missing}" if missing else "")
    low = " ".join(str(rep.get("summary_md") or "").lower().split())
    if status != "done":
        hit = next((m for m in NOT_DONE_MARKERS if m in low), None)
        if hit:
            return f"the report says it was not done («{hit}»)" + (f": {missing}" if missing else "")
    if rep.get("data_request") and not files and status != "done":
        return "it asked for data the dispatcher could not fetch" + ("" if kw_enabled else " (keyword data is off)")
    need = [p for p in required_outputs(t, kw) if p not in {f["path"] for f in files}]
    if need and not files:
        return f"the task names {', '.join(need)} and no such file came back"
    return None


from .task_state import FINISHED as DEPENDENCY_DONE    # L-12
DEPENDENCY_CIRCLE_DEPTH = 12                      # `leads_back`: how far the chain of dependencies is followed
DEPENDENCY_MERGED = "released"                    # `cycle.dependencies.at_merge`: merged into the main branch, its review still to come
SUPPORT_FAILED_EVENT = "task.support_failed"      # a task this one was started on (merged, not yet accepted) failed its review
SUPPORT_STARTED = ("claimed", "in_progress", "released", "review", "accepted", "blocked", "waiting_owner")   # … «started» = one of these


REPLACED_HOPS = 5                          # how far `replaced_by` is followed from a rejected dependency


def replacements(d: dict[str, Any] | None) -> list[str]:
    """L-04 (new version): the ids in a task's `replaced_by` — one id or a list (a task split into several)."""
    rep = (d or {}).get("replaced_by")
    if isinstance(rep, list):
        return [str(x) for x in rep if str(x).strip()]
    return [str(rep)] if rep and str(rep).strip() else []


def resolve_all(store: Any, dep: str, hops: int = REPLACED_HOPS) -> list[dict[str, Any] | None]:
    """L-04: every task a dependency really waits for — the task itself, or all of its replacements when it was rejected
    with `replaced_by` (followed up to `hops` times). None in the list = an id that does not exist."""
    d = store.task(str(dep))
    reps = replacements(d) if d and d.get("state") == "rejected" else []
    if not reps or hops <= 0:
        return [d]
    out: list[dict[str, Any] | None] = []
    for r in reps:
        out.extend(resolve_all(store, r, hops - 1))
    return out


def resolve_dependency(store: Any, dep: str) -> dict[str, Any] | None:
    """The task a dependency really waits for: the task itself, or — when it was rejected with `replaced_by` — its
    replacement (the first unfinished one of several, else the first). None when the id does not exist."""
    every = resolve_all(store, dep)
    if any(x is None for x in every):
        return None
    dead = [x for x in every if x.get("state") == "rejected"]
    if dead:
        return dead[0]
    left = [x for x in every if not task_state.finished(x)]                     # L-12
    return (left or every)[0]


def leads_back(store: Any, start: str, target: str, depth: int = DEPENDENCY_CIRCLE_DEPTH) -> bool:
    """Does the chain of `depends_on` from task `start` reach `target` (a circle through `target`)?"""
    seen, todo = set(), [(start, 0)]
    while todo:
        tid, n = todo.pop()
        if tid in seen or n > depth:
            continue
        seen.add(tid)
        d = store.task(tid)
        for nxt in ((d or {}).get("depends_on") or []):
            if str(nxt) == target:
                return True
            todo.append((str(nxt), n + 1))
    return False


def dead_reason(store: Any, t: dict[str, Any], dep: str, wide: bool = False) -> str:
    """Why dependency `dep` of task `t` can never be met ("" = it can). Always: it does not exist, or it was rejected with
    nothing in its place. `wide` (`cycle.dependencies.report_stuck`): also a dependency that is finished without a usable
    result — nothing will ever add one — and one that leads back to `t` itself."""
    d = resolve_dependency(store, str(dep))
    if d is None:
        return "missing"
    if d.get("state") == "rejected":
        return "rejected"
    if not wide:
        return ""
    res = d.get("results") or []
    if d.get("state") in DEPENDENCY_DONE and not proven(d) and (not res or is_stub_result(str(res[-1].get("summary") or ""))):
        return f"{d.get('state')} without a usable result"
    if d.get("state") not in DEPENDENCY_DONE and leads_back(store, str(d.get("id") or dep), str(t.get("id"))):
        return "a circle: it waits for this very task"
    return ""


def dead_dependencies(store: Any, t: dict[str, Any], wide: bool = False) -> list[str]:
    """Ids from `depends_on` that can never be met (`dead_reason`): the task does not exist, or it was rejected and nothing
    replaced it (hittheline 26.11: three ready tasks waited 100 minutes for tasks the same PO answer had closed)."""
    return [str(dep) for dep in t.get("depends_on") or [] if dead_reason(store, t, str(dep), wide)]


def dead_gates(store: Any, t: dict[str, Any]) -> list[str]:
    """Ids from `after_accepted` that can never be met: the task does not exist, or it was rejected and nothing replaced
    it (`cycle.dependencies.gate_notice`, ai-battles 02.12)."""
    return [str(g) for g in t.get("after_accepted") or [] if dead_reason(store, t, str(g))]


def proven(d: dict[str, Any]) -> bool:
    """Was this task's work checked — merged by the dispatcher or accepted by a review — before it was closed? Then its
    result is real whatever its summary says. The stub test («too short», «placeholder», «no new data») is for a task that
    was closed with nothing behind it; applied to everything, it called a merged and accepted task «done without a usable
    result» because its summary used the word «placeholder» (ai-battles 28.11, T-0766 — every tower task behind it waited)."""
    if d.get("released_sha") or d.get("accepted_at"):
        return True
    return any(h.get("to") in ("accepted", "released") for h in (d.get("history") or []))


def merged_counts(cfg: dict[str, Any] | None) -> Any:
    """`cycle.dependencies` as a test of one dependency: may this task, merged and not yet accepted, count as met?
    None when the switch is off (the test is then never asked)."""
    if not cfg or not cfg.get("at_merge"):
        return None
    roles = set(cfg.get("roles") or [])
    return lambda d: d.get("state") == DEPENDENCY_MERGED and (not roles or str(d.get("role") or "developer") in roles)


def _day_texts(t: dict[str, Any]) -> bool:
    """A day's texts task: `day_of` (the split's: the owner's day task; the build's and the PO's writer task of the engine,
    09.12: its own id) and its game day."""
    return bool(str(t.get("day") or "")) and bool(t.get("day_of"))


def unmet_dependencies(store: Any, t: dict[str, Any], merged_ok: Any = None) -> list[str]:
    """Ids from `depends_on` that are not finished (accepted/measured/done) with a non-stub last result; unknown ids count
    as unmet. A rejected dependency with `replaced_by` is judged by its replacement. `merged_ok` (`merged_counts`): a
    dependency that is merged and waits for its review counts as finished, too."""
    out = []
    if _day_texts(t):
        # the ninth check (С3): the texts of the game days go in their order — a later day's texts task does not start while
        # an earlier day's is IN WORK (each would write the other's texts again from main). The tenth check: only a day in
        # work holds — `ready`, or `in_progress` with no open question; a day standing with a question, deferred or proposed
        # holds nobody (one stuck day stopped every later one), and a day's task with no date holds nobody either
        held = {b for q in store.questions(["open"]) for b in q.get("blocks") or []}
        for x in store.tasks(["ready", "in_progress"]):
            if (x.get("id") != t.get("id") and _day_texts(x) and str(x["day"]) < str(t["day"])
                    and x["id"] not in held):
                out.append(str(x["id"]))
    for dep in t.get("depends_on") or []:
        for d in resolve_all(store, str(dep)):             # L-04: met only when every replacement is
            if not dependency_met(store, d, merged_ok):
                out.append(str(dep))
                break
    for dep in t.get("after_accepted") or []:
        # `team task <p> sched --after-accepted` (02.12, ai-battles T-1129): wait for these tasks to be accepted, whatever
        # `cycle.dependencies.at_merge` says — «merged» is not enough here
        if any(not d or not task_state.finished(d) for d in resolve_all(store, str(dep))):
            out.append(f"{dep} (accepted)")
    return out


def dependency_met(store: Any, d: dict[str, Any] | None, merged_ok: Any = None, depth: int = 6) -> bool:
    """L-06 (new version): is one dependency met? Its check did not fail (`check.verdict` — a field of its own, whatever the
    state says), it is finished (or merged, under `at_merge`, with no failed verdict) with a usable result, and the chain
    below it is met too: a task merged on top of one whose review failed is not met (T2 failed, T3 merged on it, T4 waits)."""
    if not d or (d.get("check") or {}).get("verdict") == "fail":
        return False
    res = d.get("results") or []
    done = task_state.finished(d) or (merged_ok is not None and merged_ok(d))
    if not done or not (proven(d) or (res and not is_stub_result(str(res[-1].get("summary") or "")))):
        return False
    if depth <= 0:
        return True
    return all(dependency_met(store, x, merged_ok, depth - 1)
               for dep in d.get("depends_on") or [] for x in resolve_all(store, str(dep)))


def no_commit_count(t: dict[str, Any]) -> int:
    """Number of «developer reported done but committed nothing» records in the task's whole history (T-0043)."""
    return sum(1 for h in (t.get("history") or []) if "committed nothing" in str(h.get("note") or ""))


def needs_measure(t: dict[str, Any]) -> bool:
    """Does the task have a user metric of its own to wait for? Not: quality, defect and design tasks, documents, tests
    and «proof» tasks (by type, by role, by what the title names). Everything else — a feature a player meets — does."""
    if str(t.get("type") or "") in NO_METRIC_TYPES or str(t.get("role") or "developer") in NO_METRIC_ROLES:
        return False
    return not NO_METRIC_TITLE_RE.search(str(t.get("title") or ""))


def accepted_moment(t: dict[str, Any]) -> datetime | None:
    """When the task was accepted: `accepted_at`, else the time of its last transition to `accepted` in the history —
    a task moved there by hand (`team task move --force`) has no `accepted_at`, and the measure phase skipped such a
    task for ever (ai-battles: five tasks of 21.11 still in `accepted` on 26.11)."""
    acc = parse_ts(t.get("accepted_at"))
    if acc:
        return acc
    for h in reversed(t.get("history") or []):
        if isinstance(h, dict) and h.get("to") == "accepted":
            return parse_ts(h.get("ts"))
    return None


OUTAGE_RE = re.compile(r"api error|overloaded|rate.?limit|usage limit|credit|quota|\b(429|500|502|503|529)\b|connection|network|cli error|not found|"
                       r"no result event|authentication|unauthorized", re.IGNORECASE)


def orphan_pids(base: str, proc: str = "/proc") -> list[int]:
    """PIDs whose working folder is a folder under `base` that no longer exists (Linux shows it as «<path> (deleted)»).
    [] where there is no such `proc` tree."""
    out: list[int] = []
    try:
        names = [x for x in os.listdir(proc) if x.isdigit()]
    except OSError:
        return out
    for name in names:
        try:
            cwd = os.readlink(os.path.join(proc, name, "cwd"))
        except OSError:
            continue
        if cwd.endswith(" (deleted)") and cwd.startswith(base.rstrip(os.sep) + os.sep):
            out.append(int(name))
    return sorted(out)


SIGNALLED_RE = re.compile(r"no result event \(exit (-?(15|9|2)|143|137|130)\)")   # 128 + SIGTERM / SIGKILL / SIGINT, or the negative signal


def is_outage(error: Any, started: bool) -> bool:
    """Does a failed run say that the NEXT run would fail too? Yes when it did not start (budget, limits) or its error
    reads like the service, the network or the CLI; no when the run failed for its own reason — its cap
    (`error_max_budget_usd`), the time limit, the loop guard, no structured answer."""
    if not started or error is None:
        return True
    if SIGNALLED_RE.search(str(error)):
        return False        # the run was terminated by a signal on this host — another run killed it, the time limit did: its own misfortune
    return bool(OUTAGE_RE.search(str(error)))


def over_budget(rr: RunResult) -> bool:
    """True when the CLI ended the run because it reached `--max-budget-usd`."""
    text = f"{(rr.raw or {}).get('subtype') or ''} {rr.error or ''}".lower()
    return "max_budget" in text or "budget" in text and "exceed" in text


def previous_no_commit(t: dict[str, Any]) -> bool:
    """True when the task has any earlier no-commit record, however many re-readies lie in between."""
    return no_commit_count(t) > 0


def _run_started(run_id: Any) -> str | None:
    """`20261201T2215-exec-T-1146` → `2026-12-01T22:15` (UTC, the dispatcher's run ids); None for a run id without a time."""
    m = re.match(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})", str(run_id or ""))
    return f"{m[1]}-{m[2]}-{m[3]}T{m[4]}:{m[5]}" if m else None


class _Feed:
    """The tasks of one seat, handed out one at a time to the lane(s) of that seat."""

    def __init__(self, tasks: list[dict[str, Any]]):
        self._tasks, self._lock = list(tasks), threading.Lock()

    def next(self) -> dict[str, Any] | None:
        with self._lock:
            return self._tasks.pop(0) if self._tasks else None


OPEN_TASK_STATES = ("ready", "claimed", "in_progress", "review", "released", "blocked", "waiting_owner")
MIN_PLAN_CHARS = 200        # a marketing-plan.md shorter than this is "no plan": the PO is asked instead of accepting it


def is_plan_task(t: dict[str, Any]) -> bool:
    """A marketer task whose deliverable is products/<slug>/marketing-plan.md, not a post (`plan: true` from the PO)."""
    return str(t.get("role") or "") == "marketer" and bool(t.get("plan"))
CLOSABLE_BY_PO = ("proposed", "ready", "blocked", "waiting_owner", "deferred")


def _norm_title(s: str) -> str:
    return re.sub(r"[^\w]+", " ", str(s or "").lower()).strip()


def _norm_ts(s: Any) -> str:
    d = parse_ts(str(s)) if s else None
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M") if d else ""


CHANNEL_WORDS = ("telegram", "bluesky", "mastodon", "threads", "devto", "dev.to", "x post", "x trial", " x ", "x:", "twitter")


def _channels_in(title: str) -> frozenset[str]:
    low = " " + str(title or "").lower() + " "
    out = set()
    for w in CHANNEL_WORDS:
        if w in low:
            out.add("x" if w.startswith("x") or w == " x " or w == "twitter" else ("devto" if w in ("devto", "dev.to") else w))
    return frozenset(out)


from .task_state import SETTLED as CLOSED_TWIN_STATES   # L-12   # `cycle.duplicates.closed_check`: states a proposal is compared with
CLOSED_TWIN_DAYS = 14                      # … closed within this many days


def closed_twin(closed: list[dict[str, Any]], rt: dict[str, Any]) -> dict[str, Any] | None:
    """The closed task a proposed ready task repeats by its normalized title, newest first, or None. Not compared: a
    proposal scheduled with `not_before` or belonging to a standing direction (a slot or a cadence repeats its title by
    design), one for another role, and one that names the closed task in `continues` (the PO builds on it knowingly)."""
    title = _norm_title(rt.get("title"))
    if not title or rt.get("not_before") or rt.get("standing"):
        return None
    named = {str(x) for x in (rt.get("continues") or [])} if isinstance(rt.get("continues"), list) else {str(rt.get("continues") or "")}
    for t in reversed(closed):
        if _norm_title(t.get("title")) == title and str(t.get("role") or "developer") == str(rt.get("role") or "developer") and t["id"] not in named:
            return t
    return None


SLOT_ROLES = ("marketer",)                 # roles whose task with a start moment is a slot (one post per channel and moment)
ROLE_ALIASES = {"artist": "designer"}      # words products use for a role → the role's name (owner 26.11: a task for the «artist»)
EXEC_ROLES = ("developer", "designer", "game-designer", "tester", "marketer", "analyst", "writer")   # roles `execute_task` can run


def canonical_role(role: Any) -> str:
    """The role's name for a word a product uses for it (`artist` → `designer`); any other word is returned as it is."""
    r = str(role or "developer").strip().lower()
    return ROLE_ALIASES.get(r, r)


def duplicate_task(open_tasks: list[dict[str, Any]], rt: dict[str, Any]) -> dict[str, Any] | None:
    """The open task a proposed ready task duplicates, or None.

    Same normalized title → duplicate. Same role, the same `not_before` moment and the same channel(s) named in the
    title → duplicate too: a scheduled post is one slot, and the PO wrote the same slot under a slightly different title in
    every cycle (luz-amanha T-0006/T-0011, release-radar T-0009/T-0012/T-0015 on 03.11). Two posts for DIFFERENT channels
    at one moment are two slots (16:13: a Threads trial was dropped as a duplicate of an X trial at the same minute)."""
    title = _norm_title(rt.get("title"))
    nb = _norm_ts(rt.get("not_before"))
    ch = _channels_in(rt.get("title", ""))
    for t in open_tasks:
        if title and _norm_title(t.get("title")) == title:
            return t
        # the slot rule is for scheduled posts only: on 26.11 the PO of ai-battles scheduled three developer tasks for
        # 00:05 UTC (spend above 80 % of the cap) and two of them were dropped here as «the same slot» as the first
        if nb and str(rt.get("role") or "") in SLOT_ROLES and t.get("role") == rt.get("role") and _norm_ts(t.get("not_before")) == nb:
            tch = _channels_in(t.get("title", ""))
            if not ch or not tch or ch & tch:
                return t
    return None


DATE_IN_TITLE_RE = re.compile(r"(?<![\w.])(\d{2})\.(\d{2})(?:\.(\d{4}))?(?!\w|\.\d)")


def future_dated_title(title: str, now: datetime) -> bool:
    """True if the title contains a standalone DD.MM or DD.MM.YYYY date later than today (UTC).

    Only two-digit day and month count (``03.11``), so version numbers (``3.12``, ``v1.12``, ``2.1.4``) and decimals
    are not dates. Without a year, December → January is read as the next year."""
    for d, m, y in DATE_IN_TITLE_RE.findall(title):
        d, m = int(d), int(m)
        if not (1 <= m <= 12 and 1 <= d <= 31):
            continue
        if y:
            if (int(y), m, d) > (now.year, now.month, now.day):
                return True
        elif (m, d) > (now.month, now.day) or (now.month == 12 and m == 1):
            return True
    return False


def fingerprint(scope: str, cls: str, url: str, title: str) -> str:
    import hashlib
    import re
    path = re.sub(r"^https?://[^/]+", "", url or "")
    t = re.sub(r"[^a-z0-9а-я]+", " ", (title or "").lower()).strip()[:60]
    return hashlib.sha1(f"{scope}|{cls}|{path}|{t}".encode()).hexdigest()[:12]


def game_metrics_md(data: dict[str, Any], balance_cfg: balance.Config | None = None) -> str:
    """metrics/latest.md for a game product (docs/game-metrics.md): one row per day, newest last, plus the live counters,
    and the balance table when the server sends the optional `balance` block (owner 21.11, team/balance.py)."""
    days = data.get("days") or {}
    now = data.get("now") or {}

    def g(d: dict[str, Any], k: str, sub: str | None = None) -> Any:
        v = d.get(k)
        if sub is not None:
            v = v.get(sub) if isinstance(v, dict) else None
        return "—" if v is None else v

    lines = [f"# game metrics {data.get('host', '')} — generated {data.get('generated', '')} (version {data.get('version', '?')})", "",
             f"Now: online {now.get('online', '—')}, rooms open {now.get('rooms_open', '—')}, playing {now.get('rooms_playing', '—')}", "",
             "| day | started | finished | abandoned | players | returning | online peak | round median s | move p50/p95 ms | rejected | disconnects | errors | first-mover wins |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for day in sorted(days)[-10:]:
        d = days[day] if isinstance(days[day], dict) else {}
        lines.append(f"| {day} | {g(d, 'rounds_started')} | {g(d, 'rounds_finished')} | {g(d, 'rounds_abandoned')} | {g(d, 'players')} | "
                     f"{g(d, 'returning_players')} | {g(d, 'online_peak')} | {g(d, 'round_length_s', 'median')} | "
                     f"{g(d, 'move_latency_ms', 'p50')}/{g(d, 'move_latency_ms', 'p95')} | {g(d, 'rejected_moves')} | {g(d, 'disconnects')} | "
                     f"{g(d, 'errors')} | {g(d, 'first_mover_wins')} |")
    bal = balance.render_md(days, balance_cfg)
    return "\n".join(lines) + "\n" + (("\n" + bal) if bal else "")


def metrics_md(data: dict[str, Any], balance_cfg: balance.Config | None = None) -> str:
    if prompts.is_game_metrics(data):
        return game_metrics_md(data, balance_cfg)
    days = data.get("days") or {}
    lines = [f"# metrics {data.get('host', '')} — generated {data.get('generated', '')}", "",
             "| day | humans | engaged | returns | agents | crawlers | targets |", "|---|---|---|---|---|---|---|"]
    for day in sorted(days)[-10:]:
        d = days[day]
        h = d.get("humans") or {}
        tg = d.get("targets") or {}
        tg_s = ", ".join(f"{k}:{(v.get('requests') if isinstance(v, dict) else v)}" for k, v in list(tg.items())[:4])
        lines.append(f"| {day} | {h.get('sources', 0)} | {h.get('engaged', 0)} | {h.get('returns', 0)} | "
                     f"{(d.get('agents') or {}).get('requests', d.get('agents', 0)) if isinstance(d.get('agents'), dict) else d.get('agents', 0)} | "
                     f"{(d.get('crawlers') or {}).get('requests', 0) if isinstance(d.get('crawlers'), dict) else d.get('crawlers', 0)} | {tg_s} |")
    top = (data.get("totals") or {}).get("top_pages") or (days.get(max(days), {}) if days else {}).get("top_pages") or []
    if top:
        lines += ["", "Top pages (humans): " + ", ".join(f"{p.get('path') if isinstance(p, dict) else p[0]} ({p.get('requests') if isinstance(p, dict) else p[1]})" for p in top[:8])]
    by_src = (data.get("totals") or {}).get("by_src") or {}
    if by_src:          # which channel brought people: team-publish adds ?src=<channel> to every linked page
        lines += ["", "Visits by ?src= (channel: human sources / engaged / requests, whole window): "
                  + ", ".join(f"{k}: {(v or {}).get('human_sources', 0)}/{(v or {}).get('engaged_sources', 0)}/{(v or {}).get('requests', 0)}"
                              for k, v in by_src.items())]
    return "\n".join(lines) + "\n"


def parked_tasks(store: Store, state: str, after_h: float | None = None, limit: int | None = None) -> list[dict[str, Any]]:
    """Tasks that have been in `state` (`proposed`, `deferred`) for at least `after_h` hours, oldest first."""
    after_h = PARKED_AFTER_H if after_h is None else after_h
    out = []
    for t in store.tasks([state]):
        hist = t.get("history") or []
        since = parse_ts(hist[-1].get("ts")) if hist else parse_ts(t.get("created"))
        if not since:
            continue
        since = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
        age_h = (_now() - since).total_seconds() / 3600
        if age_h >= after_h:
            out.append({"task_id": t["id"], "role": t.get("role"), "title": _short_text(t.get("title"), 90), "for_h": round(age_h, 1),
                        "why": _short_text(hist[-1].get("note") if hist else "", 200)})
    return sorted(out, key=lambda x: -x["for_h"])[:limit or PARKED_LIST_MAX]


def parked_digest_lines(p: Product, store: Store) -> list[str]:
    """`cycle.queue.remind_parked`: the `deferred` tasks, for the owner's daily digest. They were put on hold by his word
    and only he (or the operator) returns them — the PO is not asked. [] when the switch is off or there are none."""
    if not p.queue_cfg["remind_parked"]:
        return []
    items = parked_tasks(store, "deferred")
    if not items:
        return []
    return ["", f"На паузе по слову владельца ({len(items)}); вернуть может только владелец или оператор:"] + [
        f"- {x['task_id']} ({x['role']}), {x['for_h'] / 24:.0f} дн.: {x['title']} — {x['why'] or 'причина не записана'}" for x in items]


def daily_digest(p: Product, store: Store, day: str) -> str:
    from .store import summary
    s = summary(store)
    po = sorted((p.dir / "digests").glob("20*.md"))
    po_txt = po[-1].read_text(encoding="utf-8").split("\n", 2)[-1].strip() if po else "(PO не запускался)"
    ans = sorted((p.dir / "digests").glob(f"analyst-{day}*.md"))
    an_txt = ans[-1].read_text(encoding="utf-8").split("\n", 2)[-1].split("```")[0].strip() if ans else "(аналитик сегодня не запускался)"
    qs = store.questions(["open"])
    owner_q = [q for q in qs if q.get("to") == "owner"]
    from . import editorial
    em, en, _ = editorial.rolling(p.st, p.slug)
    from . import ux
    ux_line = ux.digest_line(p)
    ed_line = f"Тексты: средний балл редактора {em}/5 за последние {en} постов" + (" ⚠ ниже планки" if em is not None and en >= 5 and em < editorial.DEGRADE_BELOW else "") if em is not None else "Тексты: редактор ещё не оценивал"
    lines = [f"📦 {p.raw.get('name') or p.slug} — {day}", "", ux_line, ed_line,
             f"Задачи: {s['tasks']} всего · " + ", ".join(f"{k} {v}" for k, v in sorted(s["by_state"].items())),
             f"Расход сегодня: ${s['spent_today']:.2f} (кап ${p.daily_cap:.0f}) · открытых вопросов: {len(qs)}, владельцу: {len(owner_q)}"]
    kw_line = keywords.spend_line(store, keywords.settings(p.raw))
    if kw_line:                                    # owner 28.11: paid keyword data is its own money, not model spend
        lines.append(f"Данные о запросах: DataForSEO ${store.api_spent('dataforseo'):.2f} из потолка ${keywords.settings(p.raw)['dataforseo_cap_usd']:.2f}")
    lines += ["", "PO: " + po_txt[:1200], "", "Аналитик: " + an_txt[:1200]]
    if owner_q:
        lines += ["", "❓ Владельцу:"] + [f"- {q['id']}: {q['question'][:300]}" for q in owner_q[:5]]
    lines += parked_digest_lines(p, store)
    return "\n".join(lines) + "\n"


def inconclusive_count(t: dict[str, Any]) -> int:
    """L-01 (new version): the «not checked» verdicts of the commit under review — `review_inconclusive: {sha, n}` counts
    for `released_sha` only; a new merge starts from zero (an old plain number is read as it was)."""
    v = t.get("review_inconclusive")
    if isinstance(v, dict):
        return int(v.get("n") or 0) if str(v.get("sha") or "") == str(t.get("released_sha") or "") else 0
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def bump_inconclusive(t: dict[str, Any]) -> int:
    """One more «not checked» of the reviewed commit; returns the new count (writes the dict, does not save it)."""
    n = inconclusive_count(t) + 1
    t["review_inconclusive"] = {"sha": str(t.get("released_sha") or ""), "n": n}
    return n


def _words(text: Any) -> set[str]:
    return {w for w in re.findall(r"[\w-]{3,}", str(text or "").lower())}


NEGATIONS = {"not", "no", "never", "without", "none", "не", "нет", "без", "никогда", "ни"}


def criteria_conflict(a: str, b: str, share: float = 0.6) -> bool:
    """Two criteria about the same thing that cannot both hold: they share most of their words, and one is negated where the
    other is not, or they name other numbers («under 1 s» / «under 3 s»)."""
    def parts(x: str) -> tuple[set[str], bool, set[str]]:
        toks = re.findall(r"[\w-]+", str(x or "").lower())
        nums = set(re.findall(r"\d+(?:[.,]\d+)?", str(x or "")))
        core = {w for w in toks if len(w) >= 3 and w not in NEGATIONS and not re.fullmatch(r"[\d.,]+", w)}
        return core, any(w in NEGATIONS for w in toks), nums
    ca, na, xa = parts(a)
    cb, nb, xb = parts(b)
    if not ca or not cb or len(ca & cb) < share * min(len(ca), len(cb)):
        return False
    return na != nb or bool(xa and xb and xa != xb)


def criterion_kept(criterion: str, among: list[str], share: float = 0.6) -> bool:
    """L-11: is this criterion of a rejected task still among the criteria of its successor(s)? Kept when one of them shares
    at least `share` of its words (the PO may reword a criterion; dropping it is what counts)."""
    w = _words(criterion)
    if not w:
        return True
    return any(len(w & _words(c)) >= share * len(w) for c in among)


TEST_EVIDENCE = re.compile(r"\.spec\.|\btest(s)?\b|playwright|vitest|team-play", re.I)
ASSERTION = re.compile(r"\bexpect\s*\(|\bassert\b|\bshould\b|toBe|toHave|toEqual|toContain", re.I)


def unquoted_criteria(report: dict[str, Any]) -> list[str]:
    """L-15: the criteria a tester's report calls met with a test or a spec as the evidence, but without the asserting line of
    that spec quoted in `assertion` — a pass without it is a claim, not a proof."""
    out = []
    for c in report.get("criteria") or []:
        if not (isinstance(c, dict) and c.get("met") is True):
            continue
        if TEST_EVIDENCE.search(str(c.get("evidence") or "")) and not ASSERTION.search(str(c.get("assertion") or "")):
            out.append(str(c.get("criterion") or ""))
    return out
