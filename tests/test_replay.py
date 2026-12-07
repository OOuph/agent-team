"""The journal player (team/replay.py, plan step Н-2): old decisions read from a copy of the state against the new rules."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
import yaml

from team import replay

pytestmark = pytest.mark.nv


def _copy(tmp_path: Path) -> Path:
    d = tmp_path / "products" / "site"
    (d / "backlog").mkdir(parents=True)
    tasks = {
        # stuck by the old count right after the PO's answer — no run in the new epoch (L-08 / L-03)
        "T-0001": {"id": "T-0001", "role": "developer", "state": "blocked",
                   "results": [{"run_id": f"20261203T0{h}00-exec-T-0001", "status": "partial", "summary": "half", "no_new_commit": True} for h in (1, 2, 3)],
                   "history": [{"ts": "2026-12-03T03:30:00+00:00", "actor": "dispatcher", "from": "ready", "to": "blocked", "note": "stuck: 3 failed attempts"},
                               {"ts": "2026-12-03T04:00:00+00:00", "actor": "po", "from": "blocked", "to": "ready", "note": "answered Q-0001"},
                               {"ts": "2026-12-03T04:01:00+00:00", "actor": "dispatcher", "from": "ready", "to": "blocked", "note": "stuck: 3 failed attempts on this goal"}]},
        # accepted without proof (L-02)
        "T-0002": {"id": "T-0002", "state": "accepted", "results": [],
                   "history": [{"ts": "2026-12-04T10:00:00+00:00", "actor": "reviewer", "from": "released", "to": "accepted",
                                "note": "inconclusive 3×: accepted without external proof"}]},
        # a CJM defect filed on a time limit (L-21)
        "T-0003": {"id": "T-0003", "state": "proposed", "title": "CJM `duel` fails on the live site: Duel",
                   "problem": "The daily CJM check T-0009 failed journey `duel` on the live site: Timeout 30000ms exceeded", "results": [], "history": []},
    }
    for tid, t in tasks.items():
        (d / "backlog" / f"{tid}.yaml").write_text(yaml.safe_dump(t, allow_unicode=True), encoding="utf-8")
    con = sqlite3.connect(d / "team.db")
    con.execute("CREATE TABLE events(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, kind TEXT, subject TEXT, actor TEXT, detail TEXT)")
    for ts, kind, subj, det in (("2026-12-03T04:01:00+00:00", "task.replan_asked", "T-0001", {"failures": 3}),
                                ("2026-12-05T09:00:00+00:00", "cjm.fail_task", "T-0003", {"journey": "duel"}),
                                ("2026-12-05T10:00:00+00:00", "writer.editor", "T-0004", {"verdicts": {"a.md": "approve", "b.md": "approve", "c.md": "reject"}})):
        con.execute("INSERT INTO events(ts, kind, subject, actor, detail) VALUES (?, ?, ?, ?, ?)", (ts, kind, subj, "dispatcher", json.dumps(det)))
    con.commit()
    con.close()
    return tmp_path


def test_every_rule_reads_its_decisions_and_says_what_would_change(tmp_path: Path):
    root = _copy(tmp_path)
    got = {f.rule.split(":")[0]: f for f in replay.play(root / "products" / "site", "2026-12-03", "2026-12-06")}
    assert got["L-03/L-08"].old == 1 and got["L-03/L-08"].changed == 1 and "T-0001" in got["L-03/L-08"].examples[0]
    assert got["L-08"].changed == 1
    assert got["L-02"].old == got["L-02"].changed == 1
    assert got["L-21"].old == 1 and got["L-21"].changed == 1 and "точно: 1" in got["L-21"].note
    assert got["L-26"].changed == 1 and "2 одобрено, 1 отклонено" in got["L-26"].examples[0]


def test_the_command_writes_the_report(tmp_path: Path):
    root = _copy(tmp_path)
    out = tmp_path / "report.md"
    assert replay.main([str(root), "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert "## site" in text and "| L-02: «принято без проверки» | 1 | 1 |" in text
