"""Deputy owner: answers the questions roles address to the owner while the owner is away.

Why (owner 03.11, before a week unreachable: "в дороге я ничего не вижу, буду недоступен, надо автономию"): a question
to the owner puts its task into `waiting_owner`, and with nobody answering the task sits there for the whole pilot.
The deputy reads DEPUTY.md (the owner's written mandate: what may be decided in his absence, what is simply unavailable
until he is back, and the known answers), the product VISION and the question, and answers as the owner would — or
says "unavailable until <date>, proceed without it" so the PO closes or re-plans the task instead of waiting.

It never touches secrets, money, channels, accounts or VISION goals: those answers are always "unavailable", by mandate.
Runs inside phase_triage before the PO, for every open owner question older than ``deputy.after_h`` (team.yaml).
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import Product, Settings
from .store import DEPUTY_EPOCHS_MAX, Store, deputy_epochs_left, parse_ts

log = logging.getLogger("team.deputy")

# ------------------------------------------------------------------ parameters
OWNER_WORDS_DEFAULT = False       # `deputy.owner_words` (team.yaml, product.yaml overrides): true = the deputy reads what the owner
                                  # has put on record for this product and leaves to him a question about his own words (27.11)
VISION_CHARS = 9000               # without the switch: the first so many characters of VISION, as before
VISION_OWNER_CHARS = 60000        # with it: the sections whose heading names the owner, whole, up to this many characters …
VISION_REST_CHARS = 9000          # … and of the other sections this many
DECISIONS_FILE = "decisions.md"
DECISIONS_CHARS = 200_000         # L-25 (new version): the product's decisions.md whole — up to this many characters, the newest kept
OWNER_OBS_MAX = 20                # the newest observations written by the owner …
OWNER_OBS_CHARS = 700             # … this many characters of each
OWNER_SOURCES = ("owner",)        # `source` of an observation that is the owner's own word
OWNER_HEADING_RE = re.compile(r"владел|owner", re.I)
KIND_OWNER_ONLY = "owner_only"    # the deputy's answer that is no answer: the question stays open for the owner
MANDATE_FILE = "DEPUTY.md"
DEFAULT_AFTER_H = 1.0
RUN_CAP_USD = 1.0
MAX_TURNS = 4
MAX_QUESTIONS = 8


def settings(st: Settings) -> dict[str, Any]:
    return dict(st.raw.get("deputy") or {})


def mandate_file(st: Settings) -> Path:
    """`deputy.mandate_path` (the race: the owner's race mandate outside the repository), else DEPUTY.md in the root."""
    raw = str(settings(st).get("mandate_path") or "").strip()
    return Path(raw) if raw else st.root / MANDATE_FILE


def owner_away(st: Settings) -> bool:
    """`deputy.owner_away: true` (after the race, the plan session 09.12; the race profile): the owner does not answer at
    all — the deputy answers everything. A question is never left to the owner by the dispatcher (Н-1, С-5 send it back to
    the deputy with «choose yourself»), and a question the deputy still leaves him holds no task (it goes on, the PO is told)."""
    return settings(st).get("owner_away") is True


def enabled(st: Settings) -> bool:
    return bool(settings(st).get("enabled", False)) and mandate_file(st).exists()


def mandate(st: Settings) -> str:
    p = mandate_file(st)
    return p.read_text(encoding="utf-8") if p.exists() else ""


def due_questions(st: Settings, store: Store, now: datetime | None = None) -> list[dict[str, Any]]:
    """Open questions to the owner older than deputy.after_h (the owner gets that long to answer himself)."""
    now = now or datetime.now(timezone.utc)
    after = timedelta(hours=float(settings(st).get("after_h", DEFAULT_AFTER_H)))
    out = []
    for q in store.questions(["open"]):
        if q.get("deputy_left") or q.get("owner_only"):
            continue                              # the owner's alone: the deputy said so, or the dispatcher marked it (L-11)
        if q.get("to") != "owner" or q.get("from") == "onboarding":
            continue                              # onboarding (accounts, goals) is the owner's alone: no deputy answer
        spent = [tid for tid in q.get("blocks") or [] if (t := store.task(tid)) and not deputy_epochs_left(t)]
        if spent and owner_away(st):
            # 09.12: nobody else will answer — the deputy again, told that its answers did not move the task
            if not q.get("choose_yourself"):
                why = (f"your earlier answers returned {', '.join(spent)} to work {DEPUTY_EPOCHS_MAX} times and it stopped again: "
                       "choose a different way yourself — close it, narrow it or decide what it needs; the owner does not answer")
                store.mark_question(q["id"], {"choose_yourself": why})
                q = {**q, "choose_yourself": why}
                store.event("deputy.choose_yourself", q["id"], "dispatcher", {"why": "epochs", "tasks": spent})
            spent = []
        if spent:
            # Н-1: the deputy already reopened this task DEPUTY_EPOCHS_MAX times and it stopped again — the owner's now
            why = f"the deputy already returned {', '.join(spent)} to work {DEPUTY_EPOCHS_MAX} times; it waits for the owner"
            store.mark_question(q["id"], {"deputy_left": {"why": why}})
            store.event("deputy.epochs_spent", q["id"], "deputy", {"tasks": spent})
            log.info("%s: %s", q["id"], why)
            continue
        c = parse_ts(q.get("created"))
        if c and now - c >= after:
            out.append(q)
    return out[:MAX_QUESTIONS]


def owner_words(st: Settings, product: Product) -> bool:
    raw = (product.raw.get("deputy") or {}).get("owner_words", settings(st).get("owner_words", OWNER_WORDS_DEFAULT))
    return raw is True


def vision_for_deputy(text: str) -> str:
    """VISION with the owner's own sections first-class: a section whose `##` heading names the owner is kept whole (up to
    VISION_OWNER_CHARS in all), the other sections share VISION_REST_CHARS. 27.11, ai-battles: the VISION was 53 KB, the
    prompt carried its first 9000 characters, and the section «Машина по описанию создаётся всегда (владелец, 26–27.11)»
    — the very decision the question was about — began past character 30000."""
    parts = re.split(r"(?m)^(?=## )", text)
    own = [x for x in parts if OWNER_HEADING_RE.search(x.split("\n", 1)[0])]
    rest = [x for x in parts if x not in own]
    out_rest, left = [], VISION_REST_CHARS
    for x in rest:
        if left <= 0:
            out_rest.append(x.split("\n", 1)[0].rstrip() + "\n(section not shown here)\n")
            continue
        out_rest.append(x[:left] + ("\n(… cut)\n" if len(x) > left else ""))
        left -= len(x)
    out_own, left = [], VISION_OWNER_CHARS
    for x in own:
        if left <= 0:
            out_own.append(x.split("\n", 1)[0].rstrip() + "\n(section not shown here: over the size limit — a question about it is the owner's)\n")
            continue
        out_own.append(x[:left] + ("\n(… cut)\n" if len(x) > left else ""))
        left -= len(x)
    return ("### Sections that are the owner's direct words (binding; whole)\n" + ("".join(out_own) or "(none)\n")
            + "\n### The rest of VISION (shortened)\n" + "".join(out_rest))


def decisions_tail(product: Product) -> str:
    p = product.dir / DECISIONS_FILE
    if not p.exists():
        return ""
    text = p.read_text(encoding="utf-8", errors="replace")
    if len(text) <= DECISIONS_CHARS:
        return text
    tail = text[-DECISIONS_CHARS:]
    return "(… older decisions are not shown)\n" + tail[tail.find("\n") + 1:]


def owner_observations(store: Store) -> list[dict[str, Any]]:
    obs = [o for o in store.observations() if str(o.get("source") or "") in OWNER_SOURCES]
    obs.sort(key=lambda o: str(o.get("observed_at") or ""), reverse=True)
    return [{"id": o.get("id"), "at": o.get("observed_at"), "title": str(o.get("title") or "")[:200],
             "text": str(o.get("actual") or o.get("expected") or "")[:OWNER_OBS_CHARS]} for o in obs[:OWNER_OBS_MAX]]


def deputy_prompt(product: Product, store: Store, questions: list[dict[str, Any]], mandate_txt: str, owner: bool = False) -> str:
    qs = []
    for q in questions:
        t = store.task(str(q.get("task") or "")) if q.get("task") else None
        qs.append({"id": q["id"], "from": q.get("from"), "created": q.get("created"), "question": q.get("question"),
                   **({"options": list(q["options"])} if q.get("options") else {}),
                   **({"choose_yourself": str(q["choose_yourself"])} if q.get("choose_yourself") else {}),
                   "task": ({"id": t["id"], "title": t.get("title"), "state": t.get("state"), "role": t.get("role"),
                             "problem": str(t.get("problem") or "")[:400]} if t else None)})
    return (f"# DEPUTY OWNER — product `{product.slug}` ({product.site_base})\n\n"
            "The owner is away and unreachable. You answer the questions below in his place, strictly inside the mandate. "
            "An answer unblocks the task that asked; a 'not available' answer tells the PO to proceed without the thing or "
            "to close the task — never to keep waiting.\n\n"
            "## MANDATE (the owner's words; binding)\n" + mandate_txt +
            "\n\n## VISION of this product\n" + (vision_for_deputy(product.vision()) if owner else product.vision()[:VISION_CHARS]) +
            (("\n\n## DECISIONS THE OWNER PUT ON RECORD (the product's decisions.md, newest last; binding)\n" + (decisions_tail(product) or "(none)") +
              "\n\n## WHAT THE OWNER WROTE TO THE TEAM (his observations, newest first; binding)\n" +
              json.dumps(owner_observations(store), ensure_ascii=False, indent=1)) if owner else "") +
            "\n\n## QUESTIONS\n" + json.dumps(qs, ensure_ascii=False, indent=1) +
            "\n\n## RULES\n- One answer per question id, in the language of the question, 1–4 sentences, decisive.\n"
            "- A question with `options`: put exactly one of them, verbatim, into `decision` — that field is what is acted on; "
            "the answer text gives the reason.\n"
            "- `kind`: `decided` (you chose inside the mandate — say what and why in one clause), `unavailable` (secrets, money, "
            "accounts, channels, VISION goals, anything the mandate reserves — say it is not available until the owner is back "
            "and what to do meanwhile), `info` (the question only needed a fact you have).\n"
            "- Prefer the conservative option: the one that changes nothing public, costs nothing new and can be undone.\n"
            "- Never invent facts about accounts, repositories, tokens or data you cannot see; if unsure whether something "
            "exists, answer `unavailable` and tell the role to proceed as if it does not.\n"
            "- `not_before` only when the answer is 'wait until <moment>'.\n"
            "- A question with `choose_yourself`: nobody else will answer it — decide it now, in the way that line names.\n" +
            ("- `owner_only`: the question asks to CHANGE, RANK or INTERPRET the owner's own recorded words — a VISION section "
             "that is his, a line of decisions.md, one of his observations — or two of them against each other. You do not "
             "choose between the owner's words and you do not replace one of them «for now». Answer `owner_only` with one "
             "sentence naming the words in question; the question then stays open for the owner and its task waits. Before any "
             "`decided` answer, check it against the three blocks above: an answer that goes against a recorded decision is "
             "wrong even when it is the conservative option.\n" if owner else ""))


def apply(store: Store, res: dict[str, Any], questions: list[dict[str, Any]], owner_only: bool = True, away: bool = False) -> int:
    """`owner_only`: the prompt offered it (`deputy.owner_words`); not offered, such an answer is no answer — the question is
    asked again (С-5), told that leaving it to the owner is not available. `away` (`deputy.owner_away`): a question left to
    the owner holds no task — its tasks go on and the PO is told (09.12)."""
    ids = {q["id"] for q in questions}
    n = 0
    for a in res.get("answers") or []:
        qid = str(a.get("question_id") or "")
        if qid not in ids:
            continue
        if str(a.get("kind")) == KIND_OWNER_ONLY and not owner_only:
            # 09.12 (the third trial run of B, Q-0003): the card and the schema let the deputy leave a question to the owner
            # although the prompt did not offer it — with no owner words in the prompt it is not an answer: asked again
            why = ("leaving it to the owner is not available (the owner does not answer and his recorded words are not in your "
                   "prompt): decide it yourself, the conservative way, inside the mandate")
            try:
                store.mark_question(qid, {"choose_yourself": why, "owner_only_refused": str(a.get("answer") or "")[:300]})
            except FileNotFoundError:
                continue
            store.event("deputy.owner_only_refused", qid, "dispatcher", {"answer": str(a.get("answer") or "")[:200]})
            log.info("deputy: %s — owner_only not offered: asked again", qid)
            continue
        if str(a.get("kind")) == KIND_OWNER_ONLY:
            # not an answer: the question stays open and its task keeps waiting for the owner; the deputy is not asked again
            try:
                store.mark_question(qid, {"deputy_left": {"why": str(a.get("answer") or "").strip()[:600]}})
            except FileNotFoundError:
                continue
            store.event("deputy.left_to_owner", qid, "deputy", {"why": str(a.get("answer") or "")[:200]})
            log.info("deputy left %s to the owner: %s", qid, str(a.get("answer") or "")[:160])
            if away:
                release_left(store, qid)
            continue
        text = f"[{a.get('kind', 'decided')}] {str(a.get('answer') or '').strip()}"
        try:
            store.answer(qid, text, "deputy", not_before=a.get("not_before") or None, decision=a.get("decision") or None)
            n += 1
        except FileNotFoundError:
            continue
    return n


def release_left(store: Store, qid: str) -> list[str]:
    """`deputy.owner_away` (09.12): the question left to the owner stays open for the record, but holds no task — its tasks
    go back to work, the PO gets one line to give them an interim decision if they need one. Returns the released ids."""
    q = next((x for x in store.questions(["open"]) if x["id"] == qid), None)
    if not q:
        return []
    held = [tid for tid in q.get("blocks") or [] if (store.task(tid) or {}).get("state") in ("blocked", "waiting_owner")]
    store.mark_question(qid, {"blocks": [], "released": list(q.get("blocks") or [])})
    for tid in held:
        store.transition(tid, "ready", "dispatcher", f"{qid} stays for the owner, who does not answer: the task goes on (PO: an interim "
                         "decision if it needs one)", force=True)
    if q.get("blocks"):
        store.add_observation({"title": f"{qid} stays for the owner, who does not answer — {', '.join(q['blocks'])} go on"[:140],
                               "classification": "need_hypothesis", "source": "dispatcher", "url": "",
                               "actual": f"«{str(q.get('question') or '')[:240]}» — give the task(s) an interim decision if they need one.",
                               "fingerprint": f"left-released-{qid}"})
        store.event("deputy.left_released", qid, "dispatcher", {"tasks": held})
    return held


def run_for_product(cycle: Any) -> int:
    """Called from phase_triage. Returns the number of answers written."""
    st, store, p = cycle.st, cycle.store, cycle.p
    if settings(st).get("enabled") and not mandate_file(st).exists():
        log.warning("%s: the deputy is on but its mandate %s is missing — no deputy answers", p.slug, mandate_file(st))
    if not enabled(st) or getattr(cycle, "dry_run", False):
        return 0                              # dry-run (canary): no model run, and no "run failed" line to trip the canary check
    qs = due_questions(st, store)
    if not qs:
        return 0
    from .cycle import schema
    work = p.work_dir / cycle.cycle_id / "deputy"
    words = owner_words(st, p)
    prompt = deputy_prompt(p, store, qs, mandate(st), owner=words)
    sch = schema("deputy-answers")
    if not words:
        # 09.12: `owner_only` is offered only with the owner's words in the prompt — the schema says so too
        kind = sch["properties"]["answers"]["items"]["properties"]["kind"]
        kind["enum"] = [k for k in kind.get("enum") or [] if k != KIND_OWNER_ONLY]
    rr = cycle.role_run("deputy", prompt, "deputy-answers", cwd=work, label="deputy", cap=RUN_CAP_USD, allowed_tools=[], max_turns=MAX_TURNS,
                        schema_obj=sch)
    if rr is None or not (rr.ok and rr.structured):
        log.warning("%s: deputy run failed: %s", p.slug, rr.error if rr else "no run")
        return 0
    n = apply(store, rr.structured, qs, owner_only=words, away=owner_away(st))
    store.event("deputy.answered", p.slug, "deputy", {"questions": [q["id"] for q in qs], "answered": n})
    log.info("%s: deputy answered %d of %d owner questions", p.slug, n, len(qs))
    return n
