from __future__ import annotations

import re
from pathlib import Path

from conductor.policy import scan_text_for_secrets

ROOT = Path(__file__).resolve().parents[1]


def test_required_docs_and_hygiene_present() -> None:
    for doc_name in ("README.md", "AGENT.md", "SAFETY.md", "DEMO.md", ".env.example", ".gitignore"):
        path = ROOT / doc_name
        assert path.is_file(), f"Missing {doc_name}"
        content = path.read_text(encoding="utf-8")
        assert content.strip(), f"Empty {doc_name}"
        assert scan_text_for_secrets(content) == [], f"Secret pattern in {doc_name}"

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for required in ("Quickstart", "Mock", "conductor doctor", "conductor trap-pack", "AGENT.md", "SAFETY.md"):
        assert required in readme, f"README missing section/reference: {required}"

    # Verify local markdown relative file links resolve
    link_re = re.compile(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]+)?\)")
    for doc_name in ("README.md", "AGENT.md", "SAFETY.md", "DEMO.md"):
        text = (ROOT / doc_name).read_text(encoding="utf-8")
        for target in link_re.findall(text):
            if target.startswith(("http://", "https://", "mailto:", "TODO")):
                continue
            resolved = ROOT / target
            assert resolved.exists(), f"Broken link in {doc_name}: {target}"

    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for ignored in (".env", "data/", ".venv/", "dist/", "build/", "doctor-report.md", "installer/payload/"):
        assert ignored in gitignore, f".gitignore missing {ignored}"
