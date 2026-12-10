"""The plan session's decision of 09.12 (the second trial run of B: `--max 2`, one run a cycle — two texts in about 30 min,
half the time the engine stood, and the cycle waited for it): the writer tasks of the outside engine run in the engine's
own pass, beside the cycles — never inside one, so no role waits for the engine — and a run that ended with exit 10 and
brought new texts is followed by the next run on the next fast tick (`team cycle --due`), not the product's next cycle."""
from __future__ import annotations

import argparse
import stat
from pathlib import Path

import pytest

from team.cycle import Cycle
from team.store import Store

from test_writer import WRITER, _setup

pytestmark = pytest.mark.nv

TEXTS = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")


def _engine(tmp_path: Path, codes: list[int], write: bool = True) -> tuple[Path, Path]:
    """Run n exits with codes[n-1] (the last repeats); each run writes one new marked text when `write`."""
    count = tmp_path / "runs.txt"
    eng = tmp_path / "engine.sh"
    seq = " ".join(str(c) for c in codes)
    body = (f"#!/bin/bash\nn=$(( $(cat {count} 2>/dev/null || echo 0) + 1 )); echo $n > {count}\nmkdir -p reviews\n"
            + ("printf '<!-- race-review stem=s%s kind=preview day=%s engine=stub -->\\nText %s.\\n' $n \"$1\" $n > reviews/s$n.md\n" if write else "")
            + f"codes=({seq}); i=$(( n - 1 )); [ $i -ge ${{#codes[@]}} ] && i=$(( ${{#codes[@]}} - 1 )); exit ${{codes[$i]}}\n")
    eng.write_text(body, encoding="utf-8")
    eng.chmod(eng.stat().st_mode | stat.S_IEXEC)
    return eng, count


def _product(tmp_path: Path, codes: list[int], write: bool = True):
    eng, count = _engine(tmp_path, codes, write)
    day = tmp_path / "CURRENT_DAY"
    day.write_text("2026-12-01\n", encoding="utf-8")
    st, p, tid, r = _setup(tmp_path / "w", extra=TEXTS + f"  engine_cmd: \"{eng} {{day}}\"\n  day_file: {day}\n  engine_text_mark: race-review\n  editor: false\n")
    s = Store(p.dir)
    t = s.task(tid); t["day"] = "2026-12-01"; t["day_of"] = tid; s.save_task(t)
    s.close()
    return st, p, tid, r, count


def _runs(count: Path) -> int:
    return int(count.read_text(encoding="utf-8").strip()) if count.exists() else 0


def _tick(st, p, r, after: bool) -> None:
    """One `team cycle` (`after`: the product's cycle ran in this process) or one fast tick with the product not due."""
    from team.cli import _engine_passes                  # the pass of 09.12 (imported here: a red test on the code before it)
    _engine_passes(st, argparse.Namespace(cycle=None), [p], {p.slug} if after else set(), runner=r)


def _task(p, tid: str) -> dict:
    s = Store(p.dir)
    t = s.task(tid)
    s.close()
    return t


def test_a_cycle_never_runs_the_engine_its_own_pass_does(tmp_path: Path):
    st, p, tid, r, count = _product(tmp_path, [0])
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["execute"])
    cyc.store.close()
    assert _runs(count) == 0 and "writer" not in r.calls, "the cycle left the engine's task to its pass"
    _tick(st, p, r, after=True)
    assert _runs(count) == 1


def test_exit_10_with_new_texts_runs_again_on_the_next_fast_tick_and_exit_0_goes_to_the_merge(tmp_path: Path):
    st, p, tid, r, count = _product(tmp_path, [10, 10, 0])
    _tick(st, p, r, after=True)
    assert _runs(count) == 1 and _task(p, tid)["state"] == "in_progress"
    _tick(st, p, r, after=False)                                     # a fast tick, the product's cycle not due
    assert _runs(count) == 2
    _tick(st, p, r, after=False)
    assert _runs(count) == 3
    assert _task(p, tid)["state"] in ("released", "review", "accepted"), "exit 0: the task went to its merge"


def test_exit_10_while_the_task_waits_for_the_owner_is_not_run_again(tmp_path: Path):
    st, p, tid, r, count = _product(tmp_path, [10])
    _tick(st, p, r, after=True)
    s = Store(p.dir)
    s.transition(tid, "waiting_owner", "dispatcher", "a question to the owner", force=True)
    s.close()
    _tick(st, p, r, after=False)
    _tick(st, p, r, after=True)
    assert _runs(count) == 1


def test_a_run_without_new_texts_waits_for_the_cycle_and_counts_in_the_limit(tmp_path: Path):
    from team import rules
    st, p, tid, r, count = _product(tmp_path, [10], write=False)
    _tick(st, p, r, after=True)
    assert _runs(count) == 1
    _tick(st, p, r, after=False)
    assert _runs(count) == 1, "no new text: no run on the fast tick"
    _tick(st, p, r, after=True)
    assert _runs(count) == 2, "the product's next cycle runs it, as before"
    t = _task(p, tid)
    assert len(rules.counted_runs(t)) >= 2, "runs without texts count in the limit of five"


def test_the_pass_takes_the_first_task_in_the_order_of_the_days(tmp_path: Path):
    st, p, tid, r, count = _product(tmp_path, [10])
    s = Store(p.dir)
    later = s.create_task(title="Тексты дня 2", type_="content", problem="p", scope="s", acceptance=["a"], goal="G1", created_by="dispatcher",
                          priority="P0", role="writer", state="ready")
    later.update(day="2026-12-02", day_of=later["id"])
    s.save_task(later)
    s.close()
    _tick(st, p, r, after=True)
    assert _task(p, tid).get("results") and not _task(p, later["id"]).get("results"), "day 2 waits while day 1 is at work"


def test_a_stopped_product_runs_no_pass(tmp_path: Path):
    st, p, tid, r, count = _product(tmp_path, [10])
    (p.dir / "STOP").write_text("stop\n", encoding="utf-8")
    _tick(st, p, r, after=True)
    assert _runs(count) == 0


def test_the_clones_lock_holds_across_processes(tmp_path: Path):
    """The engine's pass touches the product's clone beside a cycle of another process: `repo_lock` is an flock too."""
    import subprocess
    import sys
    from team.lanes import ProcessRLock
    path = tmp_path / "repo.lock"
    lock = ProcessRLock(path)
    probe = ("import fcntl,sys; f=open(sys.argv[1],'a+')\ntry:\n fcntl.flock(f, fcntl.LOCK_EX|fcntl.LOCK_NB); print('free')\n"
             "except OSError:\n print('held')")
    with lock:
        with lock:                                                     # re-entrant in its thread
            held = subprocess.run([sys.executable, "-c", probe, str(path)], capture_output=True, text=True).stdout.strip()
    free = subprocess.run([sys.executable, "-c", probe, str(path)], capture_output=True, text=True).stdout.strip()
    assert held == "held" and free == "free"


def test_a_pass_whose_folder_went_away_ends_clean_and_two_passes_never_share_a_folder(tmp_path: Path, monkeypatch, caplog):
    """B's production of 10.12 (357a631): two processes in the same minute named their passes alike — the one that found
    the pass lock busy removed the «empty» shared folder of the other, which failed in its own clean-up with an ERROR."""
    import logging
    import shutil
    from team.cli import _engine_passes
    st, p, tid, r, count = _product(tmp_path, [10])
    seen: list[Path] = []
    real = Cycle.run_engine_pass

    def pass_and_lose_the_folder(self, after_cycle):
        seen.append(self.run_dir)
        out = real(self, after_cycle)
        shutil.rmtree(self.run_dir, ignore_errors=True)            # what the other process did
        return out

    monkeypatch.setattr(Cycle, "run_engine_pass", pass_and_lose_the_folder)
    import team.cli as cli_mod
    import itertools
    pids = itertools.count(4101)                                    # each call another process, as on the server
    monkeypatch.setattr(cli_mod.os, "getpid", lambda: next(pids))
    with caplog.at_level(logging.ERROR):
        _engine_passes(st, argparse.Namespace(cycle=None), [p], {p.slug}, runner=r)
        _engine_passes(st, argparse.Namespace(cycle=None), [p], {p.slug}, runner=r)
    assert not [x for x in caplog.records if "engine pass" in x.getMessage() and "failed" in x.getMessage()]
    assert len(seen) == 2 and seen[0] != seen[1], "each pass has a folder of its own, even in the same minute"
