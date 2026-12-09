"""The writer (owner 30.11, Hit the Line): long texts by a role of its own, the editor before the review, lessons of its
own. Hit the Line's match write-ups were written by the developer, whose card speaks of code and tests; the partner
called them «a table read aloud by a robot». FakeRunner only — no network, no models."""
from __future__ import annotations

from pathlib import Path

from team import cli, gitops, writer
from team import config as C
from team.cycle import EXEC_ROLES, Cycle
from team.store import Store

from test_parallel_lanes import DONE, LaneRunner, _commit, _events, _main_files, _product, _settings, _state

WRITER = ("writer:\n  guide: docs/writer-guide.md\n  glossary: docs/glossary.md\n  texts: ['content/**/*.md']\n"
          "")
SLOTS = {"cycle": {"execute_slots": {"developer": 1, "writer": 1}}}
TEXT = "---\ntitle: Match 12\n---\nCarlos won 6-2 6-4: he served 71 % first serves.\n"


def _setup(tmp_path: Path, extra: str = WRITER):
    st = _settings(tmp_path, SLOTS)
    p = _product(st, extra=extra)
    _commit(p.repo_dir, "docs/writer-guide.md", "# Guide\n\nGUIDE-MARKER: one angle, the fact first.\n", "guide")
    _commit(p.repo_dir, "docs/glossary.md", "# Glossary\n\nGLOSSARY-MARKER: break point.\n", "glossary")
    s = Store(p.dir)
    t = s.create_task(title="Write-up of match 12", type_="content", problem="the write-up reads like a table", scope="content/matches/12.md",
                      acceptance=["one angle"], goal="G1", created_by="po", role="writer", state="ready")
    s.close()
    r = LaneRunner()
    r.work["writer"] = lambda cwd, n: _commit(cwd, "content/matches/12.md", TEXT.replace("71", str(70 + n)), "T: write-up")
    r.answers["writer"] = dict(DONE)
    return st, p, t["id"], r


def _review(verdict: str, issues=(), lessons=()) -> dict:
    return {"summary": "read", "reviews": [{"draft": "content/matches/12.md", "verdict": verdict, "issues": list(issues), "lessons": list(lessons),
                                            "scores": {"hook": 4, "clarity": 4, "specificity": 4, "tone": 4, "honesty": 5}}]}


def _engine_after(cyc) -> None:
    """09.12: the writer tasks of the outside engine run in the engine's own pass after the cycle, as `team cycle` does."""
    eng = Cycle(cyc.st, cyc.p, cyc.runner, cyc.cycle_id + "-engine", engine_pass=True)
    try:
        eng.run_engine_pass(after_cycle=True)
    finally:
        eng.store.close()


def _run(st, p, r):
    cyc = Cycle(st, p, r, "c1")
    cyc.run(["execute"])
    cyc.store.close()
    _engine_after(cyc)


def test_writer_is_a_role_the_po_can_give_tasks_to_and_opus_by_default(tmp_path: Path):
    assert "writer" in EXEC_ROLES and C.DEFAULTS["claude"]["models"]["writer"] == "opus"
    st, p, tid, r = _setup(tmp_path)
    assert writer.settings(p)["texts"] == ["content/**/*.md"] and writer.settings(p)["rounds"] == 2


def test_approved_text_is_marked_and_merged_and_the_prompt_carries_the_guide(tmp_path: Path):
    st, p, tid, r = _setup(tmp_path)
    r.answers["editor"] = _review("approve", lessons=["Name the decisive set in the first sentence."])
    _run(st, p, r)
    assert r.calls[:2] == ["writer", "editor"]
    prompt = r.prompts["writer"][0]
    assert "GUIDE-MARKER" in prompt and "GLOSSARY-MARKER" in prompt and "# YOU ARE THE WRITER" in prompt
    assert "content/matches/12.md" in r.prompts["editor"][0] and "GUIDE-MARKER" in r.prompts["editor"][0]
    assert _state(p, tid)["state"] in ("released", "accepted")
    assert "content/matches/12.md" in _main_files(p)
    merged = gitops.git(p.repo_dir, "show", "main:content/matches/12.md")
    assert writer.is_approved(merged) and "title: Match 12" in merged
    assert "Name the decisive set" in writer.lessons_path(p).read_text(encoding="utf-8")
    assert not (p.dir / "editorial-lessons.md").exists()                     # the writer's lessons are its own
    assert _events(p, "writer.editor")[0]["detail"]["verdicts"] == {"content/matches/12.md": "approve"}


def test_revise_gives_the_writer_one_more_run_with_the_issues(tmp_path: Path):
    st, p, tid, r = _setup(tmp_path)
    reviews = iter([_review("revise", issues=["«The main question of the match is» → start with the score"]), _review("approve")])
    r.work["editor"] = lambda cwd, n: next(reviews)
    _run(st, p, r)
    assert r.calls[:4] == ["writer", "editor", "writer", "editor"]
    assert "THE EDITOR SENT YOUR TEXTS BACK" in r.prompts["writer"][1] and "start with the score" in r.prompts["writer"][1]
    assert "ISSUES YOU RAISED IN ROUND 1" in r.prompts["editor"][1]
    assert _state(p, tid)["state"] in ("released", "accepted")


def test_reject_or_a_second_revise_goes_to_the_po_and_nothing_is_merged(tmp_path: Path):
    for name, answers in (("reject", [_review("reject", issues=["invented reason"])]),
                          ("twice", [_review("revise", issues=["a"]), _review("revise", issues=["b"])])):
        st, p, tid, r = _setup(tmp_path / name)
        it = iter(answers)
        r.work["editor"] = lambda cwd, n, it=it: next(it)
        _run(st, p, r)
        t = _state(p, tid)
        assert t["state"] == "blocked", name
        assert "content/matches/12.md" not in _main_files(p), name
        s = Store(p.dir)
        q = [q for q in s.questions(["open"]) if q.get("task") == tid or tid in (q.get("blocks") or [])]
        s.close()
        assert q and "editor" in q[0]["question"], name


def test_files_outside_the_texts_go_to_the_po(tmp_path: Path):
    st, p, tid, r = _setup(tmp_path)

    def both(cwd, n):
        _commit(cwd, "content/matches/12.md", TEXT, "T: write-up")
        _commit(cwd, "src/render.ts", "export const x = 1\n", "T: and a template")
    r.work["writer"] = both
    _run(st, p, r)
    assert r.calls == ["writer"] and _state(p, tid)["state"] == "blocked"
    assert _events(p, "writer.outside")[0]["detail"]["files"] == ["src/render.ts"]


def test_without_a_writer_block_the_task_is_blocked_and_nothing_else_changes(tmp_path: Path):
    st, p, tid, r = _setup(tmp_path, extra="")
    _run(st, p, r)
    assert "writer" not in r.calls and _state(p, tid)["state"] == "blocked"
    assert writer.settings(p) is None


def test_the_command_takes_the_writer_role(tmp_path: Path, monkeypatch, capsys):
    st, p, tid, r = _setup(tmp_path)
    monkeypatch.setattr(cli.C, "load", lambda *a, **k: st)
    assert cli.main(["task", p.slug, "new", "--role", "writer", "--title", "Write-up of match 13", "--ready"]) == 0
    s = Store(p.dir)
    assert any(t.get("role") == "writer" and t["title"] == "Write-up of match 13" for t in s.tasks())
    s.close()


def test_front_matter_marking(tmp_path: Path):
    assert writer.mark_approved("Body\n") == "---\napproved: true\n---\nBody\n"
    once = writer.mark_approved("---\ntitle: A\napproved: false\n---\nBody\n")
    assert once == "---\ntitle: A\napproved: true\n---\nBody\n" and writer.mark_approved(once) == once
    assert writer.is_approved(once) and not writer.is_approved("---\ntitle: A\n---\nx")
    assert writer.matches("a.md", ["**/*.md"]) and writer.matches("content/x/y.md", ["content/**/*.md"]) and not writer.matches("src/a.ts", ["**/*.md"])


def test_data_files_the_writer_may_write_are_not_read_by_the_editor(tmp_path: Path):
    """03.12, Hit the Line: the writer writes docs/reviews/dossiers/<stem>.txt beside the draft; `writer.texts` lets it,
    `writer.check` keeps the editor (and the fact-check) on the drafts."""
    extra = ("writer:\n  guide: docs/writer-guide.md\n  glossary: docs/glossary.md\n"
             "  texts: ['content/**/*.md', 'data/dossiers/*.txt']\n  check: ['content/**/*.md']\n")
    st, p, tid, r = _setup(tmp_path, extra=extra)

    def work(cwd, n):
        _commit(cwd, "data/dossiers/12.txt", "DOSSIER-MARKER facts\n", "T: dossier")
        _commit(cwd, "content/matches/12.md", TEXT.replace("71", str(70 + n)), "T: write-up")
    r.work["writer"] = work
    r.answers["editor"] = _review("approve")
    _run(st, p, r)
    assert r.calls[:2] == ["writer", "editor"]                               # not sent to the PO as «outside the texts»
    assert "content/matches/12.md" in r.prompts["editor"][0] and "DOSSIER-MARKER" not in r.prompts["editor"][0]
    assert {"content/matches/12.md", "data/dossiers/12.txt"} <= set(_main_files(p))
    cfg = writer.settings(p)
    assert cfg["check"] == ["content/**/*.md"]
    p2 = _product(_settings(tmp_path / "b", SLOTS), extra=WRITER)
    assert writer.settings(p2)["check"] == ["content/**/*.md"]                # no `check`: the texts, as before


def test_a_changed_draft_loses_an_older_approval_and_only_this_editor_gives_it_back(tmp_path: Path):
    """Hit the Line 04.12: 7 of 26 rewritten drafts kept `approved: true` / `approved_by` / `status: approved` of an older
    chain; with partial fact-checks a draft the editor never approved could go out as approved."""
    assert writer.unapprove("---\ntitle: x\napproved: true\napproved_by: editor\nstatus: approved\n---\nbody\n") == "---\ntitle: x\n---\nbody\n"
    assert writer.unapprove("---\ntitle: x\nstatus: draft\n---\nbody\n") == "---\ntitle: x\nstatus: draft\n---\nbody\n"
    assert writer.unapprove("no front matter\n") == "no front matter\n"
    st, p, tid, r = _setup(tmp_path)
    old = "---\ntitle: Match 12\napproved: true\napproved_by: T-0282\n---\nold text\n"
    _commit(p.repo_dir, "content/matches/12.md", old, "an older chain")
    r.answers["editor"] = _review("revise", issues=["shorter"])
    r.work["writer"] = lambda cwd, n: _commit(cwd, "content/matches/12.md", old.replace("old text", f"new text {n}"), "T: rewrite, header kept")
    _run(st, p, r)
    prompts_ = r.prompts.get("editor") or []
    assert prompts_ and "approved: true" not in prompts_[0]                 # the editor reads it unapproved
    assert _events(p, "writer.unapproved")


def test_the_products_check_of_a_draft_goes_back_to_the_writer_before_the_editor(tmp_path: Path):
    """Hit the Line 04.12, T-0455: three drafts approved by the editor and fact-checked clean, hidden by the site's own gate
    (scripts/review_check.py: too many digits, too short). `writer.check_cmd` runs that check before the fact-check."""
    extra = WRITER + "  check_cmd: \"if grep -q TOO-SHORT {draft}; then echo 'too short: 1390 chars, min 1400'; exit 1; else echo '[]'; fi\"\n"
    st, p, tid, r = _setup(tmp_path, extra=extra)
    r.work["writer"] = lambda cwd, n: _commit(cwd, "content/matches/12.md",
                                              TEXT + ("TOO-SHORT\n" if n == 1 else "A longer text now.\n"), f"T: write-up {n}")
    r.answers["editor"] = _review("approve")
    _run(st, p, r)
    assert r.calls[:3] == ["writer", "writer", "editor"]
    assert "too short: 1390 chars" in r.prompts["writer"][1]               # the revision gets exactly what the check printed
    assert _state(p, tid)["state"] in ("released", "accepted")
    ev = _events(p, "writer.check")
    assert sorted(bool(e["detail"]["failed"]) for e in ev) == [False, True]   # failed once, then passed


ONCE = WRITER + "  editor_once: true\n  check_cmd: \"if grep -q TOO-SHORT {draft}; then echo 'too short'; exit 1; else echo '[]'; fi\"\n"


def test_editor_once_the_dispatcher_approves_the_revised_draft_without_a_second_reading(tmp_path: Path):
    """Hit the Line 04.12: «один круг редактора» — the editor reads once; after the writer's revision the dispatcher runs the
    product's check (and the fact-check) and approves the clean draft itself, saying so in the front matter."""
    st, p, tid, r = _setup(tmp_path, extra=ONCE)
    assert writer.settings(p)["editor_once"] is True
    r.answers["editor"] = _review("revise", issues=["Lead with the decisive set."])
    _run(st, p, r)
    assert r.calls[:3] == ["writer", "editor", "writer"] and r.calls.count("editor") == 1
    merged = gitops.git(p.repo_dir, "show", "main:content/matches/12.md")
    assert "approved: true" in merged and f"approved_by: {writer.APPROVED_BY_DISPATCHER}" in merged
    assert _events(p, "writer.approved_without_reread")


def test_editor_once_a_draft_failing_the_check_after_the_revision_goes_out_unapproved(tmp_path: Path):
    st, p, tid, r = _setup(tmp_path, extra=ONCE)
    r.work["writer"] = lambda cwd, n: _commit(cwd, "content/matches/12.md", TEXT + ("TOO-SHORT\n" if n == 2 else ""), f"T: write-up {n}")
    r.answers["editor"] = _review("revise", issues=["Shorter."])
    _run(st, p, r)
    assert r.calls.count("editor") == 1 and r.calls.count("writer") == 2      # no third writer run, no second reading
    assert _events(p, "writer.check_partial")
    merged = gitops.git(p.repo_dir, "show", "main:content/matches/12.md")
    assert "approved: true" not in merged


def test_the_closing_result_keeps_the_writers_report_and_adds_the_dispatchers_line(tmp_path: Path):
    """Hit the Line 05.12, T-0456: «N text(s) approved by the dispatcher…» replaced the writer's report (list, counts, voices)."""
    st, p, tid, r = _setup(tmp_path, extra=ONCE)
    r.answers["writer"] = {**DONE, "summary": "WRITER-REPORT: 1 rewritten — content/matches/12.md (voice A)"}
    r.answers["editor"] = _review("revise", issues=["Lead with the decisive set."])
    _run(st, p, r)
    last = _state(p, tid)["results"][-1]
    assert "WRITER-REPORT" in last["summary"] and "approved by the dispatcher after editor round 1" in last["summary"]


def test_a_draft_that_lost_its_approval_and_got_none_back_is_named_to_the_po(tmp_path: Path):
    """Hit the Line 05.12: 11 clean articles lost `approved: true` in a rerun and vanished from the site."""
    st, p, tid, r = _setup(tmp_path, extra=ONCE)
    _commit(p.repo_dir, "content/matches/12.md", "---\ntitle: Match 12\napproved: true\n---\nold\n", "approved before")
    r.work["writer"] = lambda cwd, n: _commit(cwd, "content/matches/12.md",
                                              "---\ntitle: Match 12\napproved: true\n---\nnew" + (" TOO-SHORT" if n == 2 else "") + "\n", f"T: rewrite {n}")
    r.answers["editor"] = _review("revise", issues=["Shorter."])
    _run(st, p, r)
    ev = _events(p, "writer.unapproved_left")
    assert ev and ev[0]["detail"]["texts"] == ["content/matches/12.md"]


def test_a_stricter_checker_names_the_approved_texts_it_would_hide(tmp_path: Path):
    """Hit the Line 05.12, T-0497: a stricter scripts/review_check.py was merged; a published retro stopped passing and vanished."""
    extra = WRITER + "  check_cmd: 'python3 scripts/chk.py {draft}'\n"
    st = _settings(tmp_path, {"cycle": {**SLOTS["cycle"], "guards": {"checker_regress": True}}})
    p = _product(st, extra=extra)
    _commit(p.repo_dir, "scripts/chk.py", "import sys\nsys.exit(0)\n", "lenient check")
    _commit(p.repo_dir, "content/matches/12.md", "---\ntitle: Match 12\napproved: true\n---\nCarlos won.\n", "a published text")
    s = Store(p.dir)
    t = s.create_task(title="stricter check", type_="defect", problem="p", scope="scripts/", acceptance=["x"], goal="G1",
                      created_by="po", role="developer", state="ready")
    s.close()
    r = LaneRunner()
    r.work["developer"] = lambda cwd, n: _commit(cwd, "scripts/chk.py",
                                                 "import sys\nsys.exit(1 if 'Carlos' in open(sys.argv[1]).read() else 0)\n", "stricter")
    r.answers["developer"] = dict(DONE)
    _run(st, p, r)
    ev = _events(p, "writer.checker_changed")
    assert ev and ev[0]["detail"]["fail_now"] == ["content/matches/12.md"] and ev[0]["detail"]["files"] == ["scripts/chk.py"]
    assert "scripts/chk.py" in _main_files(p)                       # the merge went on: the checker may be right


def test_the_writer_is_told_to_report_done_and_leave_the_editor_to_the_dispatcher(tmp_path: Path):
    """Hit the Line 06.12, T-0577: «the texts are ready, but 7 drafts need the editor's reading» — the writer stopped with a
    question; the editor runs only after `done`, over every text of the branch."""
    st, p, tid, r = _setup(tmp_path)
    r.answers["editor"] = _review("approve")
    _run(st, p, r)
    prompt = r.prompts["writer"][0]
    assert "REPORT `done`" in prompt and "EVERY text this task's branch changes" in prompt
