"""Н-7 (the second independent check of 07.12): R-2 has the onboarding research the audience before it writes the role
cards, but the role ran with `tools: []` and WebSearch/WebFetch denied to every role — the cards came from the brief and
the model's memory alone, while the other two racers may read the web for it. The questions step (it writes the cards)
now runs with the research tools of `onboarding.research_tools`; the plan step stays without tools."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from team import config as C
from team import onboard

pytestmark = pytest.mark.nv


def _settings(tmp_path: Path, over: dict | None = None) -> C.Settings:
    return C.Settings(C._merge(C.DEFAULTS, over or {}), tmp_path, tmp_path / "products", tmp_path / "data", tmp_path / "data" / "repos")


def _capture(monkeypatch, calls: list[dict]):
    from team import cycle as cyc_mod

    def role_run(self, role, prompt, schema_name, **kw):
        calls.append({"label": kw.get("label"), "tools": kw.get("allowed_tools"), "turns": kw.get("max_turns")})
        return SimpleNamespace(ok=True, structured=onboard.fixture("site")["questions"], error=None)
    monkeypatch.setattr(cyc_mod.Cycle, "role_run", role_run)


def test_the_questions_step_may_read_the_web(tmp_path: Path, monkeypatch):
    calls: list[dict] = []
    _capture(monkeypatch, calls)
    st = _settings(tmp_path)
    brief = tmp_path / "brief.md"
    brief.write_text("Сайт разборов испанских матчей. Для кого сайт, исследуй сам.\n", encoding="utf-8")
    onboard.start(st, "race", brief, runner=object(), profile="site")
    assert calls and calls[0]["label"] == "onboarding-questions"
    tools = calls[0]["tools"] or []
    assert "WebSearch" in tools and "WebFetch" in tools
    assert (calls[0]["turns"] or 0) > onboard.MAX_TURNS, "a search takes turns: the research step gets more of them"


def test_research_can_be_switched_off(tmp_path: Path, monkeypatch):
    calls: list[dict] = []
    _capture(monkeypatch, calls)
    st = _settings(tmp_path, {"onboarding": {"research_tools": []}})
    brief = tmp_path / "brief.md"
    brief.write_text("Сайт.\n", encoding="utf-8")
    onboard.start(st, "race", brief, runner=object(), profile="site")
    assert calls[0]["tools"] == []
