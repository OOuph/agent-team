"""`cycle.po_prompt.after_session` (30.11, the owner: «что ещё можно сделать с кэшем PO»): the PO's run right after a merged
design task continues the CLI session of the PO's earlier run of the same cycle and gets only what changed since.

ai-battles 28–30.11: 61 of 101 PO runs were such runs; each sent the whole prompt again (about 100 000 tokens written to
the prompt cache at twice the input price) although the previous PO run of the cycle was a median of 20 minutes old.
Measured with the CLI on 30.11: a resumed run wrote 152 tokens and read 82 754 from the cache. FakeRunner only."""
from __future__ import annotations

from pathlib import Path

from team import config as C
from team import prompts
from team.cycle import Cycle
from team.runner import RunResult, Runner
from team.store import Store

from test_parallel_lanes import LaneRunner, _events, _product, _settings

PO_NOTHING = {"decisions": [], "answers": [], "owner_questions": [], "no_new_tasks": True, "digest_md": "d", "ready_tasks": []}
N_DOCS = 3


class SessionRunner(LaneRunner):
    """Remembers what each PO run was started with and gives every fresh PO run a session id of its own."""

    def __init__(self, fail_resumed: bool = False):
        super().__init__()
        self.kw: list[dict] = []
        self.fail_resumed = fail_resumed
        self.fresh = 0

    def run(self, role, prompt, schema, *, max_usd, cwd, **kw):
        rr = super().run(role, prompt, schema, max_usd=max_usd, cwd=cwd, **kw)
        if role != "po":
            return rr
        self.kw.append({"resume": kw.get("resume"), "resume_cost": kw.get("resume_cost"), "prompt": prompt})
        if kw.get("resume"):
            if self.fail_resumed:
                return RunResult(False, None, None, 0.05, 1, "No conversation found with session ID", session_id=None)
            rr.session_id = kw["resume"]
        else:
            self.fresh += 1
            rr.session_id = f"sess-{self.fresh}"
        return rr


def _run(tmp_path: Path, po_prompt: dict, fail_resumed: bool = False):
    st = _settings(tmp_path, {"cycle": {"flow": {"refill": True}, "queue": {"cut_on_design": True}, "po_prompt": po_prompt}})
    p = _product(st, extra="profile: game\n")
    s = Store(p.dir)
    for i in range(N_DOCS):
        s.create_task(title=f"design/gdd/part-{i}.md", type_="design", problem=f"PROBLEM-DOC-{i}", scope="design/gdd/", acceptance=["a"],
                      goal="G1", created_by="po", role="game-designer", state="ready")
    s.create_task(title="an unrelated task", type_="feature", problem="PROBLEM-FAR " + "x" * 2000, scope="s", acceptance=["a"], goal="G1",
                  created_by="po", role="marketer", state="deferred")
    s.close()
    r = SessionRunner(fail_resumed)
    r.work["game-designer"] = lambda cwd, n: {"summary": "s", "files": [{"path": f"design/gdd/part-{n}.md", "content": f"# part {n}\n"}],
                                              "balance_changes": [], "proposed_tasks": [], "open_questions": []}
    r.answers["po"] = dict(PO_NOTHING)
    cyc = Cycle(st, p, r, "c1"); cyc.run(["execute"]); cyc.store.close()
    return p, r


def test_default_is_off_every_po_run_is_a_run_of_its_own(tmp_path: Path):
    p, r = _run(tmp_path, {})
    assert C.PO_PROMPT_DEFAULTS["after_session"] is False
    assert len(r.kw) >= 2 and all(k["resume"] is None for k in r.kw)
    assert all("# VISION" in k["prompt"] for k in r.kw)
    assert not _events(p, "po.session_step")


def test_the_second_po_run_of_a_cycle_continues_the_session_of_the_first(tmp_path: Path):
    p, r = _run(tmp_path, {"after_session": True})
    first, later = r.kw[0], r.kw[1:]
    assert first["resume"] is None and "# VISION" in first["prompt"] and "PROBLEM-FAR" in first["prompt"]
    assert later and all(k["resume"] == "sess-1" for k in later)                     # one session for the whole cycle
    for k in later:
        assert k["prompt"].startswith("# NEXT STEP OF THE SAME TRIAGE") and "# JUST MERGED" in k["prompt"]
        assert "# VISION" not in k["prompt"] and "PROBLEM-FAR" not in k["prompt"]   # what the session already holds is not sent again
        assert len(k["prompt"]) < len(first["prompt"]) / 2
    assert later[0]["resume_cost"] == 0.1                                           # what the session cost before the step
    if len(later) > 1:
        assert abs(later[1]["resume_cost"] - 0.2) < 1e-9
    ev = _events(p, "po.session_step")
    assert len(ev) == len(later) and ev[0]["detail"]["session"] == "sess-1" and ev[0]["detail"]["chars"] < ev[0]["detail"]["full_chars"]
    assert r.fresh == 1


def test_a_step_that_fails_is_followed_by_the_whole_prompt_in_a_run_of_its_own(tmp_path: Path):
    p, r = _run(tmp_path, {"after_session": True}, fail_resumed=True)
    resumed = [i for i, k in enumerate(r.kw) if k["resume"]]
    assert resumed, "no step was tried"
    for i in resumed:                                                                # right after each lost step: the full prompt, fresh
        assert r.kw[i + 1]["resume"] is None and "# VISION" in r.kw[i + 1]["prompt"] and "# JUST MERGED" in r.kw[i + 1]["prompt"]
    assert len(_events(p, "po.session_lost")) == len(resumed) and not _events(p, "po.session_step")


def test_the_step_lists_what_changed_since_the_earlier_run(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    def new(name: str, **kw) -> dict:
        return s.create_task(title=f"task {name}", type_="feature", problem=f"PROBLEM-{name}", scope="s", acceptance=[f"ACC-{name}"],
                             goal=f"GOAL-{name}", created_by="po", state="ready", **kw)
    old, merged = new("old"), new("merged")
    child = new("child", depends_on=[merged["id"]])
    since = "2999-01-01T00:00:00+00:00"                                              # nothing is newer than this
    txt = prompts.po_after_prompt(p, s, cycle_id="c1", after=merged, since=since, observations=[{"id": "O-1", "what": "OBS-NEW"}],
                                  questions=[], spent_today=1.0, cap=10.0, max_ready=3, queue_md="# JUST MERGED\nx")
    assert "PROBLEM-child" in txt and "ACC-child" in txt                             # tied to the merged task: in full
    assert "PROBLEM-old" not in txt and old["id"] not in txt                         # unchanged and untied: not sent
    assert "OBS-NEW" in txt and "# JUST MERGED" in txt and "$1.00" in txt
    txt2 = prompts.po_after_prompt(p, s, cycle_id="c1", after=merged, since="2000-01-01T00:00:00+00:00", observations=[], questions=[],
                                   spent_today=1.0, cap=10.0, max_ready=3)
    assert old["id"] in txt2 and "GOAL-old" in txt2 and "PROBLEM-old" not in txt2   # changed since: a card, not the text
    s.close()


def test_the_runner_resumes_the_session_and_books_only_this_runs_share(tmp_path: Path):
    """The fake CLI answers with its own arguments and a session total of $1.50; the session had cost $1.20 before."""
    import stat
    fake = tmp_path / "fakeclaude"
    fake.write_text("#!/usr/bin/env python3\nimport sys, json\nargv = sys.argv[1:]\nsys.stdin.read()\n"
                    "print(json.dumps({'type': 'system', 'session_id': 'sess-9'}))\n"
                    "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': '', 'session_id': 'sess-9',"
                    " 'structured_output': {'argv': argv}, 'total_cost_usd': 1.5, 'num_turns': 1}))\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    r = Runner({"binary": str(fake)}, {"po": {"description": "po", "prompt": "p"}})
    rr = r.run("po", "step", {"type": "object"}, max_usd=2.0, cwd=tmp_path / "w", resume="sess-9", resume_cost=1.2)
    assert rr.ok, rr.error
    argv = rr.structured["argv"]
    assert argv[argv.index("--resume") + 1] == "sess-9"
    assert argv[argv.index("--max-budget-usd") + 1] == "3.20"                        # the cap of the step on top of the session's cost
    assert abs(rr.cost_usd - 0.3) < 1e-6 and rr.session_id == "sess-9"               # booked: what the step added to the total
    plain = r.run("po", "whole", {"type": "object"}, max_usd=2.0, cwd=tmp_path / "w")
    assert "--resume" not in plain.structured["argv"] and plain.cost_usd == 1.5
    low = r.run("po", "step", {"type": "object"}, max_usd=2.0, cwd=tmp_path / "w", resume="sess-9", resume_cost=4.0)
    assert low.cost_usd == 1.5                                                       # a figure below the earlier total is booked as it is
