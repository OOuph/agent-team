"""The langqa engine: code checks → LanguageTool → two judges → one verdict per segment, a JSON and a Markdown report.

Verdict of a segment (worst wins):
  stop     — a code check found a forbidden word, another variant of the language, a wrong number or format: rewrite
             before anything else (research 11.12, step 2: «любое срабатывание — стоп»);
  rewrite  — both judges found a major/critical error;
  native   — judges disagree, or a code check found a betting tone («o mercado»): the native speaker decides;
  fix      — only minor errors (LanguageTool spelling/grammar, a judge's minor): auto-fix and check again;
  one-judge— only one judge answered (budget or error) and it found nothing: cannot pass by the rule;
  pass     — nothing found by anybody.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import yaml

from team.langqa import checks, judges, lt

log = logging.getLogger("team.langqa")

# --- parameters -------------------------------------------------------------------------------------------------------
DATA = Path(__file__).resolve().parent / "profiles"
ORDER = ["stop", "rewrite", "native", "fix", "one-judge", "unjudged", "pass"]
JUDGE_NAMES = ("openai", "claude")
MD_SEGMENT_LIMIT = 400
GATES = {"templates": "stop,rewrite", "publish": "stop,rewrite,native,one-judge,unjudged"}               # segments listed in the Markdown report (the JSON has all)


def load_profile(locale: str, extra_allow: Iterable[str] = ()) -> dict[str, Any]:
    p = DATA / f"{locale}.yaml"
    if not p.exists():
        raise SystemExit(f"no language profile {p.name}; known: {', '.join(sorted(x.stem for x in DATA.glob('*.yaml')))}")
    prof = yaml.safe_load(p.read_text(encoding="utf-8"))
    words: set[str] = set()
    allow_file = DATA / f"allow-{locale}.txt"
    if allow_file.exists():
        words |= {w.strip() for w in allow_file.read_text(encoding="utf-8").splitlines() if w.strip() and not w.startswith("#")}
    words |= {w.strip() for w in extra_allow if w.strip()}
    # every token of a multi-word name is a «word» for the speller
    prof["allow_words"] = sorted({t for w in words for t in w.replace("-", " ").split()} | words)
    log.info("profile %s: %d forbidden, %d suspicious, %d variant markers, %d allowed words", locale,
             len(prof.get("forbidden", [])), len(prof.get("suspicious", [])), len(prof.get("variant_markers", [])),
             len(prof["allow_words"]))
    return prof


def shape(text: str, names: re.Pattern | None) -> str:
    """The template behind a sentence: numbers → 0, known names → X («Flamengo: 22 de 37» ~ «Vasco: 3 de 9»)."""
    t = names.sub("X", text) if names else text
    return re.sub(r"\d+(?:[.,]\d+)?", "0", t).strip().lower()


def _names_rx(profile: dict[str, Any]) -> re.Pattern | None:
    ws = [w for w in profile.get("allow_words", []) if len(w) > 2]
    if not ws:
        return None
    return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(w) for w in sorted(ws, key=len, reverse=True)) + r")(?!\w)")


def _worst(vs: Iterable[str]) -> str:
    vs = list(vs)
    return min(vs, key=ORDER.index) if vs else "pass"


def segment_verdict(code: list[dict[str, Any]], ltf: list[dict[str, Any]] | None,
                    jd: dict[str, list[dict[str, Any]] | None], judged: bool) -> str:
    vs = []
    for f in code:
        if f["check"] == "suspicious" or f.get("pending"):
            vs.append("native")
        elif f["severity"] in ("critical", "major"):
            vs.append("stop")
        else:
            vs.append("fix")
    for f in ltf or []:
        if f["rule"].startswith(lt.CUSTOM_PREFIX):
            continue                                   # our server rules repeat the code checks: counted, not re-judged
        if f["severity"] != "info":
            vs.append("fix")
    if judged:
        vs.append(judges.decide(jd.get("openai"), jd.get("claude")))
    else:
        vs.append("unjudged")                          # nobody read it: fine for templates, never for a free text
    return _worst(vs)


def run(segments: list[dict[str, Any]], profile: dict[str, Any], *, facts: Iterable[float] | None = None,
        use_lt: bool = True, lt_url: str = lt.DEFAULT_URL, judge_names: Iterable[str] = JUDGE_NAMES,
        judge_cfg: dict[str, Any] | None = None, judge_by_shape: bool = True,
        author_model: str = "") -> dict[str, Any]:
    started = datetime.now(timezone.utc)
    log.info("langqa %s: %d segments, LanguageTool=%s, judges=%s", profile["locale"], len(segments), use_lt,
             ",".join(judge_names) or "none")
    facts = set(facts or [])
    code = {s["id"]: checks.run_all(s["text"], profile, facts, bool(s.get("template"))) for s in segments}
    log.info("code checks: %d findings", sum(len(v) for v in code.values()))
    lt_res: dict[str, list[dict[str, Any]]] | None = None
    lt_note = "off"
    if use_lt:
        try:
            lt_res = lt.check_segments(segments, profile, lt_url)
            lt_note = f"ok ({lt_url})"
            log.info("LanguageTool: %d findings", sum(len(v) for v in lt_res.values()))
        except Exception as e:  # noqa: BLE001 — the report says LanguageTool was not there; code checks still count
            lt_note = f"error: {e}"[:300]
            log.error("LanguageTool: %s", e)
    # judges see one segment per template shape; the others of the same shape take its answer (template sites repeat
    # the same sentence with other numbers and clubs hundreds of times)
    rep_of: dict[str, str] = {}
    to_judge = segments
    if judge_by_shape and judge_names:
        rx, first = _names_rx(profile), {}
        for s in segments:
            k = shape(s["text"], rx)
            first.setdefault(k, s)
            rep_of[s["id"]] = first[k]["id"]
        to_judge = list(first.values())
        log.info("judges: %d segments, %d distinct shapes", len(segments), len(to_judge))
    jres = {}
    for name in judge_names:
        model = ((judge_cfg or {}).get(name) or {}).get("model") or judges.DEFAULTS[name]["model"]
        if author_model and judges.same_model(model, author_model):
            # research 11.12: a judge praises its own model — the author's model never judges its own text
            jres[name] = {"judge": name, "model": model, "status": "skipped", "usd": 0.0, "errors": {},
                          "note": f"same model as the author ({author_model})"}
            log.warning("judge %s: skipped, same model as the author %s", name, author_model)
            continue
        jres[name] = judges.judge(name, to_judge, profile, judge_cfg)
        log.info("judge %s: %s %s, %.4f USD", name, jres[name]["status"], jres[name]["note"], jres[name]["usd"])
    judged = bool(jres)
    out_segs = []
    for s in segments:
        jid = rep_of.get(s["id"], s["id"])
        jd = {n: (r["errors"].get(jid) if r["status"] != "skipped" and jid in r["errors"] else None)
              for n, r in jres.items()}
        if jid != s["id"]:
            # a judge's accuracy error is about the representative's own numbers («✓» for 2 x 0): it does not carry over
            jd = {n: (None if es is None else [e for e in es if e.get("category") != "accuracy"]) for n, es in jd.items()}
        ltf = lt_res.get(s["id"], []) if lt_res is not None else None
        v = segment_verdict(code[s["id"]], ltf, jd, judged)
        judge_errs = [e for es in jd.values() if es for e in es]
        out_segs.append({**s, "verdict": v, "judged_as": jid if jid != s["id"] else None, "code": code[s["id"]], "languagetool": ltf, "judges": jd,
                         "mqm": judges.mqm_score(judge_errs, len(s["text"].split())) if judged else None})
    counts = {k: 0 for k in ORDER}
    for s in out_segs:
        counts[s["verdict"]] += 1
    return {
        "locale": profile["locale"], "started": started.isoformat(timespec="seconds"),
        "finished": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "segments_total": len(segments), "verdicts": counts, "languagetool": lt_note,
        "lt_custom_rule_hits": sum(1 for v in (lt_res or {}).values() for f in v if f["rule"].startswith(lt.CUSTOM_PREFIX)),
        "judges": {n: {k: r[k] for k in ("model", "status", "note", "usd")} for n, r in jres.items()},
        "judged_segments": len(to_judge) if jres else 0,
        "segments": out_segs,
    }


def _fmt_find(f: dict[str, Any], who: str) -> str:
    fix = f" → {f['fix']}" if f.get("fix") else ""
    msg = f.get("message") or f.get("why") or f.get("category", "")
    return f"  - {who} **{f.get('severity', '')}** «{f.get('span', '')}»{fix} — {msg}"


def to_markdown(rep: dict[str, Any], title: str = "") -> str:
    v = rep["verdicts"]
    lines = [f"# langqa {rep['locale']}{': ' + title if title else ''}", "",
             f"{rep['started']} UTC · {rep['segments_total']} segments · LanguageTool: {rep['languagetool']}", ""]
    for n, j in rep["judges"].items():
        lines.append(f"- judge {n} ({j['model']}): {j['status']} {j['note']} — {j['usd']:.4f} USD")
    lines += ["", "| verdict | segments |", "|---|---|"] + [f"| {k} | {v[k]} |" for k in ORDER if v.get(k)] + [""]
    shown = 0
    for k in ORDER[:-1]:
        segs = [s for s in rep["segments"] if s["verdict"] == k]
        if not segs:
            continue
        lines += [f"## {k} ({len(segs)})", ""]
        for s in segs:
            if shown >= MD_SEGMENT_LIMIT:
                break
            shown += 1
            lines.append(f"- `{s['where']}` — {s['text'][:300]}")
            for f in s["code"]:
                lines.append(_fmt_find(f, f"code/{f['check']}"))
            for f in s["languagetool"] or []:
                if not f["rule"].startswith(lt.CUSTOM_PREFIX) and f["severity"] != "info":
                    lines.append(_fmt_find(f, f"LT/{f['rule']}"))
            for n, es in s["judges"].items():
                for e in es or []:
                    lines.append(_fmt_find(e, f"{n}/{e.get('category', '')}"))
        lines.append("")
    return "\n".join(lines) + "\n"


def native_queue(rep: dict[str, Any], rate: float = 0.1, seed: int = 11) -> str:
    """The native speaker's sheet (research 11.12, step 7): everything judges or code sent to `native`/`rewrite`, plus a
    random `rate` of what passed, one line per template shape, with the machines' notes as a head start."""
    import random
    seen, flagged, passed = set(), [], []
    for s in rep["segments"]:
        key = s.get("judged_as") or s["id"]
        if key in seen:
            continue
        seen.add(key)
        if s["verdict"] in ("native", "rewrite"):
            flagged.append(s)
        elif s["verdict"] in ("pass", "fix", "one-judge"):
            passed.append(s)
    rnd = random.Random(seed)
    sample = rnd.sample(passed, min(len(passed), max(1, round(len(passed) * rate)))) if passed else []
    lines = [f"# Revisão do falante nativo — {rep['locale']}", "",
             f"{len(flagged)} frases marcadas pelas máquinas + {len(sample)} sorteadas entre as aprovadas ({rate:.0%}).",
             "Para cada frase: OK / corrigir (escreva a frase certa) / comentário.", ""]
    for title, segs in (("Marcadas", flagged), ("Amostra aleatória das aprovadas", sample)):
        lines += [f"## {title}", ""]
        for i, s in enumerate(segs, 1):
            notes = [f"{f['check']}: «{f['span']}» {('→ ' + f['fix']) if f.get('fix') else ''}".strip() for f in s["code"]]
            notes += [f"{n}: «{e.get('span', '')}» → {e.get('fix', '')} ({e.get('why') or e.get('category', '')})"
                      for n, es in (s.get("judges") or {}).items() for e in (es or [])]
            lines.append(f"{i}. `{s['where']}` — {s['text'][:400]}")
            lines += [f"   - máquina: {x}" for x in notes]
            lines.append("   - falante nativo: ")
        lines.append("")
    return "\n".join(lines) + "\n"


def write_reports(rep: dict[str, Any], json_path: str | None, md_path: str | None, title: str = "") -> None:
    for path, content in ((json_path, lambda: json.dumps(rep, ensure_ascii=False, indent=1)),
                          (md_path, lambda: to_markdown(rep, title))):
        if not path:
            continue
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(content(), encoding="utf-8")
        tmp.replace(p)
        log.info("report written: %s", p)
