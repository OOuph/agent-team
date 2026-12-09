"""Put the race settings of a product over what the onboarding wrote (deploy/race/INSTALL.md, step 4).

    .venv/bin/python deploy/race/apply_product.py <slug> [--name "<name>"]

Merges deploy/race/product.race.yaml into products/<slug>/product.yaml: a key of the race file replaces the same key, a
mapping is merged key by key, an empty mapping replaces (`channels: {}` empties the channels); `slug`, `name`,
`onboarding` and `stack` stay as the onboarding wrote them, `stage` is the race file's (M0); the placeholders <slug>/<name>
are filled. A copy of the old file is kept as product.yaml.before-race (the first run's; a second run keeps it). Every other
folder of products/ gets a STOP file: the race server runs the race's product only. INSTALL.md runs it twice: before the
plan step of the onboarding (so the plan knows the article engine: no developer task «run the engine», 09.12) and after the
approval (the plan step rewrites stage, repo, deploy and the gates).
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
KEEP = ("slug", "name", "onboarding", "stack")


def merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = merge(base[k], v) if isinstance(v, dict) and v and isinstance(base.get(k), dict) else v
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("slug")
    ap.add_argument("--name")
    a = ap.parse_args(argv)
    path = ROOT / "products" / a.slug / "product.yaml"
    if not path.exists():
        sys.exit(f"{path}: no product — run the onboarding first")
    cur = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    text = (ROOT / "deploy" / "race" / "product.race.yaml").read_text(encoding="utf-8")
    text = text.replace("<slug>", a.slug).replace("<name>", a.name or str(cur.get("name") or a.slug))
    race = yaml.safe_load(text) or {}
    out = merge(cur, {k: v for k, v in race.items() if k not in KEEP})
    backup = path.with_name("product.yaml.before-race")
    if not backup.exists():                 # 09.12: run twice (before the plan step and after the approval) — the onboarding's own file stays
        shutil.copy2(path, backup)
    path.write_text(yaml.safe_dump(out, sort_keys=False, allow_unicode=True), encoding="utf-8")
    print(f"{path}: race settings applied (old file: product.yaml.before-race)")
    # the trial run of B (08.12): the clone carries the team's other products — none of them runs on the race server
    stopped = []
    for d in sorted((ROOT / "products").iterdir()):
        if d.is_dir() and d.name != a.slug and not (d / "STOP").exists():
            (d / "STOP").write_text("the race server runs the race's product only (deploy/race/apply_product.py)\n", encoding="utf-8")
            stopped.append(d.name)
    if stopped:
        print(f"stopped the other products of the clone: {', '.join(stopped)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
