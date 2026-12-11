"""langqa: the language engine. The ten planted errors of the 11.12 probe, the decision rule of the two judges, the
budget cap, LanguageTool batching and our dictionary, extraction of segments, the LanguageTool files."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET

import pytest

from team.langqa import checks, engine, extract, judges, lt
from team.langqa import cli as lcli


@pytest.fixture(scope="module")
def pt():
    return engine.load_profile("pt-BR", ["Flamengo", "Vasco da Gama"])


@pytest.fixture(scope="module")
def es():
    return engine.load_profile("es-MX")


def kinds(text, prof, facts=None):
    return {(f["check"], f["span"].lower()) for f in checks.run_all(text, prof, facts)}


# --- the planted errors of the probe 11.12 (research, section 4): code alone must catch each -------------------------
@pytest.mark.parametrize("text,expect", [
    ("Equipas com mais escanteios", ("variant", "equipas")),
    ("Média de 10.6 escanteios", ("decimal", "10.6")),
    ("10,5 cantos por jogo", ("variant", "10,5 cantos")),
    ("Teve 1 cartões no jogo", ("agreement", "1 cartões")),
    ("Um palpite para a rodada", ("forbidden", "palpite")),
    ("Melhor aposta do dia", ("forbidden", "aposta")),
    ("Flamengo: mais de 10,5 escanteios em 38 de 37 jogos", ("logic", "38 de 37 jogos")),
])
def test_pt_planted(pt, text, expect):
    assert expect in kinds(text, pt)


@pytest.mark.parametrize("text,expect", [
    ("Promedio de 9,4 tiros de esquina", ("decimal", "9,4")),   # es-MX: point (corpus 11.12)
    ("Nuestro pronóstico para la jornada", ("forbidden", "pronóstico")),
    ("La mejor apuesta", ("forbidden", "apuesta")),
    ("Ambos marcan en 6 de 10 partidos", ("variant", "ambos marcan")),
    ("Más de 8,5 córners", ("variant", "córners")),
    ("Todos los aciertos y fallos", ("suspicious", "aciertos y fallos")),
    ("Anotó 1 goles", ("agreement", "1 goles")),
])
def test_es_planted(es, text, expect):
    assert expect in kinds(text, es)


def test_clean_template_sentences_pass(pt):
    for t in ("Flamengo: mais de 10,5 escanteios em 22 de 37 jogos",
              "Em casa: 12 de 18 (67%). Fora: 10 de 19 (53%).",
              "6 jogos seguidos acima de 10,5 escanteios",
              "Poucos jogos: Vasco tem só 3 jogos com dados de cartões nesta temporada, então não mostramos porcentagem.",
              "Dados até 29 de novembro de 2026.", "qua, 2/12 · 21h30", "1 gol ou mais", "Rodada 5 de 38"):
        assert checks.run_all(t, pt) == [], t


def test_percent_mismatch_and_space(pt):
    k = kinds("Em casa: 6 de 10 (70%). Faixa de 15 % a 85%.", pt)
    assert ("logic", "6 de 10 (70%)") in k and ("percent", "15 %") in k


def test_decimal_rule_follows_profile(pt):
    point = {**pt, "decimal": "point"}
    point.pop("_re", None)
    assert ("decimal", "10,5") in kinds("mais de 10,5 escanteios", point)
    assert not [f for f in checks.run_all("mais de 10.5 escanteios", point) if f["check"] == "decimal"]
    assert not [f for f in checks.run_all("1.234 torcedores", pt) if f["check"] == "decimal"]   # thousands


def test_us_date_order(pt):
    assert ("date", "12/29/2026") in kinds("Jogo de 12/29/2026", pt) and ("date", "8/19") not in [(f["check"], f["span"]) for f in checks.run_all("bateu em 8/19", pt)]


def test_facts(pt):
    facts = checks.collect_numbers({"k": 22, "n": 37, "line": 10.5, "pct": "59%"})
    assert kinds("mais de 10,5 escanteios em 22 de 37 jogos (59%)", pt, facts) == set()
    assert ("facts", "23") in kinds("mais de 10,5 escanteios em 23 de 37 jogos", pt, facts)


def test_allow_phrase_beats_marker():
    prof = engine.load_profile("pt-BR")
    prof = {**prof, "allow_phrases": ["Estádio do Canto"]}
    prof.pop("_re", None)
    assert ("variant", "canto") not in kinds("Jogo no Estádio do Canto", prof)


# --- judges: the decision rule and the money cap ---------------------------------------------------------------------
MAJ = [{"severity": "major"}]
MIN = [{"severity": "minor"}]


@pytest.mark.parametrize("a,b,v", [
    ([], [], "pass"), (MIN, [], "fix"), (MAJ, [], "native"), ([], MAJ, "native"), (MAJ, MAJ, "rewrite"),
    (None, [], "one-judge"), (None, MAJ, "native"), (None, None, "unjudged"),
])
def test_decide(a, b, v):
    assert judges.decide(a, b) == v


def _fake(answer_errors, usd=0.5):
    calls = []

    def caller(prompt, cfg):
        calls.append(prompt)
        ids = [l.split(":")[0] for l in prompt.split("Segments:\n", 1)[1].splitlines() if l.strip()]
        return json.dumps({"results": [{"id": i, "errors": answer_errors} for i in ids]}), usd
    return caller, calls


def test_judge_cache_and_budget(tmp_path, pt):
    segs = [{"id": f"s{i}", "text": f"frase {i}"} for i in range(5)]
    cfg = {"state_dir": str(tmp_path), "batch": 2, "openai": {"budget_usd_week": 1.2, "est_usd_per_call": 0.5}}
    caller, calls = _fake(MIN)
    r = judges.judge("openai", segs, pt, cfg, caller)
    # 3 batches of 0.5 USD each, cap 1.2: two calls, then the cap stops it
    assert len(calls) == 2 and r["status"] == "partial" and "cap" in r["note"]
    assert set(r["errors"]) == {"s0", "s1", "s2", "s3"}
    assert judges.Ledger(tmp_path).spent("openai") == pytest.approx(1.0)
    # a second run takes the first two batches from the cache and pays nothing for them
    caller2, calls2 = _fake(MIN)
    r2 = judges.judge("openai", segs[:4], pt, cfg, caller2)
    assert calls2 == [] and r2["status"] == "ok"


def test_judge_error_does_not_raise(tmp_path, pt):
    def boom(prompt, cfg):
        raise RuntimeError("no key")
    r = judges.judge("claude", [{"id": "a", "text": "x"}], pt, {"state_dir": str(tmp_path)}, boom)
    assert r["status"] == "skipped" and "no key" in r["note"]


def test_engine_verdicts(tmp_path, pt, monkeypatch):
    segs = extract.from_text("Equipa boa.\n\nFrase limpa do Flamengo.\n\nO mercado gosta.")
    monkeypatch.setattr(judges, "CALLERS", {"openai": _fake([])[0], "claude": _fake([])[0]})
    rep = engine.run(segs, pt, use_lt=False, judge_cfg={"state_dir": str(tmp_path)})
    v = {s["text"]: s["verdict"] for s in rep["segments"]}
    assert v == {"Equipa boa.": "stop", "Frase limpa do Flamengo.": "pass", "O mercado gosta.": "native"}
    md = engine.to_markdown(rep)
    assert "## stop (1)" in md and "equipa" in md.lower()


# --- LanguageTool client: batching, offsets, our dictionary ---------------------------------------------------------
def test_lt_batches_and_allow(pt, monkeypatch):
    monkeypatch.setattr(lt, "BATCH_CHARS", 30)
    segs = [{"id": "a", "text": "Flamengo jogou bem."}, {"id": "b", "text": "Um erro aqui: excelentee."}]
    posts = []

    def post(url, data):
        posts.append(data)
        t = data["text"]
        ms = []
        for word, rid, cat in (("Flamengo", "MORFOLOGIK_RULE_PT_BR", "TYPOS"), ("excelentee", "MORFOLOGIK_RULE_PT_BR", "TYPOS"),
                               ("bem", "PT_STYLE", "STYLE")):
            i = t.find(word)
            if i >= 0:
                ms.append({"offset": i, "length": len(word), "message": "m", "replacements": [{"value": "x"}],
                           "rule": {"id": rid, "category": {"id": cat}}})
        return {"matches": ms}
    res = lt.check_segments(segs, pt, "http://lt", post)
    assert len(posts) == 2 and "PT_BR" not in posts[0].get("disabledRules", "PT_BR")
    assert res["a"] == [{"check": "languagetool", "severity": "info", "span": "bem", "start": 15, "end": 18, "message": "m",
                         "rule": "PT_STYLE", "category": "STYLE", "fix": "x"}]
    assert [f["span"] for f in res["b"]] == ["excelentee"] and res["b"][0]["severity"] == "minor"


# --- extraction -------------------------------------------------------------------------------------------------------
def test_from_html_blocks_and_dedup():
    html = """<html><head><title>Escanteios do Flamengo</title><meta name="description" content="Só números."></head>
    <body><nav><a href="/">Início</a></nav><script>var x="aposta"</script>
    <h1>Flamengo</h1><p>Mais de 10,5 escanteios em <b>22</b> de 37 jogos.</p>
    <table><tr><td>Flamengo</td><td>58%</td></tr></table><img alt="Escudo do Flamengo"></body></html>"""
    seen: set[str] = set()
    texts = [s["text"] for s in extract.from_html(html, "p1", seen)]
    assert "Mais de 10,5 escanteios em 22 de 37 jogos." in texts
    assert "Flamengo | 58%" in texts and "Escudo do Flamengo" in texts and "Só números." in texts
    assert not any("aposta" in t for t in texts)
    again = extract.from_html(html, "p2", seen)
    assert again == []


def test_from_python_templates():
    src = '''"""Docstring aposta."""
NAME = {"corners": "escanteios", "btts": "ambas marcam"}
SLUG = "mais-de-10-5"
def f(team, k, n):
    """doc"""
    return f"{team}: ambas marcam em {k} de {n} jogos"
'''
    texts = [s["text"] for s in extract.from_python(src, "text.py")]
    assert "escanteios" in texts and "ambas marcam" in texts
    assert "7: ambas marcam em 7 de 7 jogos" in texts
    assert not any("aposta" in t or "mais-de" in t or t == "corners" for t in texts)


# --- files for our LanguageTool server -----------------------------------------------------------------------------
def test_lt_files(tmp_path):
    spell, gram = lcli.lt_files("pt-BR", tmp_path)
    assert spell.name == "spelling_custom.txt" and gram.name == "grammar_custom.xml"
    root = ET.parse(gram).getroot()
    ids = [r.get("id") for r in root.iter("rule")]
    assert any(i.startswith("LANGQA_CRITICAL_FORBIDDEN") for i in ids)
    assert any(i.startswith("LANGQA_MAJOR_VARIANT") for i in ids)
    assert all(r.find("regexp").text.startswith("(?iU)") for r in root.iter("rule"))


def test_cli_exit_code(tmp_path):
    out = tmp_path / "r.json"
    rc = lcli.main(["check", "--lang", "pt-BR", "--no-lt", "--judges", "none", "--text", "Uma aposta.", "--out", str(out)])
    assert rc == 1 and json.loads(out.read_text())["verdicts"]["stop"] == 1
    assert lcli.main(["check", "--lang", "pt-BR", "--no-lt", "--judges", "none", "--text", "Só números."]) == 0


def test_html_cells_not_glued():
    texts = [s["text"] for s in extract.from_html("<table><tr><td>1</td><td>São Paulo</td></tr></table>"
                                                  "<p><span>0</span>Atlético, <b>22</b>.</p>", "p")]
    assert texts == ["1 | São Paulo", "0 Atlético, 22."]


def test_judges_see_one_segment_per_shape(tmp_path, pt, monkeypatch):
    segs = extract.from_text("Flamengo: mais de 10,5 escanteios em 22 de 37 jogos\n\n"
                             "Vasco da Gama: mais de 8,5 escanteios em 3 de 9 jogos\n\nFrase diferente.")
    caller, calls = _fake(MAJ)
    monkeypatch.setattr(judges, "CALLERS", {"openai": caller, "claude": caller})
    rep = engine.run(segs, pt, use_lt=False, judge_cfg={"state_dir": str(tmp_path)})
    assert rep["judged_segments"] == 2
    assert [s["verdict"] for s in rep["segments"]] == ["rewrite", "rewrite", "rewrite"]
    assert rep["segments"][1]["judged_as"] == rep["segments"][0]["id"]


def test_template_numbers_skip_logic(pt):
    seg = extract.from_python('def f(k, n, p):\n    return f"Em casa: {k} de {n} ({p}%)."\n', "t.py")[0]
    assert seg["template"] and checks.run_all(seg["text"], pt, template=True) == []
    assert not [s for s in extract.from_python('F = ("corners", "cards")\nP = Path(x) / "config"\n') ]


def test_accuracy_errors_do_not_carry_over_shapes(tmp_path, pt, monkeypatch):
    segs = extract.from_text("Flamengo 2 x 0 | ✓\n\nVasco da Gama 1 x 1 | ✓")
    caller, _ = _fake([{"severity": "major", "category": "accuracy", "span": "✓"}])
    monkeypatch.setattr(judges, "CALLERS", {"openai": caller, "claude": caller})
    rep = engine.run(segs, pt, use_lt=False, judge_cfg={"state_dir": str(tmp_path)})
    assert [s["verdict"] for s in rep["segments"]] == ["rewrite", "pass"]


def test_native_queue_has_flagged_and_sample(tmp_path, pt, monkeypatch):
    segs = extract.from_text("\n\n".join(["O mercado gosta."] + [f"Frase limpa número {w}." for w in "abcdefghijklmnopqrst"]))
    monkeypatch.setattr(judges, "CALLERS", {"openai": _fake([])[0], "claude": _fake([])[0]})
    rep = engine.run(segs, pt, use_lt=False, judge_cfg={"state_dir": str(tmp_path)})
    sheet = engine.native_queue(rep, 0.1)
    assert "O mercado gosta." in sheet and sheet.count("falante nativo: ") == 3     # 1 flagged + 2 of 20 passed


def test_audit_fixes(pt, es, tmp_path, monkeypatch):
    # «opta» is the verb optar, not a banned supplier
    assert not [f for f in checks.run_all("O técnico opta por três zagueiros", pt) if f["check"] == "forbidden"]
    # number > 1 + singular
    assert ("agreement", "3 partido") in kinds("Ganó 3 partido seguidos", es)
    assert ("agreement", "2 escanteio") in kinds("Teve 2 escanteio", pt)
    # a pending glossary choice goes to the native speaker, it does not stop the text
    segs = extract.from_text("Más de 8.5 córners")
    rep = engine.run(segs, es, use_lt=False, judge_names=())
    assert rep["segments"][0]["verdict"] == "native"
    # the author's model never judges its own text
    assert judges.same_model("sonnet", "claude-sonnet-5-5") and not judges.same_model("sonnet", "claude-opus-5-5")
    monkeypatch.setattr(judges, "CALLERS", {"openai": _fake([])[0], "claude": _fake([])[0]})
    rep = engine.run(extract.from_text("Frase."), pt, use_lt=False, judge_cfg={"state_dir": str(tmp_path)},
                     author_model="claude-sonnet-5-5")
    assert rep["judges"]["claude"]["status"] == "skipped" and rep["segments"][0]["verdict"] == "one-judge"


def test_gate_publish(tmp_path):
    args = ["check", "--lang", "pt-BR", "--no-lt", "--judges", "none", "--text", "Só números."]
    assert lcli.main(args) == 0                                   # templates gate: unjudged is fine
    assert lcli.main(args + ["--gate", "publish"]) == 1           # publish gate: no judges → not live


@pytest.mark.parametrize("loc,text,expect", [
    ("es-ES", "Marcó de penal en el minuto 90", ("variant", "de penal")),
    ("es-ES", "Media de 2.5 córners por partido", ("decimal", "2.5")),
    ("es-ES", "Estaba en fuera de lugar", ("variant", "fuera de lugar")),
    ("es-ES", "La mejor apuesta del técnico", ("forbidden", "apuesta")),
    ("en-GB", "The soccer team won", ("variant", "soccer")),
    ("en-GB", "Check the odds before kick-off", ("forbidden", "odds")),
    ("en-GB", "They kept a shutout", ("variant", "shutout")),
    ("en-GB", "Average of 9,5 corners", ("decimal", "9,5")),
    ("en-GB", "Leeds: over 9.5 corners in 12 of 10 games", ("logic", "12 of 10 games")),
    ("en-GB", "Had 1 corners", ("agreement", "1 corners")),
])
def test_es_es_and_en_gb(loc, text, expect):
    assert expect in kinds(text, engine.load_profile(loc))


def test_clean_es_es_and_en_gb():
    es_es, en = engine.load_profile("es-ES"), engine.load_profile("en-GB")
    for t in ("El Betis lleva 6 partidos seguidos con más de 9,5 córners", "Lo penal no se discute aquí",
              "Saque de esquina y gol de cabeza, portería a cero"):
        assert checks.run_all(t, es_es) == [], t
    for t in ("Leeds: over 9.5 corners in 7 of 10 games (70%)", "BTTS in 6 of their last 10 matches",
              "Kept a clean sheet on the pitch; on-field review", "A cup tie at the centre circle? No: centre."):
        assert checks.run_all(t, en) == [], t


def test_lt_files_share_language(tmp_path):
    files = lcli.lt_files(["es-MX", "es-ES"], tmp_path)
    gram = [f for f in files if f.name == "grammar_custom.xml"]
    assert len(gram) == 1
    ids = [r.get("id") for r in ET.parse(gram[0]).getroot().iter("rule")]
    assert any("VARIANT_MARKERS_esMX" in i for i in ids) and not any("VARIANT_MARKERS_esES" in i for i in ids)
    assert len(ids) == len(set(ids))


def test_control_false_positives():
    pt, es = engine.load_profile("pt-BR"), engine.load_profile("es-MX")
    assert not [f for f in checks.run_all("Chutou no canto do gol; o marcador do Flamengo", pt) if f["check"] == "variant"]
    assert ("variant", "10 cantos") in kinds("Teve 10 cantos no jogo", pt)
    assert not [f for f in checks.run_all("Los dieciséis equipos; gol de Monsiváis", es) if f["check"] == "variant"]
    assert ("variant", "queréis") in kinds("¿Queréis ver el partido?", es)


def test_markers_command(tmp_path, capsys):
    (tmp_path / "a.txt").write_text("A equipa marcou dois golos.", encoding="utf-8")
    (tmp_path / "b.txt").write_text("O time fez dois gols.", encoding="utf-8")
    assert lcli.main(["markers", "--lang", "pt-BR", "--dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "2 texts, 1 with markers (50%)" in out and "equipa 1" in out
