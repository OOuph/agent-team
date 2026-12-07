"""The roles of a product's users, read from its VISION (new version, part 4, slice R-1).

Owner 05–06.12: the roles take part in UX and in the backlog of user stories, they block nothing. A role card lives in
VISION.md under the section «Роли и пути», one subsection per role, in the order of priority (the first is the most
important; the order settles a conflict of two roles on one screen, R-6):

    ## Роли и пути

    ### Болельщик перед матчем
    - С чем приходит: хочет понять, на кого ставить в субботу
    - Цель визита: прогноз и аргументы за 2 минуты
    - Шаги: главная → матч → прогноз → аргументы
    - Признак успеха: дочитал аргументы (событие `preview_read`)

`roles(text)` gives the list of roles with their steps; a VISION without the section gives [] (not an error).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

SECTION = "Роли и пути"
STEP_SPLIT = re.compile(r"\s*(?:→|->|>|;)\s*")
FIELDS = {"с чем приходит": "comes_with", "цель визита": "goal", "шаги": "steps", "признак успеха": "success"}


@dataclass
class Role:
    name: str
    order: int                                   # 1 = the most important
    comes_with: str = ""
    goal: str = ""
    steps: list[str] = field(default_factory=list)
    success: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "order": self.order, "comes_with": self.comes_with, "goal": self.goal, "steps": list(self.steps),
                "success": self.success}


def _section(text: str) -> str:
    m = re.search(rf"(?m)^##\s+{re.escape(SECTION)}\s*$", text or "")
    if not m:
        return ""
    rest = text[m.end():]
    nxt = re.search(r"(?m)^##\s+\S", rest)
    return rest[: nxt.start()] if nxt else rest


def roles(text: str) -> list[Role]:
    """The roles of VISION's «Роли и пути», in their order; [] when the section is absent or empty."""
    body = _section(text)
    out: list[Role] = []
    cur: Role | None = None
    for line in body.splitlines():
        h = re.match(r"^###\s+(.+?)\s*$", line)
        if h:
            cur = Role(name=h.group(1).strip(), order=len(out) + 1)
            out.append(cur)
            continue
        f = re.match(r"^\s*[-*]\s*([^:]+):\s*(.*)$", line)
        if not (cur and f):
            continue
        key = FIELDS.get(f.group(1).strip().lower())
        val = f.group(2).strip()
        if key == "steps":
            cur.steps = [s.strip(" .`") for s in STEP_SPLIT.split(val) if s.strip(" .`")]
        elif key:
            setattr(cur, key, val)
    return out


def role_named(text: str, name: str) -> Role | None:
    key = " ".join(str(name or "").lower().split())
    return next((r for r in roles(text) if " ".join(r.name.lower().split()) == key), None)


# ------------------------------------------------------------------ R-5: the metric by path (owner 06.12: «5 и 30»)
MIN_STARTED = 30                  # starters of a path below which the PO gets «мало данных», not a number
PATHS_FILE = "metrics/paths.json" # {role: {step: visitors who reached the step}} — written by the product's metrics


def path_metrics(roles_: list[Role], counts: dict[str, dict[str, int]], min_started: int = MIN_STARTED) -> list[dict[str, Any]]:
    """Per role: how many started its path (its first step), how many reached the end, and the share — only when at least
    `min_started` started; per step the share of starters who got there, so the worst step can be named. A path nobody
    started is not compared."""
    out = []
    for r in roles_:
        c = {str(k): int(v or 0) for k, v in (counts.get(r.name) or {}).items()}
        started = c.get(r.steps[0], 0) if r.steps else 0
        row: dict[str, Any] = {"role": r.name, "order": r.order, "started": started}
        if started == 0:
            row["state"] = "no starters"
        elif started < min_started:
            row["state"] = "мало данных"
        else:
            reached = c.get(r.steps[-1], 0)
            row.update(state="ok", reached=reached, share=round(reached / started, 3),
                       steps=[{"step": s, "share": round(c.get(s, 0) / started, 3)} for s in r.steps])
            drops = [(row["steps"][i - 1]["share"] - row["steps"][i]["share"], row["steps"][i]["step"]) for i in range(1, len(row["steps"]))]
            row["worst_step"] = max(drops)[1] if drops else r.steps[0]          # where most of the visitors are lost
        out.append(row)
    return out


def po_metrics_block(roles_: list[Role], counts: dict[str, dict[str, int]]) -> str:
    """The lines of the PO's prompt «where each role stumbles» (R-5); "" without roles."""
    if not roles_:
        return ""
    lines = []
    for m in path_metrics(roles_, counts):
        if m["state"] == "ok":
            lines.append(f"- {m['role']}: {m['started']} started, {m['reached']} reached the end ({round(m['share'] * 100)} %); "
                         f"worst step: {m['worst_step']}")
        elif m["state"] == "мало данных":
            lines.append(f"- {m['role']}: мало данных ({m['started']} started, below {MIN_STARTED}) — go by the personas' events")
        else:
            lines.append(f"- {m['role']}: nobody started the path yet — not compared")
    return ("\n\n# PATHS OF THE ROLES (share of the visitors who started a path and reached its end; a number only from "
            f"{MIN_STARTED} starters)\n" + "\n".join(lines) + "\nPick the work by the step with the worst share; with too little data, by the personas.")
