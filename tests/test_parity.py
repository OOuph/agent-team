"""Parity of switches with the reference product (04.12, Hit the Line «Да, передай»)."""
from __future__ import annotations

from pathlib import Path

import yaml

from team import config as C
from team import parity


def _st(tmp_path: Path, extra: dict | None = None) -> C.Settings:
    raw = C._merge(C.DEFAULTS, extra or {})
    return C.Settings(raw, tmp_path, tmp_path / "products", tmp_path / "data", tmp_path / "data" / "repos")


def _p(st: C.Settings, slug: str, body: dict) -> C.Product:
    d = st.products_dir / slug
    d.mkdir(parents=True)
    (d / "product.yaml").write_text(yaml.safe_dump({"slug": slug, "name": slug, "host": "", **body}, allow_unicode=True))
    (d / "VISION.md").write_text(f"# {slug}\n")
    return C.load_product(st, d)


def test_every_protection_on_for_the_reference_and_off_here_is_named_but_not_the_game_ones(tmp_path: Path):
    st = _st(tmp_path)
    ref = _p(st, "ai-battles", {"cycle": {"guards": {"crash_release": True, "stuck_progress_aware": True},
                                          "visible": {"redesign_gate": True}},
                                "roles": {"developer": {"inactivity_s": 900}}})
    p = _p(st, "site", {"cycle": {"guards": {"crash_release": True}}, "parity": {"ignore": []}})
    lines = parity.diff(p, ref, check_remote=False)
    assert any(x.startswith("guards.stuck_progress_aware") for x in lines)
    assert not any("crash_release" in x for x in lines)                  # on for both
    assert not any("redesign_gate" in x for x in lines)                  # a game switch
    assert any(x.startswith("roles.developer.inactivity_s") for x in lines)
    q = _p(st, "site2", {"parity": {"ignore": ["guards_cfg.stuck_progress_aware"]}, "roles": {"developer": {"inactivity_s": 900}}})
    assert not any("stuck_progress_aware" in x for x in parity.diff(q, ref, check_remote=False))


def test_a_closed_repository_without_repo_private_is_said(tmp_path: Path, monkeypatch):
    st = _st(tmp_path)
    p = _p(st, "site", {"repo": {"url": "https://github.com/acme/secret-src.git", "branch": "main"}})
    monkeypatch.setattr(parity, "repo_closed", lambda url, timeout_s=20: True)
    assert parity.repo_diff(p)[0].startswith("repo.private:")
    q = _p(st, "site2", {"repo": {"url": "https://github.com/acme/secret-src.git", "branch": "main", "private": True}})
    assert parity.repo_diff(q) == []
    monkeypatch.setattr(parity, "repo_closed", lambda url, timeout_s=20: False)
    assert parity.repo_diff(p) == []


def test_the_reference_is_taken_from_team_yaml(tmp_path: Path):
    st = _st(tmp_path, {"parity": {"reference": "game2"}})
    a, b = _p(st, "ai-battles", {}), _p(st, "game2", {})
    assert parity.reference_for(st, [a, b]).slug == "game2"
