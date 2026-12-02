"""The review of a released task waits until the live site is built from its commit (02.12, hittheline T-0256/T-0317/T-0319,
bateualinha T-0009/T-0021/T-0022/T-0036: «failed review 2×» because the site is rebuilt by a daily cron and the reviewer
read it before the build; the developer then answered «already in main», the branch had no diff, the next review failed
again, the task was blocked).

`cycle.review_waits_deploy` (product.yaml, off while `marker` is ""):
  marker      path of the build marker on the site, e.g. "/build.json"
  key         its field with the commit the site was built from ("source_commit")
  max_wait_h  after this many hours since the release the review runs whatever the marker says (a cron that stopped is
              seen by the reviewer, not hidden by the wait)

A marker that cannot be read, or names a commit the clone does not know, never holds a review: it runs as before."""
from __future__ import annotations

import json
import logging
import subprocess
import urllib.request
from pathlib import Path
from typing import Any

log = logging.getLogger("team.live_build")

# ------------------------------------------------------------------ parameters
DEFAULTS: dict[str, Any] = {"marker": "", "key": "source_commit", "max_wait_h": 30.0}
FETCH_TIMEOUT_S = 15
MAX_WAIT_RANGE = (1.0, 24.0 * 7)
GIT_TIMEOUT_S = 60

WAIT = "wait"          # the live build is older than the released commit
LIVE = "live"          # the live build contains it
UNKNOWN = "unknown"    # no marker, no commit, or a commit the clone does not know


def settings(raw_cycle: dict[str, Any] | None, own_cycle: dict[str, Any] | None, slug: str = "") -> dict[str, Any]:
    """team.yaml first, this product's block on top; a wrong value keeps the default with a WARNING."""
    out = dict(DEFAULTS)
    for where, src in (("team.yaml", (raw_cycle or {}).get("review_waits_deploy")),
                       (f"{slug} product.yaml", (own_cycle or {}).get("review_waits_deploy"))):
        if not isinstance(src, dict):
            if src is not None:
                log.warning("%s: cycle.review_waits_deploy=%r is not a mapping — ignored", where, src)
            continue
        for k in ("marker", "key"):
            v = src.get(k)
            if v is None:
                continue
            if isinstance(v, str):
                out[k] = v.strip()
            else:
                log.warning("%s: cycle.review_waits_deploy.%s=%r is not a string — %r in use", where, k, v, out[k])
        m = src.get("max_wait_h")
        if m is not None:
            if isinstance(m, (int, float)) and not isinstance(m, bool) and MAX_WAIT_RANGE[0] <= m <= MAX_WAIT_RANGE[1]:
                out["max_wait_h"] = float(m)
            else:
                log.warning("%s: cycle.review_waits_deploy.max_wait_h=%r is not in %s — %s in use", where, m, MAX_WAIT_RANGE, out["max_wait_h"])
    if out["marker"] and not out["marker"].startswith("/"):
        out["marker"] = "/" + out["marker"]
    return out


def live_commit(site_base: str, cfg: dict[str, Any], user_agent: str = "agent-team (dispatcher)") -> str:
    """The commit the live site says it was built from ("" = off, unreadable or absent). Never raises."""
    if not (cfg.get("marker") and site_base):
        return ""
    url = site_base.rstrip("/") + cfg["marker"]
    try:
        req = urllib.request.Request(url, headers={"User-Agent": user_agent, "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_S) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 — an unreadable marker holds nothing
        log.info("build marker %s not readable: %s", url, str(exc)[:200])
        return ""
    sha = data.get(cfg.get("key") or "source_commit") if isinstance(data, dict) else None
    sha = str(sha or "").strip()
    log.debug("build marker %s: %s", url, sha[:12] or "(no commit)")
    return sha if all(c in "0123456789abcdef" for c in sha.lower()) and len(sha) >= 7 else ""


def state(repo_dir: Path, released_sha: str, live: str) -> str:
    """WAIT / LIVE / UNKNOWN for one released commit against the live build's commit."""
    if not (released_sha and live):
        return UNKNOWN
    try:
        for sha in (released_sha, live):
            cp = subprocess.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=str(repo_dir), capture_output=True, timeout=GIT_TIMEOUT_S)
            if cp.returncode != 0:
                return UNKNOWN
        cp = subprocess.run(["git", "merge-base", "--is-ancestor", released_sha, live], cwd=str(repo_dir), capture_output=True, timeout=GIT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("live build check of %s failed: %s", released_sha[:12], str(exc)[:200])
        return UNKNOWN
    return LIVE if cp.returncode == 0 else WAIT if cp.returncode == 1 else UNKNOWN
