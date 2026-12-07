"""A partial result keeps the task's own tools in the repository (ai-battles 02.12, T-1294).

Both runs stopped at two thirds of the budget and returned `partial`. The seek scanner and the classifier they wrote
lived in /tmp/t1294 and were never committed. The second run therefore added no commit, `guards.partial_limit` called the
task stuck, and the PO split it in two. `cycle.escalation.partial_keeps_tools` makes the run's card say that such scripts
are part of the work: keep them in the repository and commit them before returning `partial`."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from team import config as C
from team import prompts

NOW = datetime(2026, 12, 2, 16, 3, tzinfo=timezone.utc)


def test_the_card_says_to_commit_the_tools_only_with_the_switch():
    off = prompts.budget_block(2700, now=NOW)
    on = prompts.budget_block(2700, now=NOW, keep_tools=True)
    assert "/tmp" not in off
    assert "/tmp" in on and "commit" in on.lower() and "stuck" in on.lower()
    assert on.startswith(off.split("Long commands")[0][:200])


@pytest.mark.nv
def test_the_switch_is_on_by_default_and_read_from_the_product(tmp_path):
    from test_parallel_lanes import _product, _settings
    assert C.ESCALATION_DEFAULTS["partial_keeps_tools"] is True
    p = _product(_settings(tmp_path))
    assert p.escalation_cfg["partial_keeps_tools"] is True
    p2 = _product(_settings(tmp_path / "b"), extra="cycle:\n  escalation:\n    partial_keeps_tools: false\n")
    assert p2.escalation_cfg["partial_keeps_tools"] is False
