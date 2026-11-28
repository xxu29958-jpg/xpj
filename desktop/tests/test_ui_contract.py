"""Bundled Manager UI asset boundary; live UI risks run in Edge."""

from __future__ import annotations

import re
from pathlib import Path


def test_manager_package_ships_only_ui_html_without_product_assets() -> None:
    spec = (Path(__file__).parents[1] / "packaging" / "ticketbox-manager.spec").read_text(encoding="utf-8")

    assert '"ui.html"' in spec or "'ui.html'" in spec
    assert '"ui.css"' in spec or "'ui.css'" in spec
    assert '"ui.js"' in spec or "'ui.js'" in spec
    assert "product.html" not in spec
    assert "product.css" not in spec
    assert "product.js" not in spec


def test_manager_ui_html_contains_zero_inline_event_handlers() -> None:
    ui_html = (Path(__file__).parents[1] / "backend_manager" / "ui.html").read_text(encoding="utf-8")
    assert re.search(r"\bon[a-z]+\s*=", ui_html, re.IGNORECASE) is None
