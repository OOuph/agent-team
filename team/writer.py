"""The writer (owner 30.11, Hit the Line): long texts of the product — match write-ups, guides — by a role of their own,
not by the developer, whose card is about code, tests and branches and says nothing of a lead, an angle or a rhythm.

The writer works the developer's way (its own task branch in the product repository, a commit, review, merge), with
three things of its own:
  1. its prompt carries the product's writer guide and glossary (files of the product repository, `writer.guide` and
     `writer.glossary` in product.yaml) and its own lessons (`products/<slug>/writer-lessons.md`);
  2. before the review, the editor reads the texts the run changed: approve → the file gets `approved: true` in its
     front matter and a commit; revise → the writer gets one more run with the editor's issues, then approve or
     reject; reject → the task goes to the PO with the editor's issues. The editor's lessons go to the writer's file;
  3. a run that changed files outside `writer.texts` (code, tests, templates) is not merged: the task goes to the PO.

A product without a `writer:` block in product.yaml has no writer: such a task is blocked with a note, nothing else
changes.
"""
from __future__ import annotations

import fnmatch
import json
import logging
import random
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Product

log = logging.getLogger("team.writer")

DEFAULTS: dict[str, Any] = {
    "guide": "",                  # path in the product repository: how this product's texts are written
    "glossary": "",               # path in the product repository: the jargon and set phrases of the subject
    "texts": ["**/*.md"],         # globs of the files the writer may change; anything else goes to the PO
    "check_cmd": "",              # the product's own check of a draft (`{draft}` = its path), run before the fact-check; a non-zero
                                  # exit (with its output) goes back to the writer (04.12, Hit the Line: drafts the site's gate hides, approved anyway)
    "check": [],                  # globs of the texts the fact-check, the editor and the voice stamp read; [] = `texts`
                                  # (03.12, Hit the Line: the writer also writes docs/reviews/dossiers/*.txt, which are data, not text)
    "editor": True,               # the editor reads the texts before the review
    "editor_model": "",           # empty = the editor's model of the product (`models.editor`, else the dispatcher's)
    "editor_cap": 1.0,            # USD of one editor run
    "rounds": 2,                  # editor rounds: 1 = approve or reject at once; 2 = one revision by the writer
    "editor_once": False,         # 04.12 (Hit the Line): the editor reads once; after the writer's one revision the dispatcher runs
                                  # check_cmd and the fact-check on the drafts and approves the clean ones itself (approved_by:
                                  # dispatcher after editor round 1); the dirty ones go out unpublished, like `factcheck.partial`
    "voices": [],                 # 03.12 (Hit the Line): files of the voices; one is picked per text, reproducibly by its stem
    # new version (07.12, the race of three): the texts come from an outside engine, not from the framework's chain. A writer
    # task is then run by the DISPATCHER: `engine_cmd` in the task's checkout ({day} = the line of `day_file`), what it writes
    # is committed, and the task goes on to `check_cmd`, the review and the merge. "" = the writer role writes, as before
    "engine_cmd": "",
    "day_file": "",               # a file holding the current (game) day, e.g. /home/ubuntu/race-data/CURRENT_DAY
    "engine_timeout_s": 3600,
    "day_task": {},               # С-4: {match: regex on a title} — the owner's game day is split into the day's texts and the rebuild
    "engine_role_deny": [],       # С-4: Bash rules denied to every role — a hint only, the words of a command are easy to vary
    "engine_busy_files": [],      # the fourth / sixth checks: files of a running engine (the race: reviews/.race-lock, .race-run.json)
    "never_merge": [],            # the fifth check (П5-2): files dropped from every branch before its merge (the race: reviews/.race-*)
    "engine_text_mark": "",       # Н-4: a new text counts only with this mark on its first line (the race: «race-review»); "" = every new text
    "engine_stop_cmd": "",        # Н-2: called after the dispatcher stopped a hung engine (the race: python -m race_pack.articles stop)
}
LESSONS_FILE = "writer-lessons.md"
MAX_LESSONS = 40
MAX_LESSONS_PER_REVIEW = 2
GUIDE_CHARS = 20000
GLOSSARY_CHARS = 20000
TEXT_CHARS = 30000                # of one text in the editor's prompt
TEXTS_MAX = 6                     # texts of one task the editor reads
APPROVED_KEY = "approved"
APPROVED_BY_DISPATCHER = "dispatcher after editor round 1"


def settings(product: Product) -> dict[str, Any] | None:
    """The product's `writer:` block merged over DEFAULTS, or None when the product has no writer."""
    raw = product.raw.get("writer")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        log.warning("%s: writer must be a mapping like {guide: docs/writer-guide.md}, got %r — no writer", product.slug, raw)
        return None
    cfg = {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS}}
    texts = cfg["texts"]
    cfg["texts"] = [str(x) for x in texts] if isinstance(texts, list) and texts else list(DEFAULTS["texts"])
    chk = cfg.get("check")
    if chk and not (isinstance(chk, list) and all(isinstance(x, str) and x.strip() for x in chk)):
        log.warning("%s: writer.check=%r is not a list of globs — writer.texts in use", product.slug, chk)
        chk = []
    cfg["check"] = [str(x) for x in chk] if chk else list(cfg["texts"])
    cfg["check_cmd"] = str(cfg.get("check_cmd") or "").strip()
    try:
        cfg["rounds"] = max(1, min(3, int(cfg["rounds"])))
        cfg["editor_cap"] = max(0.1, float(cfg["editor_cap"]))
    except (TypeError, ValueError):
        cfg["rounds"], cfg["editor_cap"] = DEFAULTS["rounds"], DEFAULTS["editor_cap"]
    cfg["editor"] = bool(cfg["editor"])
    cfg["editor_once"] = bool(cfg.get("editor_once"))
    v = cfg.get("voices")
    if isinstance(v, list) and all(isinstance(x, str) and x.strip() for x in v):
        cfg["voices"] = [x.strip() for x in v]
    else:
        log.warning("%s: writer.voices=%r is not a list of file paths — no voices", product.slug, v)
        cfg["voices"] = []
    from . import factcheck
    cfg["factcheck"] = factcheck.settings(raw.get("factcheck"), product.slug)   # 03.12: None = off, as before
    return cfg


def matches(path: str, globs: list[str]) -> bool:
    """`**/*.md` matches a file at the root too (fnmatch alone would not)."""
    for g in globs:
        if fnmatch.fnmatch(path, g) or (g.startswith("**/") and fnmatch.fnmatch(path, g[3:])):
            return True
    return False


def outside(files: list[str], globs: list[str]) -> list[str]:
    return [f for f in files if not matches(f, globs)]


def texts(files: list[str], globs: list[str]) -> list[str]:
    return [f for f in files if matches(f, globs)]


def _read(repo: Path, rel: str, n: int) -> str:
    if not rel:
        return ""
    p = (repo / rel).resolve()
    try:
        p.relative_to(repo.resolve())
    except ValueError:
        log.warning("writer: %s is outside the repository — not read", rel)
        return ""
    try:
        s = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return s if len(s) <= n else s[:n] + f"\n… [cut {len(s) - n} chars]"


def lessons_path(product: Product) -> Path:
    return product.dir / LESSONS_FILE


def read_lessons(product: Product) -> list[str]:
    p = lessons_path(product)
    if not p.exists():
        return []
    return [ln[2:].strip() for ln in p.read_text(encoding="utf-8").splitlines() if ln.startswith("- ")][-MAX_LESSONS:]


def add_lessons(product: Product, lessons: list[str], by: str) -> int:
    """Append new lessons (not already there) to the writer's own file; returns how many were added."""
    have = set(read_lessons(product))
    new = [" ".join(str(x).split()) for x in lessons if str(x).strip()]
    new = [x for x in dict.fromkeys(new) if x not in have][:MAX_LESSONS_PER_REVIEW]
    if not new:
        return 0
    p = lessons_path(product)
    head = "" if p.exists() else "# Lessons of the writer (from the editor's reviews)\n\n"
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with p.open("a", encoding="utf-8") as fh:
        fh.write(head + "".join(f"- {x} ({by}, {day})\n" for x in new))
    log.info("%s: %d writer lesson(s) added by %s", product.slug, len(new), by)
    return len(new)


_PATH = re.compile(r"[A-Za-z0-9_./-]+\.[A-Za-z0-9]+")


def text_key(task: dict[str, Any], cfg: dict[str, Any]) -> str:
    """What the voice is picked by: the stem of the first path in the task's title, scope or problem that matches
    `writer.texts` (docs/reviews/drafts/2026-12-06-norwich-vs-wrexham.md → 2026-12-06-norwich-vs-wrexham), else the
    task id. The same stem always gets the same voice — a repeated task, and the product's own scripts, agree."""
    for field in ("scope", "title", "problem"):
        for m in _PATH.findall(str(task.get(field) or "")):
            if matches(m.strip("./"), cfg.get("check") or cfg["texts"]) or matches(m, cfg.get("check") or cfg["texts"]):
                return Path(m).stem
    return str(task.get("id") or "")


def task_texts(task: dict[str, Any], cfg: dict[str, Any]) -> list[str]:
    """Every path in the task's scope, title or problem that matches `writer.check` (or `texts`), in order, once."""
    globs = cfg.get("check") or cfg["texts"]
    out: list[str] = []
    for field in ("scope", "title", "problem"):
        for m in _PATH.findall(str(task.get(field) or "")):
            m2 = m.strip("./")
            if (matches(m2, globs) or matches(m, globs)) and m2 not in out:
                out.append(m2)
    return out


def per_draft(task: dict[str, Any], cfg: dict[str, Any]) -> bool:
    """04.12 (Hit the Line, owner 03.12: «голос на разбор выбирается случайно, воспроизводимо по имени черновика»): a task
    that names no draft, or several, writes several texts — each gets the voice of its own stem, not one voice per task
    (T-0454 and T-0455: a date range of 8–12 matches, every draft in the voice picked by the task id)."""
    return bool(cfg.get("voices")) and len(task_texts(task, cfg)) != 1


def voice_command(cfg: dict[str, Any]) -> str:
    """A one-line command the writer runs to get the voice of a stem — the dispatcher's own rule, the same result."""
    names = [voice_name(v) for v in cfg.get("voices") or []]
    return ("python3 -c 'import random,sys; v=" + json.dumps(names) + "; print(random.Random(sys.argv[1]).choice(v))' <stem>")


def pick_voice(cfg: dict[str, Any], key: str) -> str:
    """The voice file for the text `key`: `random.Random(key).choice(voices)` — the order of `writer.voices` matters;
    "" without voices."""
    voices = cfg.get("voices") or []
    return random.Random(key).choice(voices) if voices else ""


def voice_name(path: str) -> str:
    return Path(path).stem if path else ""


def set_front(text: str, key: str, value: str) -> str:
    """`key: value` in the text's YAML front matter (a block is added when there is none); idempotent."""
    m = _FM.match(text)
    line = f"{key}: {value}"
    if not m:
        return f"---\n{line}\n---\n" + text
    lines = [ln for ln in m.group(1).split("\n") if not re.match(rf"^{re.escape(key)}\s*:", ln)]
    lines.append(line)
    return "---\n" + "\n".join(lines) + "\n---\n" + text[m.end():]


def unapprove(text: str) -> str:
    """04.12 (Hit the Line: 7 of 26 rewritten drafts kept `approved: true`, `approved_by` and `status` of an older chain while
    no editor had read the new text): a draft the writer changed loses its old approval — `approved`, `approved_by`, and
    `status` when it says approved; only this task's editor sets `approved: true` again. Unchanged when there is none."""
    m = _FM.match(text)
    if not m:
        return text
    keep = []
    for ln in m.group(1).split("\n"):
        if re.match(rf"^({APPROVED_KEY}|approved_by)\s*:", ln) or re.match(r"^status\s*:\s*['\"]?approved['\"]?\s*$", ln):
            continue
        keep.append(ln)
    if len(keep) == len(m.group(1).split("\n")):
        return text
    return "---\n" + "\n".join(keep) + "\n---\n" + text[m.end():]


def engine_on(cfg: dict[str, Any] | None) -> bool:
    """The writer's tasks are run by the outside engine (`writer.engine_cmd`), not by the writer role."""
    return bool(cfg) and bool(str(cfg.get("engine_cmd") or "").strip())


def engine_day(cfg: dict[str, Any], slug: str = "") -> str:
    """The current game day (the line of `writer.day_file`), or "" — what a writer task is fixed to when it is cut (Ч-6)."""
    if not cfg.get("day_file"):
        return ""
    try:
        return Path(str(cfg["day_file"])).read_text(encoding="utf-8").strip()
    except OSError as exc:
        log.warning("%s: the day file %s cannot be read: %s", slug, cfg["day_file"], exc)
        return ""


def allow_writer(schema: dict[str, Any], key: str) -> dict[str, Any]:
    """The second trial run of B (09.12): with the engine the role `writer` is one the PO (`ready_tasks`) and the onboarding
    (`backlog`) may give a task to — the schemas leave it out, so without the engine nothing changes. In place; returns it."""
    enum = (((schema.get("properties") or {}).get(key) or {}).get("items") or {}).get("properties", {}).get("role", {}).get("enum")
    if isinstance(enum, list) and "writer" not in enum:
        enum.append("writer")
    return schema


def po_block(product: Product) -> str:
    """With the engine, how the product's texts get written (nobody else cuts a writer task: the build's texts were never
    written in the second trial run of B, 09.12); with voices, the PO must name the text's file in a writer task."""
    cfg = settings(product)
    if not cfg:
        return ""
    parts = []
    if engine_on(cfg):
        parts.append("# WRITER TASKS — THE ARTICLE ENGINE\nThe product's texts (" + ", ".join(cfg["texts"]) + ") are written ONLY by a "
                     "writer task (`role: writer`): the dispatcher itself runs the article engine for the current game day on that task's "
                     "branch and merges what it writes. The dispatcher cuts the writer task of the build (the texts due before the first "
                     "game day) by itself after the approval, and splits every «Игровой день N» into the day's writer task and the "
                     "developer's rebuild. Never give a developer a task to start or run the engine, and never let it write those texts: "
                     "a developer's task builds the merged texts into the pages and names the writer task in `depends_on`. Cut ONE writer "
                     "task for the current day yourself only when texts are due and no writer task of that day is open.")
    if cfg["voices"]:
        parts.append("# WRITER TASKS\nA task for the writer names the file of its text in `scope` — a path that matches "
                     f"{', '.join(cfg['texts'])} (for a match review: the draft path with its stem, e.g. `docs/reviews/drafts/<stem>.md`). "
                     f"The dispatcher picks the text's voice ({', '.join(voice_name(v) for v in cfg['voices'])}) from that name; "
                     "without it the voice follows the task id and the product's own scripts will not agree.")
    return "\n\n".join(parts)


def prompt_block(product: Product, repo: Path, cfg: dict[str, Any], editor_issues: list[str] | None = None, voice: str = "",
                 task: dict[str, Any] | None = None) -> str:
    """What the writer's run gets on top of the task: the guide, the glossary, the lessons, the editor's issues."""
    guide = _read(repo, str(cfg.get("guide") or ""), GUIDE_CHARS)
    gloss = _read(repo, str(cfg.get("glossary") or ""), GLOSSARY_CHARS)
    lessons = read_lessons(product)
    parts = ["\n\n# YOU ARE THE WRITER\nYou write and rewrite the product's texts from the data the task gives you. You change "
             f"only text files matching {', '.join(cfg['texts'])}; code, tests, templates and data files are not yours — a change "
             "they need goes into `proposals`. Commit on the task branch as the task says; the editor reads your texts before "
             "anyone merges them.\n\nWHEN YOUR TEXTS ARE READY, REPORT `done` — also when this run changed nothing new. The dispatcher "
             "then runs the product's check, the fact-check and the editor over EVERY text this task's branch changes against the "
             "main branch, those of earlier runs of this task without `approved: true` included. You never run or wait for the "
             "editor yourself: do not return `partial` or a question to get an editor's reading (06.12, T-0577)."]
    parts.append("\n\n# WRITER GUIDE (" + (str(cfg.get("guide")) or "none") + ")\n" + (guide or "(no guide in the repository yet)"))
    parts.append("\n\n# GLOSSARY (" + (str(cfg.get("glossary")) or "none") + ")\n" + (gloss or "(no glossary in the repository yet)"))
    parts.append("\n\n# LESSONS FROM THE EDITOR (every text must respect these)\n"
                 + ("\n".join(f"- {x}" for x in lessons) if lessons else "(none yet)"))
    fc = cfg.get("factcheck") or {}
    if fc.get("section"):                       # 04.12 (T-0488): drafts without the checked section are hidden by the site
        parts.append("\n\n# STRUCTURE OF A DRAFT (binding)\nFront matter, then `" + fc["section"] + "` (the text the fact-check and "
                     "the site read)" + (", then `" + fc["dossier_section"] + "`" if fc.get("dossier_section") else "")
                     + ". A draft without `" + fc["section"] + "` is not published.")
    if task is not None and per_draft(task, cfg):
        named = task_texts(task, cfg)
        table = "\n".join(f"- `{Path(n).stem}` → {voice_name(pick_voice(cfg, Path(n).stem))}" for n in named)
        parts.append("\n\n# VOICES — ONE PER DRAFT (binding, picked by the dispatcher)\nEvery draft is written in the voice of its own "
                     "file name (stem, e.g. `2026-12-06-norwich-vs-wrexham`), not one voice for the whole task: "
                     "`random.Random(stem).choice(voices)` over " + ", ".join(voice_name(v) for v in cfg["voices"]) + ". "
                     + ("The drafts this task names:\n" + table + "\n" if table else "")
                     + "For a draft not in this list, get its voice with:\n`" + voice_command(cfg) + "`\n"
                     "The dispatcher writes `voice:` into each draft's front matter by the same rule.")
        for v in cfg["voices"]:
            parts.append(f"\n\n## VOICE {voice_name(v)} ({v})\n" + (_read(repo, v, GUIDE_CHARS) or "(not in the repository yet)"))
    elif voice:
        vtxt = _read(repo, voice, GUIDE_CHARS)
        parts.append(f"\n\n# VOICE OF THIS TEXT — {voice_name(voice)} ({voice}; binding, picked by the dispatcher)\n"
                     + (vtxt or "(the voice file is not in the repository yet: write in the guide's default voice)"))
    if editor_issues:
        parts.append("\n\n# THE EDITOR SENT YOUR TEXTS BACK — fix exactly these, then commit\n" + "\n".join(f"- {x}" for x in editor_issues))
    return "".join(parts)


def editor_prompt(product: Product, task: dict[str, Any], files: list[tuple[str, str]], guide: str, lessons: list[str],
                  round_no: int, rounds: int, previous_issues: list[str] | None = None) -> str:
    from . import style
    parts = [f"# EDITOR — product `{product.slug}` ({product.site_base}) — the writer's texts of task {task.get('id')} — round {round_no} of {rounds}",
             "You read the writer's texts BEFORE they are merged and published on the site. The drafts below are files of the "
             "product repository; the draft name is the file path. Score each on five axes 1–5 (hook, clarity, specificity, "
             "tone, honesty), then approve, send back with concrete issues (revise), or reject. Check numbers against the live "
             "site with `team-fetch` when a text states them. Do not return final_text: the writer makes the edits.",
             "## TASK\n" + json.dumps({k: task.get(k) for k in ("id", "title", "problem", "scope", "acceptance")}, ensure_ascii=False, indent=1),
             "## VISION (tone section is binding)\n" + product.vision()[:9000],
             "## WRITER GUIDE OF THIS PRODUCT (binding)\n" + (guide or "(none)"),
             "## LESSONS (every text must respect these)\n" + ("\n".join(f"- {x}" for x in lessons) if lessons else "(none yet)")]
    if previous_issues:
        parts.append(f"## ISSUES YOU RAISED IN ROUND {round_no - 1} (check they are fixed)\n" + "\n".join(f"- {x}" for x in previous_issues))
    tells = style.catalogue()
    if tells:
        parts.append("## AI TELLS (public text must not read as machine-written)\nMark every tell before scoring; a §1–§5 tell is a "
                     "concrete issue (quote the phrase, give the replacement) and lowers tone.\n\n" + tells)
    for name, text in files:
        parts.append(f"## DRAFT `{name}` — channel site\n\n```\n{text}\n```")
    last = round_no >= rounds
    parts.append("## RULES\n"
                 + ("- This is the last round: approve or reject — never revise.\n" if last else
                    "- You may send back (revise) once; the writer fixes exactly your issues.\n")
                 + "- approve only when the first sentence carries the main fact, the text keeps one angle, every number is traceable, "
                   "the guide and the tone section of VISION are met and nothing is invented.\n"
                   "- Issues are concrete edits: quote the sentence, say what replaces it.\n"
                   f"- lessons: at most {MAX_LESSONS_PER_REVIEW} per review, phrased as a rule for the writer's next text.")
    return "\n\n".join(parts)


_FM = re.compile(r"\A---\n(.*?)\n---\n", re.S)


def mark_approved(text: str, by: str = "editor") -> str:
    """`approved: true` in the text's YAML front matter (a block is added when there is none); idempotent."""
    m = _FM.match(text)
    line = f"{APPROVED_KEY}: true"
    if not m:
        return f"---\n{line}\n---\n" + text
    body = m.group(1)
    lines = [ln for ln in body.split("\n") if not re.match(rf"^{APPROVED_KEY}\s*:", ln)]
    lines.append(line)
    return "---\n" + "\n".join(lines) + "\n---\n" + text[m.end():]


def is_approved(text: str) -> bool:
    m = _FM.match(text)
    return bool(m and re.search(rf"(?m)^{APPROVED_KEY}\s*:\s*true\s*$", m.group(1)))
