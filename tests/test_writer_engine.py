"""The race (new version, owner 07.12): a writer task run by the shared outside engine instead of the writer role."""
from __future__ import annotations

import stat
from pathlib import Path

import pytest

from team import gitops

from test_parallel_lanes import _main_files, _state
from test_writer import _engine_after, WRITER, _run, _setup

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


def test_n4_runs_that_bring_new_texts_are_not_counted_in_the_limit_of_five(tmp_path: Path):
    """Н-4, owner 08.12 «А, без текстов»: a run of the engine that brought new finished texts (read by the dispatcher in
    reviews/ — with the engine's mark — not from anyone's words) does not count in the limit of five runs of an epoch.
    Ten runs with two new texts each: the task never goes to the PO. Then three runs without a new text: it stops."""
    from team.cycle import Cycle
    from test_parallel_lanes import _events
    counter = tmp_path / "n"
    eng = tmp_path / "engine-n4.sh"
    eng.write_text("#!/bin/bash\nn=$(cat " + str(counter) + " 2>/dev/null || echo 0); n=$((n+1)); echo $n > " + str(counter) + "\n"
                   "mkdir -p reviews\nif [ $n -le 10 ]; then for k in a b; do printf '<!-- race-review %s -->\\nText %s %s.\\n' $n $n $k "
                   "> reviews/2026-12-07-$n-$k.md; done; fi\nexit 10\n", encoding="utf-8")
    eng.chmod(eng.stat().st_mode | stat.S_IEXEC)
    texts = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")
    st, p, tid, r = _setup(tmp_path / "w", extra=texts + f"  engine_cmd: \"{eng}\"\n  engine_text_mark: \"<!-- race-review\"\n  editor: false\n")
    for i in range(10):
        cyc = Cycle(st, p, r, f"c{i}")
        cyc.run(["execute"])
        cyc.store.close()
        _engine_after(cyc)
    t = _state(p, tid)
    assert len(t["results"]) == 10 and all(x.get("engine_texts") == 2 for x in t["results"])
    assert _events(p, "task.run_limit") == [] and t["state"] not in ("blocked", "waiting_owner")
    for i in range(10, 14):
        cyc = Cycle(st, p, r, f"c{i}")
        cyc.run(["execute"])
        cyc.store.close()
        _engine_after(cyc)
    t = _state(p, tid)
    assert len(t["results"]) == 13, "the task ran on after three runs without a new text"
    assert t["state"] in ("blocked", "waiting_owner")


def test_exit_11_another_engine_run_is_going_is_an_infrastructure_abort(tmp_path: Path):
    """The race package (08.12): `write-due` exits 11 when another run of the engine is going (a role's --detach run, say).
    That is the lock of the engine, not a failure of the task: an abort, the task waits and is tried again."""
    texts = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")
    eng = tmp_path / "engine-11.sh"
    eng.write_text("#!/bin/bash\necho 'another run is going: pid 4242' >&2\nexit 11\n", encoding="utf-8")
    eng.chmod(eng.stat().st_mode | stat.S_IEXEC)
    st, p, tid, r = _setup(tmp_path / "w", extra=texts + f"  engine_cmd: \"{eng}\"\n  editor: false\n")
    _run(st, p, r)
    t = _state(p, tid)
    assert t["results"][-1].get("abort") == "lock" and t["state"] == "ready" and not t.get("attempts")


def test_the_engines_mark_is_read_on_the_first_line_of_a_text(tmp_path: Path):
    """The mark of the race package is the first line of every text (08.12): a text that only quotes the mark further down
    is not one of the engine's."""
    from team.cycle import engine_marked
    f = tmp_path / "a.md"
    f.write_text("<!-- race-review v1 2026-12-07 -->\n---\ntitle: x\n---\n", encoding="utf-8")
    assert engine_marked(f, "race-review")
    f.write_text("---\ntitle: x\n---\nquoting race-review here\n", encoding="utf-8")
    assert not engine_marked(f, "race-review")
    assert engine_marked(f, "")


# ------------------------------------------------------------------ С-4 (the third check of 08.12): the game day

DAY = ("  day_task: {match: '^Игровой день', priority: P1}\n"
       "  engine_role_deny: ['Bash(python -m race_pack.articles write-due:*)', 'Bash(/home/ubuntu/.local/bin/python -m race_pack.articles write-due:*)']\n")


def test_c4_the_game_day_is_split_into_the_days_texts_by_the_engine_and_the_rebuild(tmp_path: Path):
    """The owner's «Игровой день N» (no role) is the framework's to handle: the dispatcher splits it once — the day's texts
    are one writer task (the engine's route), the owner's task becomes the developer's rebuild of the site and waits for it."""
    from team.cycle import Cycle
    from team.store import Store
    texts = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")
    st, p, tid0, r = _setup(tmp_path / "w", extra=texts + f"  engine_cmd: \"{_engine_rc(tmp_path, 0)}\"\n  editor: false\n" + DAY)
    s = Store(p.dir)
    s.transition(tid0, "rejected", "po", "not this one", force=True)
    day = s.create_task(title="Игровой день 3", type_="ops", problem="", scope="", acceptance=[], goal="G1", created_by="owner",
                        state="ready")["id"]                     # the harness's command: no role, the default priority
    s.close()
    for i in range(2):
        cyc = Cycle(st, p, r, f"c{i}")
        cyc.run(["triage"])
        cyc.store.close()
    s = Store(p.dir)
    writers = [t for t in s.tasks() if t.get("day_of") == day]
    d = s.task(day)
    s.close()
    assert len(writers) == 1 and writers[0]["role"] == "writer" and writers[0]["priority"] == "P1" and writers[0]["state"] == "ready"
    assert d["role"] == "developer" and d["priority"] == "P1" and writers[0]["id"] in (d.get("depends_on") or []) and "do not run the engine" in d["scope"]


def test_c4_one_engine_at_a_time(tmp_path: Path):
    """A second writer task does not start a second engine beside the first: the product's engine lock is an abort, not a run."""
    import fcntl
    ran = tmp_path / "ran.txt"
    eng = tmp_path / "engine-mark.sh"
    eng.write_text(f"#!/bin/bash\necho run >> {ran}\nexit 0\n", encoding="utf-8")
    eng.chmod(eng.stat().st_mode | stat.S_IEXEC)
    texts = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")
    st, p, tid, r = _setup(tmp_path / "w", extra=texts + f"  engine_cmd: \"{eng}\"\n  editor: false\n")
    with open(p.dir / "engine.lock", "a+") as fh:             # the product's engine lock, held by «another engine run»
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _run(st, p, r)
    t = _state(p, tid)
    assert not ran.exists() and t["results"][-1].get("abort") == "lock" and t["state"] == "ready"


def test_c4_no_role_may_start_the_engine_itself(tmp_path: Path):
    texts = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")
    st, p, tid, r = _setup(tmp_path / "w", extra=texts + "  engine_cmd: \"true\"\n  editor: false\n" + DAY)
    from team.cycle import Cycle
    cyc = Cycle(st, p, r, "c1")
    deny = cyc.heavy_deny("developer")
    cyc.store.close()
    assert "Bash(/home/ubuntu/.local/bin/python -m race_pack.articles write-due:*)" in deny


# ------------------------------------------------------------------ the third check of 08.12: gaps of the tests

def test_the_engines_output_never_carries_the_token(tmp_path: Path, monkeypatch):
    token = "sk-ant-oat01-" + "Z" * 40
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", token)
    eng = tmp_path / "engine-leak.sh"
    eng.write_text('#!/bin/bash\necho "using $CLAUDE_CODE_OAUTH_TOKEN" >&2\nexit 3\n', encoding="utf-8")
    eng.chmod(eng.stat().st_mode | stat.S_IEXEC)
    st, p, tid, r = _setup(tmp_path / "w", extra=WRITER + f"  engine_cmd: \"{eng}\"\n  editor: false\n")
    _run(st, p, r)
    t = _state(p, tid)
    assert token not in str(t) and "***" in t["results"][-1]["summary"]


def test_a_text_without_the_engines_mark_is_not_a_new_text_in_the_cycle(tmp_path: Path):
    eng = tmp_path / "engine-nomark.sh"
    eng.write_text("#!/bin/bash\nmkdir -p reviews\necho 'no mark here' > reviews/2026-12-07-x-$RANDOM.md\nexit 10\n", encoding="utf-8")
    eng.chmod(eng.stat().st_mode | stat.S_IEXEC)
    texts = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")
    st, p, tid, r = _setup(tmp_path / "w", extra=texts + f"  engine_cmd: \"{eng}\"\n  engine_text_mark: race-review\n  editor: false\n")
    _run(st, p, r)
    assert _state(p, tid)["results"][-1].get("engine_texts") == 0


def test_a_text_the_engine_rewrote_is_not_a_new_text(tmp_path: Path):
    """The third check: `changed` held rewritten files too — an engine rewriting one file with exit 10 never met the limit."""
    eng = tmp_path / "engine-rewrite.sh"
    eng.write_text("#!/bin/bash\nmkdir -p reviews\nprintf '<!-- race-review stem=a -->\\nv%s\\n' $RANDOM > reviews/a.md\nexit 10\n", encoding="utf-8")
    eng.chmod(eng.stat().st_mode | stat.S_IEXEC)
    texts = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")
    st, p, tid, r = _setup(tmp_path / "w", extra=texts + f"  engine_cmd: \"{eng}\"\n  engine_text_mark: race-review\n  editor: false\n")
    from team.cycle import Cycle
    for i in range(2):
        cyc = Cycle(st, p, r, f"c{i}")
        cyc.run(["execute"])
        cyc.store.close()
        _engine_after(cyc)
    res = _state(p, tid)["results"]
    assert res[0].get("engine_texts") == 1 and res[1].get("engine_texts") == 0


def test_a_retro_that_replaces_the_preview_is_a_new_text(tmp_path: Path):
    """The race engine (08.12): the review of a played match is written into the same reviews/<stem>.md as its preview and
    replaces it — the mark changes from kind=preview to kind=retro. That is a new text; a rewrite with the same mark is not."""
    counter = tmp_path / "n"
    eng = tmp_path / "engine-retro.sh"
    eng.write_text("#!/bin/bash\nn=$(cat " + str(counter) + " 2>/dev/null || echo 0); n=$((n+1)); echo $n > " + str(counter) + "\n"
                   "mkdir -p reviews\nif [ $n -eq 1 ]; then k=preview; else k=retro; fi\n"
                   "printf '<!-- race-review stem=m1 kind=%s day=2026-12-07 engine=HTL -->\\nText %s.\\n' $k $n > reviews/m1.md\nexit 10\n",
                   encoding="utf-8")
    eng.chmod(eng.stat().st_mode | stat.S_IEXEC)
    texts = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")
    st, p, tid, r = _setup(tmp_path / "w", extra=texts + f"  engine_cmd: \"{eng}\"\n  engine_text_mark: race-review\n  editor: false\n")
    from team.cycle import Cycle
    for i in range(3):
        cyc = Cycle(st, p, r, f"c{i}")
        cyc.run(["execute"])
        cyc.store.close()
        _engine_after(cyc)
    res = _state(p, tid)["results"]
    assert [x.get("engine_texts") for x in res] == [1, 1, 0]      # the preview, the retro replacing it, a rewrite of the retro


@pytest.mark.parametrize("flip", ["kind", "day"])
def test_ch5_a_mark_line_that_keeps_changing_does_not_escape_the_limit(tmp_path: Path, flip: str):
    """Ч-5 (the fourth check of 08.12): any change of the first line counted as a new text — an engine flipping preview/retro
    or writing a changing day into the mark ran on past the limit of five. Only a new marked file and preview → retro of
    the same stem, once per file, count."""
    counter = tmp_path / "n"
    kind = 'if [ $((n % 2)) -eq 1 ]; then k=preview; else k=retro; fi; d=2026-12-07' if flip == "kind" else 'k=preview; d=2026-12-$((10+n))'
    eng = tmp_path / "engine-flip.sh"
    eng.write_text("#!/bin/bash\nn=$(cat " + str(counter) + " 2>/dev/null || echo 0); n=$((n+1)); echo $n > " + str(counter) + "\n"
                   f"mkdir -p reviews\n{kind}\n"
                   "printf '<!-- race-review stem=m1 kind=%s day=%s engine=HTL -->\\nText %s.\\n' $k $d $n > reviews/m1.md\nexit 10\n",
                   encoding="utf-8")
    eng.chmod(eng.stat().st_mode | stat.S_IEXEC)
    texts = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")
    st, p, tid, r = _setup(tmp_path / "w", extra=texts + f"  engine_cmd: \"{eng}\"\n  engine_text_mark: race-review\n  editor: false\n")
    from team.cycle import Cycle
    for i in range(8):
        cyc = Cycle(st, p, r, f"c{i}")
        cyc.run(["execute"])
        cyc.store.close()
        _engine_after(cyc)
    t = _state(p, tid)
    counted = [x.get("engine_texts") for x in t["results"]]
    assert sum(counted) == (2 if flip == "kind" else 1), counted          # the first preview, and its one retro
    assert len(t["results"]) < 8 and t["state"] in ("blocked", "waiting_owner")


def test_ch6_the_days_texts_are_written_for_their_own_day(tmp_path: Path):
    """Ч-6: `{day}` came from CURRENT_DAY when the task ran — a next game day posted before day N's texts ran made them the
    texts of day N+1. The split writes the day into the writer task and the engine gets that day."""
    from team.cycle import Cycle
    from team.store import Store
    day_file = tmp_path / "CURRENT_DAY"
    day_file.write_text("2026-12-09\n", encoding="utf-8")
    seen = tmp_path / "seen.txt"
    eng = tmp_path / "engine-day.sh"
    eng.write_text(f"#!/bin/bash\necho $1 >> {seen}\nexit 0\n", encoding="utf-8")
    eng.chmod(eng.stat().st_mode | stat.S_IEXEC)
    texts = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")
    st, p, tid0, r = _setup(tmp_path / "w", extra=texts + f"  engine_cmd: \"{eng} {{day}}\"\n  day_file: {day_file}\n  editor: false\n" + DAY)
    s = Store(p.dir)
    s.transition(tid0, "rejected", "po", "not this one", force=True)
    s.create_task(title="Игровой день 3", type_="ops", problem="", scope="", acceptance=[], goal="G1", created_by="owner", state="ready")
    s.close()
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["triage"])
    cyc.store.close()
    day_file.write_text("2026-12-10\n", encoding="utf-8")         # the next game day came before the texts ran
    cyc = Cycle(st, p, r, "c2")
    cyc.run(["execute"])
    cyc.store.close()
    _engine_after(cyc)
    s = Store(p.dir)
    w = next(t for t in s.tasks() if t.get("day_of"))
    s.close()
    assert w.get("day") == "2026-12-09" and seen.read_text(encoding="utf-8").split()[0] == "2026-12-09"


def test_an_engine_a_role_started_itself_is_stopped_after_its_run(tmp_path: Path):
    """The fourth check: the role's `write-due` was refused by the words of the command only (`python3.12 -m …`, `bash -c …`
    pass). Whatever way a role started the engine, its busy files in the task's checkout make the dispatcher call the
    engine's stop right after the run."""
    stopped = tmp_path / "stopped.txt"
    texts = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")
    extra = texts + (f"  engine_cmd: \"true\"\n  engine_stop_cmd: \"echo stop >> {stopped}\"\n"
                     "  engine_busy_files: ['reviews/.race-lock', 'reviews/.race-run.json']\n  editor: false\n")
    st, p, tid, r = _setup(tmp_path / "w", extra=extra)
    from team.store import Store
    s = Store(p.dir)
    t = s.task(tid); t["role"] = "developer"; t["type"] = "quality"; s.save_task(t)
    s.close()

    def dev(cwd: Path, n: int):
        _commit_files(cwd)
        (cwd / "reviews").mkdir(exist_ok=True)
        (cwd / "reviews" / ".race-lock").write_text("4242\n", encoding="utf-8")       # «python3.12 -m race_pack.articles write-due --detach», still running
    r.work["developer"] = dev
    _run(st, p, r)
    assert stopped.exists()


def test_p53_another_roles_engine_texts_are_dropped_and_the_rest_is_merged(tmp_path: Path):
    """П5-3 (the fifth check of 08.12): a developer's rebuild that also carried a text the engine wrote for it was not merged
    at all — the task blocked, public/ never updated. The stray text is dropped from the branch, the rest is merged."""
    texts = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")
    st, p, tid, r = _setup(tmp_path / "w", extra=texts + "  engine_cmd: \"true\"\n  engine_text_mark: race-review\n  editor: false\n")
    from team.store import Store
    s = Store(p.dir)
    t = s.task(tid); t["role"] = "developer"; t["type"] = "quality"; s.save_task(t)
    s.close()
    from test_parallel_lanes import _commit, _events

    def dev(cwd: Path, n: int):
        _commit(cwd, "reviews/m9.md", "<!-- race-review stem=m9 kind=retro -->\nby a role's own engine\n", "texts")
        _commit(cwd, "public/index.html", "<p>the day</p>\n", "rebuild")
        (cwd / "reviews" / "m10.md").write_text("<!-- race-review stem=m10 kind=preview -->\nleft over\n", encoding="utf-8")
    r.work["developer"] = dev
    _run(st, p, r)
    main = _main_files(p)
    assert "public/index.html" in main and "reviews/m9.md" not in main and "reviews/m10.md" not in main
    assert _state(p, tid)["state"] not in ("blocked", "waiting_owner") and _events(p, "writer.dropped_from_branch")


def test_p52_the_engines_own_files_never_reach_main(tmp_path: Path):
    """П5-2: a role that committed the engine's lock or run file took it to main, and from then on every run of every role
    looked like a running engine. The engine's own files are dropped from any branch before the merge."""
    texts = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")
    st, p, tid, r = _setup(tmp_path / "w", extra=texts + "  engine_cmd: \"true\"\n  never_merge: ['reviews/.race-*']\n  editor: false\n")
    from team.store import Store
    s = Store(p.dir)
    t = s.task(tid); t["role"] = "developer"; t["type"] = "quality"; s.save_task(t)
    s.close()
    from test_parallel_lanes import _commit

    def dev(cwd: Path, n: int):
        _commit(cwd, "reviews/.race-lock", "4242\n", "oops")
        _commit(cwd, "public/index.html", "<p>x</p>\n", "rebuild")
    r.work["developer"] = dev
    _run(st, p, r)
    main = _main_files(p)
    assert "public/index.html" in main and "reviews/.race-lock" not in main


def _commit_files(cwd: Path) -> None:
    from test_parallel_lanes import _commit
    _commit(cwd, "public/index.html", "<p>day</p>\n", "rebuild")


def test_p52_an_engine_file_already_in_the_base_is_no_sign_of_a_running_engine(tmp_path: Path):
    """П5-2: once a lock file sat in main, `stop` ran after every run of every role (and could end the writer's own engine)."""
    stopped = tmp_path / "stopped.txt"
    texts = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")
    extra = texts + (f"  engine_cmd: \"true\"\n  engine_stop_cmd: \"echo stop >> {stopped}\"\n"
                     "  engine_busy_files: ['reviews/.race-lock', 'reviews/.race-run.json']\n  editor: false\n")
    st, p, tid, r = _setup(tmp_path / "w", extra=extra)
    from test_parallel_lanes import _commit
    _commit(p.repo_dir, "reviews/.race-lock", "4242\n", "a lock that reached main before the fix")
    from team.store import Store
    s = Store(p.dir)
    t = s.task(tid); t["role"] = "developer"; t["type"] = "quality"; s.save_task(t)
    s.close()
    r.work["developer"] = lambda cwd, n: _commit_files(cwd)
    _run(st, p, r)
    assert not stopped.exists()


def test_p52_a_roles_engine_is_stopped_even_while_the_writers_engine_runs(tmp_path: Path):
    """The race package's `stop` acts on its own folder only (08.12): a role's engine is stopped at once, whatever the
    writer's engine in another checkout is doing — it is not left burning the window until the writer's run ends."""
    import fcntl
    stopped = tmp_path / "stopped.txt"
    texts = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")
    extra = texts + (f"  engine_cmd: \"true\"\n  engine_stop_cmd: \"echo stop >> {stopped}\"\n"
                     "  engine_busy_files: ['reviews/.race-lock']\n  editor: false\n")
    st, p, tid, r = _setup(tmp_path / "w", extra=extra)
    from team.store import Store
    s = Store(p.dir)
    t = s.task(tid); t["role"] = "developer"; t["type"] = "quality"; s.save_task(t)
    s.close()

    def dev(cwd: Path, n: int):
        _commit_files(cwd)
        (cwd / "reviews").mkdir(exist_ok=True)
        (cwd / "reviews" / ".race-lock").write_text("4242\n", encoding="utf-8")
    r.work["developer"] = dev
    with open(p.dir / "engine.lock", "a+") as fh:          # the writer's engine is running
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _run(st, p, r)
    assert stopped.exists()


# ------------------------------------------------------------------ the sixth check of 08.12 (Н6-1, Н6-2)

MARK1 = "<!-- race-review stem=m1 kind=retro day=2026-12-09 -->\ntext of the writer\n"


def _dev(tmp_path: Path, stopped: Path | None = None):
    texts = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")
    extra = texts + ("  engine_cmd: \"true\"\n  engine_text_mark: race-review\n"
                     + (f"  engine_stop_cmd: \"pwd >> {stopped}\"\n" if stopped else "")
                     + "  engine_busy_files: ['reviews/.race-lock', 'reviews/.race-run.json']\n  editor: false\n"
                     "  never_merge: ['reviews/.race-*', 'reviews/.race-tmp/**']\n")
    st, p, tid, r = _setup(tmp_path / "w", extra=extra)
    from team.store import Store
    s = Store(p.dir)
    t = s.task(tid); t["role"] = "developer"; t["type"] = "quality"; s.save_task(t)
    s.close()
    return st, p, tid, r


V2 = MARK1.replace("text of the writer", "text of the writer, refined")


def _writer_task(p, state: str = "proposed") -> str:   # not taken by the cycle under test: its merge is the test's
    from team.store import Store
    s = Store(p.dir)
    w = s.create_task(title="Тексты дня: 1", type_="content", problem="p", scope="s", acceptance=["x"], goal="G1",
                      created_by="dispatcher", role="writer", state="ready")["id"]
    if state != "ready":
        s.transition(w, state, "dispatcher", state, force=True)
    s.close()
    return w


def _branch(repo: Path, name: str, files: dict[str, str]) -> None:
    from test_parallel_lanes import _commit
    gitops.git(repo, "checkout", "-q", "-B", name, "main")
    for f, txt in files.items():
        _commit(repo, f, txt, f"{name}: {f}")
    gitops.git(repo, "checkout", "-q", "main")


def _merge_writer(st, p, r, wid: str) -> None:
    from team.cycle import Cycle
    from team.store import Store
    cyc = Cycle(st, p, r, "cw")
    assert cyc.merge_task(cyc.store.task(wid), None, "writer", "run-w")
    cyc.store.close()


def _show(p, f: str):
    try:
        return gitops.git(p.repo_dir, "show", f"main:{f}")
    except gitops.GitError:
        return None


def _run_cycle(st, p, r, name: str, phases=("execute",)) -> None:
    from team.cycle import Cycle
    cyc = Cycle(st, p, r, name)
    cyc.run(list(phases))
    cyc.store.close()
    if "execute" in phases:
        _engine_after(cyc)


@pytest.mark.parametrize("refined", [False, True])
def test_h61_a_developer_that_merged_the_writers_branch_waits_for_the_writers_merge(tmp_path: Path, refined: bool):
    """Н6-1 by waiting (the eighth check of 08.12): a developer's branch that carries commits of a writer's task not merged
    yet is not merged before it — `merge_waits`, an event, a line for the PO. Once the writer is merged, the developer's
    texts are as in the base (refined or not) and its merge loses nothing. The dispatcher writes nothing into the base."""
    from team.store import Store
    from test_parallel_lanes import _commit, _events
    st, p, tid, r = _dev(tmp_path)
    repo = p.repo_dir
    wid = _writer_task(p)
    _branch(repo, f"task/{wid}", {"reviews/m1.md": MARK1})

    def dev(cwd: Path, n: int):
        gitops.git(cwd, "merge", "-q", "--no-edit", f"task/{wid}")
        _commit(cwd, "public/index.html", "<p>rebuild with m1</p>\n", "rebuild")
    r.work["developer"] = dev
    _run_cycle(st, p, r, "c1")
    t = _state(p, tid)
    assert (t.get("merge_waits") or {}).get("on") == wid and "public/index.html" not in _main_files(p)
    assert _events(p, "task.merge_waits")
    s = Store(p.dir)
    assert any(wid in str(o.get("title")) and tid in str(o.get("title")) for o in s.observations())
    s.close()
    _run_cycle(st, p, r, "c2", ("review",))                       # still waiting: no review, no merge
    assert "public/index.html" not in _main_files(p) and "reviewer" not in r.calls
    if refined:
        gitops.git(repo, "checkout", "-q", f"task/{wid}")
        _commit(repo, "reviews/m1.md", V2, "refine")
        gitops.git(repo, "checkout", "-q", "main")
    _merge_writer(st, p, r, wid)
    _run_cycle(st, p, r, "c3", ("review",))
    main = _main_files(p)
    assert "public/index.html" in main and _show(p, "reviews/m1.md") == (V2 if refined else MARK1).strip()
    assert not (_state(p, tid).get("merge_waits") or {}).get("on")


def test_h61_a_rejected_writer_lets_the_developer_go_without_its_texts(tmp_path: Path):
    from team.store import Store
    from test_parallel_lanes import _commit
    st, p, tid, r = _dev(tmp_path)
    repo = p.repo_dir
    wid = _writer_task(p)
    _branch(repo, f"task/{wid}", {"reviews/m1.md": MARK1})

    def dev(cwd: Path, n: int):
        gitops.git(cwd, "merge", "-q", "--no-edit", f"task/{wid}")
        _commit(cwd, "public/index.html", "<p>rebuild</p>\n", "rebuild")
    r.work["developer"] = dev
    _run_cycle(st, p, r, "c1")
    assert "public/index.html" not in _main_files(p)
    s = Store(p.dir)
    s.transition(wid, "rejected", "po", "closed: wrong facts", force=True)
    s.close()
    _run_cycle(st, p, r, "c2", ("review",))
    main = _main_files(p)
    assert "public/index.html" in main and "reviews/m1.md" not in main


def test_the_dispatcher_commits_nothing_to_the_base_but_the_merge(tmp_path: Path):
    """The rule of the eighth check: around `merge_task` the base gets exactly one commit of the dispatcher — the merge
    itself (first-parent history); what a stray text needs is done on the task's branch."""
    from test_parallel_lanes import _commit
    st, p, tid, r = _dev(tmp_path)
    before = gitops.head(p.repo_dir)

    def dev(cwd: Path, n: int):
        _commit(cwd, "reviews/m9.md", "<!-- race-review stem=m9 kind=retro -->\nown\n", "own engine")
        _commit(cwd, "public/index.html", "<p>x</p>\n", "rebuild")
    r.work["developer"] = dev
    _run_cycle(st, p, r, "c1")
    first_parent = gitops.git(p.repo_dir, "rev-list", "--first-parent", f"{before}..main").split()
    assert len(first_parent) == 1
    parents = gitops.git(p.repo_dir, "rev-list", "--parents", "-n", "1", first_parent[0]).split()
    assert len(parents) == 3, "the one commit on the base is a merge commit"


@pytest.mark.parametrize("path", ["rejected_writer", "own_engine_same_path", "another_developers_branch", "copied_to_a_branch"])
def test_h71_no_other_branch_lends_a_text_to_a_developers_merge(tmp_path: Path, path: str):
    """Н7-1 (the seventh check of 08.12): the «rightful version» came from any task/* branch — a rejected writer's text, a
    role's own text with a twin on another developer's branch or on a branch the role made itself, an unreviewed writer
    text all reached main through a developer's branch. Now a stray text is the base's version or is not brought."""
    from team.cycle import Cycle
    from team.store import Store
    from test_parallel_lanes import _commit
    st, p, tid, r = _dev(tmp_path)
    repo = p.repo_dir
    stray = "<!-- race-review stem=m3 kind=preview -->\nstray\n"
    if path == "rejected_writer":
        wid = _writer_task(p, "rejected")
        _branch(repo, f"task/{wid}", {"reviews/m3.md": stray})
    elif path == "own_engine_same_path":
        wid = _writer_task(p)
        _branch(repo, f"task/{wid}", {"reviews/m3.md": stray})                 # the writer's, not reviewed yet
    elif path == "another_developers_branch":
        _branch(repo, "task/T-0800", {"reviews/m3.md": stray, "public/a.html": "a\n"})

    def dev(cwd: Path, n: int):
        if path == "rejected_writer":
            gitops.git(cwd, "merge", "-q", "--no-edit", f"task/{wid}")
        elif path == "another_developers_branch":
            gitops.git(cwd, "merge", "-q", "--no-edit", "task/T-0800")
        else:
            _commit(cwd, "reviews/m3.md", stray, "own engine")
            if path == "copied_to_a_branch":
                gitops.git(cwd, "branch", "-f", "task/zz-helper", "HEAD")
        _commit(cwd, "public/index.html", "<p>rebuild</p>\n", "rebuild")
    r.work["developer"] = dev
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["execute"])
    cyc.store.close()
    _engine_after(cyc)
    assert "public/index.html" in _main_files(p) and "reviews/m3.md" not in _main_files(p)


@pytest.mark.parametrize("case", ["committed", "older_than_the_run", "the_dispatchers_engine"])
def test_h62_stop_only_for_an_engine_this_run_started(tmp_path: Path, case: str):
    """Н6-2: `stop` ran in the role's folder whenever a busy file was there: a role that copied reviews/ from the writer's
    checkout could end the writer's live engine, and a committed file with an old pid made every repeat of the task call
    `stop`. Only an untracked busy file changed since the run began counts, and never one naming the dispatcher's engine."""
    import json
    import os
    import time
    from test_parallel_lanes import _commit
    stopped = tmp_path / "stopped.txt"
    st, p, tid, r = _dev(tmp_path, stopped)

    def dev(cwd: Path, n: int):
        _commit(cwd, "public/index.html", "<p>x</p>\n", "rebuild")     # first: the busy file below stays untracked unless committed on purpose
        (cwd / "reviews").mkdir(exist_ok=True)
        run = cwd / "reviews" / ".race-run.json"
        if case == "the_dispatchers_engine":
            run.write_text(json.dumps({"pid": 777001, "pgid": 777001}), encoding="utf-8")
        else:
            run.write_text(json.dumps({"pid": 4242, "pgid": 4242}), encoding="utf-8")
        if case == "committed":
            gitops.git(cwd, "add", "-f", "reviews/.race-run.json"); gitops.git(cwd, "commit", "-q", "-m", "oops")
        if case == "older_than_the_run":
            old = time.time() - 3600
            os.utime(run, (old, old))
    r.work["developer"] = dev
    if case == "the_dispatchers_engine":
        (p.dir / "engine.pid").write_text("777001\n", encoding="utf-8")   # the dispatcher's own engine is running
    _run(st, p, r)
    assert not stopped.exists()


def test_h62_a_fresh_untracked_busy_file_still_stops_the_roles_engine(tmp_path: Path):
    import json
    from test_parallel_lanes import _commit
    stopped = tmp_path / "stopped.txt"
    st, p, tid, r = _dev(tmp_path, stopped)

    def dev(cwd: Path, n: int):
        _commit(cwd, "public/index.html", "<p>x</p>\n", "rebuild")
        (cwd / "reviews").mkdir(exist_ok=True)
        (cwd / "reviews" / ".race-run.json").write_text(json.dumps({"pid": 4242, "pgid": 4242}), encoding="utf-8")
    r.work["developer"] = dev
    _run(st, p, r)
    assert stopped.exists()


def test_h73_the_dispatcher_writes_its_engines_pid_while_it_runs_and_removes_it(tmp_path: Path):
    """Н7-3: the test of Н6-2 put engine.pid itself — nothing showed run_engine writes it. The engine sees the file holding
    its own pid (= its group) while it runs; after the run the file is gone."""
    seen = tmp_path / "seen.txt"
    pidfile = tmp_path / "w" / "products" / "fleets" / "engine.pid"
    eng = tmp_path / "engine-pid.sh"
    eng.write_text(f"#!/bin/bash\ncat {pidfile} > {seen} 2>/dev/null || echo none > {seen}\nps -o pgid= -p $$ | tr -d ' ' >> {seen}\nexit 0\n", encoding="utf-8")
    eng.chmod(eng.stat().st_mode | stat.S_IEXEC)
    texts = WRITER.replace("texts: ['content/**/*.md']", "texts: ['reviews/*.md']")
    st, p, tid, r = _setup(tmp_path / "w", extra=texts + f"  engine_cmd: \"{eng}\"\n  editor: false\n")
    assert p.dir / "engine.pid" == pidfile
    _run(st, p, r)
    lines = seen.read_text(encoding="utf-8").split()
    assert lines[0] != "none" and lines[0] == lines[1], lines        # the pid of `bash -c` (the engine's group leader)
    assert not pidfile.exists()
