"""R-3 (new version): a task that changes what a visitor sees names a role and a step; a missing role blocks nothing."""
from __future__ import annotations

from pathlib import Path

import pytest

from team import gitops
from team.cycle import Cycle
from team.store import Store

from test_parallel_lanes import LaneRunner, _commit, _events, _product, _settings, _state

pytestmark = pytest.mark.nv

VISION_ROLES = "# V\n\n## Роли и пути\n\n### Болельщик перед матчем\n- Шаги: главная → матч → прогноз\n- Признак успеха: дочитал\n"


def _site(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st, extra="site_base: http://127.0.0.1:8080\ncycle:\n  design_review:\n    paths: ['site/**']\n")
    (p.dir / "VISION.md").write_text(VISION_ROLES, encoding="utf-8")
    return st, p


def _dev_task(p, title: str, **extra) -> str:
    s = Store(p.dir)
    t = s.create_task(title=title, type_="feature", problem="p", scope="site/", acceptance=["works"], goal="G1", created_by="owner",
                      role="developer", state="ready")
    t.update(extra)
    s.save_task(t)
    s.close()
    return t["id"]


def test_a_visible_task_without_a_role_is_merged_and_is_a_line_of_the_digest(tmp_path: Path):
    st, p = _site(tmp_path)
    tid = _dev_task(p, "the league switcher")
    r = LaneRunner()
    r.work["developer"] = lambda cwd, n: _commit(cwd, "site/league.html", "<ul></ul>\n", "the switcher")
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["execute"])
    cyc.store.close()
    assert _state(p, tid)["state"] not in ("blocked", "ready")                     # taken and merged: not held for the role
    assert [e["subject"] for e in _events(p, "task.visible_without_role")] == [tid]
    from team import report
    from datetime import datetime, timedelta, timezone
    s = Store(p.dir)
    led = report.product_ledger(p, s, datetime.now(timezone.utc) - timedelta(hours=1))
    s.close()
    assert [x["task"] for x in led["dispatcher"]["without_role"]] == [tid]


def test_a_task_touching_only_invisible_files_or_with_a_role_is_no_line(tmp_path: Path):
    st, p = _site(tmp_path)
    a = _dev_task(p, "a script")
    b = _dev_task(p, "the forecast block", story={"role": "Болельщик перед матчем", "step": "прогноз", "text": "как болельщик…"})
    r = LaneRunner()
    r.work["developer"] = lambda cwd, n: _commit(cwd, "scripts/x.py" if cwd.name == a else "site/match.html", f"{cwd.name}\n", "work")
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["execute"])
    cyc.store.close()
    assert _events(p, "task.visible_without_role") == []


def test_the_pos_prompt_names_the_roles_and_the_rule_and_an_owner_task_gets_its_role(tmp_path: Path):
    from team import prompts
    st, p = _site(tmp_path)
    tid = _dev_task(p, "the owner's task")
    s = Store(p.dir)
    txt = prompts.po_prompt(p, s, cycle_id="c", observations=[], questions=[], metrics_md="", spent_today=0, cap=5, max_ready=3, idle=False)
    s.close()
    assert "# ROLES OF THE USERS" in txt and "Болельщик перед матчем: главная → матч → прогноз" in txt and "story:" in txt
    cyc = Cycle(st, p, LaneRunner(), "c1")
    cyc.apply_task_edits([{"task_id": tid, "story": {"role": "Болельщик перед матчем", "step": "прогноз", "text": "как болельщик…"}}])
    cyc.store.close()
    assert _state(p, tid)["story"]["role"] == "Болельщик перед матчем"


def test_without_design_review_paths_the_sites_public_folder_is_what_visitors_see(tmp_path: Path):
    """The second independent check of 07.12: R-3 read «visible» only from `cycle.design_review.paths`; the race's profile and
    product leave it empty, so the line never appeared there. Without those globs the site's `repo.public_dir` is visible."""
    st = _settings(tmp_path)
    p = _product(st, extra="site_base: http://127.0.0.1:8080\n")
    (p.dir / "VISION.md").write_text(VISION_ROLES, encoding="utf-8")
    tid = _dev_task(p, "the league page")
    r = LaneRunner()
    r.work["developer"] = lambda cwd, n: _commit(cwd, "public/league.html", "<ul></ul>\n", "the page")
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["execute"])
    cyc.store.close()
    assert [e["subject"] for e in _events(p, "task.visible_without_role")] == [tid]
