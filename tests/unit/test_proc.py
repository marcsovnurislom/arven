"""Helper programs start without a console window, and the live tick asks git once per process (2026-11-24)."""

from __future__ import annotations

import subprocess
import sys

import pytest

from arven.core import proc
from arven.data.storage import db


def test_run_hidden_passes_no_window_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}

    def fake_run(cmd, **kw):  # type: ignore[no-untyped-def]
        seen.update(kw, cmd=cmd)
        return subprocess.CompletedProcess(cmd, 0, "abc\n", "")

    monkeypatch.setattr(proc.subprocess, "run", fake_run)
    out = proc.run_hidden(("git", "rev-parse", "HEAD"), timeout=3)
    assert out.stdout == "abc\n"
    assert seen["cmd"] == ["git", "rev-parse", "HEAD"]
    assert seen["capture_output"] and seen["text"] and seen["check"] is False and seen["timeout"] == 3
    assert seen["stdin"] is subprocess.DEVNULL
    expected = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0  # type: ignore[attr-defined]
    assert seen["creationflags"] == expected


def test_git_commit_runs_git_once_per_process(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run_hidden(cmd, timeout):  # type: ignore[no-untyped-def]
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "deadbeef\n", "")

    db.git_commit.cache_clear()
    monkeypatch.setattr(db, "run_hidden", fake_run_hidden)
    try:
        assert [db.git_commit() for _ in range(5)] == ["deadbeef"] * 5
        assert calls == [["git", "rev-parse", "HEAD"]]
    finally:
        db.git_commit.cache_clear()
