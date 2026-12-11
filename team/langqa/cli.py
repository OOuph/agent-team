"""team-langqa — check pt-BR / es-MX texts: code checks, our LanguageTool, two MQM judges.

  team-langqa check --lang pt-BR --text "Equipa com 10.5 cantos"           # one text
  team-langqa check --lang pt-BR --py bal/text.py --html public/index.html --out r.json --md r.md
  team-langqa check --lang es-MX --url https://example.com/liga-mx/ --judges none
  team-langqa lt-files --lang pt-BR --out build/lt                         # files for our LanguageTool server

Exit code of `check`: 1 — a segment has a verdict of the gate (`--gate templates`: stop, rewrite; `--gate publish`: also
native, one-judge, unjudged — for free texts like previews); 0 — passed; 3 — bad input.
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
import urllib.request
from pathlib import Path
from xml.sax.saxutils import escape

from team.langqa import engine, extract, lt

log = logging.getLogger("team.langqa.cli")

# --- parameters -------------------------------------------------------------------------------------------------------
UA = "Mozilla/5.0 (compatible; agent-team-langqa/0.1)"
FETCH_PAUSE_S = 1.0
FETCH_TIMEOUT_S = 30
LT_DIR = {"pt-BR": "pt", "es-MX": "es", "es-ES": "es", "en-GB": "en"}   # LanguageTool's resource folder of the language
LOCALES = sorted(p.stem for p in engine.DATA.glob("*.yaml"))


def _fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as r:
        return r.read().decode("utf-8", "replace")


def gather(a: argparse.Namespace) -> list[dict]:
    segs: list[dict] = []
    seen: set[str] = set()
    for t in a.text or []:
        segs += extract.from_text(t, "arg")
    for f in a.file or []:
        segs += extract.from_text(Path(f).read_text(encoding="utf-8"), f)
    for f in a.py or []:
        segs += extract.from_python(Path(f).read_text(encoding="utf-8"), f)
    htmls = list(a.html or [])
    for f in a.html_list or []:
        htmls += [h.strip() for h in Path(f).read_text(encoding="utf-8").splitlines() if h.strip() and not h.startswith("#")]
    for f in htmls:
        segs += extract.from_html(Path(f).read_text(encoding="utf-8"), f, seen)
    urls = list(a.url or [])
    for f in a.urls_file or []:
        urls += [u.strip() for u in Path(f).read_text(encoding="utf-8").splitlines() if u.strip() and not u.startswith("#")]
    for u in urls:
        log.info("fetch %s", u)
        segs += extract.from_html(_fetch(u), u, seen)
        time.sleep(FETCH_PAUSE_S)
    for f in a.segments or []:
        data = json.loads(Path(f).read_text(encoding="utf-8"))
        for i, s in enumerate(data):
            if isinstance(s, str):
                s = {"text": s}
            segs.append({"id": s.get("id") or f"s{i}", "text": s["text"], "where": s.get("where", f"{f}#{i}")})
    # ids must be unique (the same sentence in two inputs)
    out, ids = [], set()
    for s in segs:
        sid, n = s["id"], 1
        while sid in ids:
            n += 1
            sid = f"{s['id']}-{n}"
        ids.add(sid)
        out.append({**s, "id": sid})
    return out


def cmd_check(a: argparse.Namespace) -> int:
    names: list[str] = []
    for f in a.names or []:
        names += Path(f).read_text(encoding="utf-8").splitlines()
    profile = engine.load_profile(a.lang, names)
    segs = gather(a)
    if not segs:
        log.error("nothing to check: give --text, --file, --py, --html, --url or --segments")
        return 3
    facts = None
    if a.facts:
        from team.langqa.checks import collect_numbers
        facts = collect_numbers(json.loads(Path(a.facts).read_text(encoding="utf-8")))
    judges = [] if a.judges == "none" else [j.strip() for j in a.judges.split(",") if j.strip()]
    rep = engine.run(segs, profile, facts=facts, use_lt=not a.no_lt, lt_url=a.lt_url, judge_names=judges,
                     author_model=a.author_model,
                     judge_by_shape=not a.judge_all)
    engine.write_reports(rep, a.out, a.md, a.title)
    if a.native_queue:
        Path(a.native_queue).parent.mkdir(parents=True, exist_ok=True)
        Path(a.native_queue).write_text(engine.native_queue(rep, a.sample_rate), encoding="utf-8")
        log.info("native speaker's sheet: %s", a.native_queue)
    if not a.out and not a.md:
        print(engine.to_markdown(rep, a.title))
    v = rep["verdicts"]
    log.info("verdicts: %s", {k: n for k, n in v.items() if n})
    fail_on = engine.GATES.get(a.gate, a.gate).split(",")
    bad = {k: v[k] for k in fail_on if v.get(k)}
    if bad:
        log.info("gate %s: not passed (%s)", a.gate, bad)
    return 1 if bad else 0


def _java_regex(py: str) -> str:
    """Our profile regexes are plain enough for Java; (?iU) makes \\w Unicode and matching case-insensitive."""
    return "(?iU)" + checks_wrap(py)


def checks_wrap(py: str) -> str:
    from team.langqa.checks import _wrap
    return _wrap(py)


def lt_files(locales: str | list[str], out_dir: Path) -> list[Path]:
    """spelling_custom.txt (our names and glossary words) and grammar_custom.xml (forbidden words, betting tone,
    the other variant's markers) for LanguageTool's resource/rules folders of each language.

    Locales sharing one LanguageTool language (es-MX and es-ES → `es`) share the files: words of all of them, the
    forbidden and betting-tone rules of all of them (deduplicated), the variant markers of the FIRST one only — the
    markers of two variants contradict each other («córner» is wrong in Mexico, right in Spain). The engine itself
    does not judge by these server rules (it runs the same checks in code with the right profile)."""
    if isinstance(locales, str):
        locales = [locales]
    by_lang: dict[str, list[str]] = {}
    for loc in locales:
        by_lang.setdefault(LT_DIR[loc], []).append(loc)
    out: list[Path] = []
    for lang, locs in by_lang.items():
        res_dir = out_dir / "org" / "languagetool" / "resource" / lang
        rules_dir = out_dir / "org" / "languagetool" / "rules" / lang
        res_dir.mkdir(parents=True, exist_ok=True)
        rules_dir.mkdir(parents=True, exist_ok=True)
        words: set[str] = set()
        rules, seen = [], set()
        groups = (("forbidden", "CRITICAL", "Proibido no site"), ("suspicious", "MAJOR", "Tom de apostas: revisar"),
                  ("variant_markers", None, "Outra variante da língua"))
        for li, loc in enumerate(locs):
            prof = engine.load_profile(loc)
            words |= {w for w in prof["allow_words"] if " " not in w and re.search(r"[^\W\d_]", w)}
            for key, sev, cat in groups:
                if key == "variant_markers" and li > 0:
                    continue
                for i, e in enumerate(prof.get(key, []), 1):
                    if (key, e["re"]) in seen:
                        continue
                    seen.add((key, e["re"]))
                    sv = (sev or e.get("severity", "major")).upper()
                    sugg = f" <suggestion>{escape(e['use'])}</suggestion>" if e.get("use") and key == "variant_markers" else ""
                    msg = escape(e.get("why") or cat + ":") + sugg
                    rid = f"LANGQA_{sv}_{key.upper()}_{loc.replace('-', '')}_{i}"
                    rules.append(f'    <rule id="{rid}" name="{escape(cat)} {loc} {i}">\n'
                                 f'      <regexp>{escape(_java_regex(e["re"]))}</regexp>\n'
                                 f'      <message>{msg}</message>\n'
                                 f'    </rule>')
        spell = res_dir / "spelling_custom.txt"
        spell.write_text("# generated by team-langqa lt-files — names and glossary words, not typos\n"
                         + "\n".join(sorted(words)) + "\n", encoding="utf-8")
        xml = ('<?xml version="1.0" encoding="UTF-8"?>\n'
               f'<!-- generated by team-langqa lt-files from team/langqa/profiles/{", ".join(locs)}; do not edit by hand -->\n'
               f'<rules lang="{lang}" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\n'
               f'  <category id="LANGQA_{lang.upper()}" name="langqa ({", ".join(locs)})" type="misspelling">\n'
               + "\n".join(rules) + "\n  </category>\n</rules>\n")
        gram = rules_dir / "grammar_custom.xml"
        gram.write_text(xml, encoding="utf-8")
        log.info("LanguageTool files for %s: %s (%d words), %s (%d rules)", ",".join(locs), spell, len(words), gram, len(rules))
        out += [spell, gram]
    return out


def cmd_lt_files(a: argparse.Namespace) -> int:
    lt_files(a.lang, Path(a.out))
    return 0


def cmd_markers(a: argparse.Namespace) -> int:
    """Variant-marker control over a folder of plain texts (a local corpus): share of texts with markers, hits per
    1000 words, top markers. Run it after changing a profile: a native corpus should stay near 0, the other variant's
    corpus near 100%."""
    import collections
    from team.langqa import checks
    prof = engine.load_profile(a.lang)
    files = sorted(Path(a.dir).glob("*.txt"))
    docs, words, c = 0, 0, collections.Counter()
    for f in files:
        t = f.read_text(encoding="utf-8", errors="replace")
        words += len(t.split())
        hits = [x["span"].lower() for x in checks.check_words(t, prof) if x["check"] == "variant"]
        docs += bool(hits)
        c.update(hits)
    total = sum(c.values())
    print(f"{a.lang} on {a.dir}: {len(files)} texts, {docs} with markers ({100 * docs / max(1, len(files)):.0f}%), "
          f"{total} hits, {1000 * total / max(1, words):.2f} per 1000 words")
    print("top:", ", ".join(f"{k} {n}" for k, n in c.most_common(a.top)))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="team-langqa", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log-level", default="INFO")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="check texts and write a report")
    c.add_argument("--lang", required=True, choices=LOCALES)
    c.add_argument("--text", action="append", help="a text (repeatable)")
    c.add_argument("--file", action="append", help="a plain-text file, paragraphs split by blank lines")
    c.add_argument("--py", action="append", help="a Python template module: its strings and f-strings")
    c.add_argument("--html", action="append", help="a built HTML page")
    c.add_argument("--html-list", action="append", help="file of HTML paths, one per line")
    c.add_argument("--url", action="append", help="a live page")
    c.add_argument("--urls-file", action="append", help="file of live page URLs, one per line")
    c.add_argument("--segments", action="append", help='JSON list of strings or {"id","text","where"}')
    c.add_argument("--facts", help="JSON with the page's data: numbers of the text must be found in it")
    c.add_argument("--names", action="append", help="file of names (clubs, players, stadiums), one per line")
    c.add_argument("--no-lt", action="store_true", help="skip LanguageTool")
    c.add_argument("--lt-url", default=lt.DEFAULT_URL)
    c.add_argument("--judges", default="openai,claude", help="openai,claude | openai | claude | none")
    c.add_argument("--judge-all", action="store_true", help="judge every segment, not one per template shape")
    c.add_argument("--gate", default="templates",
                   help="which verdicts fail the run (exit 1): templates = stop,rewrite; publish = also native, "
                        "one-judge, unjudged (a free text never goes live without both judges and the native speaker); "
                        "or a comma list of verdicts")
    c.add_argument("--author-model", default="", help="model that wrote the text: a judge of the same model is refused")
    c.add_argument("--out", help="JSON report path")
    c.add_argument("--md", help="Markdown report path")
    c.add_argument("--title", default="")
    c.add_argument("--native-queue", help="Markdown sheet for the native speaker: flagged + a random sample of passed")
    c.add_argument("--sample-rate", type=float, default=0.1, help="share of passed shapes in the native sheet")
    c.set_defaults(fn=cmd_check)
    f = sub.add_parser("lt-files", help="write spelling_custom.txt and grammar_custom.xml for our LanguageTool")
    f.add_argument("--lang", action="append", required=True, choices=[x for x in LOCALES if x in LT_DIR])
    f.add_argument("--out", required=True)
    f.set_defaults(fn=cmd_lt_files)
    m = sub.add_parser("markers", help="variant-marker control over a folder of .txt files (a local corpus)")
    m.add_argument("--lang", required=True, choices=LOCALES)
    m.add_argument("--dir", required=True)
    m.add_argument("--top", type=int, default=10)
    m.set_defaults(fn=cmd_markers)
    a = ap.parse_args(argv)
    logging.basicConfig(level=getattr(logging, a.log_level.upper(), logging.INFO), stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
