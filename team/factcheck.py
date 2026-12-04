"""The fact-check of the writer's texts (owner 02.12, Hit the Line: «каждый текст разбора проходит фактчекер, правятся
только факты, тон и структура не трогаются»).

After the writer and before the editor, every text the writer's branch changed goes through rounds of
  factchecker (role run, schema `factcheck-report`) → factfix of exactly the flagged sentences (role run, schema
  `factfix-result`; the dispatcher writes the text) → factchecker again,
until no claim is CONTRADICTED / UNSUPPORTED / OVERREACH, at most `rounds` fixes. Each check is written next to the
text as `<stem>.factcheck.json` and committed on the task branch: a clean file is what the product's publishing step
asks for. Not clean after the last fix → the task goes to the PO with the findings.

The check reads the FULL data of the text: `dossier` names it by a template (`{stem}`, `{dir}`); without that file, the
section `dossier_section` of the text itself, marked `dossier: embedded-short` (on 02.12 a second, strict pass found
what the first missed — the short dossier of the draft is not enough).

Off while `writer.factcheck.prompt` is empty (product.yaml).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("team.factcheck")

# --- parameters -------------------------------------------------------------------------------------------------------
DEFAULTS: dict[str, Any] = {
    "prompt": "",                 # path in the product repository: the fact-checker's instructions (empty = off)
    "fix_prompt": "",             # path in the product repository: the fixer's instructions
    "dossier": "",                # template of the text's full data: "docs/reviews/dossiers/{stem}.txt" ({stem}, {dir})
    "dossier_section": "",        # heading of the data inside the text itself, used when the file is missing
    "section": "",                # heading of the part to check and fix ("## Review text"); empty = the whole file
    "rounds": 3,                  # fixes at most; a check follows each fix (1..3)
    "cap": 1.0,                   # USD of one fact-checker or fixer run
    "model": "",                  # empty = the role's model
    "partial": False,             # true = texts still not clean after the last fix do not hold the clean ones: the task goes on
                                  # without them and the PO gets their findings (04.12, Hit the Line: one of 8 drafts blocked T-0454)
    "report_wins": False,         # true = a merge conflict only in fact-check reports is settled for the task's branch: the report
                                  # is the dispatcher's own check of that branch's text (04.12, Hit the Line T-0454: main deleted a
                                  # hand-written report, the branch rewrote it — delete/modify, the task stuck)
}
CHECK_MAX = 20                    # texts of one task the fact-check reads (the editor reads them TEXTS_MAX at a time)
BAD = ("CONTRADICTED", "UNSUPPORTED", "OVERREACH")
REPORT_SUFFIX = ".factcheck.json"
PROMPT_CHARS = 20000
DOSSIER_CHARS = 60000
TEXT_CHARS = 30000
MAX_TURNS = 12


def settings(raw: Any, slug: str = "") -> dict[str, Any] | None:
    """`writer.factcheck` → the settings, or None when it is off. A wrong value keeps the default with a WARNING."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        log.warning("%s: writer.factcheck must be a mapping like {prompt: docs/reviews/factcheck.md}, got %r — off", slug, raw)
        return None
    cfg = dict(DEFAULTS)
    for k in ("prompt", "fix_prompt", "dossier", "dossier_section", "section", "model"):
        v = raw.get(k)
        if v is not None:
            if isinstance(v, str):
                cfg[k] = v.strip()
            else:
                log.warning("%s: writer.factcheck.%s=%r is not text — %r in use", slug, k, v, cfg[k])
    for key in ("partial", "report_wins"):
        pa = raw.get(key)
        if pa is not None:
            if isinstance(pa, bool):
                cfg[key] = pa
            else:
                log.warning("%s: writer.factcheck.%s=%r is not true/false — %s in use", slug, key, pa, cfg[key])
    r = raw.get("rounds")
    if r is not None:
        if isinstance(r, int) and not isinstance(r, bool) and 1 <= r <= 3:
            cfg["rounds"] = r
        else:
            log.warning("%s: writer.factcheck.rounds=%r is not 1..3 — %d in use", slug, r, cfg["rounds"])
    c = raw.get("cap")
    if c is not None:
        if isinstance(c, (int, float)) and not isinstance(c, bool) and 0.1 <= c <= 20:
            cfg["cap"] = float(c)
        else:
            log.warning("%s: writer.factcheck.cap=%r is not 0.1..20 — %.2f in use", slug, c, cfg["cap"])
    if not cfg["prompt"]:
        return None
    return cfg


def report_path(text_path: str) -> str:
    """docs/reviews/drafts/x.md → docs/reviews/drafts/x.factcheck.json"""
    p = Path(text_path)
    return str(p.with_name(p.stem + REPORT_SUFFIX))


def is_report(path: str) -> bool:
    return path.endswith(REPORT_SUFFIX)


def _read(repo: Path, rel: str, n: int) -> str:
    if not rel:
        return ""
    p = repo / rel
    try:
        return p.read_text(encoding="utf-8")[:n] if p.is_file() else ""
    except OSError as exc:
        log.warning("cannot read %s: %s", p, exc)
        return ""


def section_span(text: str, heading: str) -> tuple[int, int] | None:
    """(start, end) of the body under `heading` (a markdown heading line) up to the next heading of the same or a higher
    level; None when the heading is not there."""
    if not heading:
        return None
    level = len(heading) - len(heading.lstrip("#"))
    m = re.search(rf"(?m)^{re.escape(heading.strip())}[ \t]*\n", text)
    if not m:
        return None
    nxt = re.compile(rf"(?m)^#{{1,{max(1, level)}}}\s")
    n = nxt.search(text, m.end())
    return m.end(), (n.start() if n else len(text))


def checked_part(text: str, cfg: dict[str, Any]) -> str:
    span = section_span(text, cfg["section"])
    return text[span[0]:span[1]] if span else text


def checked_sha256(text: str, cfg: dict[str, Any]) -> str:
    """sha256 of the checked part, so a site can tell whether the text it shows is the text that was checked (Hit the Line
    03.12: the editor's `approved: true` changes the file after the check, a «report newer than the file» gate would hide
    every review). The part as `checked_part` gives it — the body under `section` up to the next heading of the same or a
    higher level, the heading line not included; the whole file without `section` — with CRLF → LF and outer whitespace
    stripped, as UTF-8."""
    return hashlib.sha256(checked_part(text, cfg).replace("\r\n", "\n").strip().encode("utf-8")).hexdigest()


def put_part(text: str, part: str, cfg: dict[str, Any]) -> str:
    """`part` in place of the checked part of `text`; the blank lines around the old part are kept."""
    span = section_span(text, cfg["section"])
    if not span:
        return part
    old = text[span[0]:span[1]]
    lead, trail = old[:len(old) - len(old.lstrip())], old[len(old.rstrip()):] or "\n"
    return text[:span[0]] + lead + part.strip() + trail + text[span[1]:]


def dossier_for(repo: Path, text_path: str, text: str, cfg: dict[str, Any]) -> tuple[str, str]:
    """(the data, where it came from): the dossier file of the text, else the dossier section of the text itself
    («embedded-short»), else ("", "none")."""
    p = Path(text_path)
    if cfg["dossier"]:
        rel = cfg["dossier"].format(stem=p.stem, dir=str(p.parent))
        got = _read(repo, rel, DOSSIER_CHARS)
        if got.strip():
            return got, rel
    span = section_span(text, cfg["dossier_section"])
    if span and text[span[0]:span[1]].strip():
        return text[span[0]:span[1]], "embedded-short"
    return "", "none"


def _lead_lines(text: str) -> list[str]:
    """The headline (first `# ` line) and the standfirst (the first line after it wrapped in * or _)."""
    lines = text.split("\n")
    out = []
    for i, ln in enumerate(lines):
        if ln.startswith("# "):
            out.append(ln)
            for nxt in lines[i + 1:]:
                if nxt.strip():
                    s = nxt.strip()
                    if len(s) > 2 and s[0] in "*_" and s[-1] == s[0]:
                        out.append(nxt)
                    break
            break
    return out


def _plain(s: str) -> str:
    return " ".join(re.sub(r"[#*_`]", " ", s).split())


def keep_lead(old: str, new: str, findings: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """The fixer must not touch the headline and the standfirst unless a finding quotes them (Hit the Line 03.12):
    a changed lead line that no finding quotes is put back. Returns (text, lines put back)."""
    quotes = [_plain(str(f.get("quote") or "")) for f in findings]
    back = []
    for o, n in zip(_lead_lines(old), _lead_lines(new)):
        if o != n and not any(q and q in _plain(o) for q in quotes):
            new = new.replace(n, o, 1)
            back.append(o)
    return new, back


def bad_findings(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [f for f in (report.get("findings") or []) if isinstance(f, dict) and str(f.get("verdict")) in BAD]


def check_prompt(product: Any, task: dict[str, Any], name: str, text: str, dossier: str, source: str, instructions: str,
                 round_no: int) -> str:
    return (f"# FACT-CHECK — product `{product.slug}` — task {task.get('id')} — text `{name}` — check {round_no}\n\n"
            "# THE PRODUCT'S FACT-CHECK INSTRUCTIONS (binding)\n" + (instructions or "(none in the repository: check every claim "
            "against the data; report what is contradicted, unsupported or an overreach)") + "\n\n"
            f"# MATCH DATA — the full data of this text ({source})\n```\n{dossier or '(no data found for this text)'}\n```\n\n"
            f"# THE TEXT TO CHECK\n```\n{text}\n```\n\n"
            "# OUTPUT\nReturn the `factcheck-report` object: `findings` — one per claim that is CONTRADICTED, UNSUPPORTED or an "
            "OVERREACH, its `quote` exactly as it stands in the text; `summary` — the counts of every claim you checked. "
            "Nothing else; write no files.")


def fix_prompt(product: Any, task: dict[str, Any], name: str, text: str, dossier: str, source: str, instructions: str,
               findings: list[dict[str, Any]], round_no: int) -> str:
    return (f"# FACT FIX — product `{product.slug}` — task {task.get('id')} — text `{name}` — fix {round_no}\n\n"
            "# THE PRODUCT'S FIXING INSTRUCTIONS (binding)\n" + (instructions or "(none in the repository: fix only the flagged "
            "sentences with the smallest change the data allows)") + "\n\n"
            f"# MATCH DATA ({source})\n```\n{dossier or '(no data found for this text)'}\n```\n\n"
            f"# THE TEXT\n```\n{text}\n```\n\n"
            "# THE FACT-CHECKER'S FINDINGS\n```json\n" + json.dumps(findings, ensure_ascii=False, indent=1) + "\n```\n\n"
            "# OUTPUT\nReturn the `factfix-result` object: `text` — the whole text above with only the flagged sentences "
            "corrected (the headline and the standfirst stay unless a finding quotes them); `changes` — one «old → new» per "
            "changed sentence; `rejected` — a finding you left as it was, and why. You write no files.")


def write_report(repo: Path, name: str, report: dict[str, Any], *, round_no: int, source: str, task_id: str,
                 cfg: dict[str, Any] | None = None) -> str:
    rel = report_path(name)
    bad = bad_findings(report)
    summary = dict(report.get("summary") or {})
    summary["dossier"] = source
    body = {"draft": name, "task": task_id, "check": round_no, "clean": not bad,
            "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "findings": bad, "summary": summary}
    if cfg is not None and (repo / name).is_file():         # what was checked: the gate of a site compares it with what it shows
        body["section"] = cfg.get("section") or ""
        body["checked_sha256"] = checked_sha256((repo / name).read_text(encoding="utf-8"), cfg)
    (repo / rel).write_text(json.dumps(body, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return rel
