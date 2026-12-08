"""The race (new version, owner 07.12): a writer task run by the shared outside engine instead of the writer role."""
from __future__ import annotations

import stat
from pathlib import Path

import pytest

from team import gitops

from test_parallel_lanes import _main_files, _state
from test_writer import WRITER, _run, _setup

pytestmark = pytest.mark.nv


def _engine(tmp_path: Path) -> Path:
    """A stand-in for `python -m race_pack.articles write-due --day D --max 2`: writes the day's two previews."""
    eng = tmp_path / "engine.sh"
    eng.write_text("#!/bin/bash\nset -e\nmkdir -p content/previews reviews/.race-tmp\necho '{}' > reviews/.race-state.json\n"
                   "for m in madrid-sevilla betis-celta; do printf -- '---\\ntitle: %s\\n---\\nA preview of %s for %s.\\n' \"$m\" \"$m\" \"$1\" "
                   "> content/previews/$1-$m.md; done\necho \"written: 2\"\n", encoding="utf-8")
    eng.chmod(eng.stat().st_mode | stat.S_IEXEC)
    return eng


def test_the_engine_writes_the_days_texts_and_the_role_is_not_run(tmp_path: Path):
    day = tmp_path / "CURRENT_DAY"
    day.write_text("2026-12-09\n", encoding="utf-8")
    eng = _engine(tmp_path)
    extra = WRITER + f"  engine_cmd: \"{eng} {{day}}\"\n  day_file: {day}\n  editor: false\n"
    st, p, tid, r = _setup(tmp_path / "w", extra=extra)
    _run(st, p, r)
    assert "writer" not in r.calls and "editor" not in r.calls          # no model run for the texts
    main = _main_files(p)
    assert "content/previews/2026-12-09-madrid-sevilla.md" in main and "content/previews/2026-12-09-betis-celta.md" in main
    assert not any(".race-" in f for f in main)                                # the engine's state stays out of the site
    t = _state(p, tid)
    assert t["state"] in ("released", "accepted", "done") and "the engine wrote 2 text(s) for 2026-12-09" in t["results"][-1]["summary"]


def test_an_engine_that_fails_is_a_failed_run(tmp_path: Path):
    eng = tmp_path / "broken.sh"
    eng.write_text("#!/bin/bash\necho 'no data for the day' >&2\nexit 3\n", encoding="utf-8")
    eng.chmod(eng.stat().st_mode | stat.S_IEXEC)
    st, p, tid, r = _setup(tmp_path / "w", extra=WRITER + f"  engine_cmd: \"{eng}\"\n  editor: false\n")
    _run(st, p, r)
    t = _state(p, tid)
    assert t["state"] in ("ready", "blocked") and "the engine exited 3" in t["results"][-1]["summary"]


def _engine_rc(tmp_path: Path, rc: int) -> Path:
    eng = tmp_path / f"engine-{rc}.sh"
    eng.write_text(f"#!/bin/bash\nmkdir -p reviews\necho one > reviews/2026-12-09-a.md\necho 'exit {rc}' >&2\nexit {rc}\n", encoding="utf-8")
    eng.chmod(eng.stat().st_mode | stat.S_IEXEC)
    return eng


def test_exit_10_is_a_partial_result_and_exit_20_is_an_infrastructure_abort(tmp_path: Path):
    """The contract of the race package (Hit the Line thread, 07.12): 10 = more texts are due, 20 = no login to the model."""
    for rc, check in ((10, lambda t: t["results"][-1]["status"] == "partial" and "more are due" in t["results"][-1]["summary"]),
                      (20, lambda t: t["results"][-1].get("abort") == "auth" and t["state"] == "ready")):
        texts = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")
        st, p, tid, r = _setup(tmp_path / str(rc), extra=texts + f"  engine_cmd: \"{_engine_rc(tmp_path, rc)}\"\n  editor: false\n")
        _run(st, p, r)
        t = _state(p, tid)
        assert check(t), (rc, t["state"], t["results"][-1])


def test_a_hung_engine_leaves_no_process_behind(tmp_path: Path):
    """Н-2 (the second independent check of 07.12): on its time limit the dispatcher killed only `bash`; the engine and its
    `claude` went on writing into the task's checkout. The engine runs in its own process group, the whole group is stopped
    on the limit, and `writer.engine_stop_cmd` (the race: `python -m race_pack.articles stop`) is called after it."""
    import time
    late = tmp_path / "late.txt"
    stopped = tmp_path / "stopped.txt"
    eng = tmp_path / "hang.sh"
    eng.write_text(f"#!/bin/bash\n(sleep 3; echo late > {late}) &\nsleep 60\n", encoding="utf-8")
    eng.chmod(eng.stat().st_mode | stat.S_IEXEC)
    extra = WRITER + (f"  engine_cmd: \"{eng}\"\n  engine_timeout_s: 1\n  engine_stop_cmd: \"echo stop > {stopped}\"\n  editor: false\n")
    st, p, tid, r = _setup(tmp_path / "w", extra=extra)
    t0 = time.monotonic()
    _run(st, p, r)
    assert time.monotonic() - t0 < 30
    time.sleep(4)
    assert not late.exists(), "a child of the engine outlived the dispatcher's stop"
    assert stopped.exists(), "the engine's own stop command was not called"
    t = _state(p, tid)
    assert "stopped by the dispatcher" in t["results"][-1]["summary"]
