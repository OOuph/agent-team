"""Signals of a stalled task (04.12, Hit the Line «Да, передай»): hittheline T-0443 sat 6 h 10 min `in_progress` for a run that
was gone, and its review was inconclusive three times for one reason before «accepted without external proof»."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from team import config as C
from team.cycle import Cycle
from team.runner import RunResult
from team.store import Store


def _setup(tmp_path: Path, guards: dict) -> tuple[C.Settings, C.Product]:
    raw = C._merge(C.DEFAULTS, {"cycle": {"guards": guards}})
    st = C.Settings(raw, tmp_path, tmp_path / "products", tmp_path / "data", tmp_path / "data" / "repos")
    d = st.products_dir / "p1"
    d.mkdir(parents=True)
    (d / "product.yaml").write_text("slug: p1\nname: p1\nhost: ''\nbudget_usd_per_day: 500\n")
    (d / "VISION.md").write_text("# p1\n")
    return st, C.load_product(st, d)


def _stuck_task(p: C.Product, minutes_ago: int) -> str:
    s = Store(p.dir)
    t = s.create_task(title="t", type_="feature", problem="p", scope="s", acceptance=["a"], goal="g", created_by="po", state="ready")
    s.transition(t["id"], "in_progress", "dispatcher", "started", force=True, assignee_run="20261203T2033-exec-" + t["id"])
    t = s.task(t["id"])
    t["history"][-1]["ts"] = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")
    s.save_task(t)
    s.close()
    return t["id"]


def test_a_task_in_progress_for_a_gone_run_is_said_once(tmp_path: Path, monkeypatch):
    st, p = _setup(tmp_path, {"stall_signal": True, "stall_min": 30})
    old, fresh = _stuck_task(p, 370), _stuck_task(p, 5)
    told: list[str] = []
    monkeypatch.setattr(Cycle, "tell_owner", lambda self, text: told.append(text))
    c = Cycle(st, p, None, "20261204T0900")
    assert c.stall_signal() == 1 and old in told[0] and "выключен" in told[0]
    assert c.stall_signal() == 0                                    # once per run
    c.store.close()
    st2, p2 = _setup(tmp_path / "off", {})
    _stuck_task(p2, 370)
    c2 = Cycle(st2, p2, None, "20261204T0900")
    assert c2.stall_signal() == 0                                   # off by default
    c2.store.close()


def test_the_second_inconclusive_review_with_the_same_reason_is_said(tmp_path: Path, monkeypatch):
    st, p = _setup(tmp_path, {"inconclusive_signal": True})
    s = Store(p.dir)
    t = s.create_task(title="t", type_="feature", problem="p", scope="s", acceptance=["a"], goal="g", created_by="po", state="released")
    s.close()
    told: list[str] = []
    monkeypatch.setattr(Cycle, "tell_owner", lambda self, text: told.append(text))
    c = Cycle(st, p, None, "c1")
    rep = {"verdict": "inconclusive", "inconclusive_reason": "not_observable", "summary": "every repository URL returns 404",
           "criteria": [], "steps": []}
    rr = RunResult(True, rep, {}, 0.1, 2, None, session_id="s", duration_s=1.0)
    c.apply_review(c.store.task(t["id"]), rr)
    assert told == []
    c.apply_review(c.store.task(t["id"]), rr)
    assert len(told) == 1 and "2×" in told[0] and "not_observable" in told[0]
    assert [e for e in c.store.events() if e["kind"] == "review.inconclusive_twice"]
    c.store.close()
