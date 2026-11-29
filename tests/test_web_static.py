from __future__ import annotations

import re
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "conductor" / "web"

REQUIRED_MODULES = {
    "css/tokens.css",
    "css/layout.css",
    "css/components.css",
    "js/main.js",
    "js/api.js",
    "js/store.js",
    "js/ui.js",
    "js/flow.js",
    "js/lanes.js",
    "js/agents.js",
    "js/feed.js",
    "js/drawer.js",
    "js/planner.js",
    "js/wizard.js",
    "js/replay.js",
    "js/report.js",
}


def test_web_modules_safety_and_stability_markers() -> None:
    for rel in REQUIRED_MODULES:
        assert (WEB_DIR / rel).is_file(), f"Missing web asset: {rel}"

    index_html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert "<style" not in index_html.lower()
    assert not re.search(r"<script(?![^>]*\bsrc=)", index_html, re.IGNORECASE)
    assert not re.search(r"\bon(?:click|change|input|load|error)\s*=", index_html, re.IGNORECASE)

    for m in re.finditer(r'(?:src|href)=["\'](/static/[^"\']+)["\']', index_html):
        target = WEB_DIR / m.group(1).removeprefix("/static/")
        assert target.is_file(), f"Missing referenced asset {m.group(1)}"

    combined_js = []
    for path in sorted(WEB_DIR.rglob("*")):
        if path.is_file() and path.suffix.lower() in (".js", ".html"):
            txt = path.read_text(encoding="utf-8")
            for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
                assert sink not in txt, f"Unsafe DOM sink {sink} found in {path.name}"
            if path.suffix.lower() == ".js":
                combined_js.append(txt)

    all_js = "\n".join(combined_js)
    assert "unhandledrejection" in all_js
    assert "setIfChanged" in all_js
    assert "updateOptions" in all_js
    assert "selftest" in all_js
    assert "X-Conductor" in all_js

    # Production UI: no diagnostics button, no mock labels, Titan #f6d34a + #111111 palette active
    assert "btn-diagnostics" not in index_html
    assert "btn-diagnostics" not in all_js
    assert "mock" not in index_html.lower()
    assert "mock" not in all_js.lower()
    tokens_css = (WEB_DIR / "css" / "tokens.css").read_text(encoding="utf-8")
    assert "#f6d34a" in tokens_css.lower()
    assert "#111111" in tokens_css.lower()
