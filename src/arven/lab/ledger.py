"""Append-only journal of every lab check (``data/lab/ledger.jsonl``).

Each line: time, git commit, hypothesis id, its spec and description, the stage (A / B / C / registered / verdict) and
the result. The ledger is what makes the factory honest: M (hypotheses ever checked) and K (ever incubated) come from it,
and a hypothesis that already has a validation result is never sent to validation again.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Ledger:
    path: Path
    events: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> Ledger:
        events = []
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    events.append(json.loads(line))
        return cls(path, events)

    def append(self, event: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False, default=float) + "\n")
        self.events.append(event)

    def last(self, hid: str, stage: str) -> dict[str, Any] | None:
        for e in reversed(self.events):
            if e["id"] == hid and e["stage"] == stage:
                return e
        return None

    def ids(self, stage: str) -> set[str]:
        return {e["id"] for e in self.events if e["stage"] == stage}

    def registered(self) -> dict[str, dict[str, Any]]:
        """id -> its registration event (registration happens at most once per id)."""
        return {e["id"]: e for e in self.events if e["stage"] == "registered"}

    def m_total(self, new_ids: Iterable[str] = (), budget: str | None = None) -> int:
        """Hypotheses ever checked at stage A (+ the new ones), optionally of one significance budget only
        (events written before budgets existed are "explore")."""
        ids = {e["id"] for e in self.events if e["stage"] == "A" and (budget is None or e.get("budget", "explore") == budget)}
        return len(ids | set(new_ids))

    def watched(self) -> dict[str, dict[str, Any]]:
        """id -> its watch-list event (docs/stage_lab.md section 10)."""
        return {e["id"]: e for e in self.events if e["stage"] == "watch"}

    def stage_map(self, stage: str) -> dict[str, dict[str, Any]]:
        """id -> its (latest) event of ``stage``; for the once-per-hypothesis stages "lead" and "watch_plan" (section 14)."""
        return {e["id"]: e for e in self.events if e["stage"] == stage}
