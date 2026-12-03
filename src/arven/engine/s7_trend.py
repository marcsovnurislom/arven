"""4h-trend direction gate for S7 (S7-U, pre-registered in ``docs/strategy_s7_unified.md``, 2026-12-03).

One code path (CLAUDE.md rule 8): the live strategy (:class:`arven.live.strategies.S7Strategy`, when its config has
``trend_ema``) and the research evaluation (``scripts/research/s7_unified.py`` via the ``keep`` hook of
``scripts/s7_all_trades_export.export``) both build the same :class:`TrendGate` and keep a setup only if its side
agrees with the 4h trend. The agreement test is exactly S7-Fit's
(:class:`arven.live.strategies.S7FitStrategy`): the last 4h bar *closed by the arming close* must be on the setup's
side of its ``EMA(period)``. Only closed, finite 4h bars are used (no look-ahead; CLAUDE.md rules 1-2).
"""

from __future__ import annotations

import numpy as np

from arven.features.indicators import ema


class TrendGate:
    """Direction gate from one higher-timeframe (4h) close series and an EMA period.

    Build it once per market/period from the 4h :class:`arven.core.series.BarSeries`; call :meth:`aligned` per setup.
    """

    def __init__(self, open_time_ms: np.ndarray, close: np.ndarray, complete: np.ndarray, tf_ms: int, period: int) -> None:
        close = np.asarray(close, dtype=float)
        ok = np.asarray(complete, dtype=bool) & np.isfinite(close)
        self.close_time_ms = np.asarray(open_time_ms)[ok] + tf_ms  # a bar is available only at its close
        self.close = close[ok]
        self.ema = ema(self.close, period, min_count=period)

    def aligned(self, side: int, arm_close_ms: int) -> bool:
        """True if the last 4h bar closed by ``arm_close_ms`` is on ``side``'s side of its EMA (0 = flat = not aligned)."""
        i = int(np.searchsorted(self.close_time_ms, arm_close_ms, side="right")) - 1
        return bool(i >= 0 and np.isfinite(self.ema[i]) and np.sign(self.close[i] - self.ema[i]) == side)
