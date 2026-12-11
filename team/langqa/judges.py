"""Two LLM judges of different families (OpenAI GPT and Claude) annotate errors by MQM.

Rule (probe 11.12): a segment passes only if NEITHER judge found a major/critical error; one judge found and the other
did not → the native speaker's queue; both found → rewrite. Severity disagreements are normal, so the threshold is
«any major or above», not a score.

Money: every call is written to a ledger (`<state>/spend.jsonl`); a judge whose ISO-week spend would pass its cap
(`budget_usd_week`, default 10 USD) is skipped and the report says so. Answers are cached by the hash of (model,
prompt) in `<state>/cache/`: a run stopped halfway continues where it stopped and pays nothing twice.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("team.langqa.judges")

# --- parameters -------------------------------------------------------------------------------------------------------
DEFAULTS: dict[str, Any] = {
    "batch": 30,                                    # segments per judge call
    "timeout_s": 600,
    "state_dir": os.environ.get("LANGQA_STATE_DIR", str(Path.home() / ".cache" / "langqa")),
    "openai": {
        "model": os.environ.get("LANGQA_OPENAI_MODEL", "gpt-5.5"),
        "url": "https://api.openai.com/v1/chat/completions",
        "key_env": "OPENAI_API_KEY",
        "usd_per_mtok_in": 5.0,                     # conservative list prices; the ledger uses them, so set the real ones
        "usd_per_mtok_out": 40.0,
        "budget_usd_week": float(os.environ.get("LANGQA_OPENAI_BUDGET_USD_WEEK", "10")),
    },
    "claude": {
        "model": os.environ.get("LANGQA_CLAUDE_MODEL", "sonnet"),
        "cli": os.environ.get("LANGQA_CLAUDE_CLI", "claude"),
        "budget_usd_week": float(os.environ.get("LANGQA_CLAUDE_BUDGET_USD_WEEK", "10")),
        "est_usd_per_call": 0.15,                   # used only to refuse a call that would pass the cap
    },
}
SEVERE = ("major", "critical")
MQM_WEIGHT = {"minor": 1, "major": 5, "critical": 25}

PROMPT = """You are a professional {locale} reviewer doing MQM error annotation (monolingual, no source text).
Context and site rules: {rules}
For EACH segment return JSON: {{"results":[{{"id":"...","errors":[{{"span":"exact text","category":"accuracy|fluency|terminology|locale|style|policy","severity":"minor|major|critical","fix":"...","why":"short reason"}}]}}]}}.
- accuracy/major: numbers or logic that contradict the statement.
- locale/major: a word or form a native {locale} sports writer would not use (other variant of the language).
- policy/critical: betting vocabulary or a betting tone, data supplier names.
- PLACEHOLDER: the digit 7 may stand for a value inserted by a template; do not flag it.
Empty errors list if the segment is fine. Return JSON only, one entry per segment id.
Segments:
{segs}"""


def _week() -> str:
    y, w, _ = datetime.now(timezone.utc).isocalendar()
    return f"{y}-W{w:02d}"


class Ledger:
    def __init__(self, state_dir: str | Path) -> None:
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "spend.jsonl"

    def spent(self, judge: str, week: str | None = None) -> float:
        week = week or _week()
        if not self.path.exists():
            return 0.0
        total = 0.0
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if e.get("judge") == judge and e.get("week") == week:
                total += float(e.get("usd", 0))
        return total

    def add(self, judge: str, usd: float, note: str = "") -> None:
        e = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "week": _week(), "judge": judge,
             "usd": round(usd, 6), "note": note}
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(e) + "\n")


def _cache_get(state: Path, key: str) -> str | None:
    p = state / "cache" / f"{key}.json"
    return p.read_text(encoding="utf-8") if p.exists() else None


def _cache_put(state: Path, key: str, raw: str) -> None:
    d = state / "cache"
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f"{key}.tmp"
    tmp.write_text(raw, encoding="utf-8")
    tmp.replace(d / f"{key}.json")


def _json_from(text: str) -> dict[str, Any]:
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        t = t[t.find("{"):]
    return json.loads(t[t.find("{"): t.rfind("}") + 1])


def call_openai(prompt: str, cfg: dict[str, Any]) -> tuple[str, float]:
    key = os.environ.get(cfg["key_env"], "")
    if not key:
        raise RuntimeError(f"{cfg['key_env']} is not set")
    body = {"model": cfg["model"], "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"}}
    req = urllib.request.Request(cfg["url"], data=json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=DEFAULTS["timeout_s"]) as r:
        res = json.load(r)
    u = res.get("usage", {})
    usd = (u.get("prompt_tokens", 0) * cfg["usd_per_mtok_in"] + u.get("completion_tokens", 0) * cfg["usd_per_mtok_out"]) / 1e6
    return res["choices"][0]["message"]["content"], usd


def call_claude(prompt: str, cfg: dict[str, Any]) -> tuple[str, float]:
    r = subprocess.run([cfg["cli"], "-p", "--model", cfg["model"], "--output-format", "json"], input=prompt,
                       capture_output=True, text=True, timeout=DEFAULTS["timeout_s"])
    if r.returncode:
        raise RuntimeError(f"claude -p exit {r.returncode}: {r.stderr[-400:]}")
    out = json.loads(r.stdout)
    return out.get("result", ""), float(out.get("total_cost_usd") or 0.0)


CALLERS: dict[str, Callable[[str, dict[str, Any]], tuple[str, float]]] = {"openai": call_openai, "claude": call_claude}


def judge(name: str, segments: list[dict[str, Any]], profile: dict[str, Any], cfg: dict[str, Any] | None = None,
          caller: Callable[[str, dict[str, Any]], tuple[str, float]] | None = None) -> dict[str, Any]:
    """{"judge", "model", "status": ok|skipped|partial, "note", "usd", "errors": {segment id: [error]}}."""
    cfg = {**DEFAULTS, **(cfg or {})}
    jc = {**DEFAULTS[name], **(cfg.get(name) or {})}
    state = Path(cfg["state_dir"])
    ledger = Ledger(state)
    caller = caller or CALLERS[name]
    res: dict[str, Any] = {"judge": name, "model": jc["model"], "status": "ok", "note": "", "usd": 0.0, "errors": {}}
    ids = {s["id"] for s in segments}
    for i in range(0, len(segments), cfg["batch"]):
        chunk = segments[i:i + cfg["batch"]]
        listing = "\n".join(f'{s["id"]}: {s["text"]}' for s in chunk)
        prompt = PROMPT.format(locale=profile["locale"], rules=profile.get("judge_rules", ""), segs=listing)
        key = hashlib.sha256((name + jc["model"] + prompt).encode()).hexdigest()[:24]
        raw = _cache_get(state, key)
        if raw is None:
            spent = ledger.spent(name)
            est = jc.get("est_usd_per_call", 0.0) or len(prompt) / 4 / 1e6 * jc.get("usd_per_mtok_in", 0) * 3
            if spent + est > jc["budget_usd_week"]:
                res["status"] = "partial" if res["errors"] else "skipped"
                res["note"] = f"weekly cap {jc['budget_usd_week']} USD reached (spent {spent:.2f})"
                log.warning("judge %s: %s — the rest is not judged", name, res["note"])
                break
            t0 = time.time()
            try:
                raw, usd = caller(prompt, jc)
                _json_from(raw)
            except Exception as e:  # noqa: BLE001 — a failed judge is reported, the other one still runs
                res["status"] = "partial" if res["errors"] else "skipped"
                res["note"] = f"error: {e}"[:300]
                log.error("judge %s batch %d: %s", name, i // cfg["batch"] + 1, e)
                break
            ledger.add(name, usd, note=f"{profile['locale']} {len(chunk)} segments")
            res["usd"] += usd
            _cache_put(state, key, raw)
            log.info("judge %s batch %d: %d segments, %.1fs, %.4f USD", name, i // cfg["batch"] + 1, len(chunk),
                     time.time() - t0, usd)
        else:
            log.info("judge %s batch %d: from cache", name, i // cfg["batch"] + 1)
        for r in _json_from(raw).get("results", []):
            sid = str(r.get("id", "")).strip()
            if sid in ids:
                res["errors"][sid] = [e for e in r.get("errors", []) if isinstance(e, dict)]
        for s in chunk:
            res["errors"].setdefault(s["id"], [])
    return res


def same_model(judge_model: str, author_model: str) -> bool:
    """«sonnet» judges a text of «claude-sonnet-5-5»? Same model. Opus judging a Sonnet text is another model."""
    j, a = judge_model.lower(), author_model.lower()
    if not j or not a:
        return False
    if j == a or j in a or a in j:
        return True
    tiers = ("opus", "sonnet", "haiku", "fable", "gpt-5.5", "gpt-5", "gemini")
    return any(t in j and t in a for t in tiers)


def decide(a: list[dict[str, Any]] | None, b: list[dict[str, Any]] | None) -> str:
    """pass | fix (minor only) | native (judges disagree, or one judge missing) | rewrite (both see major+)."""
    if a is None and b is None:
        return "unjudged"
    sa = a is not None and any(e.get("severity") in SEVERE for e in a)
    sb = b is not None and any(e.get("severity") in SEVERE for e in b)
    if a is None or b is None:
        return "native" if (sa or sb) else "one-judge"
    if sa and sb:
        return "rewrite"
    if sa or sb:
        return "native"
    return "fix" if (a or b) else "pass"


def mqm_score(errors: list[dict[str, Any]], words: int) -> float:
    """MQM penalty per 100 words (0 = clean)."""
    pen = sum(MQM_WEIGHT.get(e.get("severity", "minor"), 1) for e in errors)
    return round(100.0 * pen / max(words, 1), 2)
