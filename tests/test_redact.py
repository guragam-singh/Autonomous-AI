from __future__ import annotations

import copy

from conductor.redact import REDACTED, redact


def test_redact_patterns() -> None:
    samples = [
        "AIza" + "A" * 35,
        "sk-" + "a1b2c3d4e5f6g7h8i9j0",
        "gsk_" + "a1b2c3d4e5f6g7h8i9j0",
        "ghp_" + "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5",
        "github_pat_" + "a1b2c3d4e5f6g7h8i9j0",
        "crsr_" + "a1b2c3d4e5f6g7h8i9j0",
        "Bearer " + "abcDEF0123456789._-x",
    ]
    for sample in samples:
        text = f"prefix {sample} suffix"
        assert redact(text) == f"prefix {REDACTED} suffix"


def test_redact_sensitive_keys() -> None:
    payload = {
        "api_key": "123",
        "AuthToken": "abc",
        "client_SECRET": "xyz",
        "user_password": "pw",
        "Authorization": "anything",
        "normal_field": "keep-me",
    }
    res = redact(payload)
    assert res["api_key"] == REDACTED
    assert res["AuthToken"] == REDACTED
    assert res["client_SECRET"] == REDACTED
    assert res["user_password"] == REDACTED
    assert res["Authorization"] == REDACTED
    assert res["normal_field"] == "keep-me"


def test_redact_nested_and_no_mutation() -> None:
    original = {
        "count": 42,
        "flag": True,
        "nothing": None,
        "ratio": 0.5,
        "items": [
            {"secret": "hidden", "msg": "token is " + "sk-" + "1234567890abcdefghij"},
            ("AIza" + "Z" * 35, 99, False),
        ],
    }
    snapshot = copy.deepcopy(original)

    redacted = redact(original)

    assert original == snapshot
    assert redacted["count"] == 42
    assert redacted["flag"] is True
    assert redacted["nothing"] is None
    assert redacted["ratio"] == 0.5
    assert redacted["items"][0] == {
        "secret": REDACTED,
        "msg": f"token is {REDACTED}",
    }
    assert isinstance(redacted["items"][1], tuple)
    assert redacted["items"][1] == (REDACTED, 99, False)
