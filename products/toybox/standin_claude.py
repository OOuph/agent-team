#!/usr/bin/env python3
"""A stand-in for the `claude` binary: plays the role runs of the toybox scenarios by a script, without a model.

The dispatcher starts it exactly as it starts the real CLI (team/runner.py: `claude -p --output-format stream-json
--agent <role> --json-schema … --disallowedTools …`, the prompt on stdin) and reads the same stream of JSON lines.
What the stand-in does is real: it runs the shell commands of the scenario in the run's checkout — git, npm, vitest,
Playwright, `team-heavy`, a server in the background — and only the «thinking» is replaced by the `standin` block of
products/toybox/scenarios.yaml. So a probe with stand-in roles costs nothing, takes minutes, gives the same result every
time, and still walks the real routes of the dispatcher with real processes.

What it does NOT show: how a real model reads a prompt, and the permission layer of the real CLI. The stand-in applies
the `--disallowedTools` rules it is given in the simplest way (a command is refused when it, or a part of it after
`&&`, `;` or `|`, starts with the denied words) — enough to see whether the dispatcher PASSED a rule, not whether the
CLI enforces it. For those two things the probe is run with real roles (`probe.py run --roles real`).

Environment (set by probe.py):
  TOYBOX_STANDIN_PLAN    JSON: {"tasks": {"T-0001": {"key": "S02", "standin": {...}}, ...}}
  TOYBOX_STANDIN_STATE   a folder for the attempt counters (one small file per task and kind of run)
  TOYBOX_STANDIN_DELAY_S seconds a run «thinks» before it answers (default 1): lets lanes overlap as real runs do
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

# ------------------------------------------------------------------ parameters
PLAN_FILE = os.environ.get("TOYBOX_STANDIN_PLAN", "")
STATE_DIR = Path(os.environ.get("TOYBOX_STANDIN_STATE") or "/tmp/toybox-standin-state")
DELAY_S = float(os.environ.get("TOYBOX_STANDIN_DELAY_S", "1"))
COMMAND_TIMEOUT_S = int(os.environ.get("TOYBOX_STANDIN_COMMAND_TIMEOUT_S", "900"))
COST_USD = 0.01                    # reported per run, so that the dispatcher books a known (tiny) cost and not its reserve
OUTPUT_TAIL = 2000                 # characters of a command's output kept in the stream
EX_TEMPFAIL = 75                   # team-heavy: no place came free
GIT_ID = ["-c", "user.name=toybox-standin", "-c", "user.email=toybox-standin@example.invalid"]
DEFAULT_PO_ANSWER = "Decided inside VISION: leave it as it is; nothing changes."
CHECKOUT_RE = re.compile(r"Checkout to read[^`\n]*`([^`]+)`")   # the reviewer's prompt: where the reviewed commit is checked out
SESSION = str(uuid.uuid4())


def emit(obj: dict[str, Any]) -> None:
    obj.setdefault("session_id", SESSION)
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def log(msg: str) -> None:
    sys.stderr.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} INFO standin: {msg}\n")


def parse_argv(argv: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {"role": "", "schema": None, "disallowed": [], "allowed": []}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--agent":
            out["role"] = argv[i + 1]
            i += 2
        elif a == "--json-schema":
            out["schema"] = json.loads(argv[i + 1])
            i += 2
        elif a in ("--disallowedTools", "--allowedTools"):
            key = "disallowed" if a == "--disallowedTools" else "allowed"
            i += 1
            while i < len(argv) and not argv[i].startswith("--"):
                out[key].append(argv[i])
                i += 1
        else:
            i += 1
    return out


def denied_prefixes(rules: list[str]) -> list[tuple[str, bool]]:
    """`Bash(pkill:*)`, `Bash(pkill *)` → ("pkill", prefix); `Bash(npm test)` → ("npm test", exact)."""
    out = []
    for r in rules:
        m = re.fullmatch(r"Bash\((.*)\)", r.strip())
        if not m:
            continue
        body = m.group(1)
        if body.endswith(":*") or body.endswith(" *"):
            out.append((body[:-2].strip(), True))
        else:
            out.append((body.strip(), False))
    return out


def refused_by(command: str, rules: list[tuple[str, bool]]) -> str | None:
    for part in re.split(r"&&|\|\||;|\|", command):
        p = part.strip()
        for words, prefix in rules:
            if p == words or (prefix and p.startswith(words + " ")):
                return words
    return None


def minimal(schema: dict[str, Any] | None) -> Any:
    """The smallest value a JSON schema accepts: required properties only, first enum value, empty arrays."""
    if not isinstance(schema, dict):
        return {}
    if "enum" in schema:
        return schema["enum"][0]
    t = schema.get("type")
    if isinstance(t, list):
        t = t[0]
    if t == "object" or "properties" in schema:
        props = schema.get("properties") or {}
        return {k: minimal(props.get(k)) for k in schema.get("required") or []}
    if t == "array":
        return []
    if t == "string":
        return "stand-in"
    if t == "boolean":
        return False
    if t in ("integer", "number"):
        return 0
    return None


def attempt_no(kind: str, tid: str) -> int:
    """How many runs of this kind this task has had before this one (0 = the first). Counted in a file under a lock."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    f = STATE_DIR / f"{kind}-{tid or 'none'}.count"
    with open(f, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.seek(0)
        n = int(fh.read().strip() or 0)
        fh.seek(0)
        fh.truncate()
        fh.write(str(n + 1))
    return n


class Run:
    def __init__(self, args: dict[str, Any], prompt: str, cwd: Path):
        self.args, self.prompt, self.cwd = args, prompt, cwd
        self.rules = denied_prefixes(args["disallowed"])
        self.denials: list[dict[str, Any]] = []
        self.turns = 0
        self.last_output = ""
        self.failed: str | None = None                # the first command that failed, with its exit code

    def bash(self, command: str, ok_to_fail: bool = False, cwd: Path | None = None) -> int | None:
        """One Bash call as the stream shows it. Returns the exit code, or None when the command was refused."""
        self.turns += 1
        tool_id = f"toolu_{uuid.uuid4().hex[:20]}"
        emit({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": tool_id, "name": "Bash", "input": {"command": command}}]}})
        why = refused_by(command, self.rules)
        if why is not None:
            self.denials.append({"tool_name": "Bash", "tool_use_id": tool_id, "tool_input": {"command": command}})
            text = f"Permission to use Bash with command {command} has been denied."
            emit({"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tool_id, "is_error": True, "content": text}]}})
            self.last_output = text
            log(f"refused (rule «{why}»): {command[:120]}")
            return None
        try:
            cp = subprocess.run(["bash", "-c", command], cwd=str(cwd or self.cwd), capture_output=True, text=True, timeout=COMMAND_TIMEOUT_S)
            code, out = cp.returncode, (cp.stdout + cp.stderr)
        except subprocess.TimeoutExpired:
            code, out = 124, f"timed out after {COMMAND_TIMEOUT_S}s"
        self.last_output = out
        emit({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": tool_id, "is_error": code != 0, "content": out[-OUTPUT_TAIL:] + f"\n(exit {code})"}]}})
        log(f"exit {code}: {command[:120]}")
        if code != 0 and not ok_to_fail and self.failed is None:
            self.failed = f"`{command[:100]}` ended with exit {code}" + (" (team-heavy: no place came free)" if code == EX_TEMPFAIL else "")
        return code

    def ops(self, ops: list[dict[str, Any]]) -> str | None:
        """The steps of a scripted attempt. Stops at the first failure and returns why (None = all done)."""
        for op in ops or []:
            if "run" in op:
                self.bash(str(op["run"]), bool(op.get("ok_to_fail")))
                if self.failed:
                    return self.failed
            elif "write" in op:
                p = self.cwd / op["write"]
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(str(op["content"]).replace("{last_output}", self.last_output.strip()), encoding="utf-8")
            elif "append" in op:
                p = self.cwd / op["append"]
                text = p.read_text(encoding="utf-8")
                if str(op["text"]) not in text:            # a second run on the same branch: the text is already there
                    p.write_text(text + str(op["text"]), encoding="utf-8")
            elif "replace" in op:
                p = self.cwd / op["replace"]
                text = p.read_text(encoding="utf-8")
                if str(op["new"]) in text:                 # a second run on the same branch: already replaced
                    continue
                if str(op["old"]) not in text:
                    return f"{op['replace']}: the text to replace is not there («{str(op['old'])[:60]}»)"
                p.write_text(text.replace(str(op["old"]), str(op["new"]), 1), encoding="utf-8")
            elif "commit" in op:
                self.bash("git add -A && (git diff --cached --quiet || git " + " ".join(GIT_ID) + f" commit -q -m {json.dumps(str(op['commit']))})")
                if self.failed:
                    return self.failed
            elif "require_prompt" in op:
                if str(op["require_prompt"]) not in self.prompt:
                    return f"the prompt does not carry «{op['require_prompt']}»"
            elif "require_file" in op:
                if not (self.cwd / op["require_file"]).exists():
                    return f"{op['require_file']} is not in this checkout"
        return None

    def finish(self, structured: Any, text: str = "done") -> None:
        time.sleep(DELAY_S)
        emit({"type": "result", "subtype": "success", "is_error": False, "result": text, "num_turns": max(self.turns, 1),
              "total_cost_usd": COST_USD, "structured_output": structured, "permission_denials": self.denials})


def task_id(prompt: str, known: dict[str, Any], cwd: Path) -> str:
    head = "\n".join(prompt.splitlines()[:6])
    for src in (head, str(cwd), prompt):
        for m in re.finditer(r"T-\d{4}", src):
            if m.group(0) in known:
                return m.group(0)
    return ""


def checks(items: list[str], met: bool, evidence: str, assertion: str = "") -> list[dict[str, Any]]:
    # new version, L-15: a criterion met by a test carries the asserting line that checks it — the stand-in names its check
    extra = {"assertion": assertion[:400]} if assertion else {}
    return [{"criterion": c[:300], "met": met, "evidence": evidence[:300], **extra} for c in items] or \
        [{"criterion": "task", "met": met, "evidence": evidence[:300], **extra}]


# ------------------------------------------------------------------ the roles
def play_executor(run: Run, entry: dict[str, Any], tid: str) -> dict[str, Any]:
    """developer / designer: the attempt of the scenario with this number; a failed step turns the result into `partial`,
    as a real role reports work it could not finish."""
    sd = entry.get("standin") or {}
    attempts = sd.get("attempts") or [{}]
    n = attempt_no("exec", tid)
    at = attempts[min(n, len(attempts) - 1)]
    why = run.ops(at.get("ops") or [])
    res = dict(at.get("result") or {"status": "done"})
    if why:
        res = dict(at.get("on_failure") or {"status": "partial"})
        res.setdefault("summary", f"Stand-in could not finish attempt {n + 1}: {why}")
    status = res.get("status", "done")
    out = {"status": status, "summary": str(res.get("summary") or f"Stand-in attempt {n + 1} of scenario {entry.get('key')}: {status}.")[:1200],
           "changes": [str(c) for c in res.get("changes") or []], "how_to_verify": [str(c) for c in res.get("how_to_verify") or ["npm test"]],
           "self_check": res.get("self_check") or checks(entry.get("acceptance") or [], status == "done", "stand-in run, see the commands of the run")}
    for k in ("missing", "no_change_reason", "question"):
        if res.get(k):
            out[k] = res[k]
    return out


def play_game_designer(run: Run, entry: dict[str, Any], tid: str) -> dict[str, Any]:
    sd = entry.get("standin") or {}
    n = attempt_no("exec", tid)
    why = run.ops(sd.get("ops") or [])
    files = [{"path": f["path"], "content": str(f["content"]).replace("{last_output}", run.last_output.strip()[-3000:])} for f in sd.get("files") or []]
    out: dict[str, Any] = {"summary": str(sd.get("summary") or f"Stand-in design-spec of scenario {entry.get('key')}, attempt {n + 1}.")[:1200], "files": files}
    if why:
        out = {"summary": f"Stand-in could not finish: {why}"[:1200], "files": [], "missing": [why[:300]]}
    return out


def play_reviewer(run: Run, entry: dict[str, Any], tid: str, schema: dict[str, Any] | None) -> dict[str, Any]:
    """reviewer and the tester's playtest: `review: {check: <command>}` decides (exit 0 = pass); without it, pass."""
    sd = entry.get("standin") or {}
    attempt_no("review", tid)
    check = (sd.get("review") or {}).get("check")
    ok = True
    if check:
        # the dispatcher names the checkout of the reviewed commit in the prompt when the run's own folder is not it
        m = CHECKOUT_RE.search(run.prompt)
        where = Path(m.group(1)) if m and Path(m.group(1)).is_dir() else None
        ok = run.bash(str(check), ok_to_fail=True, cwd=where) == 0
    out = minimal(schema)
    out.update({"verdict": "pass" if ok else "fail", "steps": [],
                "criteria": checks(entry.get("acceptance") or [], ok, f"stand-in check `{check}`" if check else "stand-in: accepted by the script",
                                   f"assert `{check}` exits 0" if check else ""),
                "summary": f"Stand-in review of {tid} ({entry.get('key')}): {'pass' if ok else 'fail'}."})
    if not ok:
        out["first_failure"] = f"`{str(check)[:200]}` did not hold in the reviewed checkout"
    return out


def play_tester_task(run: Run, entry: dict[str, Any], tid: str, schema: dict[str, Any] | None) -> dict[str, Any]:
    sd = entry.get("standin") or {}
    attempt_no("exec", tid)
    why = run.ops(sd.get("tester_ops") or [])
    out = minimal(schema)
    out.update({"verdict": "inconclusive" if why else "pass", "steps": [], "scenarios": [],
                "criteria": checks(entry.get("acceptance") or [], not why, run.last_output.strip()[-280:] or "stand-in",
                                   "assert the scripted tester ops exit 0"),
                "summary": (f"Stand-in tester: {why}" if why else f"Stand-in tester run of {tid}: {run.last_output.strip()[-300:]}")[:600]})
    return out


def play_po(run: Run, plan: dict[str, Any], schema: dict[str, Any] | None) -> dict[str, Any]:
    """Answers every open question addressed to the PO: with the scenario's `po_answer` when the question names its
    task, else with a neutral line. `po_close: <reason>` closes the task the question is about. Creates nothing."""
    tasks = plan.get("tasks") or {}
    out = minimal(schema)
    out.update({"decisions": [], "answers": [], "ready_tasks": [], "owner_questions": [], "no_new_tasks": True,
                "digest_md": "Stand-in PO: questions answered by the scenario script; no new tasks."})
    section = run.prompt.split("# OPEN QUESTIONS TO YOU", 1)
    body = section[1].split("\n# ", 1)[0] if len(section) > 1 else ""
    closes = []
    for block in re.split(r"(?m)^(?=id: Q-\d+)", body):
        m = re.match(r"id: (Q-\d+)", block)
        if not m:
            continue
        answer = DEFAULT_PO_ANSWER
        for tid in re.findall(r"T-\d{4}", block):
            sd = (tasks.get(tid) or {}).get("standin") or {}
            if sd.get("po_answer"):
                answer = str(sd["po_answer"])
            if sd.get("po_close") and tid not in [c["task_id"] for c in closes]:
                closes.append({"task_id": tid, "reason": str(sd["po_close"])[:300]})
            if sd.get("po_answer") or sd.get("po_close"):
                break
        out["answers"].append({"question_id": m.group(1), "answer": answer[:1500]})
    if closes:
        out["close_tasks"] = closes
    # the second trial run of B (09.12): the scenario's writer task the PO cuts itself — only when its prompt says how the texts
    # get written with the engine and its schema lets it give a task to the writer (as a real PO could), once
    roles = ((((schema or {}).get("properties") or {}).get("ready_tasks") or {}).get("items") or {}).get("properties", {}).get("role", {}).get("enum") or []
    for cut in plan.get("po_cuts") or []:
        mark = STATE_DIR / f"po-cut-{cut['key']}"
        if "THE ARTICLE ENGINE" in run.prompt and str(cut["task"].get("role")) in roles and not mark.exists():
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            mark.write_text(cut["key"], encoding="utf-8")
            out["ready_tasks"].append({k: cut["task"][k] for k in ("title", "type", "problem", "scope", "acceptance", "goal", "priority", "size", "role")})
            out["no_new_tasks"] = False
            log(f"po: cut the writer task of {cut['key']}")
    return out


def play_analyst(run: Run, entry: dict[str, Any] | None, tid: str, schema: dict[str, Any] | None) -> dict[str, Any]:
    out = minimal(schema)
    out.update({"summary_md": "Stand-in analyst: the product has no live metrics.", "observations": []})
    if entry is not None:
        sd = entry.get("standin") or {}
        attempt_no("exec", tid)
        why = run.ops(sd.get("ops") or [])
        out["summary_md"] = (f"Stand-in analyst could not finish: {why}" if why
                             else str(sd.get("summary") or "Stand-in analysis.").replace("{last_output}", run.last_output.strip()[-1500:]))[:2500]
        if "task_status" in ((schema or {}).get("properties") or {}):
            out["task_status"] = "blocked" if why else "done"
    return out


def play_role_persona(prompt: str) -> dict[str, Any]:
    """R-4: the persona of a role walks the built steps the prompt lists; the stand-in never reaches the first one, so the
    dispatcher files one story on that pair and counts the next failures as repeats on it."""
    part = prompt.split("# BUILT STEPS", 1)[1].split("\n# ", 1)[0] if "# BUILT STEPS" in prompt else ""
    steps = [ln.split(". ", 1)[1].strip() for ln in part.splitlines() if ". " in ln and ln.split(". ", 1)[0].strip().isdigit()]
    return {"steps": [{"step": s, "reached": False, "url": "http://127.0.0.1:3299/", "why": "stand-in: no link to it" if i == 0
                       else "not tried: the step before failed"} for i, s in enumerate(steps)],
            "summary": "The stand-in visitor found no way to the first step.", "success_seen": False}


def main() -> int:
    args = parse_argv(sys.argv[1:])
    prompt = sys.stdin.read()
    cwd = Path.cwd()
    plan = json.loads(Path(PLAN_FILE).read_text(encoding="utf-8")) if PLAN_FILE and Path(PLAN_FILE).exists() else {"tasks": {}}
    tasks = plan.get("tasks") or {}
    role, schema = args["role"], args["schema"]
    emit({"type": "system", "subtype": "init", "cwd": str(cwd), "model": "stand-in", "tools": ["Bash"]})
    run = Run(args, prompt, cwd)
    tid = task_id(prompt, tasks, cwd) if role != "po" else ""
    entry = tasks.get(tid)
    if not tid and role != "po":
        # a task the stand-in PO cut (`po_cuts`): known by its title, its id is the first one the prompt names
        cut = next((c for c in plan.get("po_cuts") or [] if c["task"]["title"] in prompt or str(c.get("find") or "\0") in prompt), None)
        m = re.search(r"T-\d{4}", "\n".join(prompt.splitlines()[:6]) + str(cwd) + prompt) if cut else None
        if m:
            tid, entry = m.group(0), {"key": cut["key"], "acceptance": cut["task"].get("acceptance") or [], "standin": {}}
    props = set(((schema or {}).get("properties") or {}).keys())
    log(f"role={role} task={tid or '-'} scenario={(entry or {}).get('key', '-')} cwd={cwd}")
    if role == "po":
        out = play_po(run, plan, schema)
    elif entry is not None and role in ("developer", "designer") and "self_check" in props:
        out = play_executor(run, entry, tid)
    elif entry is not None and role == "game-designer":
        out = play_game_designer(run, entry, tid)
    elif entry is not None and role == "tester" and "team-play load" in prompt:
        out = play_tester_task(run, entry, tid, schema)
    elif entry is not None and "verdict" in props:
        out = play_reviewer(run, entry, tid, schema)
    elif role == "analyst":
        out = play_analyst(run, entry, tid, schema)
    elif role == "role-persona":
        out = play_role_persona(prompt)
    else:
        out = minimal(schema)
    run.finish(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
