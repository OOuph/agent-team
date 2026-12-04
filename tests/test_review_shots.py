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
