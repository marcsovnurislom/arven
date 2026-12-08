"""The live loop's memory guard (arven.core.memory)."""

from __future__ import annotations

import sys

import pytest

from arven.core import memory


def test_private_memory_is_measured() -> None:
    used = memory.private_mb()
    if sys.platform == "win32":
        assert used is not None and 5 < used < 100_000


@pytest.mark.parametrize(("raw", "expected"), [(None, 1500.0), ("800", 800.0), ("0", None), ("", None), ("junk", 1500.0)])
def test_limit_from_environment(monkeypatch: pytest.MonkeyPatch, raw: str | None, expected: float | None) -> None:
    if raw is None:
        monkeypatch.delenv("ARVEN_LIVE_MAX_MEMORY_MB", raising=False)
    else:
        monkeypatch.setenv("ARVEN_LIVE_MAX_MEMORY_MB", raw)
    assert memory.limit_mb() == expected


def test_over_limit() -> None:
    assert memory.over_limit(1600.0, 1500.0)
    assert not memory.over_limit(1400.0, 1500.0)
    assert not memory.over_limit(None, 1500.0) and not memory.over_limit(9e9, None)
