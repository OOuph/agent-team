"""The decision rules of the new version as functions of a task's history (team/rules.py; slice L-03, step Н-2)."""
from __future__ import annotations

import pytest

from team import rules

pytestmark = pytest.mark.nv


def _partial_with_commit(i: int) -> dict:
    return {"status": "partial", "summary": f"step {i}", "head_before": f"a{i}", "head_after": f"b{i}", "self_check": []}


def _stopped_with_wip(i: int) -> dict:
    # `head_after` is read before the dispatcher's `wip:` commit: the role committed nothing
    return {"status": "interrupted", "summary": "stopped by the time limit", "stopped": "timeout", "head_before": "a", "head_after": "a", "wip": True}


def test_a_three_partials_each_with_a_new_commit_are_no_failure():
    t = {"results": [_partial_with_commit(i) for i in range(3)]}
    assert rules.failures(t) == 0 and rules.decide(t) is None


def test_b_three_stops_by_the_time_limit_with_only_a_wip_commit_are_three_failures():
    t = {"results": [_stopped_with_wip(i) for i in range(3)]}
    assert rules.failures(t) == 3 and rules.decide(t) == "stuck"


def test_c_three_git_fetch_aborts_in_a_row_ask_the_po_and_are_no_failure():
    t = {"results": [{"status": "error", "summary": "git fetch: Connection reset by peer", "abort": "git_fetch"} for _ in range(3)]}
    assert rules.failures(t) == 0 and rules.abort_streak(t) == ("git_fetch", 3) and rules.decide(t) == "aborts"


def test_c_an_old_result_without_the_abort_field_is_read_from_its_text():
    t = {"results": [{"status": "error", "summary": "fatal: unable to access 'https://github.com/x/y.git/': Connection reset"}] * 3}
    assert rules.failures(t) == 0 and rules.decide(t) == "aborts"


def test_d_five_runs_in_the_epoch_two_of_them_aborts_of_different_kinds_go_to_the_po():
    t = {"results": [_partial_with_commit(0), {"status": "error", "abort": "auth"}, _partial_with_commit(1),
                     {"status": "error", "abort": "lock"}, _partial_with_commit(2)]}
    assert rules.failures(t) == 0 and rules.decide(t) == "run_limit"


def test_the_limit_counts_inside_the_epoch_only():
    res = [_stopped_with_wip(i) for i in range(5)]
    t = {"results": res, "epoch": {"n": 1, "at": "2026-12-07T10:00:00+00:00", "by": "po", "results": 5}}
    assert rules.epoch_results(t) == [] and rules.decide(t) is None


def test_more_met_criteria_with_evidence_is_progress_without_a_commit():
    prev = {"status": "partial", "self_check": [{"criterion": "a", "met": True, "evidence": "x"}]}
    cur = {"status": "partial", "head_before": "a", "head_after": "a", "self_check": [{"criterion": "a", "met": True, "evidence": "x"},
                                                                                       {"criterion": "b", "met": True, "evidence": "y"}]}
    assert rules.progress(cur, prev) is True and not rules.is_failure(cur, prev)
    same = {**cur, "self_check": cur["self_check"][:1]}
    assert rules.progress(same, prev) is False and rules.is_failure(same, prev)


def test_a_question_of_the_role_is_no_failure_and_an_old_partial_still_counts():
    assert not rules.is_failure({"status": "needs_context"})
    assert rules.is_failure({"status": "partial", "summary": "half"})          # nothing to read progress from: by its status


def test_an_old_result_tells_progress_by_its_commit_fields():
    assert rules.progress({"status": "partial", "commit": "abc", "no_new_commit": True}) is False
    assert rules.progress({"status": "partial", "commit": "abc"}) is True
    assert rules.progress({"status": "partial", "commit": "abc", "wip_commit": "w"}) is None


def test_the_first_result_of_an_epoch_is_compared_with_the_last_one_before_it():
    """Found by the journal player (07.12): the first run after a decision was compared with nothing, so any met criterion
    counted as progress."""
    same = {"status": "partial", "no_new_commit": True, "self_check": [{"criterion": "a", "met": True, "evidence": "x"}]}
    t = {"results": [same, same, same, same], "epoch": {"n": 1, "at": "2026-12-07T10:00:00+00:00", "by": "po", "results": 1}}
    assert rules.failures(t) == 3 and rules.decide(t) == "stuck"


def test_a_role_commit_with_files_left_over_is_progress():
    """Б-1 of the independent check: the dispatcher saved the left-over files with a wip commit, the role's own commit counts."""
    assert rules.progress({"status": "partial", "head_before": "a", "head_after": "b", "wip": True}) is True


def test_the_words_of_a_role_never_make_its_failure_an_abort():
    """С-3 of the independent check: a role's «blocked» saying «429 rate limit» is a failure of the task, not an abort."""
    r = {"status": "blocked", "summary": "the API answers 429 rate limit"}
    assert rules.abort_kind(r) is None and rules.is_failure(r)
    assert rules.abort_kind({"status": "error", "summary": "run failed: 429 rate limit"}) == "plan_limit"   # the dispatcher's old text
    assert rules.abort_kind({"status": "error", "summary": "429", "head_before": "a"}) is None              # a new result: only `abort`
