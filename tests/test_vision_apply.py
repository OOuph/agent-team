"""`team vision <product> apply` (30.11, the owner on the unpredictable VISION edits): the new text goes in at once,
without the product lock. ai-battles 30.11: two edits waited for `flock -w 7000 data/locks/product-ai-battles.lock` —
one about 1.5 h, the other from 12:40 on — because a cycle held the product. FakeRunner and files only."""
from __future__ import annotations

import fcntl
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

from team import cli, locks, prompts, vision
from team.store import Store

from test_parallel_lanes import _product, _settings

OLD = "# P1\n\nGOAL-OLD " + "words " * 200 + "\n"
NEW = "# P1\n\nGOAL-NEW " + "words " * 200 + "\n"
NOW = datetime(2026, 11, 30, 13, 0, tzinfo=timezone.utc)


def _p(tmp_path: Path):
    st = _settings(tmp_path)
    p = _product(st)
    vision.path(p).write_text(OLD, encoding="utf-8")
    return st, p


def _events(p, kind):
    s = Store(p.dir)
    try:
        return [e for e in s.events() if e["kind"] == kind]
    finally:
        s.close()


def test_apply_does_not_wait_for_the_product_lock(tmp_path: Path):
    """A cycle holds the product (as `team cycle` and `flock data/locks/product-<slug>.lock` do): the edit goes in anyway."""
    st, p = _p(tmp_path)
    lp = locks.product_lock_path(st, p.slug)
    lp.parent.mkdir(parents=True, exist_ok=True)
    with open(lp, "a+") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        done = {}
        t = threading.Thread(target=lambda: done.setdefault("rec", vision.apply(p, NEW, tag="brand", by="operator", why="owner 30.11", now=NOW)))
        t.start()
        t.join(timeout=10)
        assert not t.is_alive(), "apply waited for the product lock"
    rec = done["rec"]
    assert rec["changed"] and vision.path(p).read_text(encoding="utf-8") == NEW
    assert (p.dir / "VISION.md.before-brand-2026-11-30").read_text(encoding="utf-8") == OLD
    ev = _events(p, "vision.changed")
    assert len(ev) == 1 and ev[0]["actor"] == "operator"
    assert ev[0]["detail"]["sha_before"] == vision.sha(OLD) and ev[0]["detail"]["sha"] == rec["sha"] == vision.sha(NEW)


def test_the_next_prompt_has_the_new_text(tmp_path: Path):
    """The cycle keeps no copy of VISION: a prompt built after the edit carries the new text."""
    st, p = _p(tmp_path)
    s = Store(p.dir)
    kw = dict(cycle_id="c1", observations=[], questions=[], metrics_md="", spent_today=0.0, cap=10.0, max_ready=3, idle=False)
    assert "GOAL-OLD" in prompts.po_prompt(p, s, **kw)
    vision.apply(p, NEW, tag="t", by="operator", now=NOW)
    txt = prompts.po_prompt(p, s, **kw)
    assert "GOAL-NEW" in txt and "GOAL-OLD" not in txt
    s.close()


def test_an_edit_from_an_older_text_is_refused(tmp_path: Path):
    st, p = _p(tmp_path)
    base = vision.current(p)[1]
    vision.apply(p, NEW, tag="first", by="operator", expect_sha=base, now=NOW)
    with pytest.raises(vision.VisionError) as e:                     # the second edit was made from OLD
        vision.apply(p, OLD.replace("OLD", "SECOND"), tag="second", by="operator", expect_sha=base[:12], now=NOW)
    assert e.value.code == vision.EXIT_CONFLICT
    assert vision.path(p).read_text(encoding="utf-8") == NEW


def test_empty_or_much_shorter_text_is_refused_unless_meant(tmp_path: Path):
    st, p = _p(tmp_path)
    for bad in ("", "  \n"):
        with pytest.raises(vision.VisionError):
            vision.apply(p, bad, tag="t", by="o", now=NOW)
    with pytest.raises(vision.VisionError) as e:
        vision.apply(p, "# P1\n\nshort\n", tag="t", by="o", now=NOW)
    assert e.value.code == vision.EXIT_REFUSED and vision.path(p).read_text(encoding="utf-8") == OLD
    assert vision.apply(p, "# P1\n\nshort\n", tag="t", by="o", allow_shrink=True, now=NOW)["changed"]
    with pytest.raises(vision.VisionError):
        vision.apply(p, NEW, tag="  ", by="o", now=NOW)                # the copy needs a name


def test_a_second_edit_of_the_day_keeps_both_copies_and_the_same_text_writes_nothing(tmp_path: Path):
    st, p = _p(tmp_path)
    vision.apply(p, NEW, tag="brand", by="o", now=NOW)
    vision.apply(p, NEW + "more\n", tag="brand", by="o", now=NOW)
    copies = sorted(x.name for x in p.dir.glob("VISION.md.before-brand-2026-11-30*"))
    assert copies == ["VISION.md.before-brand-2026-11-30", "VISION.md.before-brand-2026-11-30-130000"]
    rec = vision.apply(p, NEW + "more\n", tag="again", by="o", now=NOW)
    assert rec["changed"] is False and not list(p.dir.glob("VISION.md.before-again*"))
    assert not list(p.dir.glob(".VISION.md.tmp-*"))                  # no temporary file left behind


def test_the_command(tmp_path: Path, monkeypatch, capsys):
    st, p = _p(tmp_path)
    monkeypatch.setattr(cli.C, "load", lambda *a, **k: st)
    new = tmp_path / "new.md"
    new.write_text(NEW, encoding="utf-8")
    assert cli.main(["vision", p.slug, "show"]) == 0
    assert vision.current(p)[1] in capsys.readouterr().out
    assert cli.main(["vision", p.slug, "apply", "--file", str(new), "--tag", "brand", "--why", "owner 30.11",
                     "--expect-sha", vision.sha(OLD)[:12]]) == 0
    assert vision.path(p).read_text(encoding="utf-8") == NEW
    assert cli.main(["vision", p.slug, "apply", "--file", str(new), "--tag", "x", "--expect-sha", vision.sha(OLD)[:12]]) == vision.EXIT_CONFLICT
    assert cli.main(["vision", p.slug, "apply", "--tag", "x"]) == vision.EXIT_REFUSED
