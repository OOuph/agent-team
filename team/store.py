"""The product store: tasks and questions as YAML files in git, claims and events in SQLite.

Files are the source of truth (anyone can read them, git keeps history); SQLite only holds leases and the event log.
State machine of a task (ТЗ v2 §4.2):
  proposed → ready → claimed → in_progress → review → accepted → released → measured → done
  side states: blocked (question id), waiting_owner, rejected, deferred
Every transition is appended to task["history"] with actor and note: that is the decision history of the pilot.
"""
from __future__ import annotations

import copy

import fcntl
import json
import logging
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from functools import wraps
from typing import Any, Callable, Iterable

import yaml

log = logging.getLogger("team.store")

TASK_STATES = ("proposed", "ready", "claimed", "in_progress", "review", "accepted", "released", "measured", "done",
               "blocked", "waiting_owner", "rejected", "deferred")
TERMINAL = ("done", "rejected")
# L-08 (new version): an epoch of a task is the stretch between two decisions on it. A decision is a move back to `ready`
# made by the PO, the owner or the operator (an answer to a question bound to the task, `team task move --to ready`, a
# dropped replan, a rolled-back split). Every count of failures reads the current epoch only.
EPOCH_DECIDERS = ("po", "owner", "operator")
# Н-1 (the second independent check of 07.12): the deputy answers questions to the owner in his place, so its answer that
# returns a task to `ready` opens an epoch too — without it `guard_runs` saw the same runs and blocked the task again at
# once, and the deputy answered every hour while the task never ran. It may do so this many times per task; then the
# deputy is not asked about the task again (`team/deputy.py`) and the task waits for the owner.
DEPUTY = "deputy"
DEPUTY_EPOCHS_MAX = 2
# L-10 (new version, audit А5): a task waits only on an open question with an addressee. `blocked` / `waiting_owner`
# without one opens a general question to the PO (WAIT_QUESTION_TO) instead of a silent stop; the next real question of
# the same task replaces it. A task leaves the wait only when no open question holds it; closing a task closes its questions.
WAIT_STATES = ("blocked", "waiting_owner")
WAIT_QUESTION_TO = "po"                   # … the owner when the task was put to `waiting_owner`
WAIT_QUESTION_TEXT = ("Task {tid} ({title}) stopped ({to}) with no question to anyone: «{note}». Decide: retry it, re-scope it, "
                      "give it to another role, or close it.")
QUESTION_CLOSED = "expired"               # the state of a question closed without an answer (its task closed, or a decision)
DECISIONS_FILE = "decisions.md"   # L-25: the owner's decisions of a product, one line per answer, newest last
EPOCH_FROM = ("blocked", "waiting_owner")
TASK_TYPES = ("feature", "defect", "quality", "research", "content", "marketing", "ops",
              "milestone", "design", "load", "cjm")   # owner 20.11: game profile — milestone (outside the hypothesis rule until M2), design (designer / game-designer), load (tester: N clients vs a threshold), cjm (tester: the daily check of the player journeys, team/cjm.py)
PRIORITIES = ("P0", "P1", "P2", "P3")
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "proposed": ("ready", "rejected", "deferred"),
    "ready": ("claimed", "deferred", "rejected", "blocked", "waiting_owner"),
    "claimed": ("in_progress", "ready"),
    "in_progress": ("review", "released", "blocked", "ready", "waiting_owner"),
    "review": ("accepted", "in_progress", "blocked"),
    "released": ("review", "accepted", "in_progress", "blocked"),
    "accepted": ("released", "measured", "done"),
    "measured": ("done",),
    "blocked": ("ready", "in_progress", "waiting_owner", "rejected", "deferred"),
    "waiting_owner": ("ready", "in_progress", "rejected", "deferred"),
    "deferred": ("ready", "rejected"),
    "done": (), "rejected": (),
}
QUESTION_STATES = ("open", "answered", "expired")
_ID = re.compile(r"^(T|Q|OBS|R)-(\d{4})")


REASK_TO_OWNER_AFTER = 2            # (was `cycle.escalation.reask_blocks`, always on since L-10): from this repeat of an answered question on, the new question goes to the owner
QUESTION_DEDUPE_H = 72


def _iso_hours_ago(h: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=h)).isoformat(timespec="seconds")


def _norm(s: Any) -> str:
    return " ".join(str(s or "").lower().replace("«", "").replace("»", "").replace("\"", "").split())


def pick_option(q: dict[str, Any], value: Any) -> str | None:
    """С-5: the option of the question `value` names exactly (case and quotes aside), else None."""
    v = _norm(value)
    return next((o for o in q.get("options") or [] if _norm(o) == v), None)


def decision_of(q: dict[str, Any] | None) -> str | None:
    """С-5 (the third check of 08.12): what an answer decided, for a question with `options`. The field `decision` (the
    deputy fills it; `team answer --decision`) wins; else an owner's text decides only when it STARTS with an option or one
    of its `aliases` («keep: …», «разрешаю, …»). Anything else is no decision — the caller asks again; words are never
    searched for inside the text («Do not allow» is not «allow»)."""
    if not q or not q.get("options"):
        return None
    if q.get("decision"):
        return pick_option(q, q["decision"])
    text = _norm(re.sub(r"^\s*\[[^\]]*\]\s*", "", str(q.get("answer") or "")))
    aliases = {o: [o] + list((q.get("aliases") or {}).get(o) or []) for o in q["options"]}
    hits = [o for o, names in aliases.items() for n in names if n and re.match(rf"{re.escape(_norm(n))}(?![\w-])", text)]
    return hits[0] if len(set(hits)) == 1 else None


def is_decider(actor: Any) -> bool:
    """True for the PO, the owner and the operator (their session names start with «owner» or «operator»)."""
    a = str(actor or "").strip().lower()
    return a in EPOCH_DECIDERS or a.startswith(("owner", "operator"))


def deputy_epochs_left(t: dict[str, Any] | None) -> int:
    """How many more epochs the deputy's answers may open on this task (Н-1)."""
    return max(0, DEPUTY_EPOCHS_MAX - int((t or {}).get("deputy_epochs") or 0))


def open_epoch(t: dict[str, Any], by: str, why: str = "") -> dict[str, Any]:
    """Start a new epoch of the task (L-08): writes `epoch: {n, at, by, why}` on the dict and returns it."""
    prev = t.get("epoch") or {}
    from . import rules                                   # L-03: did the epoch that ends now move the task?
    old = rules.epoch_results(t)
    moved = any(rules.progress(r, old[i - 1] if i else None) for i, r in enumerate(old))
    still = 0 if moved or not old else int(prev.get("still") or 0) + 1
    t["epoch"] = {"n": int(prev.get("n") or 0) + 1, "at": utcnow(), "by": str(by), "why": str(why or "")[:200], "still": still,
                  # how many results and history lines came before the decision: the epoch counts what comes after them
                  "results": len(t.get("results") or []), "history": len(t.get("history") or [])}
    # every count of the task belongs to its epoch (the independent check of 07.12, С-2: `attempts` blocked a task the PO
    # had returned after its first failure); the counts of rounds of decisions (`review_asks`, `review_returns`) stay
    for k in ("attempts", "crashes"):
        if t.get(k):
            t[k] = 0
    return t["epoch"]


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_ts(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


def _dump(obj: dict[str, Any]) -> str:
    return yaml.safe_dump(obj, sort_keys=False, allow_unicode=True, width=110)


SQLITE_TIMEOUT_S = 30          # a writer of another process (CLI, another connection) is waited for this long
STORE_LOCK_FILE = "store.lock"   # products/<slug>/store.lock: the flock half of `Store.lock`
STORE_LOCK_WAIT_LOG_S = 2.0    # a writer that waited longer than this for another process says so at INFO


class StoreLock:
    """`Store.lock`: one writer at a time — among the threads of a process (a re-entrant thread lock, as before) AND
    among processes (flock on products/<slug>/store.lock, owner 25.11). The cycle holds it for single writes and for
    short read-modify-write sections only (team/lanes.py invariants 4 and 8: never across a model run, a slot or the
    repository lock), so a writer of another process — `team obs`, `team task new|move`, `team ask|answer` typed by the
    operator while the product's cycle runs — waits milliseconds for it, not the whole cycle for the product lock.

    One object per store directory per process (`for_dir`): two `Store` instances of one product in one process share
    it, so a write through the second inside a section of the first re-enters instead of deadlocking on the flock."""

    _by_dir: dict[str, "StoreLock"] = {}
    _registry = threading.Lock()

    def __init__(self, path: Path):
        self.path = Path(path)
        self._threads = threading.RLock()
        self._depth = 0                       # how many times the owning thread holds it; guarded by `_threads`
        self._fh: Any = None

    @classmethod
    def for_dir(cls, product_dir: Path) -> "StoreLock":
        key = os.path.realpath(str(product_dir))
        with cls._registry:
            lk = cls._by_dir.get(key)
            if lk is None:
                lk = cls._by_dir[key] = cls(Path(key) / STORE_LOCK_FILE)
            return lk

    def acquire(self) -> bool:
        self._threads.acquire()
        if self._depth == 0:
            try:
                t0 = time.monotonic()
                if self._fh is None:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    self._fh = self.path.open("a+", encoding="utf-8")
                fcntl.flock(self._fh, fcntl.LOCK_EX)          # blocking: every holder is a short section without model runs
                waited = time.monotonic() - t0
                if waited >= STORE_LOCK_WAIT_LOG_S:
                    log.info("store lock %s: waited %.1fs for a writer of another process", self.path, waited)
            except BaseException:
                self._threads.release()
                raise
        self._depth += 1
        return True

    def release(self) -> None:
        self._depth -= 1
        if self._depth == 0 and self._fh is not None:
            try:
                fcntl.flock(self._fh, fcntl.LOCK_UN)
            except OSError as exc:                            # the description is closed below: the kernel drops the lock with it
                log.warning("store lock %s: unlock failed (%s); closing the file", self.path, exc)
                try:
                    self._fh.close()
                finally:
                    self._fh = None
        self._threads.release()

    def __enter__(self) -> "StoreLock":
        self.acquire()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.release()


def _locked(fn: Callable[..., Any]) -> Callable[..., Any]:
    """The method runs under `Store.lock`: one writer at a time, among the lanes of a cycle (team/lanes.py) and among
    processes (the operator's CLI beside a running cycle)."""
    @wraps(fn)
    def inner(self: "Store", *args: Any, **kwargs: Any) -> Any:
        with self.lock:
            return fn(self, *args, **kwargs)
    return inner


_FAST_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)      # libyaml when the package was built with it; the same safe types


def _parse(text: str, fast: bool) -> Any:
    return yaml.load(text, Loader=_FAST_LOADER) if fast else yaml.safe_load(text)     # noqa: S506 — both loaders are the safe ones


def _write(p: Path, obj: dict[str, Any]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(_dump(obj), encoding="utf-8")
    tmp.replace(p)


class Store:
    """One product's store rooted at products/<slug>/."""

    def __init__(self, product_dir: Path, db_path: Path | None = None):
        self.dir = Path(product_dir)
        for sub in ("backlog", "questions", "observations", "reviews", "digests", "metrics"):
            (self.dir / sub).mkdir(parents=True, exist_ok=True)
        self.db_path = db_path or (self.dir / "team.db")
        # `cycle.flow.fast_store`, set by the cycle: the C parser, and what was parsed is kept per file while the file's
        # time, size and inode stand (a write replaces the file, so all three change). Every caller gets its own copy.
        self.fast = False
        self._parsed: dict[str, tuple[tuple[int, int, int], Any]] = {}
        self._parsed_lock = threading.Lock()
        # Thread safety (parallel lanes of one cycle, team/lanes.py invariant 4): every writing method holds `lock`
        # (re-entrant: ask → transition → event), so taking an id and writing its file is one step and two lanes never
        # interleave inside a method; every thread has its own SQLite connection (`db`), so a lane may also read with
        # `store.db.execute(...)` directly. Code that reads a task, changes it and saves it while another thread may
        # touch the same task wraps the three steps in `with store.lock:`.
        # Since 25.11 the same lock also excludes the writers of OTHER processes (`StoreLock`: flock on store.lock).
        self.lock = StoreLock.for_dir(self.dir)
        self._local = threading.local()
        self._conns: list[sqlite3.Connection] = []
        self._conn_lock = threading.Lock()
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS claims(task_id TEXT PRIMARY KEY, role TEXT, run_id TEXT, lease_until REAL, claimed_at REAL);
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, kind TEXT, subject TEXT, actor TEXT,
                                              detail TEXT);
            CREATE TABLE IF NOT EXISTS spend(day TEXT, run_id TEXT, role TEXT, usd REAL, reported INTEGER, ts TEXT);
            CREATE TABLE IF NOT EXISTS cycles(cycle_id TEXT PRIMARY KEY, started TEXT, finished TEXT, phases TEXT, spent_usd REAL);
            CREATE TABLE IF NOT EXISTS posts(day TEXT, channel TEXT, post_id TEXT, url TEXT, task_id TEXT, ts TEXT);
            CREATE TABLE IF NOT EXISTS working(task_id TEXT PRIMARY KEY, lane TEXT, pid INTEGER, since TEXT);
            CREATE TABLE IF NOT EXISTS api_spend(ts TEXT, provider TEXT, endpoint TEXT, task_id TEXT, usd REAL,
                                                 balance_before REAL, detail TEXT);
        """)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(posts)")}
        if "text" not in cols:          # 03.11: the marketer's memory ("published in the last 7 days") needs the text that went out
            self.db.execute("ALTER TABLE posts ADD COLUMN text TEXT")
        self.db.commit()

    @property
    def db(self) -> sqlite3.Connection:
        """The calling thread's own connection to team.db (opened on first use, closed by `close` / `close_thread`)."""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            # check_same_thread=False only so that `close()` may close it from the main thread; it is never shared
            conn = sqlite3.connect(str(self.db_path), timeout=SQLITE_TIMEOUT_S, check_same_thread=False)
            with self._conn_lock:
                self._conns.append(conn)
            self._local.conn = conn
            log.debug("store %s: SQLite connection #%d for thread %s", self.dir.name, len(self._conns), threading.current_thread().name)
        return conn

    # ------------------------------------------------------------ ids and files

    def _next_id(self, prefix: str, sub: str) -> str:
        n = 0
        for p in (self.dir / sub).glob(f"{prefix}-*.yaml"):
            m = _ID.match(p.name)
            if m:
                n = max(n, int(m.group(2)))
        return f"{prefix}-{n + 1:04d}"

    def _path(self, kind: str, id_: str) -> Path:
        sub = {"T": "backlog", "Q": "questions", "OBS": "observations", "R": "reviews"}[kind]
        return self.dir / sub / f"{id_}.yaml"

    def _load_all(self, sub: str, states: set[str] | None = None) -> list[dict[str, Any]]:
        """Every record of `sub`, in the order of the file names. `states` (fast store only): the records in one of these
        states — the filter is applied before the copy is made, so a listing of the 50 ready tasks of 933 copies 50."""
        out = []
        for p in sorted((self.dir / sub).glob("*.yaml")):
            try:
                if not self.fast:
                    d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
                    if isinstance(d, dict) and d.get("id"):
                        out.append(d)
                    continue
                d = self._cached(p)
                if isinstance(d, dict) and d.get("id") and (states is None or d.get("state") in states):
                    out.append(copy.deepcopy(d))
            except yaml.YAMLError:
                log.warning("unreadable %s", p)
        return out

    def _cached(self, p: Path) -> Any:
        """The parsed file, read again only when the file changed. The caller copies it before handing it out."""
        try:
            st = p.stat()
        except OSError:
            return None
        sig = (st.st_mtime_ns, st.st_size, st.st_ino)
        key = str(p)
        with self._parsed_lock:
            hit = self._parsed.get(key)
        if hit is not None and hit[0] == sig:
            return hit[1]
        d = _parse(p.read_text(encoding="utf-8"), True) or {}
        with self._parsed_lock:
            self._parsed[key] = (sig, d)
        return d

    # ------------------------------------------------------------ events

    @_locked
    def event(self, kind: str, subject: str, actor: str, detail: dict[str, Any] | str | None = None) -> None:
        self.db.execute("INSERT INTO events(ts, kind, subject, actor, detail) VALUES(?,?,?,?,?)",
                        (utcnow(), kind, subject, actor, json.dumps(detail, ensure_ascii=False, default=str) if detail is not None else None))
        self.db.commit()
        log.info("event %s %s by %s %s", kind, subject, actor, (json.dumps(detail, ensure_ascii=False, default=str)[:200] if detail else ""))

    def events(self, since: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        q = "SELECT ts, kind, subject, actor, detail FROM events" + (" WHERE ts >= ?" if since else "") + " ORDER BY id DESC LIMIT ?"
        rows = self.db.execute(q, ((since, limit) if since else (limit,))).fetchall()
        return [{"ts": r[0], "kind": r[1], "subject": r[2], "actor": r[3], "detail": json.loads(r[4]) if r[4] else None} for r in rows]

    # ------------------------------------------------------------ spend

    @_locked
    def book_spend(self, run_id: str, role: str, usd: float, reported: bool) -> None:
        self.db.execute("INSERT INTO spend(day, run_id, role, usd, reported, ts) VALUES(?,?,?,?,?,?)",
                        (datetime.now(timezone.utc).strftime("%Y-%m-%d"), run_id, role, float(usd), int(reported), utcnow()))
        self.db.commit()

    @_locked
    def book_api_spend(self, provider: str, endpoint: str, task_id: str | None, usd: float, balance_before: float | None = None,
                       detail: str = "") -> None:
        """Money paid to an external data API (team/keywords.py, owner 28.11: DataForSEO) — not model spend, its own ledger."""
        self.db.execute("INSERT INTO api_spend(ts, provider, endpoint, task_id, usd, balance_before, detail) VALUES(?,?,?,?,?,?,?)",
                        (utcnow(), provider, endpoint, task_id, float(usd), balance_before, detail[:500]))
        self.db.commit()

    def api_spent(self, provider: str, task_id: str | None = None) -> float:
        q, args = "SELECT COALESCE(SUM(usd), 0) FROM api_spend WHERE provider=?", [provider]
        if task_id:
            q, args = q + " AND task_id=?", args + [task_id]
        return float(self.db.execute(q, args).fetchone()[0] or 0.0)

    def api_calls(self, provider: str) -> int:
        return int(self.db.execute("SELECT COUNT(*) FROM api_spend WHERE provider=?", (provider,)).fetchone()[0] or 0)

    def spent_by_cycle(self, cycle_id: str) -> float:
        """What the runs of one cycle spent: the rows of `spend` whose run id is `<cycle_id>-<label>`, whatever day they
        were booked on. A cycle that crosses midnight UTC has runs on both days (27.11: the difference of two
        `spent_today()` readings gave «$-345.13» for ai-battles 20261126T2350)."""
        esc = str(cycle_id).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        row = self.db.execute("SELECT COALESCE(SUM(usd), 0) FROM spend WHERE run_id LIKE ? ESCAPE '\\'", (esc + "-%",)).fetchone()
        return round(float(row[0] or 0.0), 6)

    def spent_today(self) -> float:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        r = self.db.execute("SELECT COALESCE(SUM(usd),0) FROM spend WHERE day=?", (day,)).fetchone()
        return float(r[0] or 0.0)

    def spent_by_day(self) -> dict[str, float]:
        return {r[0]: float(r[1]) for r in self.db.execute("SELECT day, SUM(usd) FROM spend GROUP BY day ORDER BY day")}

    # ------------------------------------------------------------ tasks

    def tasks(self, states: Iterable[str] | None = None) -> list[dict[str, Any]]:
        s = set(states) if states else None
        ts = self._load_all("backlog", s if self.fast else None)
        if s:
            ts = [t for t in ts if t.get("state") in s]
        return ts

    def task(self, task_id: str) -> dict[str, Any] | None:
        p = self._path("T", task_id)
        if self.fast:
            d = self._cached(p) if p.exists() else None
            return copy.deepcopy(d) if d else None
        return (yaml.safe_load(p.read_text(encoding="utf-8")) or None) if p.exists() else None

    @_locked
    def save_task(self, t: dict[str, Any]) -> Path:
        t["updated"] = utcnow()
        p = self._path("T", t["id"])
        _write(p, t)
        return p

    @_locked
    def create_task(self, *, title: str, type_: str, problem: str, scope: str, acceptance: list[str], goal: str,
                    created_by: str, priority: str = "P2", size: str = "S", negative_cases: list[str] | None = None,
                    observations: list[str] | None = None, role: str = "developer", state: str = "proposed",
                    budget_usd: float | None = None, links: list[str] | None = None, note: str = "", not_before: str | None = None,
                    plan: bool = False, depends_on: list[str] | None = None) -> dict[str, Any]:
        tid = self._next_id("T", "backlog")
        t = {"id": tid, "title": title[:140], "type": type_ if type_ in TASK_TYPES else "feature", "state": state,
             "priority": priority if priority in PRIORITIES else "P2", "size": size, "goal": goal, "role": role,
             "plan": bool(plan),            # marketer: write products/<slug>/marketing-plan.md instead of posts (accepted without a post)
             "problem": problem, "scope": scope, "acceptance": list(acceptance or []), "negative_cases": list(negative_cases or []),
             "observations": list(observations or []), "links": list(links or []), "budget_usd": budget_usd,
             "assignee_run": None, "review_fails": 0, "results": [], "created": utcnow(), "created_by": created_by, "not_before": not_before,
             "depends_on": list(depends_on or []),
             "history": [{"ts": utcnow(), "actor": created_by, "from": None, "to": state, "note": note[:500]}]}
        self.save_task(t)
        self.event("task.create", tid, created_by, {"title": t["title"], "state": state, "priority": t["priority"]})
        return t

    @_locked
    def transition(self, task_id: str, to: str, actor: str, note: str = "", force: bool = False, **fields: Any) -> dict[str, Any]:
        t = self.task(task_id)
        if t is None:
            raise KeyError(task_id)
        frm = t.get("state")
        if not force and to not in TRANSITIONS.get(frm, ()):
            raise ValueError(f"{task_id}: {frm} → {to} is not allowed")
        if frm in WAIT_STATES and to in ("ready", "in_progress"):
            held = self._holders(task_id)
            if held and not self._decide_holders(task_id, held, actor, note):
                # L-10 / F-04: an open question to someone above the actor still holds the task — it stays where it is
                self.event("task.still_waiting", task_id, actor, {"to": to, "questions": [q["id"] for q in held], "note": note[:200]})
                log.info("%s stays %s: %s still open (move to %s by %s refused)", task_id, frm, ", ".join(q["id"] for q in held), to, actor)
                return t
        t["state"] = to
        for k, v in fields.items():
            t[k] = v
        if to == "ready" and frm in EPOCH_FROM and is_decider(actor):
            open_epoch(t, actor, note)
        elif to == "ready" and frm in EPOCH_FROM and str(actor) == DEPUTY and deputy_epochs_left(t):
            open_epoch(t, actor, note)
            t["deputy_epochs"] = int(t.get("deputy_epochs") or 0) + 1
        if to in ("accepted", "measured", "done") and is_decider(actor) and (t.get("check") or {}).get("verdict") == "fail" and "check" not in fields:
            # L-06: the PO, the owner or the operator closing a task whose check failed is a decision on it — the failure is answered
            t["check"] = {"verdict": "pass", "by": str(actor), "sha": str(t.get("released_sha") or ""), "why": "closed by a decision"}
        t.setdefault("history", []).append({"ts": utcnow(), "actor": actor, "from": frm, "to": to, "note": note[:500]})
        self.save_task(t)
        self.event("task.transition", task_id, actor, {"from": frm, "to": to, "note": note[:200]})
        if to in TERMINAL or to in ("ready", "blocked", "waiting_owner", "deferred"):
            self.release(task_id)
        if to in TERMINAL:
            self._close_questions_of(task_id, f"task {task_id} closed ({to}) by {actor}")        # F-09
        elif to in WAIT_STATES and not self._holders(task_id):
            # F-05: a wait with no question and no addressee — a general question to the PO, bound to the task
            q = self.ask(from_=str(actor), to="owner" if to == "waiting_owner" else WAIT_QUESTION_TO, blocks=[task_id], question=WAIT_QUESTION_TEXT.format(
                tid=task_id, title=str(t.get("title") or "")[:100], to=to, note=" ".join(note.split())[:400] or "no reason given"))
            self.mark_question(q["id"], {"auto_wait": True, "task": task_id})
            t = self.task(task_id) or t
        return t

    # ------------------------------------------------------------ L-10: what holds a task

    def _holders(self, task_id: str) -> list[dict[str, Any]]:
        """The open questions the task waits on (it is in their `blocks`)."""
        return [q for q in self.questions(["open"]) if task_id in (q.get("blocks") or [])]

    def _decide_holders(self, task_id: str, held: list[dict[str, Any]], actor: str, note: str) -> bool:
        """A move out of the wait while questions hold the task: the owner and the operator decide over any of them, the PO
        over its own; a decided question is closed («decided by …»). False = a question above the actor is still open."""
        a = str(actor or "").strip().lower()
        top = a.startswith(("owner", "operator"))
        mine = [q for q in held if top or (a == "po" and q.get("to") == "po") or q.get("auto_wait")]
        if len(mine) < len(held):
            return False
        for q in mine:
            self._close_question(q, f"decided by {actor}: {' '.join(note.split())[:200]}")
        return True

    def _close_question(self, q: dict[str, Any], why: str) -> None:
        p = self._path("Q", q["id"])
        cur = yaml.safe_load(p.read_text(encoding="utf-8"))
        cur.update({"state": QUESTION_CLOSED, "closed_because": why[:300], "closed": utcnow()})
        _write(p, cur)
        self.event("question.closed", q["id"], "dispatcher", {"why": why[:200]})

    def _close_questions_of(self, task_id: str, why: str) -> None:
        """F-09: the task is closed — a question that held only it closes with it; a shared one lets it go."""
        for q in self._holders(task_id):
            rest = [b for b in q.get("blocks") or [] if b != task_id]
            if rest:
                self.mark_question(q["id"], {"blocks": rest})
            else:
                self._close_question(q, why)

    @_locked
    def add_result(self, task_id: str, result: dict[str, Any]) -> None:
        t = self.task(task_id)
        if t is None:
            return
        result = {**result, "at": result.get("at") or utcnow()}       # L-08: a result is counted inside the epoch it came in
        t.setdefault("results", []).append(result)
        self.save_task(t)

    # ------------------------------------------------------------ claims (leases)

    @_locked
    def claim(self, task_id: str, role: str, run_id: str, lease_s: int = 7200) -> bool:
        """Atomic: only one live lease per task. Returns False when another run holds it (never retry the same cycle)."""
        now = time.time()
        cur = self.db.execute("SELECT run_id, lease_until FROM claims WHERE task_id=?", (task_id,)).fetchone()
        if cur and cur[1] > now and cur[0] != run_id:
            return False
        self.db.execute("INSERT OR REPLACE INTO claims(task_id, role, run_id, lease_until, claimed_at) VALUES(?,?,?,?,?)",
                        (task_id, role, run_id, now + lease_s, now))
        self.db.commit()
        return True

    @_locked
    def heartbeat(self, task_id: str, run_id: str, lease_s: int = 7200) -> None:
        self.db.execute("UPDATE claims SET lease_until=? WHERE task_id=? AND run_id=?", (time.time() + lease_s, task_id, run_id))
        self.db.commit()

    @_locked
    def release(self, task_id: str) -> None:
        self.db.execute("DELETE FROM claims WHERE task_id=?", (task_id,))
        self.db.commit()

    def stale_claims(self) -> list[dict[str, Any]]:
        now = time.time()
        return [{"task_id": r[0], "role": r[1], "run_id": r[2]} for r in
                self.db.execute("SELECT task_id, role, run_id FROM claims WHERE lease_until < ?", (now,))]

    # ------------------------------------------------------------ tasks in a lane of the running cycle

    # team/lanes.py invariant 2 («one lane per task») made visible to other processes: a lane keeps its own copy of the
    # task for the length of its run and writes it back, so a `team task move` of that task from outside would be lost
    # or would break the lane. The cycle marks the task here while a lane works on it; the CLI looks before it moves.

    @_locked
    def mark_working(self, task_id: str, lane: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO working(task_id, lane, pid, since) VALUES(?,?,?,?)", (task_id, lane or "main", os.getpid(), utcnow()))
        self.db.commit()

    @_locked
    def unmark_working(self, task_id: str) -> None:
        self.db.execute("DELETE FROM working WHERE task_id=?", (task_id,))
        self.db.commit()

    @_locked
    def clear_working(self) -> int:
        """Forget every mark: called by a starting cycle, which holds the product lock — whatever is marked then was
        left by a cycle that died. Returns how many marks there were."""
        n = int(self.db.execute("SELECT COUNT(*) FROM working").fetchone()[0])
        if n:
            self.db.execute("DELETE FROM working")
            self.db.commit()
            log.warning("store %s: %d task mark(s) of a cycle that did not finish were cleared", self.dir.name, n)
        return n

    def working_lane(self, task_id: str) -> str | None:
        """The lane of the running cycle that works on the task right now, or None."""
        r = self.db.execute("SELECT lane FROM working WHERE task_id=?", (task_id,)).fetchone()
        return str(r[0]) if r else None

    # ------------------------------------------------------------ questions

    def questions(self, states: Iterable[str] | None = None) -> list[dict[str, Any]]:
        qs = self._load_all("questions")
        if states:
            s = set(states)
            qs = [q for q in qs if q.get("state") in s]
        return qs

    @_locked
    def ask(self, *, from_: str, to: str, question: str, task_id: str | None = None, options: list[str] | None = None,
            blocks: list[str] | None = None) -> dict[str, Any]:
        norm = " ".join(question.lower().split())[:300]
        bound = set(blocks or []) | ({task_id} if task_id else set())
        if bound:
            for prev in self.questions(["open"]):
                if prev.get("auto_wait") and bound & set(prev.get("blocks") or []):
                    # L-10: the general question of a silent stop gives way to the real question of the task; it no longer
                    # holds the task (`task` keeps where it came from)
                    self._close_question(prev, f"replaced by a question from {from_}")
                    self.mark_question(prev["id"], {"blocks": []})
            # T-0091: a repeated block of the same task links to its still-open question instead of opening a second one
            for prev in self.questions(["open"]):
                if prev.get("to") == to and task_id in (prev.get("blocks") or []):
                    self.event("question.repeat", prev["id"], from_, {"to": to, "question": question[:200], "task": task_id})
                    try:
                        self.transition(task_id, "waiting_owner" if to == "owner" else "blocked", from_, f"question {prev['id']} (repeat)", blocked_by=prev["id"])
                    except ValueError:
                        pass
                    return prev
        for prev in self.questions(["open", "answered"]):
            if prev.get("to") == to and " ".join(str(prev.get("question", "")).lower().split())[:300] == norm \
                    and str(prev.get("created") or "") >= _iso_hours_ago(QUESTION_DEDUPE_H):
                if prev.get("state") == "answered" and task_id:
                    # the lifecycle table's F-02 (28.11): the role asks again what was answered — the answer did not help.
                    # Returning the answered question left the task unblocked and it ran again every cycle, with no end
                    again = self._asked_again(task_id, prev, from_, to, question)
                    if again is not None:
                        return again
                self.event("question.repeat", prev["id"], from_, {"to": to, "question": question[:200]})
                if task_id and prev.get("state") == "open" and task_id not in (prev.get("blocks") or []):
                    # F-03: the same open question asked by another task holds that task too; the answer moves both
                    prev = self.mark_question(prev["id"], {"blocks": list(prev.get("blocks") or []) + [task_id]})
                if task_id and prev.get("state") == "open":
                    try:
                        self.transition(task_id, "waiting_owner" if to == "owner" else "blocked", from_, f"question {prev['id']} (repeat)", blocked_by=prev["id"])
                    except ValueError:
                        pass
                return prev
        qid = self._next_id("Q", "questions")
        q = {"id": qid, "from": from_, "to": to, "task": task_id, "question": question[:1500], "options": list(options or []),
             "blocks": list(blocks or ([task_id] if task_id else [])), "state": "open", "answer": None, "answered_by": None,
             "created": utcnow(), "answered": None}
        _write(self._path("Q", qid), q)
        self.event("question.open", qid, from_, {"to": to, "task": task_id, "question": question[:200]})
        if task_id:
            try:
                self.transition(task_id, "waiting_owner" if to == "owner" else "blocked", from_, f"question {qid}", blocked_by=qid)
            except ValueError:
                pass
        return q

    def _asked_again(self, task_id: str, prev: dict[str, Any], from_: str, to: str, question: str) -> dict[str, Any] | None:
        """(L-10: always, the switch `reask_blocks` is gone) a question the task repeats after it was answered becomes a NEW question that
        blocks the task — to the same addressee the first time, to the owner from the second (REASK_TO_OWNER_AFTER)."""
        t = self.task(task_id)
        if t is None:
            return None
        n = int((t.get("asked_again") or {}).get(prev["id"], 0)) + 1
        t.setdefault("asked_again", {})[prev["id"]] = n
        self.save_task(t)
        whom = "owner" if n >= REASK_TO_OWNER_AFTER and to != "owner" else to
        text = (f"Task {task_id} asks again (time {n}) what {prev['id']} answered: «{' '.join(str(prev.get('answer') or '').split())[:300]}». "
                f"The answer did not unblock it. Say what is missing in other words, re-scope the task, or close it. The question: {question}")
        self.event("question.asked_again", prev["id"], from_, {"task": task_id, "times": n, "to": whom})
        return self.ask(from_=from_, to=whom, question=text, task_id=task_id, blocks=[task_id])

    @_locked
    def mark_question(self, qid: str, fields: dict[str, Any]) -> dict[str, Any]:
        """Set fields of a question (e.g. `told`: when its line went to the owner's channel)."""
        p = self._path("Q", qid)
        q = yaml.safe_load(p.read_text(encoding="utf-8"))
        q.update(fields)
        _write(p, q)
        return q

    @_locked
    def hold_task(self, task_id: str, by: str, note: str = "") -> dict[str, Any]:
        """The operator takes a task (`team task <product> take`): `held_by`, a line in its history, an event. The state
        does not change; with `cycle.escalation.operator_hold` the cycle leaves a held task alone."""
        t = self.task(task_id)
        if t is None:
            raise KeyError(task_id)
        t.update({"held_by": by, "held_at": utcnow(), "held_note": note[:300]})
        t.setdefault("history", []).append({"ts": utcnow(), "actor": by, "from": t.get("state"), "to": t.get("state"),
                                            "note": f"taken by {by}: the cycle leaves it alone" + (f" — {note[:200]}" if note else "")})
        self.save_task(t)
        self.event("task.held", task_id, by, {"note": note[:200], "state": t.get("state")})
        return t

    @_locked
    def give_task(self, task_id: str, by: str, note: str = "") -> dict[str, Any]:
        """The operator gives a taken task back (`team task <product> give`)."""
        t = self.task(task_id)
        if t is None:
            raise KeyError(task_id)
        was = t.pop("held_by", None)
        t.pop("held_at", None); t.pop("held_note", None)
        t.setdefault("history", []).append({"ts": utcnow(), "actor": by, "from": t.get("state"), "to": t.get("state"),
                                            "note": f"given back by {by} (was held by {was or 'nobody'})" + (f" — {note[:200]}" if note else "")})
        self.save_task(t)
        self.event("task.given", task_id, by, {"note": note[:200], "state": t.get("state"), "was_held_by": was})
        return t

    def record_decision(self, q: dict[str, Any]) -> None:
        """L-25 (new version): every answer of the owner is a line of the product's decisions.md — the one file of the
        owner's decisions that goes whole into the prompts of the PO and of the deputy."""
        path = self.dir / DECISIONS_FILE
        task = f" ({q['task']})" if q.get("task") else ""
        line = (f"- {str(q.get('answered') or utcnow())[:16].replace('T', ' ')} UTC, {q.get('id')}{task}: "
                f"«{' '.join(str(q.get('question') or '').split())[:400]}» → {' '.join(str(q.get('answer') or '').split())[:1200]}\n")
        try:
            if not path.exists():
                path.write_text("# Решения владельца\n\n", encoding="utf-8")
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line)
        except OSError as exc:
            log.warning("decisions.md: %s not recorded: %s", q.get("id"), exc)

    @_locked
    def answer(self, qid: str, answer: str, by: str, not_before: str | None = None, decision: str | None = None) -> dict[str, Any]:
        """Answer a question; blocked tasks return to ready. `not_before` (ISO UTC) keeps them from restarting before
        that moment — the fix for 'dated post → blocked → answered → restarted an hour later → blocked again'."""
        p = self._path("Q", qid)
        q = yaml.safe_load(p.read_text(encoding="utf-8"))
        prev: dict[str, Any] | None = None
        if q.get("state") == "answered" and q.get("answer"):
            # 02.12, ai-battles Q-0431: the owner's answer of 09:50 went over the PO's of 09:47 without a trace. The new
            # answer still wins (as before); the old one is kept and the overwrite is said
            prev = {"answer": q.get("answer"), "by": q.get("answered_by"), "answered": q.get("answered")}
            q.setdefault("previous_answers", []).append(prev)
            self.event("question.reanswer", qid, by, {"was_by": prev["by"], "was_at": prev["answered"], "was": str(prev["answer"])[:200]})
            log.warning("%s was already answered by %s at %s — that answer is overwritten by %s (kept in previous_answers)",
                        qid, prev["by"], prev["answered"], by)
        q.update({"state": "answered", "answer": answer[:3000], "answered_by": by, "answered": utcnow()})
        picked = pick_option(q, decision) if decision else None
        if picked or q.get("decision"):
            q["decision"] = picked                        # С-5: the answer's decision, one of the question's options (or none)
        _write(p, q)
        if str(by).strip().lower() == "owner" or str(by).strip().lower().startswith("owner"):
            self.record_decision(q)
        self.event("question.answer", qid, by, {"answer": answer[:200], "not_before": not_before})
        norm = " ".join(str(q.get("question", "")).lower().split())[:300]
        for tid in q.get("blocks") or []:
            t = self.task(tid)
            if t and t.get("state") in ("blocked", "waiting_owner"):
                same = [o for o in self.questions() if tid in (o.get("blocks") or [])
                        and " ".join(str(o.get("question", "")).lower().split())[:300] == norm]
                if by != "owner" and not not_before and len(same) >= 2:
                    # blocked twice on the same question: an automatic answer does not restart it a third time — and the task
                    # does not stand with an answered question either (F-14): the owner gets it, bound to the task
                    self.event("task.restart_suppressed", tid, by, {"question": qid, "times": len(same)})
                    if not self._holders(tid):
                        self.ask(from_="dispatcher", to="owner", blocks=[tid], question=(
                            f"Task {tid} asked the same question {len(same)} times and the answers did not move it: "
                            f"«{' '.join(str(q.get('question') or '').split())[:300]}». Last answer ({by}): «{answer[:300]}». "
                            "Say what is missing, re-scope the task, or close it."))
                        if (self.task(tid) or {}).get("state") == "blocked":
                            self.transition(tid, "waiting_owner", "dispatcher", f"the same question {len(same)} times: the owner's", force=True)
                    continue
                others = [o for o in self._holders(tid) if o["id"] != qid]
                if others:
                    # F-04: another open question still holds the task — this answer is noted, the task waits for the rest
                    self.event("task.still_waiting", tid, by, {"answered": qid, "questions": [o["id"] for o in others]})
                    self.save_task({**t, "blocked_by": others[0]["id"]})
                    want = "waiting_owner" if any(o.get("to") == "owner" for o in others) else "blocked"
                    if t.get("state") != want:     # the wait follows whom the task still waits for
                        self.transition(tid, want, "dispatcher", f"answered {qid}; still waits for {', '.join(o['id'] for o in others)}", force=True)
                    continue
                fields = {"blocked_by": None}
                if not_before:
                    fields["not_before"] = not_before
                self.transition(tid, "ready", by, f"answered {qid}" + (f"; not before {not_before}" if not_before else ""), **fields)
        return {**q, "overwritten": prev} if prev else q     # `overwritten`: for the caller to say; not written to the file

    # ------------------------------------------------------------ observations and reviews

    @_locked
    def mark_question(self, qid: str, fields: dict[str, Any]) -> dict[str, Any]:
        """Write extra fields on a question without answering it (the deputy's «this one is the owner's»)."""
        p = self._path("Q", qid)
        q = yaml.safe_load(p.read_text(encoding="utf-8"))
        q.update(fields)
        _write(p, q)
        return q

    def observations(self, status: str | None = None) -> list[dict[str, Any]]:
        obs = self._load_all("observations")
        return [o for o in obs if o.get("status") == status] if status else obs

    @_locked
    def add_observation(self, card: dict[str, Any]) -> dict[str, Any]:
        """Dedup by fingerprint: a repeat of a live card is appended to it, not duplicated."""
        fp = card.get("fingerprint")
        if fp:
            for o in self.observations():
                if o.get("fingerprint") == fp and o.get("status") != "archived":
                    o.setdefault("repeats", []).append({"observed_at": utcnow(), "run_id": card.get("run_id")})
                    o["repeat_count"] = len(o["repeats"])
                    o["last_seen"] = utcnow()
                    _write(self._path("OBS", o["id"]), o)
                    return o
        oid = self._next_id("OBS", "observations")
        card = {"id": oid, "status": "new", "observed_at": utcnow(), **card}
        _write(self._path("OBS", oid), card)
        self.event("observation.new", oid, str(card.get("source", "?")), {"title": card.get("title", "")[:140],
                                                                          "classification": card.get("classification")})
        return card

    @_locked
    def update_observation(self, oid: str, **fields: Any) -> None:
        p = self._path("OBS", oid)
        if not p.exists():
            return
        o = yaml.safe_load(p.read_text(encoding="utf-8"))
        o.update(fields)
        _write(p, o)

    @_locked
    def add_review(self, task_id: str, verdict: dict[str, Any], run_id: str) -> dict[str, Any]:
        rid = self._next_id("R", "reviews")
        r = {"id": rid, "task": task_id, "run_id": run_id, "created": utcnow(), **verdict}
        _write(self._path("R", rid), r)
        self.event("review", task_id, "reviewer", {"id": rid, "verdict": verdict.get("verdict"),
                                                   **({"reason": verdict["inconclusive_reason"]} if verdict.get("inconclusive_reason") else
                                                      {"reason": verdict["fail_reason"]} if verdict.get("fail_reason") else {})})
        return r

    # ------------------------------------------------------------ posts

    def posts_today(self, channel: str) -> int:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        return int(self.db.execute("SELECT COUNT(*) FROM posts WHERE day=? AND channel=?", (day, channel)).fetchone()[0])

    def posts_last_days(self, channel: str, days: int = 7) -> int:
        """Posts on `channel` in the last `days` calendar days, today included (the weekly cap's window)."""
        since = (datetime.now(timezone.utc) - timedelta(days=days - 1)).strftime("%Y-%m-%d")
        return int(self.db.execute("SELECT COUNT(*) FROM posts WHERE day>=? AND channel=?", (since, channel)).fetchone()[0])

    @_locked
    def record_post(self, channel: str, post_id: str, url: str, task_id: str | None, text: str | None = None) -> None:
        self.db.execute("INSERT INTO posts(day, channel, post_id, url, task_id, ts, text) VALUES(?,?,?,?,?,?,?)",
                        (datetime.now(timezone.utc).strftime("%Y-%m-%d"), channel, post_id, url, task_id, utcnow(), (text or "")[:4000]))
        self.db.commit()
        self.event("post", channel, "marketer", {"post_id": post_id, "url": url, "task": task_id})

    def recent_posts(self, days: int = 7, text_chars: int = 120) -> list[dict[str, Any]]:
        """What went out in the last `days` days, newest first: day, channel, url, task, the first `text_chars` of the text.
        The marketer's memory: it reads this before writing so it does not repeat itself; the PO reads it to cut the plan."""
        since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        rows = self.db.execute("SELECT day, channel, url, task_id, ts, text FROM posts WHERE day>=? ORDER BY ts DESC, rowid DESC", (since,))
        return [{"day": r[0], "channel": r[1], "url": r[2], "task": r[3], "ts": r[4], "text": " ".join(str(r[5] or "").split())[:text_chars]}
                for r in rows]

    def first_post_day(self, channel: str) -> str | None:
        r = self.db.execute("SELECT MIN(day) FROM posts WHERE channel=?", (channel,)).fetchone()
        return r[0] if r and r[0] else None

    # ------------------------------------------------------------ cycles

    @_locked
    def cycle_start(self, cycle_id: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO cycles(cycle_id, started, phases, spent_usd) VALUES(?,?,?,0)", (cycle_id, utcnow(), "[]"))
        self.db.commit()

    @_locked
    def cycle_finish(self, cycle_id: str, phases: list[str], spent: float) -> None:
        self.db.execute("UPDATE cycles SET finished=?, phases=?, spent_usd=? WHERE cycle_id=?",
                        (utcnow(), json.dumps(phases), spent, cycle_id))
        self.db.commit()

    def cycles(self, limit: int = 50) -> list[dict[str, Any]]:
        return [{"cycle_id": r[0], "started": r[1], "finished": r[2], "phases": json.loads(r[3] or "[]"), "spent_usd": r[4]}
                for r in self.db.execute("SELECT cycle_id, started, finished, phases, spent_usd FROM cycles ORDER BY started DESC LIMIT ?", (limit,))]

    def close_thread(self) -> None:
        """Close the calling thread's connection (a lane's thread ends; the store itself stays open)."""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            return
        self._local.conn = None
        with self._conn_lock:
            if conn in self._conns:
                self._conns.remove(conn)
        conn.close()

    def close(self) -> None:
        """Close the connections of every thread."""
        with self._conn_lock:
            conns, self._conns = self._conns, []
        for conn in conns:
            conn.close()
        self._local = threading.local()


def summary(store: Store) -> dict[str, Any]:
    tasks = store.tasks()
    by_state: dict[str, int] = {}
    for t in tasks:
        by_state[t.get("state", "?")] = by_state.get(t.get("state", "?"), 0) + 1
    return {"tasks": len(tasks), "by_state": by_state, "open_questions": len(store.questions(["open"])),
            "new_observations": len(store.observations("new")), "spent_today": round(store.spent_today(), 3),
            "spent_by_day": store.spent_by_day()}
