"""Voices of the writer (Hit the Line, owner 03.12): three voices — analyst, columnist, storyteller; one per text, picked
at random but reproducibly by the text's stem, its file in the writer's prompt, its name in the front matter and the
result. `writer.voices`; without it nothing changes. FakeRunner only."""
from __future__ import annotations

import random
from pathlib import Path

from team import gitops, prompts, writer
from team.store import Store

from test_parallel_lanes import _commit, _events, _product, _settings, _state
from test_writer import DONE, SLOTS, _review, _run

VOICES = ["docs/writer/voices/analyst.md", "docs/writer/voices/columnist.md", "docs/writer/voices/storyteller.md"]
STEM = "2026-12-06-norwich-vs-wrexham"
DRAFT = f"docs/reviews/drafts/{STEM}.md"
WRITER = ("writer:\n  texts: ['docs/reviews/drafts/*.md']\n  voices:\n" + "".join(f"    - {v}\n" for v in VOICES))


def _setup(tmp_path: Path, extra: str = WRITER, scope: str = f"write {DRAFT} from the dossier"):
    from test_parallel_lanes import LaneRunner
    st = _settings(tmp_path, SLOTS)
    p = _product(st, extra=extra)
    for v in VOICES:
        _commit(p.repo_dir, v, f"VOICE-{Path(v).stem.upper()}: how this voice writes.\n", "voice")
    s = Store(p.dir)
    t = s.create_task(title="Review of Norwich v Wrexham", type_="content", problem="a review", scope=scope,
                      acceptance=["one angle"], goal="G1", created_by="po", role="writer", state="ready")
    s.close()
    r = LaneRunner()
    r.work["writer"] = lambda cwd, n: _commit(cwd, DRAFT, "---\ntitle: Norwich v Wrexham\n---\nNorwich lost 1-3.\n", "T: draft")
    r.answers["writer"] = dict(DONE)
    ed = _review("approve")
    ed["reviews"][0]["draft"] = DRAFT
    r.answers["editor"] = ed
    return st, p, t["id"], r


def test_the_voice_is_picked_by_the_stem_and_lands_in_the_prompt_the_front_matter_and_the_result(tmp_path: Path):
    st, p, tid, r = _setup(tmp_path)
    want = random.Random(STEM).choice(VOICES)
    _run(st, p, r)
    name = Path(want).stem
    assert f"# VOICE OF THIS TEXT — {name}" in r.prompts["writer"][0] and f"VOICE-{name.upper()}" in r.prompts["writer"][0]
    merged = gitops.git(p.repo_dir, "show", f"main:{DRAFT}")
    assert f"voice: {name}" in merged and "title: Norwich v Wrexham" in merged
    assert any(x.get("voice") == name for x in _state(p, tid)["results"])
    assert _events(p, "writer.voice")[0]["detail"]["key"] == STEM


def test_the_same_stem_gets_the_same_voice_and_no_path_falls_back_to_the_task_id():
    cfg = {"texts": ["docs/reviews/drafts/*.md"], "voices": VOICES}
    t = {"id": "T-0001", "scope": f"write {DRAFT}"}
    assert writer.text_key(t, cfg) == STEM and writer.pick_voice(cfg, STEM) == writer.pick_voice(cfg, STEM)
    assert writer.text_key({"id": "T-0009", "scope": "write the review"}, cfg) == "T-0009"
    assert writer.pick_voice({"voices": []}, STEM) == ""


def test_without_voices_nothing_changes_and_the_po_is_told_only_with_them(tmp_path: Path):
    st, p, tid, r = _setup(tmp_path, extra="writer:\n  texts: ['docs/reviews/drafts/*.md']\n")
    _run(st, p, r)
    assert "# VOICE OF THIS TEXT" not in r.prompts["writer"][0]
    assert "voice:" not in gitops.git(p.repo_dir, "show", f"main:{DRAFT}")
    assert writer.po_block(p) == ""
    st2, p2, _, _ = _setup(tmp_path / "b")
    assert "docs/reviews/drafts/<stem>.md" in writer.po_block(p2) and "analyst" in writer.po_block(p2)


def _stems_with_different_voices(n: int) -> list[str]:
    """Stems of real-looking drafts whose voices differ (the rule is random by stem; pick ones that show the difference)."""
    out, seen = [], set()
    for d in range(1, 40):
        stem = f"2026-12-{d:02d}-home-vs-away"
        v = random.Random(stem).choice(VOICES)
        if v not in seen:
            out.append(stem)
            seen.add(v)
        if len(out) == n:
            break
    return out


def test_a_task_of_several_drafts_gets_a_voice_per_draft(tmp_path: Path):
    """Hit the Line 04.12: T-0454/T-0455 (a date range, 8–12 matches) — every draft got the voice of the task id."""
    a, b = _stems_with_different_voices(2)
    st, p, tid, r = _setup(tmp_path, scope="write the previews of 04–07.12 (docs/reviews/drafts/<date>-<home>-vs-<away>.md)")

    def work(cwd, n):
        for stem in (a, b):
            _commit(cwd, f"docs/reviews/drafts/{stem}.md", f"---\ntitle: {stem}\n---\ntext\n", f"T: {stem}")
    r.work["writer"] = work
    ed = _review("approve")
    ed["reviews"] = [{**ed["reviews"][0], "draft": f"docs/reviews/drafts/{s}.md"} for s in (a, b)]
    r.answers["editor"] = ed
    _run(st, p, r)
    prompt = r.prompts["writer"][0]
    assert "# VOICES — ONE PER DRAFT" in prompt and "# VOICE OF THIS TEXT" not in prompt
    assert all(f"VOICE-{Path(v).stem.upper()}" in prompt for v in VOICES)                     # every voice text is given
    assert "random.Random(sys.argv[1])" in prompt                                            # the command for unnamed drafts
    for stem in (a, b):
        merged = gitops.git(p.repo_dir, "show", f"main:docs/reviews/drafts/{stem}.md")
        assert f"voice: {Path(random.Random(stem).choice(VOICES)).stem}" in merged           # stamped by its own stem
    assert _events(p, "writer.voice")[0]["detail"]["voice"] == "per draft"


def test_the_voice_command_gives_the_dispatchers_voice():
    import subprocess
    cfg = {"texts": ["docs/reviews/drafts/*.md"], "voices": VOICES}
    cmd = writer.voice_command(cfg).replace("<stem>", STEM)
    out = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True).stdout.strip()
    assert out == Path(writer.pick_voice(cfg, STEM)).stem
    t2 = {"id": "T-2", "scope": "docs/reviews/drafts/a.md and docs/reviews/drafts/b.md"}
    assert writer.per_draft(t2, cfg) and not writer.per_draft({"id": "T-3", "scope": f"write {DRAFT}"}, cfg)


def test_max_turns_per_role_from_product_yaml(tmp_path: Path):
    """Hit the Line 04.12: a writer task of 8–13 drafts ended at error_max_turns (61). `roles.<role>.max_turns`."""
    st = _settings(tmp_path, SLOTS)
    p = _product(st, extra=WRITER + "roles:\n  writer: {max_turns: 150, timeout_s: 3600}\n  developer: {max_turns: 'many'}\n")
    assert p.run_limits("writer")["max_turns"] == 150 and p.run_limits("writer")["timeout_s"] == 3600
    assert "max_turns" not in p.run_limits("developer") and "max_turns" not in p.run_limits("reviewer")
