"""`cycle.test_budget.related_only` denies the whole suite (04.12, ai-battles T-1489 and T-1543 ran `team-heavy npm test`, 15 min
each, with «NEVER THE WHOLE SUITE» in their prompt)."""
from __future__ import annotations

from pathlib import Path

import yaml

from team import config as C
from team.cycle import Cycle


def _p(tmp_path: Path, test_budget: dict | None, heavy: dict | None = None) -> tuple[C.Settings, C.Product]:
    st = C.Settings(C._merge(C.DEFAULTS, {}), tmp_path, tmp_path / "products", tmp_path / "data", tmp_path / "data" / "repos")
    d = st.products_dir / "game"
    d.mkdir(parents=True)
    cyc = {}
    if test_budget is not None:
        cyc["test_budget"] = test_budget
    if heavy is not None:
        cyc["heavy_runs"] = heavy
    (d / "product.yaml").write_text(yaml.safe_dump({"slug": "game", "name": "game", "host": "", "cycle": cyc,
                                                    "repo": {"url": "", "branch": "main", "kind": "service",
                                                             "test_cmd": "npm run build && npm test"}}))
    (d / "VISION.md").write_text("# game\n")
    return st, C.load_product(st, d)


def test_the_whole_suite_is_denied_to_the_developer_directly_and_through_team_heavy(tmp_path: Path):
    st, p = _p(tmp_path, {"related_only": True}, {"queue": ["Bash(npm run sim:*)"]})
    c = Cycle(st, p, None, "c1")
    deny = c.heavy_deny("developer")
    for rule in ("Bash(npm test)", "Bash(npm test:*)", "Bash(team-heavy npm test)", "Bash(team-heavy npm test:*)", "Bash(npm run test:*)"):
        assert rule in deny, rule
    assert "Bash(npm run sim:*)" in deny                                     # the heavy queue stays
    assert not any("npm run build" in r for r in deny)                       # the build is not the suite
    assert not any("vitest" in r for r in deny)                              # `npx vitest related --run <files>` stays allowed
    assert "denied to this run" in c.test_budget_prompt("developer")
    assert not any("npm test" in r for r in c.heavy_deny("reviewer"))
    c.store.close()


def test_without_related_only_nothing_more_is_denied(tmp_path: Path):
    st, p = _p(tmp_path, None)
    c = Cycle(st, p, None, "c1")
    assert not any("npm test" in r for r in c.heavy_deny("developer"))
    c.store.close()
