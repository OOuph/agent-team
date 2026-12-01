"""`guards.stuck_progress_aware` (01.12, ai-battles T-1146): the «same partial twice = stuck» guard fired on a run that moved on.

20:15–22:40, T-1146: the owner rolled back the PO's split at 22:09; the next run (1549 s, 45 turns) merged main and committed
bb4bfdb. Its result shared one friction kind (`unclear_instruction`) with a partial result from 11:05 — before the rollback —
and the dispatcher blocked the task as stuck and asked the PO to split it again. With the switch on, a run that moved the
task's branch is not stuck, and results from before a rollback of the split are not compared. Off = the old behaviour."""
from __future__ import annotations

from team import cycle as C

OLD = {"run_id": "20261201T1105-exec-T-1146", "status": "partial", "commit": "f17ceb6", "summary": "Not finished: npm test was running.",
       "friction": [{"kind": "environment", "what": "slow"}, {"kind": "unclear_instruction", "what": "which specs"}]}
ASK = {"run_id": "20261201T2120-exec-T-1146", "status": "needs_context", "commit": "f17ceb6", "no_new_commit": True, "summary": "No work done."}
NEW = {"run_id": "20261201T2215-exec-T-1146", "status": "partial", "commit": "bb4bfdb", "summary": "Not finished: merged main, fixed Next floor.",
       "friction": [{"kind": "environment", "what": "slow"}, {"kind": "unclear_instruction", "what": "a modal over the screen"}]}
UNSPLIT = {"at": "2026-12-01T22:09:17+00:00", "by": "owner", "slices": ["T-1175"]}


def test_off_the_old_behaviour_blocks_the_t1146_case():
    t = {"results": [OLD, ASK], "unsplit": UNSPLIT}
    assert C.repeated_partial(t, NEW)


def test_a_run_that_moved_the_branch_is_not_stuck():
    t = {"results": [OLD, ASK]}
    assert not C.repeated_partial(t, NEW, progress_aware=True)
    assert not C.repeated_partial(t, {**NEW, "commit": "f17ceb6", "wip_commit": "c0ffee"}, progress_aware=True)    # saved work counts
    still = {**NEW, "commit": "f17ceb6", "no_new_commit": True}
    assert C.repeated_partial(t, still, progress_aware=True)                         # the branch did not move: stuck, as before


def test_results_from_before_the_rollback_are_not_compared():
    still = {**NEW, "commit": "f17ceb6", "no_new_commit": True}
    t = {"results": [OLD, ASK], "unsplit": UNSPLIT}
    assert not C.repeated_partial(t, still, progress_aware=True)
    after = {**OLD, "run_id": "20261201T2230-exec-T-1146"}
    assert C.repeated_partial({"results": [OLD, ASK, after], "unsplit": UNSPLIT}, still, progress_aware=True)
    odd = {**OLD, "run_id": "manual"}                                                # a run id without a time: compared, as before
    assert C.repeated_partial({"results": [odd], "unsplit": UNSPLIT}, still, progress_aware=True)


def test_the_switch_is_a_guard_off_by_default():
    from team import config as C2
    assert C2.GUARDS_DEFAULTS["stuck_progress_aware"] is False
