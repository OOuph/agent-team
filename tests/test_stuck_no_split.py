"""The stuck question does not offer «split it» for a task whose branch moves (owner 03.12, after ai-battles T-1294).

T-1294: two partial runs, a commit of its own on task/T-1294 (b718590); the guard asked the PO «Re-scope it, split it, or
close it.» and the PO split it. Owner: «убрать вариант split it … когда ветка задачи движется (есть новые коммиты);
остаются re-scope it и close it; если ветка не движется, вопрос как прежде». `cycle.escalation.no_split_when_moving`."""
from __future__ import annotations

from pathlib import Path

from team import config as C
from team import gitops
from team.cycle import Cycle, stuck_choices

from test_parallel_lanes import _product, _settings


def test_the_choices_drop_split_only_for_a_moving_branch_with_the_switch():
    assert stuck_choices(moving=False, no_split=False) == "Re-scope it, split it, or close it."
    assert stuck_choices(moving=True, no_split=False) == "Re-scope it, split it, or close it."
    assert stuck_choices(moving=False, no_split=True) == "Re-scope it, split it, or close it."
    moving = stuck_choices(moving=True, no_split=True, commits=2)
    assert "split it" not in moving.lower().replace("do not split it", "") and "re-scope it" in moving.lower() and "close it" in moving.lower()
    assert "2 commit" in moving and "do not split" in moving.lower()


def test_the_switch_is_off_by_default(tmp_path: Path):
    assert C.ESCALATION_DEFAULTS["no_split_when_moving"] is False
    p = _product(_settings(tmp_path), extra="cycle:\n  escalation:\n    no_split_when_moving: true\n")
    assert p.escalation_cfg["no_split_when_moving"] is True


def test_the_branch_moves_when_it_has_commits_of_its_own(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    repo = p.repo_dir
    c = Cycle(st, p, None, "c1")
    gitops.git(repo, "checkout", "-q", "-b", "task/T-0001")
    assert c.branch_commits(repo) == 0
    (repo / "scan.mjs").write_text("// scanner\n", encoding="utf-8")
    gitops.git(repo, "add", "-A"); gitops.git(repo, "commit", "-q", "-m", "scanner")
    assert c.branch_commits(repo) == 1
    c.store.close()
