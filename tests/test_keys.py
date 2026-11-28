from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from conductor.adapters import clear_agent_cache
from conductor.config import get_keys_path
from conductor.keys import (
    add_key,
    delete_key,
    load_entries,
    public_view,
    reset_state,
)
from conductor.stop import clear_stop


@pytest.fixture(autouse=True)
def _env_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONDUCTOR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CONDUCTOR_SIM_DELAY", "0.01")
    for var in ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "CEREBRAS_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    clear_stop()
    clear_agent_cache()
    reset_state()
    yield
    clear_stop()
    clear_agent_cache()
    reset_state()


def test_add_list_delete_and_public_view_hides_key() -> None:
    secret_val = "good-" + "secret-xyz-1234"
    entry = add_key("gemini", secret_val, label="my gemini", model="gemini-2.5-flash")
    assert re.match(r"^key_[0-9a-f]{6}$", entry.id)
    assert get_keys_path().is_file()
    assert secret_val not in repr(entry)

    entries = load_entries()
    assert [e.id for e in entries] == [entry.id]

    view = public_view(entry)
    assert view["key_hint"] == "...1234"
    assert secret_val not in json.dumps(view)

    delete_key(entry.id)
    assert load_entries() == []

    with pytest.raises(LookupError):
        delete_key(entry.id)


def test_env_and_dotenv_keys_and_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "\n"
        "# comment line\n"
        'GEMINI_API_KEY="env-from-file-1111"\n'
        "GROQ_API_KEY='groq-file-2222'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GEMINI_API_KEY", "real-env-9999")

    entries = load_entries()
    by_provider = {e.provider: e for e in entries}
    assert by_provider["gemini"].key == "real-env-9999"
    assert by_provider["gemini"].source == "env"
    assert by_provider["groq"].key == "groq-file-2222"
    assert by_provider["groq"].source == "env"

    with pytest.raises(ValueError, match="environment"):
        delete_key(by_provider["gemini"].id)


def test_add_key_validation_errors() -> None:
    with pytest.raises(ValueError):
        add_key("unknown_provider", "good-12345678")

    with pytest.raises(ValueError):
        add_key("gemini", "short")

    with pytest.raises(ValueError):
        add_key("gemini", "bad key with spaces")
