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
