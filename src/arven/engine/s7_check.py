"""S7 drawing check (the owner's "controller", 2026-11-24): is a setup's trend line drawn the way the owner draws it?

Three checks, each a complaint from the owner's 23 "wrong" trade verdicts (``data/s7_study/trade_labels.json``), with the
thresholds pre-registered for S7 v2 (``scripts/research/s7_v2.py``, commit 023105e) - nothing is fitted here:

- ``crooked``: between the line's first anchor and the first close beyond it, a wick pokes through the line by more than
  ``max_wick_pierce_atr`` ATR ("the line is crooked, a low in the middle sticks out");
- ``not_from_major``: a higher confirmed swing high (long; lower swing low for a short) stands before the line's first
  anchor within ``major_high_window_bars`` bars back from the break - S7 v2's window - ("start the line from the
  earlier low");
- ``clustered``: two counted touches are fewer than ``cluster_min_bars`` bars apart ("touches 2, 3, 4 sit in one small
  sideways range").

Only bars up to the break are read, all closed before the arming close (no look-ahead). It marks, it never changes a
signal: the owner decides (CLAUDE.md rule 5 is about data, this is about the drawing). Development check (2026-11-24,
S7 15m, 1 526 trades, all markets): crooked -0.18 R vs -0.05 R, not-from-major -0.12 vs -0.03, clustered -0.09 vs
-0.06; S7 v2 with these rules: validation -0.11 R per trade vs -0.26 for v1 - better, still negative.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from arven.engine.strategy_s7 import SWING_K, Line, S7Setup, swing_highs

REASONS = ("crooked", "not_from_major", "clustered")


@dataclass(frozen=True, slots=True)
class DrawingCheckParams:
    max_wick_pierce_atr: float
    cluster_min_bars: int
    major_high_window_bars: int


@dataclass(frozen=True, slots=True)
class DrawingCheck:
    crooked: bool
    not_from_major: bool
    clustered: bool

    @property
    def reasons(self) -> tuple[str, ...]:
        return tuple(r for r in REASONS if getattr(self, r))

    @property
    def passed(self) -> bool:
        return not self.reasons


def check_drawing(s: S7Setup, high: np.ndarray, low: np.ndarray, atr: np.ndarray, p: DrawingCheckParams) -> DrawingCheck:
    """``high`` / ``low`` / ``atr``: the S7 timeframe's bars the setup's indices refer to. A short is checked as the long
    detector sees it (the reflected series), so both sides follow exactly the same rule."""
    side = s.side
    hh = np.asarray(high, dtype=float) if side == 1 else -np.asarray(low, dtype=float)
    a_tr = np.nan_to_num(np.asarray(atr, dtype=float), nan=np.inf)
    line = Line(s.line.a_index, side * s.line.a_price, side * s.line.slope)
    a, cross = s.line.a_index, s.cross_index

    seg = np.arange(a, cross)  # bars before the first close beyond the line
    crooked = bool(seg.size and np.any(hh[a:cross] > line.at(seg) + p.max_wick_pierce_atr * a_tr[a:cross]))

    swings = swing_highs(hh)
    first = max(0, cross - p.major_high_window_bars)  # S7 v2's search window: lookback_bars back from the break
    earlier = swings[(swings >= first) & (swings < a) & (swings + SWING_K <= cross)]
    not_from_major = bool(earlier.size and np.max(hh[earlier]) > hh[a])

    t = sorted(s.touches)
    clustered = any(y - x < p.cluster_min_bars for x, y in zip(t, t[1:], strict=False))
    return DrawingCheck(crooked, not_from_major, clustered)


__all__ = ["REASONS", "DrawingCheck", "DrawingCheckParams", "check_drawing"]
