"""The owner's S7 drawing check (arven.engine.s7_check): each rule on a hand-built setup, long = mirrored short, and no
bar after the break is ever read."""

from __future__ import annotations

import numpy as np
import pytest

from arven.engine.s7_check import DrawingCheckParams, check_drawing
from arven.engine.strategy_s7 import Line, S7Setup

P = DrawingCheckParams(max_wick_pierce_atr=0.5, cluster_min_bars=10, major_high_window_bars=400)
N, A, CROSS = 80, 20, 60
ATR = 1.0


def _bars():
    """A falling line from bar 20 (price 120, -0.5 per bar); highs sit 2 below it except at the anchors (touches);
    lows 3 below the highs. Bars after the break go wild (they must never matter)."""
    line = Line(A, 120.0, -0.5)
    i = np.arange(N)
    high = line.at(i) - 2.0
    high[:A] = 110.0  # before the line: below its start
    for t in (A, 35, 50):
        high[t] = float(line.at(t))  # touches
    high[CROSS:] = 500.0
    low = high - 3.0
    low[CROSS:] = -500.0
    return line, high, low


def _setup(line, touches=(A, 35, 50), side=1):
    return S7Setup(side=side, line=line, touches=touches, last_touch=touches[-1], h_last=0.0, range_box=None, cross_index=CROSS,
                   break_index=CROSS, level0_index=55, level0=90.0, level1_index=65, level1=100.0, arm_index=70, zone_low=94.0, zone_high=96.0)


def _mirror(line, high, low, s):
    """The same picture upside down: a short on the lows."""
    ml = Line(line.a_index, -line.a_price, -line.slope)
    return ml, -low, -high, S7Setup(**{**{f: getattr(s, f) for f in s.__slots__}, "side": -1, "line": ml})


def test_a_clean_drawing_passes():
    line, high, low = _bars()
    chk = check_drawing(_setup(line), high, low, np.full(N, ATR), P)
    assert chk.passed and chk.reasons == ()


def test_each_fault_is_found_long_and_short():
    cases = {}
    line, high, low = _bars()
    h = high.copy(); h[42] = float(line.at(42)) + 0.6 * ATR  # noqa: E702 - a wick through the line
    cases["crooked"] = (h, low, (A, 35, 50))
    h = high.copy(); h[10] = 125.0  # noqa: E702 - a higher swing high before the anchor
    cases["not_from_major"] = (h, low, (A, 35, 50))
    cases["clustered"] = (high, low, (A, 26, 50))  # 6 bars apart < 10
    for reason, (h, lo, touches) in cases.items():
        s = _setup(line, touches)
        assert check_drawing(s, h, lo, np.full(N, ATR), P).reasons == (reason,)
        ml, mh, mlo, ms = _mirror(line, h, lo, s)
        assert check_drawing(ms, mh, mlo, np.full(N, ATR), P).reasons == (reason,), reason


def test_thresholds_are_the_configured_ones():
    line, high, low = _bars()
    h = high.copy()
    h[42] = float(line.at(42)) + 0.4 * ATR
    assert check_drawing(_setup(line), h, low, np.full(N, ATR), P).passed  # 0.4 ATR < 0.5
    assert check_drawing(_setup(line), h, low, np.full(N, ATR), DrawingCheckParams(0.3, 10, 400)).reasons == ("crooked",)
    h = high.copy()
    h[10] = 125.0
    assert check_drawing(_setup(line), h, low, np.full(N, ATR), DrawingCheckParams(0.5, 10, 5)).passed  # outside a 5-bar window
    assert check_drawing(_setup(line, (A, 26, 50)), high, low, np.full(N, ATR), DrawingCheckParams(0.5, 6, 400)).passed


@pytest.mark.parametrize("side", [1, -1])
def test_no_bar_after_the_break_is_read(side):
    """Truncating the bars right after the first close beyond the line gives the same check (no look-ahead)."""
    line, high, low = _bars()
    high[42] = float(line.at(42)) + 0.6 * ATR
    s = _setup(line)
    if side == -1:
        line, high, low, s = _mirror(line, high, low, s)
    atr = np.full(N, ATR)
    full = check_drawing(s, high, low, atr, P)
    cut = check_drawing(s, high[: CROSS + 1], low[: CROSS + 1], atr[: CROSS + 1], P)
    assert full == cut and full.reasons == ("crooked",)
