"""Code checks of the langqa engine: what code checks better than any model, at zero cost.

Each check takes one segment of text and the locale profile and returns findings
  {"check", "severity" (critical|major|minor), "span", "start", "end", "message", "fix"}.
A `critical` finding (a forbidden word) stops the text; `major` sends it to a rewrite or to the native queue.

Checks: forbidden words, suspicious (betting-tone) words, variant markers (pt-PT in pt-BR, es-ES in es-MX), decimal
separator, percent spacing, number agreement («1 cartões»), «k de n» logic (k > n, a percent that does not match k/n),
dates in the wrong order, English leftovers, and optionally numbers not found in the build data (`facts`).
"""
from __future__ import annotations

import logging
import re
from typing import Any, Iterable

log = logging.getLogger("team.langqa.checks")

# --- parameters -------------------------------------------------------------------------------------------------------
WB_L = r"(?<![\w-])"                 # word boundary that treats «guarda-redes» as one word
WB_R = r"(?![\w-])"
YEAR_RE = re.compile(r"^(19|20)\d\d$")
FACT_TOLERANCE = 0.051               # «58%» vs 57.96 in the data; «10,5» vs 10.5
SKIP_FACT_NUMBERS = {0.0, 1.0}       # «1 gol ou mais», «0 gols» are words of the template, not data


def _wrap(pattern: str) -> str:
    return WB_L + "(?:" + pattern + ")" + WB_R


def compile_profile(profile: dict[str, Any]) -> dict[str, Any]:
    """Compile the regular expressions of a profile once; the result is cached in profile['_re']."""
    if "_re" in profile:
        return profile["_re"]
    flags = re.IGNORECASE | re.UNICODE
    comp = {
        "forbidden": [(re.compile(_wrap(e["re"]), flags), e) for e in profile.get("forbidden", [])],
        "suspicious": [(re.compile(_wrap(e["re"]), flags), e) for e in profile.get("suspicious", [])],
        "variant": [(re.compile(_wrap(e["re"]), flags), e) for e in profile.get("variant_markers", [])],
        "english": re.compile(_wrap(profile["english_leftovers"]), flags) if profile.get("english_leftovers") else None,
        "allow": [re.compile(_wrap(a), flags) for a in profile.get("allow_phrases", [])],
    }
    units = profile.get("units", {}) or {}
    if units:
        plurals = "|".join(sorted((re.escape(p) for p in units.values()), key=len, reverse=True))
        comp["one_plural"] = re.compile(r"(?<![\d.,])\b1\s+(" + plurals + r")" + WB_R, flags)
        singulars = "|".join(sorted((re.escape(s) for s in units), key=len, reverse=True))
        comp["many_singular"] = re.compile(r"(?<![\d.,])\b(?:[2-9]|\d{2,})\s+(" + singulars + r")" + WB_R, flags)
    else:
        comp["one_plural"] = comp["many_singular"] = None
    gw = profile.get("games_word") or r"jogos|partidos"
    of = profile.get("of_word") or "de"                  # «22 de 37 jogos», «22 of 37 games»
    comp["k_of_n"] = re.compile(r"\b(\d+)\s+(?:" + of + r")\s+(\d+)(?:\s+(?:" + gw + r"))?(?:\s*\((\d+(?:[.,]\d+)?)\s*%\))?", flags)
    profile["_re"] = comp
    return comp


def _allowed(text: str, start: int, end: int, comp: dict[str, Any]) -> bool:
    """A hit inside an allow-listed phrase (a club name like «Equipa X», a quoted term) is not an error."""
    for rx in comp["allow"]:
        for m in rx.finditer(text):
            if m.start() <= start and end <= m.end():
                return True
    return False


def _finding(check: str, severity: str, m: re.Match | None, message: str, fix: str = "", span: str = "",
             start: int = -1, end: int = -1) -> dict[str, Any]:
    if m is not None:
        span, start, end = m.group(0), m.start(), m.end()
    return {"check": check, "severity": severity, "span": span, "start": start, "end": end, "message": message, "fix": fix}


def check_words(text: str, profile: dict[str, Any]) -> list[dict[str, Any]]:
    comp = compile_profile(profile)
    out = []
    for kind, sev in (("forbidden", "critical"), ("suspicious", "major")):
        for rx, e in comp[kind]:
            for m in rx.finditer(text):
                if not _allowed(text, m.start(), m.end(), comp):
                    out.append(_finding(kind, sev, m, e.get("why", kind)))
    for rx, e in comp["variant"]:
        for m in rx.finditer(text):
            if _allowed(text, m.start(), m.end(), comp):
                continue
            note = " (glossário pendente: decisão do falante nativo)" if e.get("glossary") == "pending" else ""
            f = _finding("variant", e.get("severity", "major"), m, f"marcador de outra variante da língua{note}",
                         fix=e.get("use", ""))
            f["pending"] = e.get("glossary") == "pending"      # a glossary choice the native speaker has not made yet
            out.append(f)
    if comp["english"] is not None:
        for m in comp["english"].finditer(text):
            if not _allowed(text, m.start(), m.end(), comp):
                out.append(_finding("english", "minor", m, "palavra inglesa sobrando de um modelo"))
    return out


DEC_POINT = re.compile(r"(?<![\d.,])(\d+)\.(\d{1,2})(?![\d.]|\.\d)")     # 10.5  (not 1.234, not 1.2.3, not a date 2.12.)
DEC_COMMA = re.compile(r"(?<![\d.,])(\d+),(\d{1,2})(?![\d,])")
PCT_SPACE = re.compile(r"\d+\s+%")
PCT_NOSPACE = re.compile(r"\d+%")
DATE_SLASH = re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})/(\d{2,4})(?![\d/])")   # k/n is a fraction: only full dates


def check_format(text: str, profile: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    dec = profile.get("decimal", "comma")
    if dec == "comma":
        for m in DEC_POINT.finditer(text):
            if text[max(0, m.start() - 1):m.start()] in ("/", ":"):
                continue
            out.append(_finding("decimal", "major", m, "separador decimal: vírgula/coma, não ponto",
                                fix=f"{m.group(1)},{m.group(2)}"))
    elif dec == "point":
        for m in DEC_COMMA.finditer(text):
            nxt = text[m.end():m.end() + 1]
            if nxt == " " and re.match(r"\s\d", text[m.end():m.end() + 2] or ""):
                continue                    # «1, 2 e 3» — an enumeration, not a decimal
            out.append(_finding("decimal", "major", m, "separador decimal: punto, no coma", fix=f"{m.group(1)}.{m.group(2)}"))
    space = profile.get("percent_space", False)
    rx = None if space == "any" else (PCT_NOSPACE if space else PCT_SPACE)
    for m in (rx.finditer(text) if rx else []):
        out.append(_finding("percent", "minor", m, "espaço antes de % diferente do resto do site",
                            fix=m.group(0).replace(" ", "") if not space else m.group(0)[:-1] + " %"))
    if profile.get("date_order", "dmy") == "dmy":
        for m in DATE_SLASH.finditer(text):
            d, mo = int(m.group(1)), int(m.group(2))
            if mo > 12 and d <= 12:
                out.append(_finding("date", "major", m, "data na ordem mês/dia (americana)", fix=f"{mo}/{d}"))
            elif (d > 31 or mo > 12 or d == 0 or mo == 0):
                out.append(_finding("date", "minor", m, "data impossível"))
    return out


def _num(s: str) -> float:
    return float(s.replace(",", "."))


def check_logic(text: str, profile: dict[str, Any]) -> list[dict[str, Any]]:
    comp = compile_profile(profile)
    out = []
    if comp["one_plural"] is not None:
        for m in comp["one_plural"].finditer(text):
            out.append(_finding("agreement", "major", m, "concordância: 1 + plural", fix="singular"))
        for m in comp["many_singular"].finditer(text):
            out.append(_finding("agreement", "major", m, "concordância: número > 1 + singular", fix="plural"))
    for m in comp["k_of_n"].finditer(text):
        k, n = int(m.group(1)), int(m.group(2))
        # «29 de novembro» or «Rodada 5 de 38»: only «k de n jogos/partidos» or «k de n (p%)» are claims
        tail = m.group(0)[len(m.group(1)) + 1:]
        is_claim = bool(m.group(3)) or bool(re.search(profile.get("games_word") or "jogos|partidos", tail, re.I))
        if not is_claim:
            continue
        if n == 0 or k > n:
            out.append(_finding("logic", "major", m, f"{k} de {n}: a parte é maior que o todo"))
            continue
        if m.group(3):
            p = _num(m.group(3))
            if abs(100.0 * k / n - p) > 1.0:
                out.append(_finding("logic", "major", m, f"{k} de {n} é {100.0 * k / n:.0f}%, o texto diz {m.group(3)}%",
                                    fix=f"{round(100.0 * k / n)}%"))
    return out


NUM_IN_TEXT = re.compile(r"(?<![\w.,/])(\d+(?:[.,]\d+)?)(?![\w/]|[.,]\d)")


def collect_numbers(obj: Any) -> set[float]:
    """Every number in a JSON-like structure (build data, a match's facts), as floats."""
    out: set[float] = set()
    stack = [obj]
    while stack:
        x = stack.pop()
        if isinstance(x, bool):
            continue
        if isinstance(x, (int, float)):
            out.add(float(x))
        elif isinstance(x, str):
            for m in NUM_IN_TEXT.finditer(x):
                try:
                    out.add(_num(m.group(1)))
                except ValueError:
                    pass
        elif isinstance(x, dict):
            stack.extend(x.values())
        elif isinstance(x, (list, tuple, set)):
            stack.extend(x)
    return out


def check_facts(text: str, facts: Iterable[float] | None) -> list[dict[str, Any]]:
    """Numbers of the text that are not in the build data. Years and 0/1 are skipped."""
    if not facts:
        return []
    fs = sorted(set(facts))
    out = []
    for m in NUM_IN_TEXT.finditer(text):
        raw = m.group(1)
        if YEAR_RE.match(raw):
            continue
        try:
            v = _num(raw)
        except ValueError:
            continue
        if v in SKIP_FACT_NUMBERS:
            continue
        if not any(abs(v - f) <= FACT_TOLERANCE for f in fs):
            out.append(_finding("facts", "major", m, f"o número {raw} não está nos dados da página"))
    return out


def run_all(text: str, profile: dict[str, Any], facts: Iterable[float] | None = None,
            template: bool = False) -> list[dict[str, Any]]:
    """`template`: an f-string whose placeholders became a dummy number — its numbers mean nothing, logic is skipped."""
    out = check_words(text, profile) + check_format(text, profile)
    if not template:
        out += check_logic(text, profile) + check_facts(text, facts)
    out.sort(key=lambda f: (f["start"], f["check"]))
    return out
