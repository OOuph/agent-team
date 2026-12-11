"""LanguageTool client of the langqa engine: our own server (localhost on agentteam, see deploy/languagetool/).

Segments go in batches (one request per ~BATCH_CHARS), matches are mapped back to their segments. Our dictionary
(club, player and stadium names, glossary terms) lives on the server in `spelling_custom.txt`; the same words are also
dropped here (`allow_words`), so a server without our files still gives no false «typos» for «Flamengo».
Style categories become notes (severity `info`), spelling and grammar become `minor`, our custom rules (id LANGQA_*)
keep the severity written in the rule.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

log = logging.getLogger("team.langqa.lt")

# --- parameters -------------------------------------------------------------------------------------------------------
DEFAULT_URL = os.environ.get("LANGQA_LT_URL", "http://127.0.0.1:8081/v2/check")
BATCH_CHARS = 12000                  # LanguageTool's own default limit is far above; small batches keep errors local
SEP = "\n\n"
TIMEOUT_S = 90
RETRIES = 3
RETRY_PAUSE_S = 5
SPELL_RULE_HINTS = ("MORFOLOGIK", "HUNSPELL", "SPELLER", "SPELLING")
CUSTOM_PREFIX = "LANGQA_"
ABBREV_RE = re.compile(r"[A-ZÀ-Ý]{2,5}")


def _post(url: str, data: dict[str, str]) -> dict[str, Any]:
    body = urllib.parse.urlencode(data).encode()
    last: Exception | None = None
    for i in range(RETRIES):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=body), timeout=TIMEOUT_S) as r:
                return json.load(r)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
            log.warning("LanguageTool %s: attempt %d/%d failed: %s", url, i + 1, RETRIES, e)
            time.sleep(RETRY_PAUSE_S * (i + 1))
    raise RuntimeError(f"LanguageTool unreachable at {url}: {last}")


def _severity(m: dict[str, Any], profile: dict[str, Any]) -> str:
    rid = m["rule"]["id"]
    if rid.startswith(CUSTOM_PREFIX):
        # our rules carry the severity in the rule id: LANGQA_MAJOR_..., LANGQA_MINOR_..., LANGQA_CRITICAL_...
        for sev in ("CRITICAL", "MAJOR", "MINOR"):
            if rid.startswith(f"{CUSTOM_PREFIX}{sev}_"):
                return sev.lower()
        return "major"
    if m["rule"].get("category", {}).get("id") in set(profile.get("lt_info_categories", [])):
        return "info"
    return "minor"


def check_segments(segments: list[dict[str, Any]], profile: dict[str, Any], url: str = DEFAULT_URL,
                   post: Callable[[str, dict[str, str]], dict[str, Any]] = _post) -> dict[str, list[dict[str, Any]]]:
    """{segment id: [finding]} for every segment; `post` is injectable for tests."""
    allow = {w.lower() for w in profile.get("allow_words", [])}
    disabled = ",".join(profile.get("lt_disabled_rules", []))
    out: dict[str, list[dict[str, Any]]] = {s["id"]: [] for s in segments}
    batches: list[list[dict[str, Any]]] = [[]]
    size = 0
    for s in segments:
        if size + len(s["text"]) > BATCH_CHARS and batches[-1]:
            batches.append([])
            size = 0
        batches[-1].append(s)
        size += len(s["text"]) + len(SEP)
    for bi, batch in enumerate(batches):
        if not batch:
            continue
        text = SEP.join(s["text"] for s in batch)
        starts, pos = [], 0
        for s in batch:
            starts.append(pos)
            pos += len(s["text"]) + len(SEP)
        data = {"text": text, "language": profile.get("lt_language", profile["locale"])}
        if disabled:
            data["disabledRules"] = disabled
        log.debug("LanguageTool batch %d/%d: %d segments, %d chars", bi + 1, len(batches), len(batch), len(text))
        res = post(url, data)
        for m in res.get("matches", []):
            off, ln = m["offset"], m["length"]
            idx = max(i for i, st in enumerate(starts) if st <= off)
            seg = batch[idx]
            local = off - starts[idx]
            span = seg["text"][local:local + ln]
            rid = m["rule"]["id"]
            if any(h in rid for h in SPELL_RULE_HINTS) and (span.lower() in allow or ABBREV_RE.fullmatch(span)):
                continue                                   # our names; club codes like «RBB», «ATH»
            out[seg["id"]].append({
                "check": "languagetool", "severity": _severity(m, profile), "span": span, "start": local,
                "end": local + ln, "message": m.get("message", ""), "rule": rid,
                "category": m["rule"].get("category", {}).get("id", ""),
                "fix": ", ".join(r["value"] for r in m.get("replacements", [])[:3]),
            })
    return out


def available(url: str = DEFAULT_URL) -> bool:
    try:
        urllib.request.urlopen(url.replace("/v2/check", "/v2/languages"), timeout=5).read(100)
        return True
    except Exception as e:  # noqa: BLE001 — any failure means «not available»
        log.info("LanguageTool not available at %s: %s", url, e)
        return False
