"""Secrets out of the run logs and out of the product's repository (the race, 08.12: the login token reaches the roles and
the engine, which need it, and nothing else).

`values()` — the values of the secret variables of the dispatcher's environment (names by SECRET_ENV_PREFIXES, at least
MIN_LEN characters: shorter ones are not secrets and would cut ordinary words). `redact(text)` replaces each with `***`.
`found_in(text)` names the secrets a text carries (for the merge guard in team/gitops.py)."""
from __future__ import annotations

import os
from typing import Mapping

SECRET_ENV_PREFIXES = ("TELEGRAM_", "BLUESKY_", "DEVTO_", "MASTODON_", "THREADS_", "X_", "GITHUB_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
                       "ANTHROPIC_API_KEY", "GSC_", "DATAFORSEO_", "BING_WEBMASTER_")
MIN_LEN = 12
MASK = "***"


def values(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    env = os.environ if environ is None else environ
    return {k: v for k, v in env.items() if k.startswith(SECRET_ENV_PREFIXES) and len(v or "") >= MIN_LEN}


def redact(text: str, environ: Mapping[str, str] | None = None) -> str:
    for v in sorted(values(environ).values(), key=len, reverse=True):
        if v in text:
            text = text.replace(v, MASK)
    return text


def found_in(text: str, environ: Mapping[str, str] | None = None) -> list[str]:
    return sorted(k for k, v in values(environ).items() if v in text)
