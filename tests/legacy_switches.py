"""The switches of the live framework and their old «off» defaults (new version, slice D-4a, 07.12.2026).

In the new version every behaviour is one decision for every product: `config.DEFAULTS` carries the decided value. The
single-switch unit tests of the live framework were written against «off by default»; they run on these old values
(`tests/conftest.py`, fixture `_legacy_switches`) until a slice deletes the switch together with its tests. A test of the new
version's behaviour is marked `@pytest.mark.nv` (or the module sets `pytestmark = pytest.mark.nv`) and sees the decided
defaults. The scenarios of whole cycles (tests/test_cycle_scenarios.py) and the lifecycle table are `nv`.

Triage of 07.12.2026: the tests of the old «off» branch and of «the default is off» were deleted, and the assertions that
stated an old default were turned into `nv` tests of the decided value. Every test that still runs on these old defaults
is one whose SETUP assumes them — a review that does not run in the same cycle, no refill, no retake, no `by_day`, no
`related_only`, and so on; none of them failed for a defect of the new version (TEAM_TESTS_NO_LEGACY=1 shows them). The
triage list is kept in docs/new-version.md, section «Тесты».

Shrinks with every slice: a key is removed here when the code of its «off» branch is removed.
"""
from __future__ import annotations

from typing import Any

from team import config as C
from team import flow, lanes

# block of config.DEFAULTS["cycle"] → (the module dict it is copied from, {key: the old default})
LEGACY: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "po_prompt": (C.PO_PROMPT_DEFAULTS, dict.fromkeys(("compact_finished", "stable_first", "after_light", "after_session"), False)),
    "escalation": (C.ESCALATION_DEFAULTS, dict.fromkeys((
        "needs_context", "review_return", "references", "budget_split", "review_exit", "owner_ping", "operator_hold", "task_checks",
        "review_needs_merge", "reask_blocks", "continue_branch", "partial_keeps_tools",
        "failed_asks"), False)),
    "duplicates": (C.DUPLICATES_DEFAULTS, dict.fromkeys(("closed_list", "closed_check"), False)),
    "visible": (C.VISIBLE_DEFAULTS, dict.fromkeys(("review_before_merge", "redesign_gate"), False)),
    "queue": (C.QUEUE_DEFAULTS, {"remind_parked": False}),
    "dependencies": (C.DEPENDENCIES_DEFAULTS, dict.fromkeys(("at_merge", "report_stuck", "gate_notice"), False)),
    "analyst_prompt": (C.ANALYST_PROMPT_DEFAULTS, {"compact_tasks": False}),
    "measure": (C.MEASURE_DEFAULTS, {"by_day": False}),
    "game_designer": (C.GAME_DESIGNER_DEFAULTS, {"checkout": False}),
    "review_tests": (C.REVIEW_TESTS_DEFAULTS, dict.fromkeys(("skip_for_docs", "once_per_batch", "changed_files", "docs_outside_slots"), False)),
    "node_cache": (C.NODE_CACHE_DEFAULTS, {"enabled": False}),
    "test_budget": (C.TEST_BUDGET_DEFAULTS, {"related_only": False}),
    "guards": (C.GUARDS_DEFAULTS, {**dict.fromkeys((
        "loop", "cost", "idle_reasons", "reap_orphans", "end_run_tree", "stop_drains", "no_name_kill", "tester_load_only", "budget_halt",
        "crash_release", "checker_regress", "texts_are_writers", "drop_checkouts", "plan_stop_drains",
        "auth_stop", "pending_edits", "stall_signal"), False)}),
    "flow": (flow.DEFAULTS, dict.fromkeys((
        "refill", "refill_keep_on_failure", "refill_while_running", "early_execute", "retake", "chain", "fair_seats", "review_in_cycle",
        "no_late_pass", "fast_store", "skip_waiting", "refill_until_idle"), False)),
    "parallel": (lanes.DEFAULTS, {"main_outside": False}),
}


def apply(monkeypatch: Any) -> None:
    """Put the old defaults back for one test: the module dicts and their copies in config.DEFAULTS["cycle"]."""
    for block, (base, old) in LEGACY.items():
        copy_in_defaults = C.DEFAULTS["cycle"].get(block)
        for key, val in old.items():
            monkeypatch.setitem(base, key, val)
            if isinstance(copy_in_defaults, dict) and copy_in_defaults is not base:
                monkeypatch.setitem(copy_in_defaults, key, val)
