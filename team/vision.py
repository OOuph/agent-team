"""`team vision <product> show | apply`: the owner's word goes into VISION.md at once, not after the running cycle.

30.11, ai-battles: an edit of VISION waited for the product lock (`flock -w 7000 data/locks/product-<slug>.lock`) —
the whole running cycle, about 1.5 h — and could miss the gap between two cycles when the next one started at once.
The product lock was never needed for VISION: the cycle keeps no copy of it, every prompt reads the file anew
(`Product.vision()`), and the dispatcher itself writes VISION only at onboarding. What a lock had to prevent is a role
reading a half-written file; a write to a temporary file and a rename does that without waiting for anyone.

What `apply` does, in this order, under a short lock of its own (`data/locks/vision-<slug>.lock`, seconds):
  1. compares the sha256 of the current VISION with `--expect-sha` when given: an edit made from an older text is
     refused (two edits of one day must not overwrite each other);
  2. refuses a text that is empty or much shorter than the current one unless `--allow-shrink` (a script that cut the
     file by mistake);
  3. copies the current file to `VISION.md.before-<tag>-<YYYY-MM-DD>` (a time is added when that name is taken);
  4. writes the new text to a temporary file beside it, syncs it and renames it over VISION.md;
  5. records the event `vision.changed` in the product's store (sha before and after, sizes, tag, who, why, the copy).

A run that already started keeps the text it was given; every prompt built after the rename has the new one.
"""
from __future__ import annotations

import fcntl
import hashlib
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Product

log = logging.getLogger("team.vision")

VISION_FILE = "VISION.md"
LOCK_NAME = "vision-{slug}.lock"           # under data/locks/
LOCK_WAIT_S = 30.0                         # another `apply` of the same product holds it for well under a second
LOCK_POLL_S = 0.2
MIN_SHARE = 0.5                            # a new text shorter than this share of the current one needs --allow-shrink
TAG_CHARS = 60
EXIT_CONFLICT = 3                          # --expect-sha does not match: re-read the file and make the edit again
EXIT_REFUSED = 2                           # empty, too short, bad tag, no such file
EXIT_BUSY = 75                             # the vision lock was not free within LOCK_WAIT_S


class VisionError(Exception):
    def __init__(self, msg: str, code: int):
        super().__init__(msg)
        self.code = code


def path(p: Product) -> Path:
    return p.dir / VISION_FILE


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def current(p: Product) -> tuple[str, str]:
    """(text, sha256) of the product's VISION.md; ("", sha of "") when there is none."""
    f = path(p)
    text = f.read_text(encoding="utf-8") if f.exists() else ""
    return text, sha(text)


def _lock(p: Product, wait_s: float):
    d = p.st.data_dir / "locks"
    d.mkdir(parents=True, exist_ok=True)
    fh = open(d / LOCK_NAME.format(slug=p.slug), "a+")
    t0 = time.monotonic()
    while True:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            log.debug("%s: vision lock taken after %.1fs", p.slug, time.monotonic() - t0)
            return fh
        except BlockingIOError:
            if time.monotonic() - t0 >= wait_s:
                fh.close()
                raise VisionError(f"the vision lock of {p.slug} was not free in {wait_s:g}s", EXIT_BUSY)
            time.sleep(LOCK_POLL_S)


def _clean_tag(tag: str) -> str:
    t = "".join(c if c.isalnum() or c in "-_" else "-" for c in str(tag or "").strip().lower()).strip("-")[:TAG_CHARS]
    if not t:
        raise VisionError("a --tag is needed: it names the copy VISION.md.before-<tag>-<date>", EXIT_REFUSED)
    return t


def _write_atomic(f: Path, text: str) -> None:
    tmp = f.with_name(f".{f.name}.tmp-{os.getpid()}")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if f.exists():
            os.chmod(tmp, f.stat().st_mode & 0o777)
        os.replace(tmp, f)
    finally:
        if tmp.exists():
            tmp.unlink()
    try:
        dfd = os.open(f.parent, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError as exc:                                 # not every filesystem syncs a directory; the rename is done
        log.debug("directory sync of %s failed: %s", f.parent, exc)


def apply(p: Product, new_text: str, *, tag: str, by: str, why: str = "", expect_sha: str | None = None,
          allow_shrink: bool = False, lock_wait_s: float = LOCK_WAIT_S, now: datetime | None = None) -> dict[str, Any]:
    """Put `new_text` into the product's VISION.md now (see the module doc). Returns what was done; raises VisionError."""
    tag = _clean_tag(tag)
    if not new_text.strip():
        raise VisionError("the new VISION is empty", EXIT_REFUSED)
    if not new_text.endswith("\n"):
        new_text += "\n"
    now = now or datetime.now(timezone.utc)
    fh = _lock(p, lock_wait_s)
    try:
        old, old_sha = current(p)
        log.info("%s: vision apply: tag=%s by=%s, current %d chars sha %s, new %d chars", p.slug, tag, by, len(old), old_sha[:12], len(new_text))
        if expect_sha and not old_sha.startswith(expect_sha.strip().lower()):
            raise VisionError(f"VISION.md of {p.slug} changed since you read it (sha now {old_sha[:12]}, expected {expect_sha[:12]}): "
                              "read it again and make the edit on the current text", EXIT_CONFLICT)
        new_sha = sha(new_text)
        if new_sha == old_sha:
            log.info("%s: vision apply: the text is the same, nothing written", p.slug)
            return {"changed": False, "sha": old_sha, "backup": None}
        if old and len(new_text) < MIN_SHARE * len(old) and not allow_shrink:
            raise VisionError(f"the new VISION has {len(new_text)} chars, the current one {len(old)}: shorter than "
                              f"{MIN_SHARE:.0%} of it — pass --allow-shrink if that is meant", EXIT_REFUSED)
        f = path(p)
        backup = None
        if f.exists():
            backup = f.with_name(f"{VISION_FILE}.before-{tag}-{now:%Y-%m-%d}")
            if backup.exists():
                backup = f.with_name(f"{VISION_FILE}.before-{tag}-{now:%Y-%m-%d-%H%M%S}")
            backup.write_text(old, encoding="utf-8")
            log.info("%s: vision apply: copy %s", p.slug, backup.name)
        _write_atomic(f, new_text)
        log.info("%s: vision apply: written, sha %s → %s", p.slug, old_sha[:12], new_sha[:12])
    finally:
        fh.close()
    rec = {"changed": True, "tag": tag, "by": by, "why": why[:500], "sha_before": old_sha, "sha": new_sha, "chars_before": len(old),
           "chars": len(new_text), "backup": backup.name if backup else None}
    try:
        from .store import Store                           # the store has its own lock; no product lock (PR #443)
        s = Store(p.dir)
        try:
            s.event("vision.changed", p.slug, by, rec)
        finally:
            s.close()
    except Exception as exc:  # noqa: BLE001 — the file is written; a missing event must not undo it or hide that
        log.warning("%s: vision apply: the event was not recorded: %s", p.slug, exc)
        rec["event_error"] = str(exc)[:300]
    return rec
