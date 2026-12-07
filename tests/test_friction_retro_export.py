"""Friction register (deterministic + reported), retro plumbing, public export."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from team import config as C
from team import export, friction, retro
from team.store import Store


def _settings(tmp_path: Path) -> C.Settings:
    raw = {**C.DEFAULTS, "framework": {"retro_every_h": 24, "repo": "", "issues": False, "product": ""}}
    return C.Settings(raw, tmp_path, tmp_path / "products", tmp_path / "data", tmp_path / "data" / "repos")


def _product(st: C.Settings, slug: str = "p1") -> C.Product:
    d = st.products_dir / slug
    d.mkdir(parents=True, exist_ok=True)
    (d / "product.yaml").write_text(yaml.safe_dump({"slug": slug, "name": slug, "host": "p1.example"}), encoding="utf-8")
    (d / "VISION.md").write_text("# p1\n\n## Цели\n| id | метрика | опр | база | цель | как |\n|---|---|---|---|---|---|\n| G1 | визиты | люди | 0 | 10 | логи |\n\n## Каналы\n", encoding="utf-8")
    return C.Product(slug, d, {**C.PRODUCT_DEFAULTS, "slug": slug, "name": slug, "host": "p1.example"}, st)


def test_friction_collects_signals_and_dedupes(tmp_path: Path) -> None:
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    t = s.create_task(title="x", type_="feature", problem="p", scope="s", acceptance=["a"], goal="G1", created_by="po", state="ready")
    s.transition(t["id"], "blocked", "dispatcher", "merge/push failed: boom", force=True)
    s.add_result(t["id"], {"run_id": "r1", "status": "done", "friction": [{"kind": "missing_tool", "what": "no curl"}]})
    s.add_review(t["id"], {"verdict": "inconclusive", "summary": "site down", "friction": [{"kind": "missing_data", "what": "page cut"}]}, "r2")
    s.event("run", "r3", "developer", {"ok": False, "error": "timeout"})
    s.event("phase.error", "execute", "dispatcher", "KeyError")
    rd = p.runs_dir / "c1" / "dev"
    rd.mkdir(parents=True)
    (rd / "run.json").write_text(json.dumps({"run_id": "r4", "role": "developer", "denials": [{"tool_name": "WebFetch", "tool_input": {"url": "https://x.example/" + "a" * 100}}, {"tool_name": "Bash", "tool_input": {"command": "curl x"}}], "finished": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()}), encoding="utf-8")
    recs = friction.collect_product(p, s)
    kinds = sorted(r["kind"] for r in recs)
    assert kinds == ["phase_error", "reported", "reported", "review_inconclusive", "run_failed", "task_blocked", "tool_denied"]
    reg = friction.Register(st.data_dir / "framework")
    assert reg.add(recs) == 7
    assert reg.add(friction.collect_product(p, s)) == 0        # idempotent
    md = reg.register_md(7)
    assert "tool_denied" in md and "WebFetch(https://x.example/" in md and "Bash(curl x)" in md and "F-0001" in md
    assert "a" * 81 not in md                                  # input truncated to 80 chars
    out = reg.export_public(tmp_path / "pub")
    j = json.loads(out.read_text(encoding="utf-8"))
    assert j["total"] == 7 and j["by_kind"]["reported"] == 2
    s.close()


def test_friction_redacts_secrets() -> None:
    assert "ghp_abc" not in friction.redact("push https://x-access-token:ghp_abc123@github.com failed")


def test_retro_due_and_dry_run(tmp_path: Path) -> None:
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    s.event("run", "r1", "po", {"ok": False, "error": "schema"})
    s.close()
    assert retro.due(st)
    assert friction.collect_all(st, [p]) == 1
    assert retro.run_retro(st, None, dry_run=True) is None
    prompt = (st.data_dir / "framework" / "retro" / "prompt-dry-run.md").read_text(encoding="utf-8")
    assert "run_failed" in prompt and "## Role cards" in prompt
    (st.data_dir / "framework" / "last-retro").write_text("2099-01-01T00:00:00+00:00", encoding="utf-8")
    assert not retro.due(st)


def test_export_public_day_files(tmp_path: Path) -> None:
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    t = s.create_task(title="feed", type_="feature", problem="p", scope="s", acceptance=["a"], goal="G1", created_by="po", state="ready")
    s.ask(from_="po", to="owner", question="secret question text")
    s.close()
    files = export.export_product(p, tmp_path / "pub", days=2)
    assert len(files) == 1
    d = json.loads(files[0].read_text(encoding="utf-8"))
    assert d["tasks"][0]["id"] == t["id"] and d["owner_questions_open"] == 1
    assert "secret question text" not in files[0].read_text(encoding="utf-8")
    pj = json.loads((tmp_path / "pub" / "p1" / "product.json").read_text(encoding="utf-8"))
    assert pj["goals"][0]["id"] == "G1"


def test_pr_mode_config(tmp_path: Path) -> None:
    st = _settings(tmp_path)
    p = C.Product("fw", tmp_path / "fw", {**C.PRODUCT_DEFAULTS, "repo": {"url": "https://github.com/o/r.git", "mode": "pr", "test_cmd": "true"}}, st)
    assert p.repo_mode == "pr" and p.test_cmd == "true"
    assert C.Product("x", tmp_path / "x", dict(C.PRODUCT_DEFAULTS), st).repo_mode == "merge"


def test_not_before_is_stored(tmp_path: Path) -> None:
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    t = s.create_task(title="post", type_="marketing", problem="p", scope="s", acceptance=["a"], goal="G1", created_by="po", state="ready",
                      not_before="2099-01-01T14:00:00+00:00")
    assert s.task(t["id"])["not_before"] == "2099-01-01T14:00:00+00:00"
    s.close()


def test_ask_dedupes_same_question(tmp_path: Path) -> None:
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    q1 = s.ask(from_="po", to="owner", question="Is the retro loop running?")
    q2 = s.ask(from_="po", to="owner", question="is the  retro loop running? ")
    assert q2["id"] == q1["id"]
    assert any(e["kind"] == "question.repeat" for e in s.events())
    s.answer(q1["id"], "yes, every cycle", "owner")
    q3 = s.ask(from_="po", to="owner", question="Is the retro loop running?")
    assert q3["id"] == q1["id"]                        # answered recently: still not re-asked
    q4 = s.ask(from_="po", to="owner", question="Which canary product?")
    assert q4["id"] != q1["id"]
    s.close()


def test_po_prompt_has_answers_and_framework_context(tmp_path: Path) -> None:
    from team import prompts
    st = _settings(tmp_path)
    st.raw["framework"] = {"product": "p1", "retro_every_h": 1, "auto_merge": True, "canary_product": "rr"}
    p = _product(st)
    s = Store(p.dir)
    q = s.ask(from_="po", to="owner", question="May the dispatcher change its own code?")
    s.answer(q["id"], "Yes, decision 18.", "owner")
    (st.data_dir / "framework").mkdir(parents=True)
    (st.data_dir / "framework" / "register.md").write_text("# Framework friction register\n\n| tool_denied | 5 |", encoding="utf-8")
    txt = prompts.po_prompt(p, s, cycle_id="c", observations=[], questions=[], metrics_md="", spent_today=0, cap=5, max_ready=3, idle=False)
    assert "THE OWNER'S DECISIONS" in txt and "decision 18" in txt      # L-25: decisions.md
    assert "FRAMEWORK CONTEXT" in txt and "tool_denied" in txt and "do not ask the owner whether it does" in txt
    s.close()


def test_answer_with_not_before_reschedules(tmp_path: Path) -> None:
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    t = s.create_task(title="post", type_="marketing", problem="p", scope="s", acceptance=["a"], goal="G1", created_by="po", state="ready")
    q = s.ask(from_="marketer", to="po", question="data not published yet", task_id=t["id"])
    assert s.task(t["id"])["state"] == "blocked"
    s.answer(q["id"], "wait for the scan", "po", not_before="2099-01-01T04:15:00+00:00")
    t2 = s.task(t["id"])
    assert t2["state"] == "ready" and t2["not_before"] == "2099-01-01T04:15:00+00:00"
    s.close()


def test_retro_spend_section(tmp_path: Path) -> None:
    from datetime import datetime, timezone
    st = _settings(tmp_path)
    now = datetime(2026, 11, 7, tzinfo=timezone.utc)
    md, ok = retro.spend_section(st, now=now, cap=5.0)
    assert not ok and "spend: n/a" in md and "$" not in md.split("n/a")[0].split("## Spend")[1]
    (st.data_dir / "framework").mkdir(parents=True, exist_ok=True)
    from team import billing
    billing._path(st).write_text(json.dumps({"spend": {"2026-11-07": 4.5, "2026-11-06": 1.0, "2026-10-01": 9.0}}), encoding="utf-8")
    md, ok = retro.spend_section(st, now=now, cap=5.0)
    assert ok
    assert "| 2026-11-07 | $4.50 | $5.00 | 90 % | $0.00 | OVER 80% |" in md
    assert "| 2026-11-06 | $1.00 | $5.00 | 20 % | $0.00 |  |" in md
    assert "2026-11-05 | n/a" in md and "2026-10-01" not in md
    assert "over 80 % of the cap: 1" in md


def test_retro_cap_is_sum_of_product_budgets(tmp_path: Path) -> None:
    st = _settings(tmp_path)
    for slug, b in (("a", 10), ("b", 20)):
        d = st.products_dir / slug
        d.mkdir(parents=True, exist_ok=True)
        (d / "product.yaml").write_text(f"slug: {slug}\nbudget_usd_per_day: {b}\n", encoding="utf-8")
    assert retro.team_cap_usd(st) == 30.0
    st.raw.setdefault("framework", {})["spend_cap_usd"] = 7
    assert retro.team_cap_usd(st) == 7.0


def test_retro_duplicate_of_done_task() -> None:
    done = {"id": "T-0099", "state": "done", "title": "[retro] Reviewer allowlist", "scope": "team/cycle.py, team/roles/reviewer.md",
            "problem": "Friction: F-0182, F-0183. allow unittest"}
    openq = {**done, "id": "T-0100", "state": "ready"}
    same_title = {"title": "reviewer  allowlist!", "files": ["x.py"], "evidence": ["F-9"]}
    same_files = {"title": "other wording", "files": ["team/roles/reviewer.md", "team/cycle.py"], "evidence": ["F-0183"]}
    differs = {"title": "other wording", "files": ["team/cycle.py"], "evidence": ["F-0190"]}
    assert retro.duplicate_of(same_title, [done]) == "T-0099"
    assert retro.duplicate_of(same_files, [done]) == "T-0099"
    assert retro.duplicate_of(differs, [done]) is None
    assert retro.duplicate_of(same_title, [openq]) == "T-0100"                  # open tasks count too (15.11)
    assert retro.duplicate_of(same_title, [{**done, "state": "rejected"}]) is None
    waiting = {**done, "id": "T-0101", "state": "waiting_owner", "title": "something else", "problem": "F-0001"}
    assert retro.duplicate_of(differs | {"files": ["team/roles/reviewer.md", "team/cycle.py"]}, [waiting]) == "T-0101"


def test_friction_tolerates_string_and_scalar_entries(tmp_path: Path) -> None:
    """ai-battles 21.11: a role returned friction items as bare strings; collect_product raised
    `'str' object has no attribute 'get'` and the whole friction/retro pass of every product died for seven hours."""
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    t = s.create_task(title="x", type_="feature", problem="p", scope="s", acceptance=["a"], goal="G1", created_by="po", state="ready")
    s.add_result(t["id"], {"run_id": "r1", "status": "partial", "friction": ["e2e takes 92% of the run", {"kind": "missing_tool", "what": "no curl"}, None, 7]})
    s.add_result(t["id"], {"run_id": "r2", "status": "partial", "friction": "one string instead of a list"})
    s.add_review(t["id"], {"verdict": "inconclusive", "summary": "x", "friction": ["page cut"]}, "r3")
    recs = [r for r in friction.collect_product(p, s) if r["kind"] == "reported"]
    text = " | ".join(r["summary"] for r in recs)
    assert len(recs) == 6
    assert "[unspecified] e2e takes 92% of the run" in text and "[missing_tool] no curl" in text
    assert "[unspecified] one string instead of a list" in text and "reviewer: [unspecified] page cut" in text
    assert friction.entry({"what": "w"}) == {"kind": "unspecified", "what": "w"} and friction.entry(None) == {"kind": "unspecified", "what": ""}
    s.close()


def test_stuck_check_tolerates_string_friction() -> None:
    """The continuation check compares friction of two attempts; a bare string item must not raise."""
    from team import cycle
    assert cycle._friction_items("x") == ["x"] and cycle._friction_items(None) == [] and cycle._friction_items([1, "a"]) == [1, "a"]
    assert cycle._friction_text("slow e2e") == "slow e2e" and cycle._friction_text({"kind": "k", "what": "w"}) == "w"
    assert cycle._friction_text({"kind": "k"}).startswith("{")


def test_string_friction_gives_a_reported_record_and_collection_goes_on(tmp_path: Path) -> None:
    """Server 20–21.11: the game designer's result carried `friction: ["text"]` (its schema asked for strings) and the
    hourly friction/retro pass failed with `'str' object has no attribute 'get'`."""
    st = _settings(tmp_path)
    p = _product(st)
    s = Store(p.dir)
    t = s.create_task(title="gdd", type_="design", problem="p", scope="s", acceptance=["a"], goal="G1", created_by="po", state="ready")
    s.add_result(t["id"], {"run_id": "gd1", "role": "game-designer", "status": "done", "friction": ["text"]})
    s.close()
    assert friction.collect_all(st, [p]) == 1                                   # does not raise
    recs = friction.Register(friction.register_dir(st)).records
    assert [(r["kind"], r["product"], r["role"], r["task"]) for r in recs] == [("reported", "p1", "game-designer", t["id"])]
    assert recs[0]["summary"].endswith("text")
    assert friction.collect_all(st, [p]) == 0                                   # and stays idempotent


def test_design_spec_friction_is_kind_and_what_like_task_result() -> None:
    """The source of the string items: design-spec was the only result schema whose friction items were strings."""
    import jsonschema
    schemas = Path(friction.__file__).resolve().parent / "schemas"
    ds = json.loads((schemas / "design-spec.schema.json").read_text(encoding="utf-8"))
    tr = json.loads((schemas / "task-result.schema.json").read_text(encoding="utf-8"))
    assert ds["properties"]["friction"]["items"] == tr["properties"]["friction"]["items"]
    assert tuple(ds["properties"]["friction"]["items"]["properties"]["kind"]["enum"]) == friction.REPORTED_KINDS
    base = {"summary": "s", "files": [{"path": "GAME-DESIGN.md", "content": "# rules\n"}]}
    jsonschema.validate({**base, "friction": [{"kind": "missing_data", "what": "no metrics in the prompt"}]}, ds)
    try:
        jsonschema.validate({**base, "friction": ["no metrics in the prompt"]}, ds)
    except jsonschema.ValidationError:
        pass
    else:
        raise AssertionError("a bare string must not pass the design-spec schema")
    card = (schemas.parent / "roles" / "game-designer.md").read_text(encoding="utf-8")
    assert "{kind, what}" in card and "missing_data" in card


def test_collect_all_goes_on_when_one_product_fails(tmp_path: Path, monkeypatch, caplog) -> None:
    """One product whose records cannot be read must not keep the others out of the register (20–21.11: every
    product after ai-battles in the alphabet was left out for a day)."""
    st = _settings(tmp_path)
    bad, good = _product(st, "a-bad"), _product(st, "b-good")
    for p in (bad, good):
        s = Store(p.dir)
        t = s.create_task(title="x", type_="feature", problem="p", scope="s", acceptance=["a"], goal="G1", created_by="po", state="ready")
        s.add_result(t["id"], {"run_id": f"r-{p.slug}", "status": "partial", "friction": [{"kind": "missing_tool", "what": f"no curl on {p.slug}"}]})
        s.close()
    real = friction.collect_product

    def flaky(p, store):
        if p.slug == "a-bad":
            raise AttributeError("'str' object has no attribute 'get'")
        return real(p, store)
    monkeypatch.setattr(friction, "collect_product", flaky)
    with caplog.at_level("ERROR", logger="team.friction"):
        assert friction.collect_all(st, [bad, good]) == 1                       # the failure comes first and does not stop the pass
    recs = friction.Register(friction.register_dir(st)).records
    assert [r["product"] for r in recs] == ["b-good"] and "no curl on b-good" in recs[0]["summary"]
    assert "collection failed for a-bad" in caplog.text and "not collected: a-bad" in caplog.text
    monkeypatch.setattr(friction, "collect_product", real)                      # the next pass picks the failed product up
    assert friction.collect_all(st, [bad, good]) == 1
    assert sorted(r["product"] for r in friction.Register(friction.register_dir(st)).records) == ["a-bad", "b-good"]
