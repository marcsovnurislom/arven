"""What the entry hypotheses under forward check hold right now, and what their history would have meant for a plain
account (docs/stage_lab.md section 15).

Information only. The positions are PAPER positions of unconfirmed hypotheses; nothing here places, sizes or recommends
a trade (CLAUDE.md rules 6 and 12). The figures are history with costs, drawdown and a buy-and-hold baseline, not a
forecast.

Both functions reuse the lab's own simulators (:func:`arven.lab.entries.simulate`, :func:`~arven.lab.entries.carry_rows`):
the position shown today is exactly the trade the lab will score when it closes (tests/lab/test_lab_today.py).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np

from arven.lab import entries as le
from arven.lab.entries import DAY, H1, EntryRule, Market
from arven.lab.evaluate import MONTH_MS

CARRY = ("funding_carry", "funding_carry_b")


def _open_signal(m: Market, i: int, side: int, hold: int) -> dict[str, Any]:
    """The open (or about to open) trade of the signal at bar ``i``, marked at the last closed bar."""
    signal_ms = int(m.t[i] + H1)
    if i + 1 >= len(m.t):  # the signal came on the last closed bar: the entry is the next bar's open
        return {"state": "pending", "side": side, "entry_ms": signal_ms, "exit_ms": signal_ms + hold * H1}
    entry_ms, entry = int(m.t[i + 1]), float(m.o[i + 1])
    last_ms, last = int(m.t[-1] + H1), float(m.c[-1])
    gross = side * (last / entry - 1)
    frac = gross - le._cost_frac(m, i) - le._funding_frac(m, entry_ms, last_ms, side)  # as if closed now, both sides paid
    return {"state": "open", "side": side, "entry_ms": entry_ms, "entry": entry, "exit_ms": entry_ms + hold * H1,
            "gross_pct": gross * 100, "net_pct": frac * 100, "net_r": frac * entry / float(m.atr[i])}


def _open_carry(m: Market, e: int, hold: int, basis: bool) -> dict[str, Any]:
    """The open carry hold entered at bar ``e``: funding received so far, the hedge's price result if spot is known."""
    if e >= len(m.t):
        entry_ms = int(m.t[-1] + H1)
        return {"state": "pending", "side": -1, "entry_ms": entry_ms, "exit_ms": entry_ms + hold * H1}
    entry_ms, last_ms = int(m.t[e]), int(m.t[-1] + H1)
    a = np.searchsorted(m.f_time, entry_ms, side="right")
    b = np.searchsorted(m.f_time, last_ms, side="right")
    earned = float(m.f_rate[a:b].sum())
    hedge = None
    if basis and len(m.spot_t):
        se = le.spot_open_at(m, entry_ms)
        k = int(np.searchsorted(m.t, int(m.spot_t[-1])))  # the latest hour that has both a spot and a perpetual bar
        if se and k < len(m.t) and int(m.t[k]) == int(m.spot_t[-1]) and k >= e:
            hedge = (float(m.spot_o[-1]) / se - 1) - (float(m.o[k]) / float(m.o[e]) - 1)
    cost = 2 * (m.costs.side_bps + le.SPOT_SIDE_BPS) / 1e4
    return {"state": "open", "side": -1, "entry_ms": entry_ms, "entry": float(m.o[e]), "exit_ms": entry_ms + hold * H1,
            "funding_pct": earned * 100, "hedge_pct": None if hedge is None else hedge * 100,
            "net_pct": (earned + (hedge or 0.0) - cost) * 100, "net_r": (earned + (hedge or 0.0) - cost) * 100}


def _waiting(m: Market, h: EntryRule) -> dict[str, Any]:
    """What would open a trade on a flat market (only for the families where one number says it)."""
    prm = dict(h.params)
    last = float(m.c[-1])
    if h.family == "donchian" and len(m.t) >= prm["N"]:
        up = float(m.h[-prm["N"]:].max())
        out = {"wait": "breakout", "level_up": up, "up_pct": (up / last - 1) * 100}
        if h.mode == "both":
            dn = float(m.l[-prm["N"]:].min())
            out |= {"level_down": dn, "down_pct": (dn / last - 1) * 100}
        return out
    if h.family in CARRY and prm["variant"] == "high" and len(m.f_rate) >= 9:
        return {"wait": "funding", "mean_rate_bps": float(m.f_rate[-9:].mean()) * 1e4, "thr_bps": prm["thr"] * 1e4}
    return {}


def positions(h: EntryRule, world: Sequence[Market]) -> list[dict[str, Any]]:
    """One entry per market of the hypothesis: an open trade, a trade opening at the next bar, or flat."""
    out: list[dict[str, Any]] = []
    prm = dict(h.params)
    fn = le.FAMILIES[h.family][0]
    if fn is None and h.family not in CARRY:
        return out  # cross-market families (xs_mom) are not shown market by market
    for m in h.markets(world):
        pend: list[tuple[int, int]] = []
        if h.family in CARRY:
            le.carry_rows(m, prm["variant"], prm["thr"], prm["days"], basis=h.family == "funding_carry_b", pending=pend)
            state = _open_carry(m, pend[0][1], prm["days"] * 24, h.family == "funding_carry_b") if pend else None
        else:
            idx, sides = fn(m, **prm, mode=h.mode)
            le.simulate(m, idx, sides, h.hold, pending=pend)
            state = _open_signal(m, pend[0][0], pend[0][1], h.hold) if pend else None
        out.append({"market": m.name, "as_of_ms": int(m.t[-1] + H1), "last": float(m.c[-1])}
                   | (state or ({"state": "flat"} | _waiting(m, h))))
    return out


def _buy_hold(ms: Sequence[Market], a: int, b: int) -> dict[str, Any]:
    """Equal shares bought at the period's start and held: average % per month, and the largest fall from a peak on the
    days when every market already trades."""
    per_month, paths = [], []
    start = max((int(m.t[np.searchsorted(m.t, a)]) for m in ms if np.searchsorted(m.t, a) < len(m.t)), default=None)
    if start is None or start >= b:
        return {}
    grid = np.arange(start, b, DAY, dtype=np.int64)
    for m in ms:
        i, j = int(np.searchsorted(m.t, a)), int(np.searchsorted(m.t, b))
        if j - i < 48:
            continue
        per_month.append((float(m.c[j - 1]) / float(m.o[i]) - 1) * 100 / ((int(m.t[j - 1]) + H1 - int(m.t[i])) / MONTH_MS))
        k = np.clip(np.searchsorted(m.t, grid, side="right") - 1, 0, len(m.t) - 1)
        paths.append(m.c[k] / m.c[k[0]])
    if not paths:
        return {}
    value = np.mean(paths, axis=0)
    fall = float((1 - value / np.maximum.accumulate(value)).max()) * 100
    return {"bh_month_pct": float(np.mean(per_month)), "bh_fall_pct": fall}


def practical(h: EntryRule, world: Sequence[Market]) -> list[dict[str, Any]]:
    """Per period: what the hypothesis's closed trades added up to for an account split in equal shares over its markets,
    one share per position and no leverage. Results are booked when a trade closes; the drawdown is of that closed-trade
    curve, in % of the starting capital. For price entries the same markets bought and held are the baseline."""
    ms = h.markets(world)
    if not ms:
        return []
    trades = h.trades(world)
    out = []
    for period in ("development", "validation", "forward"):
        if period not in ms[0].periods:
            continue
        a, b = ms[0].periods[period]
        b = min(b, max(int(m.t[-1] + H1) for m in ms))
        live = [m for m in ms if np.searchsorted(m.t, b) - np.searchsorted(m.t, a) >= 48]
        months = (b - a) / MONTH_MS
        if months <= 0 or not live:
            continue
        tr = sorted((r for r in trades if r["period"] == period), key=lambda r: r["exit_ms"])
        pnl = np.array([r["net_pct"] for r in tr], dtype=float) / len(live)
        curve = np.r_[0.0, np.cumsum(pnl)]
        monthly = np.bincount(((np.array([r["exit_ms"] for r in tr], dtype=np.int64) - a) // MONTH_MS).astype(int), weights=pnl,
                              minlength=max(1, math.ceil(months))) if len(tr) else np.zeros(1)
        row = {"period": period, "months": months, "markets": len(live), "trades": len(tr), "month_pct": float(pnl.sum() / months),
               "worst_month_pct": float(monthly.min()), "max_dd_pct": float((np.maximum.accumulate(curve) - curve).max())}
        out.append(row | ({} if h.family in CARRY else _buy_hold(live, a, b)))
    return out
