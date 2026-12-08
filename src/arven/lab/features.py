"""Lab rows: every exported S7 trade with the circumstances known when its setup was armed.

A row is one trade from ``scripts/s7_all_trades_export.py`` (``<root>/s7_study/trades_<model>_<period>.json``; only the
development, validation and forward periods - the sealed-test and stress files are never read). Its features use only
1h / 4h bars closed by the trade's ``arm_time_ms`` (:func:`arven.trade_context.context_at` plus the setup geometry the
detector fixed at arming) and the public FOMC / CPI / NFP schedule. The one fitted thing - the tercile cuts of the fib
range in ATR - is fitted on development rows only (:func:`fit_cuts`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from arven.core.macro_config import MacroEvent
from arven.features import indicators as ind
from arven.trade_context import TfBars, context_at

H1_MS = 3_600_000
PERIODS: tuple[str, ...] = ("development", "validation", "forward")
FILE_RE = re.compile(r"^trades_(?P<model>.+)_(?P<period>development|validation|forward)\.json$")
# feature columns a hypothesis may use (all categorical strings)
FEATURES: tuple[str, ...] = (
    "trend_4h", "trend_1h", "volatility", "stop_atr", "move_24h", "session", "weekday", "news",
    "side", "market_class", "market", "model", "touches", "has_fvg", "has_order_block", "zones", "range_atr",
)
# history instrument roots -> the symbols whose bars describe that market (history feed first, then the live one)
BAR_SYMBOLS = {"XAUUSD": ("XAUUSD", "XAUUSDT"), "XAGUSD": ("XAGUSDT",)}


def market_class(market: str) -> str:
    if market.startswith(("XAU", "XAG")):
        return "metals"
    if market in ("EURUSD", "GBPUSD"):
        return "fx"
    return "crypto"


def market_roots(data_dir: Path) -> dict[str, tuple[Path, tuple[str, ...]]]:
    """market -> (research root holding ``s7_study``, bar symbols). BTC lives at ``data/``, the rest under ``data/markets``."""
    out = {"BTCUSDT": (data_dir, ("BTCUSDT",))}
    markets = data_dir / "markets"
    if markets.is_dir():
        for d in sorted(markets.iterdir()):
            if (d / "s7_study").is_dir() and any(FILE_RE.match(f.name) for f in (d / "s7_study").iterdir()):
                out[d.name] = (d, BAR_SYMBOLS.get(d.name, (d.name,)))
    return out


def trade_files(root: Path, models: Iterable[str]) -> list[tuple[str, str, Path]]:
    """(model, period, path) of a root's development / validation / forward exports of the given models."""
    wanted = set(models)
    out = []
    for f in sorted((root / "s7_study").glob("trades_*.json")):
        m = FILE_RE.match(f.name)
        if m and m["model"] in wanted:
            out.append((m["model"], m["period"], f))
    return out


def stress_extra_r(costs: dict[str, Any], entry: float, stop: float) -> float:
    """Extra cost in R under the profile's stress multiplier: (multiplier - 1) x fixed slippage x 2 sides, over the stop
    distance. An approximation (the volatility part of slippage is left out); used only by the lab's stress check."""
    slip = costs.get("slippage", {})
    extra_bps = (float(slip.get("stress_multiplier", 1.0)) - 1.0) * float(slip.get("fixed_bps", 0.0)) * 2.0
    risk = abs(entry - stop)
    return 0.0 if risk <= 0 else extra_bps / 1e4 * entry / risk


def atr_at(h1: TfBars, t_ms: int) -> float:
    """1h ATR(14) of the bars closed by ``t_ms`` (nan if under 15 bars)."""
    n = h1.closed_by(t_ms)
    if n < 15:
        return float("nan")
    a = max(0, n - 24 * 60)
    return float(ind.atr(h1.high[a:n], h1.low[a:n], h1.close[a:n], 14, 14)[-1])


def geometry(trade: dict[str, Any]) -> dict[str, str]:
    kinds = {z.get("kind") for z in trade.get("smc_zones") or []}
    n_z = len(trade.get("smc_zones") or [])
    return {
        "side": "long" if int(trade["side"]) == 1 else "short",
        "touches": "4+" if len(trade.get("touches") or []) >= 4 else "3 or fewer",
        "has_fvg": "yes" if kinds & {"fvg", "ifvg"} else "no",
        "has_order_block": "yes" if "order_block" in kinds else "no",
        "zones": "0" if n_z == 0 else "1" if n_z == 1 else "2+",
    }


@dataclass(frozen=True)
class MarketBars:
    h1: TfBars
    h4: TfBars


def build_rows(market: str, files: Sequence[tuple[str, str, Path]], bars: MarketBars, events: Sequence[MacroEvent]) -> list[dict[str, Any]]:
    """Rows of one market. ``range_atr_value`` is numeric; :func:`apply_cuts` turns it into the ``range_atr`` bucket."""
    rows = []
    for model, period, path in files:
        payload = json.loads(path.read_text(encoding="utf-8"))
        costs = payload.get("costs") or {}
        for t in payload["trades"]:
            if t.get("exit_time_ms") is None or t.get("net_r") is None:
                continue  # still open: not a result yet
            arm = int(t["arm_time_ms"])
            entry, stop, side = float(t["entry"]), float(t["stop"]), int(t["side"])
            atr = atr_at(bars.h1, arm)
            l0, l1 = (t.get("level0") or {}).get("price"), (t.get("level1") or {}).get("price")
            rng = abs(float(l1) - float(l0)) / atr if l0 is not None and l1 is not None and atr > 0 else float("nan")
            row = {
                "key": f"{market}|{model}|{t['id']}", "period": period, "arm_ms": arm, "entry_ms": int(t["entry_time_ms"]),
                "exit_ms": int(t["exit_time_ms"]), "net_r": float(t["net_r"]), "stress_extra_r": stress_extra_r(costs, entry, stop),
                "market": market, "market_class": market_class(market), "model": model, "range_atr_value": rng,
            }
            row |= context_at(arm, side, entry, stop, bars.h1, bars.h4, events)
            row |= geometry(t)
            rows.append(row)
    return rows


def fit_cuts(rows: Sequence[dict[str, Any]]) -> list[float]:
    """Tercile cuts of the fib range in ATR - development rows only (no leakage into validation / forward)."""
    v = np.array([r["range_atr_value"] for r in rows if r["period"] == "development"], dtype=float)
    v = v[np.isfinite(v)]
    if len(v) < 30:
        return []
    return [float(np.quantile(v, 1 / 3)), float(np.quantile(v, 2 / 3))]


def apply_cuts(rows: Iterable[dict[str, Any]], cuts: Sequence[float]) -> None:
    for r in rows:
        v = r["range_atr_value"]
        if not cuts or not np.isfinite(v):
            r["range_atr"] = "unknown"
        else:
            r["range_atr"] = "small" if v < cuts[0] else "large" if v >= cuts[1] else "medium"


def sort_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda r: (r["arm_ms"], r["key"]))
