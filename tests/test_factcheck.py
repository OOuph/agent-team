"""The fact-check of the writer's texts (owner 02.12, Hit the Line: every match write-up goes through a fact-checker;
only facts are fixed, tone and structure stay). `writer.factcheck`: check → fix the flagged sentences → check, at most
`rounds` fixes, the report next to the text, the PO when it does not come clean. FakeRunner only."""
from __future__ import annotations

import pytest

import json
from pathlib import Path

from team import factcheck, gitops, writer
from team.runner import RunResult

from test_parallel_lanes import _commit, _events, _main_files, _state
from test_writer import _review, _run, _setup

FC = ("writer:\n  texts: ['docs/reviews/drafts/*.md']\n  editor: true\n  factcheck:\n    prompt: docs/reviews/factcheck.md\n"
      "    fix_prompt: docs/reviews/factfix.md\n    dossier: docs/reviews/dossiers/{stem}.txt\n    dossier_section: '## Dossier facts used'\n"
      "    section: '## Review text'\n    rounds: 2\n")
DRAFT = ("# Norwich v Wrexham\n\n*A tight one at Carrow Road*\n\n## Review text\n\nNorwich won 3-1 at home last time out. "
         "They press high because they fear the counter.\n\n## Dossier facts used\n\nLAST: Norwich 1-3 Millwall (H)\n")
WRONG = "Norwich won 3-1 at home last time out."
FIXED = "Norwich lost 1-3 at home to Millwall last time out."


def _ok(structured: dict) -> RunResult:
    return RunResult(True, structured, {"total_cost_usd": 0.1}, 0.1, 2, None, session_id="s", duration_s=1.0)


def _report(*bad: tuple[str, str]) -> dict:
    return {"findings": [{"quote": q, "verdict": v, "why": "the data says otherwise", "data": "LAST: Norwich 1-3 Millwall (H)"} for q, v in bad],
            "summary": {"claims_checked": 4, "supported": 4 - len(bad), "interpretation_ok": 0, "contradicted": len(bad), "unsupported": 0, "overreach": 0}}


def _fc_setup(tmp_path: Path, checks: list[dict], dossier: bool = True):
    st, p, tid, r = _setup(tmp_path, extra=FC)
    _commit(p.repo_dir, "docs/reviews/factcheck.md", "FC-MARKER: check every claim.\n", "fc prompt")
    _commit(p.repo_dir, "docs/reviews/factfix.md", "FIX-MARKER: smallest change.\n", "fix prompt")
    if dossier:
        _commit(p.repo_dir, "docs/reviews/dossiers/nor-wre.txt", "FULL-DOSSIER: LAST: Norwich 1-3 Millwall (H), Carrow Road\n", "dossier")
    r.work["writer"] = lambda cwd, n: _commit(cwd, "docs/reviews/drafts/nor-wre.md", DRAFT, "T: draft")
    r.work["factchecker"] = lambda cwd, n: _ok(checks[min(n, len(checks)) - 1])

    def fix(cwd, n):
        return _ok({"text": "\n# Changed headline\n\n" + FIXED + " They press high because they fear the counter.\n",
                    "changes": [f"{WRONG} → {FIXED}"], "rejected": []})
    r.work["factfix"] = fix
    ed = _review("approve")
    ed["reviews"][0]["draft"] = "docs/reviews/drafts/nor-wre.md"
    r.answers["editor"] = ed
    return st, p, tid, r


def test_off_without_the_block(tmp_path: Path):
    st, p, tid, r = _setup(tmp_path)
    assert writer.settings(p)["factcheck"] is None


def test_a_flagged_sentence_is_fixed_then_checked_clean_then_the_editor_reads_it(tmp_path: Path):
    st, p, tid, r = _fc_setup(tmp_path, [_report((WRONG, "CONTRADICTED")), _report()])
    _run(st, p, r)
    assert r.calls[:5] == ["writer", "factchecker", "factfix", "factchecker", "editor"]
    assert "FC-MARKER" in r.prompts["factchecker"][0] and "FULL-DOSSIER" in r.prompts["factchecker"][0]
    assert "## Dossier facts used" not in r.prompts["factchecker"][0].split("# THE TEXT TO CHECK")[1]   # only the review part
    assert "FIX-MARKER" in r.prompts["factfix"][0] and WRONG in r.prompts["factfix"][0]
    merged = gitops.git(p.repo_dir, "show", "main:docs/reviews/drafts/nor-wre.md")
    assert FIXED in merged and WRONG not in merged
    assert "# Norwich v Wrexham" in merged and "*A tight one at Carrow Road*" in merged                  # the lead was put back
    assert "## Dossier facts used\n\nLAST: Norwich 1-3 Millwall (H)" in merged                          # outside the part: untouched
    rep = json.loads(gitops.git(p.repo_dir, "show", "main:docs/reviews/drafts/nor-wre.factcheck.json"))
    assert rep["clean"] is True and rep["check"] == 2 and rep["summary"]["dossier"] == "docs/reviews/dossiers/nor-wre.txt"
    assert _state(p, tid)["state"] in ("released", "accepted")
    assert [e["detail"]["findings"] for e in reversed(_events(p, "writer.factcheck"))] == [1, 0]


def test_still_wrong_after_the_last_fix_goes_to_the_po_and_nothing_is_merged(tmp_path: Path):
    bad = _report((FIXED, "CONTRADICTED"))
    st, p, tid, r = _fc_setup(tmp_path, [bad, bad, bad])
    _run(st, p, r)
    assert r.calls.count("factchecker") == 3 and r.calls.count("factfix") == 2 and "editor" not in r.calls
    assert _state(p, tid)["state"] == "blocked"
    assert "docs/reviews/drafts/nor-wre.md" not in _main_files(p)
    from team.store import Store
    s = Store(p.dir)
    q = [q for q in s.questions() if tid in (q.get("blocks") or [])]
    s.close()
    assert q and "nor-wre.factcheck.json" in q[0]["question"] and "CONTRADICTED" in q[0]["question"]


def test_without_the_dossier_file_the_short_one_of_the_draft_is_used_and_marked(tmp_path: Path):
    st, p, tid, r = _fc_setup(tmp_path, [_report()], dossier=False)
    _run(st, p, r)
    assert "embedded-short" in r.prompts["factchecker"][0] and "LAST: Norwich 1-3 Millwall (H)" in r.prompts["factchecker"][0]
    rep = json.loads(gitops.git(p.repo_dir, "show", "main:docs/reviews/drafts/nor-wre.factcheck.json"))
    assert rep["summary"]["dossier"] == "embedded-short" and rep["clean"] is True


def test_helpers():
    assert factcheck.report_path("docs/reviews/drafts/x.md") == "docs/reviews/drafts/x.factcheck.json"
    cfg = factcheck.settings({"prompt": "a.md", "section": "## Review text", "rounds": 9}, "s")
    assert cfg["rounds"] == 3 and factcheck.settings({"fix_prompt": "b.md"}) is None
    assert factcheck.checked_part(DRAFT, cfg).strip().startswith("Norwich won")
    out = factcheck.put_part(DRAFT, "New body.\n", cfg)
    assert out == DRAFT.split("## Review text")[0] + "## Review text\n\nNew body.\n\n## Dossier facts used\n\nLAST: Norwich 1-3 Millwall (H)\n"


def test_the_report_names_the_checked_text_by_its_hash_and_the_editor_mark_does_not_change_it(tmp_path: Path):
    """Hit the Line 03.12: the editor's `approved: true` comes after the check; a site gate compares the hash of the checked
    section with `checked_sha256` instead of file times."""
    import hashlib
    import re
    st, p, tid, r = _fc_setup(tmp_path, [_report()])                         # the editor approves (see _fc_setup)
    _run(st, p, r)
    merged = gitops.git(p.repo_dir, "show", "main:docs/reviews/drafts/nor-wre.md")
    rep = json.loads(gitops.git(p.repo_dir, "show", "main:docs/reviews/drafts/nor-wre.factcheck.json"))
    assert "approved: true" in merged and rep["section"] == "## Review text"
    # the gate's own reading, as written for the product: the body under the heading up to the next «## », CRLF → LF, stripped
    body = re.search(r"(?ms)^## Review text[ \t]*\n(.*?)(?=^#{1,2}\s|\Z)", merged).group(1)
    assert rep["checked_sha256"] == hashlib.sha256(body.replace("\r\n", "\n").strip().encode("utf-8")).hexdigest()


FCP = FC.replace("    rounds: 2\n", "    rounds: 1\n    partial: true\n")


def _many(tmp_path: Path, n: int, dirty: str, extra: str):
    st, p, tid, r = _setup(tmp_path, extra=extra)
    _commit(p.repo_dir, "docs/reviews/factcheck.md", "FC-MARKER\n", "fc")
    _commit(p.repo_dir, "docs/reviews/factfix.md", "FIX-MARKER\n", "fix")
    stems = [f"d{i:02d}" for i in range(n)]

    def write(cwd, k):
        for st_ in stems:
            _commit(cwd, f"docs/reviews/drafts/{st_}.md", DRAFT.replace("Norwich v Wrexham", st_), f"T: {st_}")
    r.work["writer"] = write
    r.work["factchecker"] = lambda cwd, k: _ok(_report((WRONG, "CONTRADICTED")) if f"drafts/{dirty}.md" in r.prompts["factchecker"][-1] else _report())
    r.work["factfix"] = lambda cwd, k: _ok({"text": DRAFT.split("## Review text")[1].split("## Dossier")[0], "changes": [], "rejected": [WRONG]})
    ed = _review("approve")
    ed["reviews"] = [{**ed["reviews"][0], "draft": f"docs/reviews/drafts/{s}.md"} for s in stems]
    r.answers["editor"] = ed
    return st, p, tid, r, stems


@pytest.mark.nv
def test_one_dirty_draft_of_eight_does_not_hold_the_others(tmp_path: Path):
    """Hit the Line 04.12, T-0454: one draft of eight still wrong after the fixes blocked the task; two were never checked."""
    st, p, tid, r, stems = _many(tmp_path, 8, "d03", FCP)
    _run(st, p, r)
    checked = {s for s in stems for pr in r.prompts["factchecker"] if f"drafts/{s}.md" in pr}
    assert checked == set(stems)                                                  # all eight, not the first six
    assert _state(p, tid)["state"] in ("released", "accepted")
    editor_prompts = "".join(r.prompts["editor"])
    assert "drafts/d03.md" not in editor_prompts and "drafts/d07.md" in editor_prompts   # the dirty one is not edited
    assert len(r.prompts["editor"]) == 2                                          # seven texts: two editor runs of up to six
    rep = json.loads(gitops.git(p.repo_dir, "show", "main:docs/reviews/drafts/d03.factcheck.json"))
    assert rep["clean"] is False                                                  # merged unclean: the site's gate hides it
    from team.store import Store
    s = Store(p.dir)
    back = [x for x in s.tasks() if x["id"] != tid and "d03.md" in str(x.get("scope"))]      # L-26: a task of its own for the writer
    s.close()
    assert len(back) == 1 and back[0]["role"] == "writer" and tid in (back[0].get("continues") or []) and "fact errors" in back[0]["problem"]


def test_without_partial_a_dirty_draft_still_goes_to_the_po(tmp_path: Path):
    st, p, tid, r, stems = _many(tmp_path, 3, "d01", FC.replace("    rounds: 2\n", "    rounds: 1\n"))
    _run(st, p, r)
    assert _state(p, tid)["state"] not in ("released", "accepted")


def test_a_draft_without_the_checked_section_is_not_clean(tmp_path: Path):
    """Hit the Line 04.12, T-0488: four previews without «## Review text» were checked whole and written clean: true; the site's
    gate found no section and hid them. Now: not clean, with the reason, no check run; the writer is told the structure."""
    st, p, tid, r = _fc_setup(tmp_path, [_report()])
    r.work["writer"] = lambda cwd, n: _commit(cwd, "docs/reviews/drafts/nor-wre.md", DRAFT.replace("## Review text\n\n", ""), "T: draft")
    _run(st, p, r)
    assert "factchecker" not in r.calls                                         # nothing to check
    rep = json.loads(gitops.git(p.repo_dir, "show", "task/" + tid + ":docs/reviews/drafts/nor-wre.factcheck.json"))
    assert rep["clean"] is False and "no section" in rep["findings"][0]["why"]
    assert "# STRUCTURE OF A DRAFT" in r.prompts["writer"][0] and "## Review text" in r.prompts["writer"][0]


def test_the_products_check_runs_again_on_what_the_fact_fix_changed(tmp_path: Path):
    """Hit the Line 04.12, T-0456: the check passed, the fact fix made two drafts too short, they were approved and hidden."""
    st, p, tid, r = _fc_setup(tmp_path, [_report((WRONG, "CONTRADICTED")), _report()])
    raw = (p.dir / "product.yaml").read_text(encoding="utf-8").replace(
        "  editor: true\n", "  editor: true\n  check_cmd: \"if grep -q 'lost 1-3' {draft}; then echo 'too short: 1395'; exit 1; fi\"\n", 1)
    (p.dir / "product.yaml").write_text(raw, encoding="utf-8")
    from team import config as C
    p = C.load_product(st, p.dir)
    _run(st, p, r)
    assert "editor" not in r.calls                                       # the only draft is dirty: nobody approves it
    ev = _events(p, "writer.check_after_factfix")
    assert ev and ev[0]["detail"]["dirty"] == ["docs/reviews/drafts/nor-wre.md"]
    merged = gitops.git(p.repo_dir, "show", "main:docs/reviews/drafts/nor-wre.md")
    assert "approved: true" not in merged


def test_texts_over_the_fact_check_limit_are_not_approved_and_named_to_the_po(tmp_path: Path, monkeypatch):
    """Hit the Line 05.12, T-0457: 34 changed texts, 20 checked; 14 merged without a report and hidden by the site, untold."""
    monkeypatch.setattr(factcheck, "CHECK_MAX", 3)
    st, p, tid, r, stems = _many(tmp_path, 5, "none", FCP)
    _run(st, p, r)
    ev = _events(p, "writer.factcheck_over_limit")
    assert ev and ev[0]["detail"]["unchecked"] == [f"docs/reviews/drafts/{s}.md" for s in stems[3:]]
    for s in stems[3:]:
        assert "approved: true" not in gitops.git(p.repo_dir, "show", f"main:docs/reviews/drafts/{s}.md")
    assert "approved: true" in gitops.git(p.repo_dir, "show", f"main:docs/reviews/drafts/{stems[0]}.md")


def test_a_developer_branch_that_changes_the_writers_texts_is_not_merged(tmp_path: Path):
    """Hit the Line 05.12, T-0544: a developer edited 10 live articles directly; no fact-check, the site hid all ten."""
    from test_writer import SLOTS, Store, _commit as _c, _product, _settings
    st = _settings(tmp_path, {"cycle": {**SLOTS["cycle"], "guards": {"texts_are_writers": True}}})
    p = _product(st, extra=FC)
    _c(p.repo_dir, "docs/reviews/drafts/nor-wre.md", DRAFT, "a live article")
    s = Store(p.dir)
    t = s.create_task(title="replace causal phrases", type_="defect", problem="p", scope="docs/reviews/drafts/", acceptance=["x"],
                      goal="G1", created_by="po", role="developer", state="ready")
    s.close()
    from test_parallel_lanes import DONE, LaneRunner, _state
    r = LaneRunner()
    r.work["developer"] = lambda cwd, n: _c(cwd, "docs/reviews/drafts/nor-wre.md", DRAFT.replace("They press", "They pressed"), "dev edit")
    r.answers["developer"] = dict(DONE)
    _run(st, p, r)
    assert _state(p, t["id"])["state"] == "blocked"
    ev = _events(p, "writer.texts_by_other_role")
    assert ev and ev[0]["detail"]["files"] == ["docs/reviews/drafts/nor-wre.md"]
    assert "They pressed" not in gitops.git(p.repo_dir, "show", "main:docs/reviews/drafts/nor-wre.md")
