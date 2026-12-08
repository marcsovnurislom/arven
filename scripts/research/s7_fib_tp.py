"""Every live S7 version with ONLY the take-profit plan changed (owner, 2026-12-04) - exploratory comparison.

New plan ("fibtp"): TP1 at fib 1.618, TP2 at fib 2.1, TP3 at fib 2.618 of the setup's own grid (fib 0 = level 0, fib 1 =
level 1); close 50 % at TP1 and move the stop to break-even (the fill), close 30 % at TP2 and move the stop to TP1, the
last 20 % at TP3 - the existing ``LADDER`` management. Everything else (detector, entry, stop, filters, S7-U's 4h-trend
gate, costs, simulator) is the model's live configuration from ``config/live.yaml``, unchanged; "orig" re-runs it as is.

Periods: development, validation, forward. The sealed test is NOT used (it was opened once for S7-U on 2026-12-04).
This is an exploratory comparison on already-seen data, not a pre-registered test: nothing here is a verdict.

Variant 2 ("fibtp_l1", owner 2026-12-04): the same targets, but after TP2 the stop goes to fib 1.0 (level 1).

Output: data/research/s7_fib_tp/<instrument>/trades_<model>_<period>_<variant>.json and summary.json.
Usage: ARVEN_DB_WAIT_SECONDS=900 PYTHONPATH=src python scripts/research/s7_fib_tp.py <INSTRUMENT> [periods...]
       PYTHONPATH=src python scripts/research/s7_fib_tp.py --summary
"""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import s7_all_trades_export as ex  # noqa: E402

from arven.core.timeframes import Timeframe  # noqa: E402
from arven.engine.s7_trend import TrendGate  # noqa: E402
from arven.live.review import forward_review  # noqa: E402

ROOT = Path("data/research/s7_fib_tp")
FIB_TP = {"tp1_fib": 1.618, "tp2_band": (2.1, 2.1), "tp3_fib": 2.618, "management": "LADDER"}
# variant 2 (owner, 2026-12-04): the same targets; after TP2 the stop goes to fib 1.0 (level 1) instead of TP1
PLANS = {"orig": None, "fibtp": FIB_TP, "fibtp_l1": FIB_TP | {"management": "LADDER_L1"}}
VARIANTS = ("orig", "fibtp")  # default run; --variants fibtp_l1 adds the second plan later
ALL_VARIANTS = tuple(PLANS)
HISTORY = ["BTCUSDT", "XAUUSD", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT", "DOGEUSDT", "ADAUSDT", "LINKUSDT"]
FORWARD = ["BTCUSDT", "XAUUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT", "DOGEUSDT", "ADAUSDT", "LINKUSDT", "XAGUSDT", "EURUSD", "GBPUSD"]
PERIODS = ("development", "validation", "forward")

_orig_s7_params = ex.s7_params
_variant = {"name": "orig"}


def _patched_s7_params(cfg):  # noqa: ANN001, ANN202
    tf, p, tp = _orig_s7_params(cfg)
    plan = PLANS[_variant["name"]]
    return (tf, p, tp) if plan is None else (tf, p, dataclasses.replace(tp, **plan))


ex.s7_params = _patched_s7_params  # export() resolves s7_params from its module globals


def keep_for(d: ex.Data, cfg: dict):
    if not cfg.get("trend_ema"):
        return None
    h4 = d.bars[Timeframe.H4]
    gate = TrendGate(h4.open_time_ms, h4.close, h4.complete, Timeframe.H4.ms, int(cfg["trend_ema"]))
    return lambda s, arm: gate.aligned(s.side, arm)


def run(instrument: str, periods: list[str], variants: tuple[str, ...] = VARIANTS) -> None:
    out = ROOT / instrument
    out.mkdir(parents=True, exist_ok=True)
    models = ex.models()
    for period in periods:
        if instrument not in (FORWARD if period == "forward" else HISTORY):
            continue
        d = ex.Data(instrument, period)
        if len(d.m) == 0:
            print(f"{instrument} {period}: no data", flush=True)
            continue
        for model, cfg in models.items():
            keep = keep_for(d, cfg)
            for v in variants:
                _variant["name"] = v
                s = ex.export(d, instrument, model, cfg, period, out, keep=keep, tag=f"_{v}")
                print(f"{instrument} {period} {model} {v}: {s['trades']} trades {s['total_r']:+.1f} R", flush=True)
        _variant["name"] = "orig"


def _stats(trades: list[dict]) -> dict:
    rs = np.array([t["net_r"] for t in trades])
    rev = forward_review(list(rs), min_closed=30)
    tp1 = np.mean([any(r.startswith("TP1") or r == "tp1" or "TP1" in r for r in t["exit_reasons"]) for t in trades]) if trades else None
    return {"n": len(rs), "win_rate": float(np.mean(rs > 0)) if len(rs) else None, "total_r": float(rs.sum()),
            "mean_r": rev["mean_r"], "ci": [rev["ci_low"], rev["ci_high"]], "profit_factor": rev.get("profit_factor"),
            "max_dd_r": rev.get("max_dd_r"), "tp1_hit": None if tp1 is None else float(tp1)}


def summary() -> None:
    files = sorted(ROOT.glob("*/trades_*_*_*.json"))
    pooled: dict[str, list[dict]] = {}
    per_market: dict[str, list[dict]] = {}
    for f in files:
        p = json.loads(f.read_text(encoding="utf-8"))
        v = next(x for x in sorted(ALL_VARIANTS, key=len, reverse=True) if f.stem.endswith("_" + x))
        key = f"{p['model']}|{p['period']}|{v}"
        pooled.setdefault(key, []).extend(p["trades"])
        per_market.setdefault(f"{key}|{f.parent.name}", []).extend(p["trades"])
    res = {"pooled": {k: _stats(t) for k, t in sorted(pooled.items())},
           "per_market": {k: {"n": len(t), "total_r": float(sum(x["net_r"] for x in t))} for k, t in sorted(per_market.items())}}
    (ROOT / "summary.json").write_text(json.dumps(res, indent=1, default=float), encoding="utf-8")
    models = sorted({k.split("|")[0] for k in pooled})
    for m in models:
        for per in PERIODS:
            row = []
            for v in ALL_VARIANTS:
                s = res["pooled"].get(f"{m}|{per}|{v}")
                row.append("-" if s is None else f"n={s['n']:4d} win={s['win_rate'] or 0:.0%} mean={s['mean_r'] if s['mean_r'] is not None else float('nan'):+.3f} tot={s['total_r']:+7.1f}")
            print(f"{m:20s} {per:11s} " + "  ".join(f"{v}[{r}]" for v, r in zip(ALL_VARIANTS, row, strict=True)))


if __name__ == "__main__":
    a = sys.argv[1:]
    if a == ["--summary"]:
        summary()
    else:
        variants = VARIANTS
        if "--variants" in a:
            i = a.index("--variants")
            variants = tuple(a[i + 1].split(","))
            a = a[:i] + a[i + 2:]
        run(a[0], a[1:] or list(PERIODS), variants)
