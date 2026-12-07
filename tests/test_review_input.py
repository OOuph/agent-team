"""L-05 (new version): what the review looks at comes from the task and the diff, not from the author's report.

Hit the Line 04.12: the pages for the screenshots were taken from the author's `how_to_verify`, so the author chose what
the reviewer saw; a report of raw.githubusercontent links put the review into a checkout although the change touched a
page the visitors see."""
from __future__ import annotations

from pathlib import Path

import pytest

from team import gitops
from team.cycle import Cycle

from test_parallel_lanes import LaneRunner, _commit, _product, _settings

pytestmark = pytest.mark.nv

SITE = "https://site.example"


def test_the_pages_for_the_shots_are_the_tasks_not_the_authors(tmp_path: Path, monkeypatch):
    import subprocess
    import team.cycle as cyc_mod
    st, p = _site_product(tmp_path)
    shot: list[str] = []

    def fake_run(cmd, *a, **kw):
        if "screenshot" in cmd:
            shot.append(cmd[cmd.index("screenshot") + 1])
        return subprocess.CompletedProcess(cmd, 1, "", "no browser in the test")
    monkeypatch.setattr(cyc_mod.subprocess, "run", fake_run)
    t = {"id": "T-1", "scope": f"the league switcher on {SITE}/a/", "acceptance": ["shows 7 leagues"], "problem": "names are cut"}
    result = {"how_to_verify": [f"{SITE}/b/ — look at the header"]}
    cyc = Cycle(st, p, LaneRunner(), "c1")
    cyc.review_shots(t, result, tmp_path / "work")
    cyc.store.close()
    assert shot and set(shot) == {f"{SITE}/a/"}                           # the task's page only, never the author's /b/


def _site_product(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st, extra=f"site_base: {SITE}\ncycle:\n  design_review:\n    paths: ['site/**']\n")
    return st, p


def test_raw_links_in_the_report_do_not_hide_a_visible_change_from_the_live_review(tmp_path: Path):
    st, p = _site_product(tmp_path)
    _commit(p.repo_dir, "site/league.html", "<ul><li>7 leagues</li></ul>\n", "the switcher")
    sha = gitops.head(p.repo_dir)
    cyc = Cycle(st, p, LaneRunner(), "c1")
    t = {"id": "T-1", "released_sha": sha, "results": [{"how_to_verify": ["https://raw.githubusercontent.com/o/r/abc/site/league.html"]}]}
    assert cyc.wants_checkout(t, sha) is False                          # a visitor sees it: the live site
    _commit(p.repo_dir, "scripts/tool.py", "print(1)\n", "a tool")
    sha2 = gitops.head(p.repo_dir)
    assert cyc.wants_checkout({"id": "T-2"}, sha2) is True               # nothing a visitor sees: the checkout
    assert cyc.wants_checkout({"id": "T-3", "visible": True}, sha2) is False   # the PO marked it visible
    cyc.store.close()


def test_a_report_of_raw_links_does_not_send_a_visible_change_to_the_checkout(tmp_path: Path, monkeypatch):
    """The review itself: the merged commit changes a page visitors see, the author's report lists only raw links — the
    review goes to the live site (no read-only checkout, no `repo_only`)."""
    from team.runner import RunResult
    st, p = _site_product(tmp_path)
    _commit(p.repo_dir, "site/league.html", "<ul><li>7 leagues</li></ul>\n", "the switcher")
    sha = gitops.head(p.repo_dir)
    from team.store import Store
    s = Store(p.dir)
    t = s.create_task(title="league switcher", type_="feature", problem="p", scope="site/", acceptance=["7 leagues"], goal="G1",
                      created_by="po", state="ready", role="developer")
    s.add_result(t["id"], {"status": "done", "how_to_verify": [f"https://raw.githubusercontent.com/o/r/{sha}/site/league.html"]})
    s.transition(t["id"], "released", "dispatcher", "merged", force=True, released_sha=sha, released_at="2026-12-07T10:00:00+00:00")
    t = s.task(t["id"])
    seen = {}

    class R(LaneRunner):
        def run(self, role, prompt, schema, *, cwd, allowed_tools=None, **kw):
            seen.setdefault("cwd", cwd)
            return RunResult(ok=False, structured=None, error="stop", raw="", cost_usd=0.0, num_turns=0)
    Cycle(st, p, R(), "c1").review_task(t)
    after = s.task(t["id"])
    s.close()
    assert not after.get("repo_only") and not str(seen["cwd"]).endswith("checkout")
