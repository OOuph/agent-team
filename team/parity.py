"""Parity of a product's switches with a reference product (04.12, Hit the Line, owner «Да, передай»).

On 03–04.12 hittheline lost ~12 h of one task's critical path to protections that were on for ai-battles and never carried
over: `crash_release`, `stuck_progress_aware`, `repo.private`, a longer inactivity watchdog. This says each difference aloud:
every boolean switch of the `*_cfg` blocks that is on for the reference and off for the product, except the game-only ones
and the product's own `parity: {ignore: [...]}`; a shorter inactivity watchdog of a role; a repository that answers without a
token with «not found» while `repo.private` is not set. `team parity <product|all>`; the daily digest carries the lines when
`cycle.guards.parity_signal` is on.
"""
from __future__ import annotations

import logging
import os
import subprocess
from typing import Any

log = logging.getLogger("team.parity")

REFERENCE = "ai-battles"
# switches that belong to a game, or to the game's stack and economy — not a missing protection elsewhere
GAME_ONLY = {"visible_cfg.redesign_gate", "game_designer_cfg.checkout", "node_cache_cfg.enabled", "test_budget_cfg.related_only",
             "review_tests_cfg.once_per_batch", "review_tests_cfg.skip_for_docs", "review_tests_cfg.docs_outside_slots",
             "review_tests_cfg.changed_files", "queue_cfg.cut_on_design", "queue_cfg.remind_parked", "po_prompt_cfg.after_light",
             "po_prompt_cfg.after_session", "dependencies_cfg.at_merge", "escalation_cfg.references", "measure_cfg.by_day",
             "analyst_prompt_cfg.compact_tasks", "cjm_cfg", "e2e_tests_cfg", "heavy_tests_cfg"}
ROLES = ("developer", "writer", "designer", "reviewer", "tester")


def _cfgs(product: Any) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for name in sorted(n for n in dir(type(product)) if n.endswith("_cfg")):
        try:
            v = getattr(product, name)
        except Exception:  # noqa: BLE001 — a block that cannot be read is not a difference
            continue
        if isinstance(v, dict):
            out[name] = v
    return out


def switch_diff(product: Any, reference: Any) -> list[str]:
    ignore = set(GAME_ONLY) | {str(x) for x in ((product.raw.get("parity") or {}).get("ignore") or [])}
    mine, ref = _cfgs(product), _cfgs(reference)
    lines = []
    for block, rv in ref.items():
        if block in ignore:
            continue
        pv = mine.get(block) or {}
        for k, v in sorted(rv.items()):
            key = f"{block}.{k}"
            if key in ignore or not (isinstance(v, bool) and v):
                continue
            if pv.get(k) is not True:
                lines.append(f"{key.replace('_cfg', '')}: on for {reference.slug}, off for {product.slug}")
    return lines


def roles_diff(product: Any, reference: Any) -> list[str]:
    lines = []
    for role in ROLES:
        try:
            p, r = product.run_limits(role), reference.run_limits(role)
        except Exception:  # noqa: BLE001
            continue
        if int(p.get("inactivity_s") or 0) < int(r.get("inactivity_s") or 0):
            lines.append(f"roles.{role}.inactivity_s: {p.get('inactivity_s')} for {product.slug}, {r.get('inactivity_s')} for {reference.slug}")
    return lines


def repo_closed(url: str, timeout_s: int = 20) -> bool | None:
    """True = the repository does not answer without a token (private or gone), False = it answers, None = unknown."""
    if not url.startswith("https://github.com/"):
        return None
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/bin/true", "GIT_CONFIG_NOSYSTEM": "1", "HOME": "/nonexistent"}
    try:
        r = subprocess.run(["git", "-c", "credential.helper=", "ls-remote", "--heads", url], capture_output=True, text=True,
                           timeout=timeout_s, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode == 0:
        return False
    err = (r.stderr or "").lower()
    return True if ("not found" in err or "could not read username" in err or "authentication" in err or "403" in err) else None


def repo_diff(product: Any, check_remote: bool = True) -> list[str]:
    if product.repo_private or not product.repo_url or not check_remote:
        return []
    if repo_closed(product.repo_url):
        return [f"repo.private: {product.repo_url} does not answer without a token, but repo.private is not set — "
                "every review reads public URLs (404) and has no checkout"]
    return []


def diff(product: Any, reference: Any | None, check_remote: bool = True) -> list[str]:
    lines = []
    if reference is not None and reference.slug != product.slug:
        lines += switch_diff(product, reference) + roles_diff(product, reference)
    return repo_diff(product, check_remote) + lines


def reference_for(st: Any, products: list[Any]) -> Any | None:
    want = str((st.raw.get("parity") or {}).get("reference") or REFERENCE)
    return next((p for p in products if p.slug == want), None)
