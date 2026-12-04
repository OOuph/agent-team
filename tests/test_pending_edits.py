"""Edits queued for a product's lock (04.12, framework backlog P0): chained cycles kept the product lock from operator scripts
waiting with flock for 15–40 minutes; the cycle now runs the queued edits itself, under its lock, before it reads product.yaml."""
from __future__ import annotations

from pathlib import Path

from team import cli, pending
from team import config as C


def _settings(tmp_path: Path, guards: dict | None = None) -> C.Settings:
    raw = C._merge(C.DEFAULTS, {"cycle": {"guards": guards}} if guards else {})
    st = C.Settings(raw, tmp_path, tmp_path / "products", tmp_path / "data", tmp_path / "data" / "repos")
    return st


def _product(st: C.Settings, slug: str, body: str = "") -> C.Product:
    d = st.products_dir / slug
    d.mkdir(parents=True)
    (d / "product.yaml").write_text(f"slug: {slug}\nname: {slug}\nhost: ''\nbudget_usd_per_day: 50\n{body}", encoding="utf-8")
    (d / "VISION.md").write_text(f"# {slug}\n", encoding="utf-8")
    return C.load_product(st, d)


def _script(tmp_path: Path, name: str, body: str) -> Path:
    f = tmp_path / name
    f.write_text("#!/usr/bin/env bash\nset -e\ncd \"$DISPATCHER_DIR\"\n" + body, encoding="utf-8")
    return f


def test_queued_edits_run_in_order_and_a_failure_is_said(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st, "site")
    pending.add(st, "site", _script(tmp_path, "a.sh", "sed -i.bak 's/budget_usd_per_day: 50/budget_usd_per_day: 70/' products/site/product.yaml\n"))
    pending.add(st, "site", _script(tmp_path, "b.sh", "echo broken >&2; exit 3\n"))
    told: list[str] = []
    res = pending.apply(st, "site", notify=told.append)
    assert [r["ok"] for r in res] == [True, False]
    assert "budget_usd_per_day: 70" in (p.dir / "product.yaml").read_text()
    q = pending.queue_dir(st, "site")
    assert len(list((q / "done").glob("*a.sh"))) == 1 and len(list((q / "failed").glob("*b.sh"))) == 1
    assert "broken" in next((q / "failed").glob("*b.sh.log")).read_text()
    assert len(told) == 1 and "код 3" in told[0]
    assert pending.waiting(st, "site") == []


class _FakeCycle:
    seen: list[float] = []

    def __init__(self, st, p, runner, cycle_id, dry_run=False):
        self.p = p

    def run(self, phases=None):
        _FakeCycle.seen.append(self.p.daily_cap)
        return {"phases": [], "runs": 0, "spent_usd": 0}

    def chain_reason(self, res):
        return False, "test"


def test_the_cycle_runs_the_queue_under_its_lock_before_reading_product_yaml(tmp_path: Path, monkeypatch):
    st = _settings(tmp_path, {"pending_edits": True})
    _product(st, "site")
    pending.add(st, "site", _script(tmp_path, "cap.sh", "sed -i.bak 's/budget_usd_per_day: 50/budget_usd_per_day: 90/' products/site/product.yaml\n"))
    monkeypatch.setattr(cli.C, "load", lambda *a, **k: st)
    monkeypatch.setattr(cli, "Cycle", _FakeCycle)
    _FakeCycle.seen = []
    assert cli.main(["cycle", "--product", "site", "--phase", "collect"]) == 0
    assert _FakeCycle.seen == [90.0]                                         # this cycle already has the edit
    assert pending.waiting(st, "site") == []


def test_off_by_default_the_queue_waits(tmp_path: Path, monkeypatch):
    st = _settings(tmp_path)
    _product(st, "site")
    pending.add(st, "site", _script(tmp_path, "cap.sh", "exit 0\n"))
    monkeypatch.setattr(cli.C, "load", lambda *a, **k: st)
    monkeypatch.setattr(cli, "Cycle", _FakeCycle)
    assert cli.main(["cycle", "--product", "site", "--phase", "collect"]) == 0
    assert len(pending.waiting(st, "site")) == 1
