"""The journal player (plan, step Н-2; stage 1 of the check of the new version).

Reads a copy of the live products' state — the task files (`backlog/*.yaml`, with their history and results) and the
product's event base (`team.db`) — and asks, for every decision of the live framework in a window of days, what the rules
of the new version (`team/rules.py` and the slices of part 1) would have decided instead. No cycle is run, no model.

    python3 -m team.replay /Users/Shared/files/info/agent-team-replay-input/2026-12-03-05 --since 2026-12-03 --until 2026-12-06 \
        --out report.md

The output is the table «rule → how many decisions would change → example tasks», one block per product. A number the
data cannot give exactly is marked «оценка» with what it rests on.
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

from . import rules
from .cjm import infra_failure
from .store import is_decider

log = logging.getLogger("team.replay")

# ------------------------------------------------------------------ parameters
EXAMPLES = 6                       # example tasks per rule in the report
DEFAULT_SINCE, DEFAULT_UNTIL = "2026-12-03", "2026-12-06"
NO_PROOF_NOTE = "accepted without external proof"
STUCK_NOTE = re.compile(r"^stuck|partial repeated|partial results in a row|partial twice", re.I)


@dataclass
class Finding:
    rule: str                      # the slice and what it changes
    old: int                       # decisions of the live framework in the window
    changed: int                   # of them, decided otherwise by the new rules — surely
    examples: list[str] = field(default_factory=list)
    note: str = ""                 # what the number rests on
    estimate: int = 0              # … and more, by an estimate (an upper bound; the note says what it rests on)
    same: list[str] = field(default_factory=list)      # examples the new rules decide the same way
    outcome: str = ""              # how the changed ones ended (accepted / rejected / open, runs after the event)


# ------------------------------------------------------------------ reading the copy

def load_tasks(product_dir: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for f in sorted((product_dir / "backlog").glob("T-*.yaml")):
        try:
            t = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            log.warning("%s: not read: %s", f.name, exc)
            continue
        if t.get("id"):
            out[str(t["id"])] = t
    return out


def load_events(product_dir: Path, since: str, until: str) -> list[dict[str, Any]]:
    db = product_dir / "team.db"
    if not db.exists():
        return []
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT ts, kind, subject, actor, detail FROM events WHERE ts >= ? AND ts < ? ORDER BY id", (since, until)).fetchall()
    finally:
        con.close()
    out = []
    for ts, kind, subject, actor, detail in rows:
        try:
            d = json.loads(detail) if detail else {}
        except (TypeError, ValueError):
            d = {}
        out.append({"ts": ts, "kind": kind, "subject": subject, "actor": actor, "detail": d})
    return out


def _in(ts: Any, since: str, until: str) -> bool:
    return since <= str(ts or "")[:19] < until


def _run_time(r: dict[str, Any], t: dict[str, Any] | None = None) -> str:
    """When a run took the task, to the second: its `at`, else the history line where the dispatcher claimed the task for
    this run id, else the start of the CYCLE the run id names (to the minute — a run may start long after its cycle)."""
    if r.get("at"):
        return str(r["at"])[:19]
    rid = str(r.get("run_id") or "")
    for h in (t or {}).get("history") or []:
        if rid and str(h.get("note") or "") == rid and h.get("to") in ("claimed", "in_progress"):
            return str(h.get("ts") or "")[:19]
    m = re.match(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})", rid)
    return f"{m[1]}-{m[2]}-{m[3]}T{m[4]}:{m[5]}" if m else ""


def as_of(t: dict[str, Any], ts: str) -> dict[str, Any]:
    """The task as the new rules would have seen it at moment `ts`: the results of runs started before it, and its epoch
    opened by the last decision (a move to `ready` by the PO, the owner or the operator) before it."""
    res = [r for r in t.get("results") or [] if (_run_time(r, t) or "0") < ts[:19]]
    hist = [h for h in t.get("history") or [] if str(h.get("ts") or "")[:19] < ts[:19]]
    view = {**t, "results": res, "history": hist}
    view.pop("epoch", None)
    for h in reversed(hist):
        if h.get("to") == "ready" and h.get("from") in ("blocked", "waiting_owner") and is_decider(h.get("actor")):
            at = str(h.get("ts") or "")[:19]
            view["epoch"] = {"n": 1, "at": str(h.get("ts")), "by": h.get("actor"),
                             "results": len([r for r in res if (_run_time(r, t) or "0") < at])}
            break
    return view


# ------------------------------------------------------------------ the reading of results written before 07.12

MODES = ("as_read", "no_field_no_progress", "no_field_progress")


def with_mode(view: dict[str, Any], mode: str) -> dict[str, Any]:
    """A result written before 07.12 has no `head_before`/`head_after`. `as_read`: progress read from `commit` /
    `no_new_commit` (team/rules.py); `no_field_no_progress`: a result without the head fields moved nothing unless the
    self-check says so; `no_field_progress`: a result whose progress cannot be read moved the task."""
    if mode == "as_read":
        return view
    out = []
    for i, r in enumerate(view.get("results") or []):
        r = dict(r)
        if not (r.get("head_before") and r.get("head_after")):
            if mode == "no_field_no_progress":
                r.pop("commit", None)
                r["no_new_commit"] = True
            elif rules.progress(r, (view["results"][i - 1] if i else None)) is None:
                r["head_before"], r["head_after"] = "before", "after"
        out.append(r)
    return {**view, "results": out}


def outcome(tasks: dict[str, Any], ids: list[str], ts_of: dict[str, str]) -> str:
    """How the tasks ended in the copy, and how many runs they took after their event."""
    states = {"accepted": 0, "closed": 0, "open": 0}
    runs = 0
    for tid in dict.fromkeys(ids):
        t = tasks.get(tid) or {}
        st = str(t.get("state") or "")
        states["accepted" if st in ("accepted", "measured", "done", "released") else "closed" if st == "rejected" else "open"] += 1
        runs += sum(1 for r in t.get("results") or [] if _run_time(r, t) > ts_of.get(tid, "9"))
    return f"приняты {states['accepted']}, отклонены {states['closed']}, открыты {states['open']}; запусков после события {runs}"


# ------------------------------------------------------------------ the rules, one function each

def l03_replans(tasks: dict[str, Any], events: list[dict[str, Any]], since: str, until: str) -> Finding:
    """L-03 + L-08: every replan the live framework asked (`task.replan_asked`) and every block for repeated partials
    (`task.partial_limit`, `task.partial_same_unmet`) — would the new rules have stopped the task at that moment?"""
    olds = [e for e in events if e["kind"] in ("task.replan_asked", "task.partial_limit", "task.partial_same_unmet")]
    counts = {m: 0 for m in MODES}
    ex, same, changed_ids, ts_of = [], [], [], {}
    for e in olds:
        t = tasks.get(str(e["subject"]))
        if not t:
            continue
        base = as_of(t, e["ts"])
        for m in MODES:
            if rules.decide(with_mode(base, m)) not in ("stuck", "run_limit"):
                counts[m] += 1
        view = base
        new = rules.decide(view)
        res = rules.epoch_results(view)
        if new not in ("stuck", "run_limit"):
            changed_ids.append(t["id"])
            ts_of.setdefault(t["id"], e["ts"][:19])
            kinds = sorted({k for k in (rules.abort_kind(r) for r in res) if k})
            why = (("aborts: " + ", ".join(kinds)) if kinds else f"{len(res)} run(s) in the epoch, {rules.failures(view)} without progress")
            ex.append(f"{t['id']} ({e['kind'].split('.')[-1]} → {new or 'runs on'}; {why})")
        else:
            same.append(f"{t['id']} ({e['kind'].split('.')[-1]}: {len(res)} run(s) in the epoch, {rules.failures(view)} without progress → {new})")
    return Finding("L-03/L-08: остановка задачи после неудач (перепланировка, «частичный» подряд)", len(olds), counts["as_read"], ex[:EXAMPLES],
                   f"итог без полей продвижения: «без поля = нет продвижения» → иначе {counts['no_field_no_progress']}, «без поля = есть» → иначе "
                   f"{counts['no_field_progress']}; время итога — по записи, где прогон взял задачу",
                   same=same[:EXAMPLES], outcome=outcome(tasks, changed_ids, ts_of))


def l03_run_limit(tasks: dict[str, Any], events: list[dict[str, Any]], since: str, until: str) -> Finding:
    """L-03: tasks that took more than TASK_RUN_LIMIT runs inside one epoch in the window — the new version would have
    put them to the PO after the fifth (a stop the live framework did not make)."""
    hits = []
    for t in tasks.values():
        runs = [r for r in t.get("results") or [] if _in(_run_time(r, t), since, until)]
        if len(runs) <= rules.TASK_RUN_LIMIT:
            continue
        view = as_of(t, until)
        if len(rules.epoch_results(view)) > rules.TASK_RUN_LIMIT:
            hits.append(f"{t['id']} ({len(rules.epoch_results(view))} runs)")
    return Finding("L-03: предел 5 запусков в эпохе (новые остановки)", 0, len(hits), hits[:EXAMPLES], "остановок, которых живой фреймворк не делал")


def l02_no_proof(tasks: dict[str, Any], events: list[dict[str, Any]], since: str, until: str) -> Finding:
    """L-02: «accepted without external proof» after three inconclusive reviews — the new version never accepts."""
    hits = [t["id"] for t in tasks.values() for h in t.get("history") or []
            if NO_PROOF_NOTE in str(h.get("note") or "") and _in(h.get("ts"), since, until)]
    return Finding("L-02: «принято без проверки»", len(hits), len(hits), hits[:EXAMPLES], "каждое стало бы возвратом роли или вопросом PO")


def l21_cjm(tasks: dict[str, Any], events: list[dict[str, Any]], since: str, until: str) -> Finding:
    """L-21: defects filed by the CJM check. A defect whose evidence is a time limit / the test guest's limit / the network
    is not filed at all; the others would have waited for a replay — counted as «would not be filed» only when the PO
    rejected the defect later (оценка: the replay's outcome is not in the data)."""
    filed = [e for e in events if e["kind"] == "cjm.fail_task"]
    infra, rejected_rest = [], []
    for e in filed:
        t = tasks.get(str(e["subject"]))
        if not t:
            continue
        if infra_failure(str(t.get("problem") or "")):
            infra.append(t["id"])
        elif t.get("state") == "rejected":
            rejected_rest.append(t["id"])
    return Finding("L-21: дефекты проверки путей", len(filed), len(infra), (infra + rejected_rest)[:EXAMPLES],
                   "точно — заведены по обрыву (таймаут, лимит гостя, сеть); по оценке — отклонённые PO позже: их снял бы повтор, если бы он прошёл "
                   "(исхода повтора в данных нет)", estimate=len(rejected_rest))


def l26_editor(tasks: dict[str, Any], events: list[dict[str, Any]], since: str, until: str) -> Finding:
    """L-26: editor rounds that rejected some texts and approved others — the live framework held all of them."""
    hits = []
    for e in events:
        if e["kind"] != "writer.editor":
            continue
        v = (e["detail"] or {}).get("verdicts") or {}
        rej = [n for n, x in v.items() if x not in ("approve", "revise")]
        ok = [n for n, x in v.items() if x == "approve"]
        if rej and ok:
            hits.append(f"{e['subject']} ({len(ok)} одобрено, {len(rej)} отклонено)")
    return Finding("L-26: отказ редактора по части текстов держал остальные", len(hits), len(hits), hits[:EXAMPLES],
                   "одобренные тексты этих кругов вышли бы сразу")


def l26_factcheck(tasks: dict[str, Any], events: list[dict[str, Any]], since: str, until: str) -> Finding:
    """L-26: partial releases after the fact-check (or the product's check after the fact fix) — the live framework asked
    the PO about the dirty texts; the new version gives each to the writer as a task of its own."""
    fc = [e for e in events if e["kind"] in ("writer.factcheck_partial", "writer.check_after_factfix")]
    return Finding("L-26: грязный по фактчеку текст — вопрос PO заменяется задачей автору", len(fc), len(fc), [str(e["subject"]) for e in fc][:EXAMPLES],
                   "способ, а не исход: текст и так выпадал из выпуска; меняется, кто и как его возвращает")


def l08_reblocked(tasks: dict[str, Any], events: list[dict[str, Any]], since: str, until: str) -> Finding:
    """L-08: a decision (the PO, the owner, the operator moved the task to ready) followed by a «stuck» block before any
    new run — the old count of failures stopped the task again at once."""
    hits = []
    for t in tasks.values():
        hist = t.get("history") or []
        for i, h in enumerate(hist):
            if not (_in(h.get("ts"), since, until) and h.get("to") == "ready" and h.get("from") in ("blocked", "waiting_owner") and is_decider(h.get("actor"))):
                continue
            nxt = next((x for x in hist[i + 1:] if x.get("to") != "ready"), None)
            runs_between = [r for r in t.get("results") or [] if str(h.get("ts"))[:16] <= _run_time(r, t) <= str((nxt or {}).get("ts") or "9")[:16]]
            if nxt and nxt.get("to") == "blocked" and STUCK_NOTE.search(str(nxt.get("note") or "")) and not runs_between:
                hits.append(f"{t['id']} ({h.get('actor')} {str(h.get('ts'))[:16]})")
                break
    return Finding("L-08: решение PO/оператора не обнуляло счёт — задача снова встала без запуска", len(hits), len(hits), hits[:EXAMPLES])


def l03_truly_stuck(tasks: dict[str, Any], events: list[dict[str, Any]], since: str, until: str) -> Finding:
    """The other side of L-03: tasks that really did not move — three runs in a row in the window without progress (read
    as the new rules read them). The new version stops each of them; was it stopped by the live framework too?"""
    stuck_kinds = ("task.replan_asked", "task.partial_limit", "task.partial_same_unmet")
    stopped = {str(e["subject"]) for e in events if e["kind"] in stuck_kinds}
    hits, both = [], []
    for t in tasks.values():
        every = list(t.get("results") or [])
        streak = 0
        for i, r in enumerate(every):
            if not _in(_run_time(r, t), since, until):
                continue
            streak = streak + 1 if rules.is_failure(r, every[i - 1] if i else None) else 0
            if streak >= rules.FAIL_THRESHOLD:
                hits.append(t["id"])
                if t["id"] in stopped:
                    both.append(t["id"])
                break
    return Finding("L-03: задачи, которые правда не двигались (3 запуска подряд без продвижения)", len(hits), len(hits) - len(both),
                   [x for x in hits if x not in both][:EXAMPLES],
                   f"новая версия останавливает все; живой фреймворк остановил {len(both)} из них, остальные шли дальше",
                   same=both[:EXAMPLES])


RULES: list[Callable[..., Finding]] = [l03_replans, l03_truly_stuck, l03_run_limit, l08_reblocked, l02_no_proof, l21_cjm, l26_editor, l26_factcheck]


def play(product_dir: Path, since: str = DEFAULT_SINCE, until: str = DEFAULT_UNTIL) -> list[Finding]:
    tasks = load_tasks(product_dir)
    events = load_events(product_dir, since, until)
    log.info("%s: %d tasks, %d events in %s … %s", product_dir.name, len(tasks), len(events), since, until)
    return [rule(tasks, events, since, until) for rule in RULES]


def render(results: dict[str, list[Finding]], since: str, until: str) -> str:
    out = [f"# Проигрывание журнала {since} … {until} через правила новой версии", "",
           "Правило → решений живого фреймворка в окне → сколько из них новая версия решила бы иначе → примеры.", ""]
    for product, findings in results.items():
        out += [f"## {product}", "",
                "| Правило | Решений было | Так же | Иначе, точно | Иначе, по оценке сверху | Чем кончились изменённые | Примеры «иначе» | Примеры «так же» | На чём держится |",
                "|---|---|---|---|---|---|---|---|---|"]
        for f in findings:
            kept = max(0, f.old - f.changed - f.estimate) if f.old else 0
            out.append(f"| {f.rule} | {f.old} | {kept} | {f.changed} | {f.estimate or '—'} | {f.outcome or '—'} | {', '.join(f.examples) or '—'} | "
                       f"{', '.join(f.same) or '—'} | {f.note or '—'} |")
        out.append("")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="team.replay", description="the journal player: old decisions against the new rules")
    ap.add_argument("copy", help="a copy of the state: <copy>/products/<slug>/backlog, team.db")
    ap.add_argument("--since", default=DEFAULT_SINCE)
    ap.add_argument("--until", default=DEFAULT_UNTIL)
    ap.add_argument("--product", action="append", help="only these products (default: every one in the copy)")
    ap.add_argument("--out", help="write the markdown report here (default: stdout)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    root = Path(a.copy) / "products"
    products = a.product or sorted(p.name for p in root.iterdir() if (p / "backlog").is_dir())
    results = {p: play(root / p, a.since, a.until) for p in products}
    text = render(results, a.since, a.until)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        log.info("report → %s", a.out)
    else:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
