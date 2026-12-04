"""Screenshots for a site review (04.12, Hit the Line: the league switcher cut names at 1440 px and `**` showed in a headline;
the reviewer read HTML through team-fetch and could see neither)."""
from __future__ import annotations

from pathlib import Path

import yaml

from team import config as C
from team.cycle import REVIEW_SHOTS_PROMPT, Cycle


def _p(tmp_path: Path, shots: dict | None) -> tuple[C.Settings, C.Product]:
    st = C.Settings(C._merge(C.DEFAULTS, {}), tmp_path, tmp_path / "products", tmp_path / "data", tmp_path / "data" / "repos")
    d = st.products_dir / "site"
    d.mkdir(parents=True)
    body = {"slug": "site", "name": "site", "host": "hittheline.com", "site_base": "https://hittheline.com",
            "cycle": ({"review_shots": shots} if shots is not None else {})}
    (d / "product.yaml").write_text(yaml.safe_dump(body))
    (d / "VISION.md").write_text("# site\n")
    return st, C.load_product(st, d)


def test_settings_and_off_by_default(tmp_path: Path):
    st, p = _p(tmp_path, None)
    assert p.review_shots_cfg["widths"] == []
    st2, p2 = _p(tmp_path / "b", {"widths": [375, 1280, 1440], "max_pages": 2})
    assert p2.review_shots_cfg == {"widths": [375, 1280, 1440], "height": 900, "max_pages": 2}
    st3, p3 = _p(tmp_path / "c", {"widths": [10, 99999]})
    assert p3.review_shots_cfg["widths"] == []


def test_the_pages_of_the_task_are_shot_at_every_width(tmp_path: Path, monkeypatch):
    st, p = _p(tmp_path, {"widths": [375, 1440], "max_pages": 2})
    calls: list[list[str]] = []

    def fake_run(argv, cwd, env, capture_output, text, timeout):
        calls.append(argv)
        Path(cwd, argv[argv.index("--out") + 1]).write_bytes(b"png")
        assert env["TEAM_ALLOWED_HOSTS"] == "hittheline.com"

        class R:
            returncode, stdout, stderr = 0, "", ""
        return R()
    import team.cycle as cyc_mod
    monkeypatch.setattr(cyc_mod.subprocess, "run", fake_run)
    c = Cycle(st, p, None, "c1")
    t = {"id": "T-1", "scope": "the league switcher on https://hittheline.com/leagues/ and https://hittheline.com/",
         "acceptance": ["names are not cut on https://hittheline.com/leagues/championship/"]}
    res = {"how_to_verify": ["https://raw.githubusercontent.com/x/y/z.py", "https://other.example/a"]}
    shots = c.review_shots(t, res, tmp_path / "work")
    assert [(Path(f).name, u, w) for f, u, w in shots] == [
        ("page1-375.png", "https://hittheline.com/leagues/", 375), ("page1-1440.png", "https://hittheline.com/leagues/", 1440),
        ("page2-375.png", "https://hittheline.com/", 375), ("page2-1440.png", "https://hittheline.com/", 1440)]  # max_pages 2, own host only
    assert all("--width" in a for a in calls)
    assert "cut-off text" in REVIEW_SHOTS_PROMPT and "raw markup" in REVIEW_SHOTS_PROMPT
    c.store.close()


def test_no_page_named_means_the_home_page(tmp_path: Path, monkeypatch):
    st, p = _p(tmp_path, {"widths": [1280]})
    import team.cycle as cyc_mod

    def fake_run(argv, cwd, **kw):
        Path(cwd, argv[argv.index("--out") + 1]).write_bytes(b"png")

        class R:
            returncode, stdout, stderr = 0, "", ""
        return R()
    monkeypatch.setattr(cyc_mod.subprocess, "run", fake_run)
    c = Cycle(st, p, None, "c1")
    shots = c.review_shots({"id": "T-2", "scope": "fix the headline"}, None, tmp_path / "w")
    assert [(u, w) for _, u, w in shots] == [("https://hittheline.com/", 1280)]
    c.store.close()


def _repo_with(p: C.Product, path: str) -> str:
    from team import gitops
    r = gitops.init_local(p.repo_dir)
    (r / "DESIGN.md").write_text("# Design\nNav: one row, wraps on small screens.\n")
    gitops.git(r, "add", "-A"); gitops.git(r, "commit", "-q", "-m", "init")
    f = r / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("<nav>7 leagues</nav>\n")
    gitops.git(r, "add", "-A"); gitops.git(r, "commit", "-q", "-m", "T-1: 7 leagues")
    return gitops.head(r)


class _Designer:
    def __init__(self, verdict: dict):
        self.verdict, self.prompts, self.tools = verdict, [], []
        self.roles = {}

    def run(self, role, prompt, schema, **kw):
        from team.runner import RunResult
        self.prompts.append(prompt)
        self.tools.append(kw.get("allowed_tools"))
        return RunResult(True, self.verdict, {"total_cost_usd": 0.1}, 0.1, 3, None, session_id="s", duration_s=1.0)


def test_the_designer_turns_a_pass_into_a_fail_with_a_concrete_remark(tmp_path: Path):
    """Hit the Line 04.12: the switcher built for 3 leagues got 7 and cut their names; no designer saw it."""
    from team.runner import RunResult
    st, p = _p(tmp_path, {"widths": [1440]})
    raw = yaml.safe_load((p.dir / "product.yaml").read_text())
    raw["cycle"]["design_review"] = {"paths": ["templates/**", "static/*.css"]}
    (p.dir / "product.yaml").write_text(yaml.safe_dump(raw))
    p = C.load_product(st, p.dir)
    sha = _repo_with(p, "templates/header.html")
    d = _Designer({"verdict": "fail", "first_failure": "page1-1440.png: the league switcher cuts «Championship» — let it wrap",
                   "summary": "does not hold 7 leagues", "criteria": []})
    c = Cycle(st, p, d, "c1")
    t = {"id": "T-1", "title": "7 leagues", "scope": "add leagues"}
    assert c.design_due(t, sha) is True
    passed = RunResult(True, {"verdict": "pass", "summary": "all criteria met", "criteria": []}, {}, 0.1, 3, None, session_id="s")
    out = c.design_review(t, passed, [("/w/page1-1440.png", "https://hittheline.com/", 1440)], sha, tmp_path / "w")
    assert out.structured["verdict"] == "fail" and out.structured["fail_reason"] == "design"
    assert "cuts «Championship»" in out.structured["first_failure"]
    assert "holds when the data grows" in d.prompts[0] and "Nav: one row" in d.prompts[0] and "templates/header.html" in d.prompts[0]
    assert d.tools[0] == ["Read"]
    d2 = _Designer({"verdict": "pass", "summary": "fine", "criteria": []})
    c2 = Cycle(st, p, d2, "c2")
    assert c2.design_review(t, passed, [("/w/a.png", "u", 375)], sha, tmp_path / "w") is passed
    c.store.close(); c2.store.close()


def test_the_designer_is_not_called_for_files_nobody_sees(tmp_path: Path):
    st, p = _p(tmp_path, None)
    raw = yaml.safe_load((p.dir / "product.yaml").read_text())
    raw["cycle"]["design_review"] = {"paths": ["templates/**"]}
    (p.dir / "product.yaml").write_text(yaml.safe_dump(raw))
    p = C.load_product(st, p.dir)
    sha = _repo_with(p, "scripts/review_dossier.py")
    c = Cycle(st, p, None, "c1")
    assert c.design_due({"id": "T-2"}, sha) is False
    assert c.design_due({"id": "T-3", "visible": True}, sha) is True               # the PO's mark is enough
    st2, p2 = _p(tmp_path / "off", None)
    assert Cycle(st2, p2, None, "c1").design_due({"id": "T-4", "visible": True}, sha) is False   # off without paths
    c.store.close()


def _with_design(p: C.Product, st: C.Settings, build: str) -> C.Product:
    raw = yaml.safe_load((p.dir / "product.yaml").read_text())
    raw.setdefault("cycle", {})["design_review"] = {"paths": ["templates/**"], "build_cmd": build, "serve_dir": "public"}
    raw["repo"] = {"url": "", "branch": "main", "kind": "static"}
    (p.dir / "product.yaml").write_text(yaml.safe_dump(raw))
    return C.load_product(st, p.dir)


def test_the_site_is_built_from_the_held_commit_and_served_here(tmp_path: Path):
    """Owner 04.12 «Да, до слияния»: the designer judges the site built from the task's branch, nothing merged yet."""
    import urllib.request
    st, p = _p(tmp_path, None)
    p = _with_design(p, st, "mkdir -p public && cp templates/header.html public/index.html")
    sha = _repo_with(p, "templates/header.html")
    c = Cycle(st, p, None, "c1")
    proc, base, err = c.local_site({"id": "T-1"}, sha, tmp_path / "w")
    try:
        assert err == "" and base.startswith("http://127.0.0.1:")
        assert "7 leagues" in urllib.request.urlopen(base + "/", timeout=10).read().decode()
    finally:
        proc.terminate(); proc.wait(timeout=10)
    p2 = _with_design(_p(tmp_path / "b", None)[1], C.Settings(C._merge(C.DEFAULTS, {}), tmp_path / "b", tmp_path / "b" / "products", tmp_path / "b" / "data", tmp_path / "b" / "data" / "repos"), "echo BUILD-BROKE >&2; exit 3")
    sha2 = _repo_with(p2, "templates/header.html")
    c2 = Cycle(p2.st, p2, None, "c1")
    proc2, base2, err2 = c2.local_site({"id": "T-2"}, sha2, tmp_path / "w2")
    assert proc2 is None and "exit 3" in err2 and "BUILD-BROKE" in err2
    c.store.close(); c2.store.close()


def test_a_branch_that_changes_what_visitors_see_is_held_for_review(tmp_path: Path):
    from team import gitops
    st, p = _p(tmp_path, None)
    p = _with_design(p, st, "true")
    _repo_with(p, "README.md")                                     # main: init + one commit
    r = p.repo_dir
    gitops.git(r, "checkout", "-q", "-b", "task/T-5")
    (r / "templates").mkdir(exist_ok=True)
    (r / "templates" / "nav.html").write_text("<nav/>\n")
    gitops.git(r, "add", "-A"); gitops.git(r, "commit", "-q", "-m", "T-5")
    c = Cycle(st, p, None, "c1")
    assert c.review_first({"id": "T-5"}, r) is True
    gitops.git(r, "checkout", "-q", "main")
    gitops.git(r, "checkout", "-q", "-b", "task/T-6")
    (r / "scripts").mkdir(exist_ok=True)
    (r / "scripts" / "x.py").write_text("x = 1\n")
    gitops.git(r, "add", "-A"); gitops.git(r, "commit", "-q", "-m", "T-6")
    assert c.review_first({"id": "T-6"}, r) is False
    c.store.close()


def test_the_shots_go_into_a_read_only_checkout_too(tmp_path: Path, monkeypatch):
    """Hit the Line 04.12 (repo.private): the reviewer's folder is the read-only checkout; `shots` could not be made, the
    review crashed before its own `try` and left its 2 GB of checkouts on the disk."""
    st, p = _p(tmp_path, {"widths": [1280]})
    import team.cycle as cyc_mod

    def fake_run(argv, cwd, **kw):
        Path(cwd, argv[argv.index("--out") + 1]).write_bytes(b"png")

        class R:
            returncode, stdout, stderr = 0, "", ""
        return R()
    monkeypatch.setattr(cyc_mod.subprocess, "run", fake_run)
    ro = tmp_path / "checkout"
    ro.mkdir()
    ro.chmod(0o555)
    c = Cycle(st, p, None, "c1")
    shots = c.review_shots({"id": "T-3", "scope": "fix the headline"}, None, ro)
    assert len(shots) == 1 and Path(shots[0][0]).is_file()
    c.store.close()


def test_a_crashed_review_still_frees_its_checkouts(tmp_path: Path, monkeypatch):
    st, p = _p(tmp_path, None)
    c = Cycle(st, p, None, "c1")
    lane = p.work_dir / "c1" / "review-T-4"
    (lane / "tests-run" / "x").mkdir(parents=True)
    (lane / "checkout").mkdir()

    def boom(self, t):
        raise PermissionError("shots")
    monkeypatch.setattr(Cycle, "_review_task", boom)
    import pytest
    with pytest.raises(PermissionError):
        c.review_task({"id": "T-4"})
    assert not (lane / "tests-run").exists() and not (lane / "checkout").exists()
    c.store.close()
