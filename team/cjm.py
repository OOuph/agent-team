"""Player journeys (CJM) of a game product (owner 02.12: «нужно максимальное тестирование - составить все логичные CJM и
потом проверить их»).

Three duties, all off until `cycle.cjm.file` names the journeys file in the product's repository (e.g. `tests/e2e/cjm.json`):

1. The file is written from VISION by a role (`cycle.cjm.author`, default `game-designer`): when the file is missing, or
   VISION changed since the last request, the dispatcher puts one task for that role into the backlog (never two open).
2. Every journey names its e2e spec. A journey whose spec file is not in the repository is listed for the PO, who gives
   the developer a task to write it.
3. Once in `cycle.cjm.every_h` hours (inside `hours_utc`, when set) the dispatcher puts one task of type `cjm` for the
   tester: play every journey on the live site, on the phone and the desktop, with frames. Every journey that fails
   becomes a task in the backlog (state `cycle.cjm.fail_state`, default `proposed`: the PO takes it into work), one open
   task per journey.

The file (JSON):
    {"journeys": [{"id": "first-entry", "title": "First entry", "steps": [{"do": "...", "expect": "..."}],
                   "spec": "tests/e2e/cjm-first-entry.spec.ts", "devices": ["desktop", "mobile"]}]}
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("team.cjm")

# --- parameters -------------------------------------------------------------------------------------------------------
CJM_DEFAULTS: dict[str, Any] = {"file": "", "every_h": 24.0, "hours_utc": [], "author": "game-designer",
                                "devices": ["desktop", "mobile"], "fail_state": "proposed", "budget_usd": 0.0,
                                # 03.12 (ai-battles T-1390: 19 journeys did not fit one 1500 s run four times): at most this many
                                # journeys a run, the played ones kept on the task, half as many after a timeout, the PO's note in
                                # the prompt, a question to the PO after three failed runs; 0 = every journey in one run, as before
                                # new version (L-21): 6 — the parts are how every product plays its journeys; a failed
                                # journey is replayed at the head of the next part of the same check
                                "per_run": 6,
                                # 03.12 (ai-battles T-1466: a part of 4 journeys ran 680 s of e2e one after another, the next part
                                # hit the 1500 s limit; a live match lasts 3 minutes): `parallel` N > 0 = the dispatcher runs the
                                # specs of a part itself, N browsers at once against the deployed host, before the tester, who gets
                                # the results and only frames and judges; `part_s` S > 0 = a part takes journeys while their
                                # measured (else PRERUN_DEFAULT_S) spec time / N fits S — long journeys go one or two at a time
                                "parallel": 0, "part_s": 0,
                                # 04.12 (T-1469: an hour between two parts, waiting for the next cycle): `chain_parts` N > 1 = after
                                # a part that left journeys, the next runs at once in the same seat, up to N parts in one go
                                "chain_parts": 1}
CJM_AUTHORS = ("game-designer", "designer", "analyst", "po")
CJM_DEVICES = ("desktop", "mobile", "mobile-webkit")
CJM_FAIL_STATES = ("proposed", "ready")
MARK_FILE = "cjm-last.json"                 # products/<slug>/: vision hash asked for, last check, last failures
TASK_TYPE = "cjm"
AUTHOR_TITLE = "CJM: write the player journeys file from VISION"
CHECK_TITLE = "CJM check: play every player journey on the live site"   # no date: a date in a title trips the not_before guard
FAIL_TITLE = "CJM `{jid}` fails on the live site: {title}"
OPEN_STATES_EXCLUDED = ("done", "rejected", "measured", "accepted")   # a task in one of these no longer counts as open
MAX_JOURNEYS = 40
MAX_STEPS = 30
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,60}$")
_CRIT_RE = re.compile(r"^\s*`?([a-z0-9][a-z0-9._-]{0,60})`?\s*[:—-]")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


def _parse(v: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


# --- config -----------------------------------------------------------------------------------------------------------

def settings(raw_cycle: dict[str, Any] | None, own_cycle: dict[str, Any] | None, slug: str = "") -> dict[str, Any]:
    """`cycle.cjm`: team.yaml first, this product's block on top; a wrong value keeps the default with a WARNING."""
    out: dict[str, Any] = {k: (list(v) if isinstance(v, list) else v) for k, v in CJM_DEFAULTS.items()}
    for where, src in (("team.yaml", (raw_cycle or {}).get("cjm")), (f"{slug} product.yaml", (own_cycle or {}).get("cjm"))):
        if not isinstance(src, dict):
            continue
        f = src.get("file")
        if isinstance(f, str):
            out["file"] = f.strip()
        a = src.get("author")
        if a is not None:
            if a in CJM_AUTHORS:
                out["author"] = a
            else:
                log.warning("%s: cycle.cjm.author=%r is not one of %s — %s in use", where, a, CJM_AUTHORS, out["author"])
        s = src.get("fail_state")
        if s is not None:
            if s in CJM_FAIL_STATES:
                out["fail_state"] = s
            else:
                log.warning("%s: cycle.cjm.fail_state=%r is not one of %s — %s in use", where, s, CJM_FAIL_STATES, out["fail_state"])
        d = src.get("devices")
        if d is not None:
            if isinstance(d, list) and d and all(x in CJM_DEVICES for x in d):
                out["devices"] = list(dict.fromkeys(d))
            else:
                log.warning("%s: cycle.cjm.devices=%r is not a list of %s — %s in use", where, d, CJM_DEVICES, out["devices"])
        e = src.get("every_h")
        if e is not None:
            if isinstance(e, (int, float)) and not isinstance(e, bool) and 1 <= e <= 24 * 14:
                out["every_h"] = float(e)
            else:
                log.warning("%s: cycle.cjm.every_h=%r is not a number of hours in 1..336 — %s in use", where, e, out["every_h"])
        b = src.get("budget_usd")
        if b is not None:
            if isinstance(b, (int, float)) and not isinstance(b, bool) and 0 <= b <= 50:
                out["budget_usd"] = float(b)
            else:
                log.warning("%s: cycle.cjm.budget_usd=%r is not a number in 0..50 — %s in use", where, b, out["budget_usd"])
        n = src.get("per_run")
        if n is not None:
            if isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= MAX_JOURNEYS:
                out["per_run"] = n
            else:
                log.warning("%s: cycle.cjm.per_run=%r is not a whole number in 0..%d — %s in use", where, n, MAX_JOURNEYS, out["per_run"])
        for key, hi in (("parallel", 4), ("part_s", 1400), ("chain_parts", 20)):
            v = src.get(key)
            if v is not None:
                if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= hi:
                    out[key] = v
                else:
                    log.warning("%s: cycle.cjm.%s=%r is not a whole number in 0..%d — %s in use", where, key, v, hi, out[key])
        h = src.get("hours_utc")
        if h is not None:
            if isinstance(h, list) and (not h or (len(h) == 2 and all(isinstance(x, int) and not isinstance(x, bool) and 0 <= x <= 24 for x in h)
                                                  and h[0] % 24 != h[1] % 24)):
                out["hours_utc"] = list(h)
            else:
                log.warning("%s: cycle.cjm.hours_utc=%r is not [start, end] in hours 0..24 — %s in use", where, h, out["hours_utc"])
    return out


def in_hours(hours: list[int], now: datetime) -> bool:
    """[start, end) in UTC, across midnight when start > end; [] = any hour."""
    if not hours:
        return True
    a, b, h = hours[0] % 24, hours[1] % 24, now.hour
    return a <= h < b if a < b else (h >= a or h < b)


# --- the journeys file ------------------------------------------------------------------------------------------------

def load(path: Path) -> tuple[list[dict[str, Any]], str]:
    """The journeys of the file and an error text ("" when the file is good). A journey without an id or a title is
    dropped with the reason in the error; steps and devices are cut to what the schema allows."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [], "no file"
    except (OSError, ValueError) as exc:
        return [], f"unreadable: {exc}"[:300]
    items = data.get("journeys") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return [], "no `journeys` list"
    out: list[dict[str, Any]] = []
    bad: list[str] = []
    seen: set[str] = set()
    for i, j in enumerate(items[:MAX_JOURNEYS]):
        jid = str((j or {}).get("id") or "").strip() if isinstance(j, dict) else ""
        title = str(j.get("title") or "").strip() if isinstance(j, dict) else ""
        if not _ID_RE.match(jid) or not title or jid in seen:
            bad.append(f"#{i + 1} {jid or '?'}")
            continue
        seen.add(jid)
        steps = [{"do": str(s.get("do") or "")[:300], "expect": str(s.get("expect") or "")[:300]}
                 for s in (j.get("steps") or [])[:MAX_STEPS] if isinstance(s, dict)]
        devices = [d for d in (j.get("devices") or []) if d in CJM_DEVICES]
        out.append({"id": jid, "title": title[:120], "steps": steps, "spec": str(j.get("spec") or "").strip(), "devices": devices})
    err = (f"journeys dropped (no id, no title or a repeated id): {', '.join(bad)}" if bad else "")
    if len(items) > MAX_JOURNEYS:
        err = (err + "; " if err else "") + f"only the first {MAX_JOURNEYS} journeys are read"
    return out, err


def uncovered(checkout: Path, journeys: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Journeys whose e2e spec is not named or not in the checkout."""
    return [j for j in journeys if not j["spec"] or not (Path(checkout) / j["spec"]).is_file()]


def vision_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


# --- the mark ---------------------------------------------------------------------------------------------------------

def read_mark(product_dir: Path) -> dict[str, Any]:
    try:
        d = json.loads((Path(product_dir) / MARK_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def write_mark(product_dir: Path, mark: dict[str, Any]) -> None:
    p = Path(product_dir) / MARK_FILE
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(mark, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


# --- tasks ------------------------------------------------------------------------------------------------------------

def _open(store: Any, pred: Any) -> dict[str, Any] | None:
    for t in store.tasks():
        if t.get("state") not in OPEN_STATES_EXCLUDED and pred(t):
            return t
    return None


def tick(product: Any, store: Any, now: datetime | None = None, *, checkout: Path | None = None) -> list[str]:
    """One look per cycle: the author's task when the file is missing or VISION changed, the tester's check when due.
    Returns the ids of the tasks it created (logged and recorded as events)."""
    cfg = product.cjm_cfg
    if not cfg["file"]:
        return []
    now = now or _now()
    repo = Path(checkout or product.repo_dir)
    path = repo / cfg["file"]
    mark = read_mark(product.dir)
    made: list[str] = []
    vh = vision_hash(product.vision())
    journeys, err = load(path)
    exists = path.is_file()
    log.debug("%s: cjm tick — file %s exists=%s journeys=%d err=%r vision=%s asked=%s", product.slug, cfg["file"], exists,
              len(journeys), err, vh, mark.get("vision_asked"))
    if not exists and not repo.exists():
        log.info("%s: cjm — no repository checkout yet at %s, nothing to do", product.slug, repo)
        return []
    if exists and not err and "vision_asked" not in mark:
        mark["vision_asked"] = vh                 # first sight of a good file: it is taken as written for this VISION
    need = (not exists) or bool(err and not journeys) or mark.get("vision_asked") != vh
    if need and not _open(store, lambda t: t.get("title") == AUTHOR_TITLE):
        why = ("the file is missing" if not exists else f"the file is broken: {err}" if err and not journeys else "VISION changed since the file was written")
        t = store.create_task(
            title=AUTHOR_TITLE, type_="design", role=cfg["author"], state="ready", priority="P1", size="M",
            goal="Every logical player journey of VISION is written down with steps and expected results, and checked daily",
            problem=(f"`{cfg['file']}` holds the player journeys (CJM) the team tests every day; {why}. Owner 02.12: «нужно "
                     "максимальное тестирование - составить все логичные CJM и потом проверить их»."),
            scope=(f"Write `{cfg['file']}` from VISION.md and the game as it is: {{\"journeys\": [{{\"id\", \"title\", \"steps\": "
                   "[{\"do\", \"expect\"}], \"spec\": \"tests/e2e/cjm-<id>.spec.ts\", \"devices\": [\"desktop\", \"mobile\"]}]}. "
                   "Cover at least: first entry, garage, battle with bots, room with a friend, tower, cups, losing the car, "
                   "the phone, and every other path VISION promises (entry from CrazyGames once it is in VISION). Keep "
                   "existing ids; add, never silently drop, a journey. Each step's `expect` is something a tester can see."),
            acceptance=[f"`{cfg['file']}` exists, is valid JSON and every journey has an id, a title, steps with `expect` and a `spec` path",
                        "every path VISION promises to the player is a journey (list in the result which VISION line each covers)",
                        "existing journey ids are kept"],
            created_by="dispatcher", note=f"cjm: {why}")
        mark["vision_asked"] = vh
        made.append(t["id"])
        store.event("cjm.author_task", t["id"], "dispatcher", {"why": why, "file": cfg["file"]})
        log.info("%s: cjm — task %s for %s: %s", product.slug, t["id"], cfg["author"], why)
    last = _parse(mark.get("check_at"))
    due = journeys and (last is None or now - last >= timedelta(hours=cfg["every_h"])) and in_hours(cfg["hours_utc"], now)
    if due and not _open(store, lambda t: t.get("type") == TASK_TYPE):
        t = store.create_task(
            title=CHECK_TITLE, type_=TASK_TYPE, role="tester", state="ready", priority="P1", size="M",
            goal="Every player journey works on the live site, on the phone and the desktop",
            problem=f"Daily check ({now.strftime('%Y-%m-%d')}) of the player journeys in `{cfg['file']}` ({len(journeys)} journeys).",
            scope="Play every journey on the live site; one criterion per journey; frames of the phone and the desktop.",
            acceptance=[f"{j['id']}: {j['title']}" for j in journeys],
            budget_usd=cfg["budget_usd"] or None, created_by="dispatcher", note="cjm: daily check")
        mark["check_at"] = _iso(now)
        made.append(t["id"])
        store.event("cjm.check_task", t["id"], "dispatcher", {"journeys": len(journeys)})
        log.info("%s: cjm — check task %s, %d journeys", product.slug, t["id"], len(journeys))
    elif journeys and not due:
        log.debug("%s: cjm — check not due (last %s, every %.0f h, hours %s)", product.slug, mark.get("check_at"), cfg["every_h"], cfg["hours_utc"])
    write_mark(product.dir, mark)
    return made


# a criterion whose evidence says the journey was not played (ai-battles 03.12, T-1390: «Not run: the session budget was
# spent», «not run: paused») — with `per_run` such a journey waits for the next part instead of becoming a defect task
_NOT_PLAYED = re.compile(r"\bnot (?:run|played)\b|\bskipped\b|\bpaused\b", re.I)
# a pass that was not on the deployed host (ai-battles 03.12, T-1466: «The deployed host has no @live test for this spec.
# Local server of the same checkout: passed 4») proves the code, not the live site: «local», never «passed»
_LOCAL = re.compile(r"\blocal server\b|\bno @live\b|\blocalhost\b|\b127\.0\.0\.1\b|\bnot (?:on|against) the (?:deployed|live)\b", re.I)
PRERUN_DEFAULT_S = 300            # a journey's spec time on one device before it was ever measured
PRERUN_TIMEOUT_S = 900            # one spec on one device, the dispatcher's own run (a live match lasts 3 minutes)
LOCAL_MAX = 2                     # local-only results of one journey before it is reported as such and a @live spec task is filed
# L-21 (new version): a failure of the infrastructure, not of the site — the test hit its time limit, the test guest's limit,
# the network. It neither starts nor continues a series of failures: the journey waits for the next part, as an unplayed one
_INFRA_FAIL = re.compile(r"\btimed? ?out\b|\btimeout\b|exceeded \d+ ?m?s|guest (?:limit|quota)|limit of (?:the )?(?:test )?guest|rate.?limit|\b429\b|"
                         r"net::err_|econnreset|econnrefused|socket hang up|the dispatcher stopped it", re.I)


def infra_failure(evidence: str) -> bool:
    """True when the evidence of a failed journey says the infrastructure failed, not the site (L-21)."""
    return bool(_INFRA_FAIL.search(str(evidence or "")))
LIVE_SPEC_TITLE = "CJM `{jid}`: its spec needs a @live variant to be played on the live site"


def journey_results(report: dict[str, Any], journeys: list[dict[str, Any]], live: bool = True) -> dict[str, tuple[str, str]]:
    """{journey id: ("passed" | "failed" | "unplayed" | "local", evidence)}: a journey with no criterion of its own, or whose
    failed criterion says it was not run, is unplayed — not a failure of the site. A pass whose evidence says it ran on a
    local server, or any pass of a run that had no live host (`live` false), is «local»: not a pass of the live site."""
    by_id = {j["id"]: j for j in journeys}
    out: dict[str, tuple[str, str]] = {}
    for c in report.get("criteria") or []:
        m = _CRIT_RE.match(str(c.get("criterion") or ""))
        if not (m and m.group(1) in by_id):
            continue
        jid, ev = m.group(1), str(c.get("evidence") or "")
        if c.get("met"):
            state = "passed" if live and not _LOCAL.search(ev) else "local"
        elif _NOT_PLAYED.search(ev) or _NOT_PLAYED.search(str(c.get("criterion") or "")):
            state = "unplayed"
        else:
            state = "failed"
        prev = out.get(jid)
        rank = {"failed": 3, "local": 2, "unplayed": 1, "passed": 0}
        if not prev or rank[state] > rank[prev[0]]:
            out[jid] = (state, ev)
    for j in journeys:
        out.setdefault(j["id"], ("unplayed", "no criterion for this journey in the report: it was not played"))
    return out


def failed_journeys(report: dict[str, Any], journeys: list[dict[str, Any]]) -> list[tuple[dict[str, Any], str]]:
    """(journey, evidence) for every journey the report did not pass: a criterion `<id>: …` with met=false, or a journey
    with no criterion at all (not played is not passed)."""
    by_id = {j["id"]: j for j in journeys}
    seen: dict[str, tuple[bool, str]] = {}
    for c in report.get("criteria") or []:
        m = _CRIT_RE.match(str(c.get("criterion") or ""))
        if m and m.group(1) in by_id:
            ok, ev = bool(c.get("met")), str(c.get("evidence") or "")
            prev = seen.get(m.group(1))
            seen[m.group(1)] = (ok and (prev[0] if prev else True), ev if not ok else (prev[1] if prev else ev))
    out = []
    for j in journeys:
        ok, ev = seen.get(j["id"], (False, "no criterion for this journey in the report: it was not played"))
        if not ok:
            out.append((j, ev))
    return out


def file_live_specs(product: Any, store: Any, check: dict[str, Any], local: dict[str, str], journeys: list[dict[str, Any]]) -> list[str]:
    """A developer task for every journey played only on a local server (its spec has no @live variant): the check cannot
    say the live site works until it has one. One open task per journey; a repeat is an event on it."""
    made: list[str] = []
    for j in journeys:
        if j["id"] not in local:
            continue
        prefix = f"CJM `{j['id']}`: its spec needs a @live"
        old = _open(store, lambda t: str(t.get("title") or "").startswith(prefix))
        if old:
            store.event("cjm.local_repeat", old["id"], "dispatcher", {"check": check["id"], "evidence": local[j["id"]][:300]})
            continue
        t = store.create_task(
            title=LIVE_SPEC_TITLE.format(jid=j["id"])[:140], type_="feature", role="developer", state=product.cjm_cfg["fail_state"],
            priority="P1", size="S", goal="Every player journey works on the live site, on the phone and the desktop",
            problem=(f"The CJM check {check['id']} could play journey `{j['id']}` ({j['title']}) only on a local server: "
                     f"{local[j['id']]}"[:1200]),
            scope=f"Spec {j['spec'] or '(none yet)'}: a variant tagged @live that runs against the deployed host (base URL from the "
                  "environment), read-only for real players' data.",
            acceptance=[f"`team-play test --spec {j['spec'] or '<spec>'}` against the deployed host runs the @live variant and passes",
                        f"the next CJM check plays journey `{j['id']}` on the live site"],
            links=[check["id"]], created_by="dispatcher", note=f"cjm: local only in {check['id']}")
        made.append(t["id"])
        store.event("cjm.live_spec_task", t["id"], "dispatcher", {"check": check["id"], "journey": j["id"]})
        log.warning("%s: cjm — journey %s played only locally in %s → task %s", product.slug, j["id"], check["id"], t["id"])
    return made


def file_failures(product: Any, store: Any, check: dict[str, Any], report: dict[str, Any], journeys: list[dict[str, Any]],
                  skip: set[str] | None = None) -> list[str]:
    """A task in the backlog for every failed journey that has no open one; a repeat is an event on the open task.
    `skip`: journeys not failed but played only locally — they get a @live spec task instead (`file_live_specs`)."""
    cfg = product.cjm_cfg
    made: list[str] = []
    for j, ev in failed_journeys(report, journeys):
        if skip and j["id"] in skip:
            continue
        title = FAIL_TITLE.format(jid=j["id"], title=j["title"])[:140]
        prefix = f"CJM `{j['id']}` fails"
        old = _open(store, lambda t: str(t.get("title") or "").startswith(prefix))
        if old:
            store.event("cjm.fail_repeat", old["id"], "dispatcher", {"check": check["id"], "evidence": ev[:300]})
            log.info("%s: cjm — %s fails again, open task %s", product.slug, j["id"], old["id"])
            continue
        steps = "; ".join(f"{s['do']} → {s['expect']}" for s in j["steps"])[:900]
        t = store.create_task(
            title=title, type_="defect", role="developer", state=cfg["fail_state"], priority="P1", size="S",
            goal="Every player journey works on the live site, on the phone and the desktop",
            problem=f"The daily CJM check {check['id']} failed journey `{j['id']}` on the live site: {ev}"[:1200],
            scope=f"Journey `{j['id']}` ({j['title']}): {steps or 'see the journeys file'}. Spec: {j['spec'] or '(none yet)'}.",
            acceptance=[f"journey `{j['id']}` passes on {', '.join(j['devices'] or cfg['devices'])} on the live site",
                        f"the spec {j['spec'] or 'for this journey'} passes"],
            links=[check["id"]], created_by="dispatcher", note=f"cjm: failed in {check['id']}")
        made.append(t["id"])
        store.event("cjm.fail_task", t["id"], "dispatcher", {"check": check["id"], "journey": j["id"]})
        log.warning("%s: cjm — journey %s failed in %s → task %s", product.slug, j["id"], check["id"], t["id"])
    mark = read_mark(product.dir)
    mark["last_failed"] = [j["id"] for j, _ in failed_journeys(report, journeys)]
    mark["last_check_task"] = check["id"]
    write_mark(product.dir, mark)
    return made


# --- prompts ----------------------------------------------------------------------------------------------------------

def po_block(product: Any, checkout: Path | None = None) -> str:
    """What the PO sees: journeys that have no e2e spec yet (a developer task each), the last check's failures."""
    cfg = getattr(product, "cjm_cfg", None)
    if not cfg or not cfg["file"]:
        return ""
    repo = Path(checkout or product.repo_dir)
    journeys, err = load(repo / cfg["file"])
    if not journeys:
        return (f"# PLAYER JOURNEYS (CJM)\n`{cfg['file']}`: {err or 'empty'}. The dispatcher has given the {cfg['author']} a task "
                "to write it; nothing to do for you until it is merged.")
    miss = uncovered(repo, journeys)
    mark = read_mark(product.dir)
    lines = [f"# PLAYER JOURNEYS (CJM)\n`{cfg['file']}`: {len(journeys)} journeys, checked daily by the tester on the live site."]
    if miss:
        lines.append("Journeys without an e2e spec in the repository — give the developer one task per journey (type `quality`, "
                     "the spec file named in the journey, one Playwright test per step's `expect`, project desktop and mobile):")
        lines += [f"- `{j['id']}` {j['title']} → {j['spec'] or '(no spec path: name tests/e2e/cjm-' + j['id'] + '.spec.ts)'}" for j in miss]
    else:
        lines.append("Every journey has its e2e spec.")
    if mark.get("last_failed"):
        lines.append(f"Last check {mark.get('last_check_task', '?')} failed: {', '.join(mark['last_failed'])} (tasks are in the backlog).")
    return "\n".join(lines)


def po_note(task: dict[str, Any]) -> str:
    """The PO's last word on the check (a return to work, an answer): `per_run` puts it in the tester's prompt — ai-battles
    T-1390, «use the desktop frame only» never reached the run that followed it."""
    for h in reversed(task.get("history") or []):
        if h.get("actor") == "po" and str(h.get("note") or "").strip():
            return str(h["note"]).strip()[:800]
    return ""


def merged_report(played: dict[str, dict[str, Any]], journeys: list[dict[str, Any]]) -> dict[str, Any]:
    """One report from the parts: a criterion per played journey, as the tester would have written it in one run."""
    def word(x: dict[str, Any]) -> str:
        return "passed" if x.get("met") else "only on a local server, not on the live site" if x.get("local") else "failed"
    crit = [{"criterion": f"{j['id']}: {word(played[j['id']])} (part {played[j['id']].get('run', '?')})",
             "met": bool(played[j["id"]].get("met")), "evidence": str(played[j["id"]].get("evidence") or "")[:600]}
            for j in journeys if j["id"] in played]
    passed = sum(1 for j in journeys if played.get(j["id"], {}).get("met"))
    local = sum(1 for j in journeys if played.get(j["id"], {}).get("local"))
    return {"verdict": "pass" if passed == len(journeys) else "fail", "criteria": crit,
            "summary": f"{passed}/{len(journeys)} journeys passed on the live site" + (f", {local} only on a local server" if local else "")
                       + ", played in parts"}


def part_by_time(todo: list[dict[str, Any]], devices: list[str], durations: dict[str, dict[str, float]], parallel: int, part_s: int,
                 most: int) -> list[dict[str, Any]]:
    """`part_s`: the journeys of the next part, in order, while their spec time (measured per device, else
    PRERUN_DEFAULT_S) divided by the browsers at once fits `part_s`; at least one, at most `most`."""
    out: list[dict[str, Any]] = []
    total = 0.0
    for j in todo[:max(1, most)]:
        cost = sum(float((durations.get(j["id"]) or {}).get(d) or PRERUN_DEFAULT_S) for d in (j["devices"] or devices))
        if out and (total + cost) / max(1, parallel) > part_s:
            break
        out.append(j)
        total += cost
    return out


def prerun(journeys: list[dict[str, Any]], devices: list[str], *, checkout: Path, base_url: str, out_dir: Path, parallel: int,
           play_bin: str, env: dict[str, str], timeout_s: int = PRERUN_TIMEOUT_S) -> dict[str, list[dict[str, Any]]]:
    """`cycle.cjm.parallel`: every spec of the part on every device, `parallel` at once, against the deployed host only (no
    local fallback; the repository's one-run-per-host lock off for these live runs). {journey id: [{device, reason, rc,
    seconds, file, tail}]}; a journey without a spec in the checkout is left out (the tester walks it by screenshots)."""
    import concurrent.futures as cf
    import subprocess
    import time as _time
    items = [(j, d) for j in journeys if j["spec"] and (checkout / j["spec"]).is_file() for d in (j["devices"] or devices)]
    out: dict[str, list[dict[str, Any]]] = {}
    if not items:
        return out
    base_env = {**env, "TEAM_PLAY_CWD": str(checkout), "TEAM_PLAY_BASE_URL": base_url, "TEAM_PLAY_OUT": str(out_dir),
                "TEAM_PLAY_LOCAL_FALLBACK": "0", "E2E_HOST_LOCK": "off", "TEAM_PLAY_TIMEOUT_S": str(timeout_s)}

    def one(j: dict[str, Any], dev: str) -> dict[str, Any]:
        t0 = _time.time()
        f = out_dir / f"prerun-{j['id']}-{dev}.txt"
        try:
            r = subprocess.run(["nice", "-n", "5", play_bin, "test", "--spec", j["spec"], "--project", dev], cwd=str(checkout),
                               env=base_env, capture_output=True, text=True, timeout=timeout_s + 120)
            text, rc = (r.stdout or "") + ("\n" + r.stderr if r.stderr else ""), r.returncode
        except subprocess.TimeoutExpired as exc:
            text, rc = f"{exc.stdout or ''}\nthe dispatcher stopped it after {timeout_s + 120}s", 124
        except OSError as exc:
            text, rc = f"could not start team-play: {exc}", 2
        f.write_text(text, encoding="utf-8")
        m = re.findall(r"team-play: result (\w+)", text)
        sec = round(_time.time() - t0, 1)
        log.info("cjm prerun %s %s: rc=%s %s in %.0fs", j["id"], dev, rc, m[-1] if m else "?", sec)
        return {"device": dev, "rc": rc, "reason": m[-1] if m else ("stopped" if rc == 124 else "no_result"), "seconds": sec,
                "file": str(f), "tail": "\n".join(text.strip().splitlines()[-12:])[-1500:]}
    with cf.ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        futs = {pool.submit(one, j, d): j["id"] for j, d in items}
        for fu in cf.as_completed(futs):
            out.setdefault(futs[fu], []).append(fu.result())
    return out


def prerun_block(results: dict[str, list[dict[str, Any]]]) -> str:
    """What the tester reads instead of running the specs itself."""
    if not results:
        return ""
    lines = ["# SPECS THE DISPATCHER ALREADY RAN ON THE BASE URL (do not run them again)",
             "Each journey's spec ran against the deployed host, one browser per device, several journeys at once. Read the "
             "result and the tail below (the whole output is in the named file). passed → take the end frame per device and judge "
             "it; tests_failed or stopped → read the file, the journey fails unless the output shows the site was not at fault "
             "(say so); no_tests_live → the spec has no @live test: walk the journey by screenshots on the base URL."]
    for jid, rs in results.items():
        for r in sorted(rs, key=lambda x: x["device"]):
            lines.append(f"- `{jid}` {r['device']}: {r['reason']} (exit {r['rc']}, {r['seconds']:.0f} s) — `{r['file']}`\n"
                         + "\n".join("    " + ln for ln in r["tail"].splitlines()))
    return "\n".join(lines) + "\n\n"


def tester_prompt(product: Any, task: dict[str, Any], journeys: list[dict[str, Any]], *, base_url: str, local: bool, checkout: Path,
                  out_dir: Path, sha: str, part: str = "", note: str = "", pre: str = "") -> str:
    cfg = product.cjm_cfg
    jtxt = []
    for j in journeys:
        devs = j["devices"] or cfg["devices"]
        st = "\n".join(f"   {i + 1}. {s['do']} → expect: {s['expect']}" for i, s in enumerate(j["steps"])) or "   (no steps written)"
        have = bool(j["spec"]) and (checkout / j["spec"]).is_file()
        jtxt.append(f"- `{j['id']}` — {j['title']} — devices: {', '.join(devs)} — spec: "
                    + (f"`{j['spec']}`" if have else f"none in the checkout ({j['spec'] or 'not named'}): play it by screenshots") + "\n" + st)
    head = (f"# CJM CHECK {task['id']} — product `{product.slug}` — every player journey on the live site\n\n"
            + (f"# THIS PART\n{part}\n\n" if part else "") + (f"# THE PO'S NOTE ON THIS CHECK (follow it)\n{note}\n\n" if note else ""))
    return (head +
            f"Base URL: {base_url} — " + ("a local server of commit " + sha[:10] + " (no live host)" if local else "the deployed host") + ".\n"
            f"Checkout to read: `{checkout}`. Review folder: `{out_dir}`.\n\n"
            "# JOURNEYS\n" + "\n".join(jtxt) + "\n\n" + pre +
            "# HOW\n"
            "For every journey and every device it names:\n"
            "1. a journey with a spec (and no result above): `team-play test --spec <spec> --project <device>` (desktop | mobile | mobile-webkit); quote the line;\n"
            "2. a frame of where the journey ends: `team-play screenshot <url> --out <id>-<device>.png` — phone 360×740 (default), "
            "desktop `--width 1280 --height 720`; open every frame with Read and compare it with the steps' `expect`;\n"
            "3. a journey without a spec: walk its steps by screenshots and say in `limits` that the spec is missing.\n"
            "Only the base URL counts. Never start a local server: a spec with no @live test for the deployed host is played "
            "by screenshots on the base URL, and its evidence says so. A pass on a local server is not a pass of the live site "
            "(the dispatcher reads «local server» in the evidence as not passed).\n"
            "One criterion per journey, its text starting with the journey id and a colon (`first-entry: …`), `met` true only "
            "when every device passed; the evidence names the test line or the frame. A journey you could not play is "
            "`met: false` with the reason. Verdict: pass when every journey passed, fail when one did not, inconclusive only "
            "when the site could not be reached. Never change code; the dispatcher files a task for every failed journey.\n")
