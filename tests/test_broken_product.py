"""S-2 (new version, audit R12): one broken product.yaml does not stop the other products."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from team import config as C

pytestmark = pytest.mark.nv


def test_a_broken_product_is_left_out_and_the_others_load(tmp_path: Path, caplog):
    st = C.Settings(C._merge(C.DEFAULTS, {}), tmp_path, tmp_path / "products", tmp_path / "data", tmp_path / "data" / "repos")
    for slug, text in (("good", yaml.safe_dump({"slug": "good", "name": "good", "host": ""})),
                       ("broken", "slug: broken\nname: [unclosed\n"),
                       ("bad-value", yaml.safe_dump({"slug": "bad-value", "name": "x", "host": "", "cycle": {"every_min": 3}}))):
        d = st.products_dir / slug
        d.mkdir(parents=True)
        (d / "product.yaml").write_text(text, encoding="utf-8")
        (d / "VISION.md").write_text("# V\n", encoding="utf-8")
    got = [p.slug for p in C.load_products(st)]
    assert got == ["good"]
    assert "broken" in caplog.text and "bad-value" in caplog.text
    assert C.broken_products(st) and {b["slug"] for b in C.broken_products(st)} == {"broken", "bad-value"}
