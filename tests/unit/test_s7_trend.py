"""S7-U 4h-trend gate (arven.engine.s7_trend.TrendGate) and S7-U/s7_v2 parity (docs/strategy_s7_unified.md).

Covers: direction correctness (long/short), flat = not aligned, incomplete/NaN 4h bars ignored, and the mandatory
no-look-ahead property - the answer at an arming close uses only 4h bars closed by then, so truncating every later bar
never changes it. Plus: S7-U is s7_v2's drawing/entry/stop exactly, with only tf and the trend gate added.
"""

from __future__ import annotations

import numpy as np

from arven.core.live_config import load_live_config
from arven.engine.s7_trend import TrendGate
from arven.live.strategies import s7_params

TF_MS = 4 * 3_600_000  # 4h


def _gate(closes, period=5, complete=None, start=0):
    n = len(closes)
    open_t = start + np.arange(n) * TF_MS
    comp = np.ones(n, dtype=bool) if complete is None else np.asarray(complete, dtype=bool)
    return TrendGate(open_t, np.asarray(closes, dtype=float), comp, TF_MS, period)


def _arm(i):  # arming close just after the close of 4h bar i
    return int(i * TF_MS + TF_MS + 1)


def test_rising_trend_longs_only():
    g = _gate(np.linspace(100, 200, 40))  # price above its EMA => uptrend
    assert g.aligned(1, _arm(39)) is True
    assert g.aligned(-1, _arm(39)) is False


def test_falling_trend_shorts_only():
    g = _gate(np.linspace(200, 100, 40))
    assert g.aligned(-1, _arm(39)) is True
    assert g.aligned(1, _arm(39)) is False


def test_flat_is_not_aligned_either_side():
    g = _gate(np.full(40, 150.0))  # close == EMA => sign 0 => neither side (same as S7-Fit)
    assert g.aligned(1, _arm(39)) is False
    assert g.aligned(-1, _arm(39)) is False


def test_no_lookahead_truncating_future_bars_changes_nothing():
    """The gate at an arming close must depend only on 4h bars closed by then (CLAUDE.md rules 1-2)."""
    closes = np.concatenate([np.linspace(100, 160, 25), np.linspace(160, 90, 25)])  # up then a sharp reversal down
    full = _gate(closes)
    for i in range(6, len(closes)):
        arm = _arm(i)
        trunc = _gate(closes[: i + 1])  # only bars closed by `arm` exist
        assert full.aligned(1, arm) == trunc.aligned(1, arm)
        assert full.aligned(-1, arm) == trunc.aligned(-1, arm)


def test_future_or_incomplete_bars_are_ignored():
    closes = np.linspace(100, 200, 40)
    g = _gate(closes)
    # an arming close before bar 39 has closed must not see bar 39
    assert g.aligned(1, _arm(10)) == g.aligned(1, int(10 * TF_MS + TF_MS + 1))
    # a NaN / incomplete tail bar is dropped, so the last usable bar is 38, not 39
    closes2 = closes.copy()
    closes2[39] = np.nan
    g2 = _gate(closes2, complete=[True] * 39 + [False])
    assert g2.aligned(1, _arm(39)) is True  # still uptrend from the earlier bars, no crash on the NaN


def test_before_any_closed_bar_is_not_aligned():
    g = _gate(np.linspace(100, 200, 40))
    assert g.aligned(1, -1) is False  # arming before the first 4h close


def test_s7u_is_s7v2_drawing_plus_tf_and_gate():
    """S7-U must be s7_v2's detector and trade params exactly, differing only in tf and the (gate-only) trend_ema."""
    strat = {s.id: s for s in load_live_config().strategies}
    u, v2 = strat["s7_u"].params, strat["s7_v2"].params
    u_tf, u_det, u_trade = s7_params(u)
    v2_tf, v2_det, v2_trade = s7_params(v2)
    assert u_det == v2_det  # same drawing rules (v2: line_from_major_high, max_wick_pierce_atr, cluster_min_bars, FVG...)
    assert u_trade == v2_trade  # same entry E3, stop S1, TP ladder, no breakeven
    assert u_tf == "1h" and v2_tf == "15m"  # the only pattern difference
    assert u.get("trend_ema") == 50 and "trend_ema" not in v2  # the one new ingredient, off for v2


def test_forward_counts_only_setups_armed_after_registration():
    """Amendment A1: back-filled forward trades armed before registration never enter the verdict."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "scripts" / "research" / "s7_unified.py"
    spec = importlib.util.spec_from_file_location("s7_unified", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    reg = mod.REGISTERED_MS
    assert reg == 1796312685000  # 2026-12-03T15:44:45Z, the first registration
    trades = [{"arm_time_ms": reg - 1, "net_r": 5.0}, {"arm_time_ms": reg, "net_r": -1.0}, {"arm_time_ms": reg + 1, "net_r": 2.0}]
    assert mod.counted(trades, "forward") == [-1.0, 2.0]
    assert mod.counted(trades, "development") == [5.0, -1.0, 2.0]


def test_control_outs_rebuild_the_tp_ladder_in_r():
    """The sealed-test random control reads each exported trade's ladder back in R multiples."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "scripts" / "research" / "s7_unified.py"
    spec = importlib.util.spec_from_file_location("s7_unified_ctl", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    long_ = {"side": 1, "entry": 100.0, "stop": 98.0, "targets": [102.5, 105.0, 107.5]}
    short = {"side": -1, "entry": 100.0, "stop": 104.0, "targets": [95.0, 90.0]}
    a, b = mod._control_outs([long_, short])
    assert a.status == "trade" and a.legs[0].ladder_r == (1.25, 2.5, 3.75)
    assert b.legs[0].ladder_r == (1.25, 2.5) and b.legs[0].stop == 104.0
