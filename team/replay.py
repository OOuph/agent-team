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
    changed: int                   # of them, decided otherwise by the new rules
    examples: list[str] = field(default_factory=list)
    note: str = ""                 # what the number rests on (an «оценка» says so)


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


def _run_time(r: dict[str, Any]) -> str:
    m = re.match(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})", str(r.get("run_id") or ""))
    return f"{m[1]}-{m[2]}-{m[3]}T{m[4]}:{m[5]}" if m else str(r.get("at") or "")[:16]


def as_of(t: dict[str, Any], ts: str) -> dict[str, Any]:
    """The task as the new rules would have seen it at moment `ts`: the results of runs started before it, and its epoch
    opened by the last decision (a move to `ready` by the PO, the owner or the operator) before it."""
    res = [r for r in t.get("results") or [] if (_run_time(r) or "0") <= ts[:16]]
    hist = [h for h in t.get("history") or [] if str(h.get("ts") or "")[:19] <= ts[:19]]
    view = {**t, "results": res, "history": hist}
    view.pop("epoch", None)
    for h in reversed(hist):
        if h.get("to") == "ready" and h.get("from") in ("blocked", "waiting_owner") and is_decider(h.get("actor")):
            at = str(h.get("ts") or "")[:16]
            view["epoch"] = {"n": 1, "at": str(h.get("ts")), "by": h.get("actor"),
                             "results": len([r for r in res if (_run_time(r) or "0") < at])}
            break
    return view


# ------------------------------------------------------------------ the rules, one function each

def l03_replans(tasks: dict[str, Any], events: list[dict[str, Any]], since: str, until: str) -> Finding:
    """L-03 + L-08: every replan the live framework asked (`task.replan_asked`) and every block for repeated partials
    (`task.partial_limit`, `task.partial_same_unmet`) — would the new rules have stopped the task at that moment?"""
    olds = [e for e in events if e["kind"] in ("task.replan_asked", "task.partial_limit", "task.partial_same_unmet")]
    changed, ex = 0, []
    for e in olds:
        t = tasks.get(str(e["subject"]))
        if not t:
            continue
        view = as_of(t, e["ts"])
        new = rules.decide(view)
        if new not in ("stuck", "run_limit"):
            changed += 1
            kinds = sorted({k for k in (rules.abort_kind(r) for r in rules.epoch_results(view)) if k})
            why = ("aborts: " + ", ".join(kinds)) if kinds else ("progress in the epoch" if new is None else str(new))
            ex.append(f"{t['id']} ({e['kind'].split('.')[-1]} → {new or 'runs on'}; {why})")
    return Finding("L-03/L-08: остановка задачи после неудач (перепланировка, «частичный» подряд)", len(olds), changed, ex[:EXAMPLES],
                   "решение нового правила на момент события по итогам эпохи; итог без полей продвижения читается по `commit`/`no_new_commit`")


def l03_run_limit(tasks: dict[str, Any], events: list[dict[str, Any]], since: str, until: str) -> Finding:
    """L-03: tasks that took more than TASK_RUN_LIMIT runs inside one epoch in the window — the new version would have
    put them to the PO after the fifth (a stop the live framework did not make)."""
    hits = []
    for t in tasks.values():
        runs = [r for r in t.get("results") or [] if _in(_run_time(r), since, until)]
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
    return Finding("L-21: дефекты проверки путей", len(filed), len(infra) + len(rejected_rest), (infra + rejected_rest)[:EXAMPLES],
                   f"точно: {len(infra)} по обрыву (таймаут, лимит гостя, сеть); оценка: {len(rejected_rest)} отклонённых PO позже — их снял бы повтор")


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
    fc = [e for e in events if e["kind"] in ("writer.factcheck_partial", "writer.check_after_factfix")]
    return Finding("L-26: отказ редактора по части текстов держал остальные", len(hits), len(hits), hits[:EXAMPLES],
                   f"плюс {len(fc)} частичных выпусков после фактчека, где вместо вопроса PO была бы задача автору")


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
            runs_between = [r for r in t.get("results") or [] if str(h.get("ts"))[:16] <= _run_time(r) <= str((nxt or {}).get("ts") or "9")[:16]]
            if nxt and nxt.get("to") == "blocked" and STUCK_NOTE.search(str(nxt.get("note") or "")) and not runs_between:
                hits.append(f"{t['id']} ({h.get('actor')} {str(h.get('ts'))[:16]})")
                break
    return Finding("L-08: решение PO/оператора не обнуляло счёт — задача снова встала без запуска", len(hits), len(hits), hits[:EXAMPLES])


RULES: list[Callable[..., Finding]] = [l03_replans, l03_run_limit, l08_reblocked, l02_no_proof, l21_cjm, l26_editor]


def play(product_dir: Path, since: str = DEFAULT_SINCE, until: str = DEFAULT_UNTIL) -> list[Finding]:
    tasks = load_tasks(product_dir)
    events = load_events(product_dir, since, until)
    log.info("%s: %d tasks, %d events in %s … %s", product_dir.name, len(tasks), len(events), since, until)
    return [rule(tasks, events, since, until) for rule in RULES]


def render(results: dict[str, list[Finding]], since: str, until: str) -> str:
    out = [f"# Проигрывание журнала {since} … {until} через правила новой версии", "",
           "Правило → решений живого фреймворка в окне → сколько из них новая версия решила бы иначе → примеры.", ""]
    for product, findings in results.items():
        out += [f"## {product}", "", "| Правило | Решений было | Изменилось бы | Примеры | На чём держится |", "|---|---|---|---|---|"]
        for f in findings:
            out.append(f"| {f.rule} | {f.old} | {f.changed} | {', '.join(f.examples) or '—'} | {f.note or '—'} |")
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
