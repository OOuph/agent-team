"""L-22 (new version): the verification command of a task is run by the dispatcher, and the reviewer judges from its output.

ai-battles and Hit the Line 03–05.12 (T-1588, T-1609, T-1613): criteria like «sha256 of the build file equals X» or «the clip
renders» — the reviewer has no shell, so the verdict was «inconclusive» and the task went round. Now the task carries
`verify: [{criterion, cmd}]`; the dispatcher runs each command in a read-only checkout of the reviewed commit, with no
secret in the environment, and gives the output to the reviewer. A command the environment cannot run (exit 126/127) is a
question to the PO, not a verdict."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from team.cycle import Cycle
from team.store import Store

from test_parallel_lanes import LaneRunner, _commit, _product, _released, _settings, _state

pytestmark = pytest.mark.nv

DATA = "the build of 07.12\n"
SHA_CMD = "python3 -c \"import hashlib; print(hashlib.sha256(open('data.txt','rb').read()).hexdigest())\""


def _task_with(tmp_path: Path, cmd: str):
    st = _settings(tmp_path)
    p = _product(st)
    _commit(p.repo_dir, "data.txt", DATA, "the build file")
    tid = _released(p)
    s = Store(p.dir)
    t = s.task(tid)
    t["acceptance"] = [f"sha256 of data.txt equals {hashlib.sha256(DATA.encode()).hexdigest()}"]
    t["verify"] = [{"criterion": t["acceptance"][0], "cmd": cmd}]
    s.save_task(t)
    s.close()
    return st, p, tid


def test_the_reviewer_gets_the_output_of_the_command_and_gives_a_verdict(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("TEAM_SECRET_FOR_THE_TEST", "do-not-leak")
    st, p, tid = _task_with(tmp_path, SHA_CMD + "; echo secret=${TEAM_SECRET_FOR_THE_TEST:-none}")
    r = LaneRunner()
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["review"])
    cyc.store.close()
    prompt = r.prompts["reviewer"][0]
    assert "THE DISPATCHER RAN THE TASK'S VERIFICATION COMMANDS" in prompt
    assert hashlib.sha256(DATA.encode()).hexdigest() in prompt and "exit code 0" in prompt
    assert "secret=none" in prompt and "do-not-leak" not in prompt          # no variable of the dispatcher reaches the command
    assert _state(p, tid)["state"] == "accepted"


def test_a_command_the_server_cannot_run_is_a_question_to_the_po_and_no_verdict(tmp_path: Path):
    st, p, tid = _task_with(tmp_path, "no-such-program-on-this-server --sha data.txt")
    r = LaneRunner()
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["review"])
    cyc.store.close()
    assert "reviewer" not in r.calls
    t = _state(p, tid)
    s = Store(p.dir)
    q = [x for x in s.questions(["open"]) if tid in (x.get("blocks") or [])]
    s.close()
    assert t["state"] == "blocked" and len(q) == 1 and q[0]["to"] == "po" and "exit 127" in q[0]["question"]


def test_the_po_adds_a_command_without_changing_the_criteria(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    tid = _released(p)
    before = _state(p, tid)["acceptance"]
    cyc = Cycle(st, p, LaneRunner(), "c1")
    notes = cyc.apply_task_edits([{"task_id": tid, "verify": [{"criterion": "works", "cmd": "npm run check:works"}]}])
    cyc.store.close()
    t = _state(p, tid)
    assert notes and t["verify"] == [{"criterion": "works", "cmd": "npm run check:works"}] and t["acceptance"] == before


def test_the_command_does_not_see_the_home_of_the_dispatcher(tmp_path: Path, monkeypatch):
    """С-4 of the independent check (07.12): HOME of the command is an empty folder of its own, not the dispatcher user's."""
    fake_home = tmp_path / "dispatcher-home"
    (fake_home / ".config").mkdir(parents=True)
    (fake_home / ".config" / "credentials").write_text("token=do-not-read\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(fake_home))
    st, p, tid = _task_with(tmp_path / "w", "cat \"$HOME/.config/credentials\" 2>/dev/null || echo no-credentials-here")
    r = LaneRunner()
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["review"])
    cyc.store.close()
    prompt = r.prompts["reviewer"][0]
    assert "no-credentials-here" in prompt and "do-not-read" not in prompt
