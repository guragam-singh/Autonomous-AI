from __future__ import annotations

import os
from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True, scope="session")
def _conductor_testing_env() -> Iterator[None]:
    prev = os.environ.get("CONDUCTOR_TESTING")
    os.environ["CONDUCTOR_TESTING"] = "1"
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("CONDUCTOR_TESTING", None)
        else:
            os.environ["CONDUCTOR_TESTING"] = prev
