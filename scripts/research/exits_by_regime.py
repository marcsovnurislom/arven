"""Stage 3 - exits: when to hold for a big target, when to take small steps. Pre-registered (2026-11-25, owner: "the TP
ladder and stops seem wrong; know when to wait for a big TP and when to fix small by steps"). sha256 logged in
data/research/exits_by_regime_prereg.log BEFORE any run.

Earlier exit work (not repeated): S7 managements V0 / BE_TP1 / LADDER / PRE_BE_LADDER / RUNNER on BTC (no variant helps,
scripts/research/s7_management.py); S4 breakeven and fixed 2R/3R (worse); S7-Fit grid of stop x target x filter under a
70 % win-rate constraint (scripts/research/s7_fit_search2.py). What has NOT been tested: choosing the exit BY THE MARKET
STATE at the fill, scored on expected R (not on win rate).

Data: data/s7_fit/<market>_<period>.npz (scripts/research/s7_fit.py): per S7 fill, the first minute the price reached
+0.1 ... +4.0 R and the stop; stop S2 (the live one), entry E1 (the live one), the live detectors 15m / 30m / 1h v1_fvg and
15m v2_fvg (S7 v2); 9 markets with history; development decides, validation tests, the new data (2026-07 ->) is a check.
Same-minute target and stop -> stop (rule 4); time exit at 7 days at that minute's close; costs: the market's per-side
cost on the whole position, in R of the trade. Signals independent (as the live stores).

EXITS (7): a single full target at 0.5 / 1 / 1.5 / 2 / 3 / 4 R, or a ladder of thirds at 1 / 2 / 3 R (stop unchanged).
STATE at the fill (fixed now, causal features already in the files): "strong trend" = ADX(14) > 25 AND the 4h trend
(close vs EMA50) with the trade; everything else = "other".

POLICY A (by state): for each state, the exit with the highest development mean R in that state.
POLICY B (one exit for all): the exit with the highest development mean R on all development trades.
VERDICT (fixed now): SUPPORTED only if on VALIDATION mean R(A) - mean R(B) > 0 with the paired bootstrap 95 % interval
(2000 draws, seed 7) wholly above 0, AND mean R(A) > 0. Otherwise NOT SUPPORTED. If A and B pick the same exits the
answer is "state does not change the best exit" (NOT SUPPORTED). No other state, exit or threshold is tried on these numbers.
Also printed (descriptive, the owner's question): per state, the share of trades reaching +1 / +2 / +3 R before the stop
and the mean R of every exit, per period.

Usage: PYTHONPATH=src python scripts/research/exits_by_regime.py
Output: data/research/exits_by_regime.json, a line in data/research/exits_by_regime_eval.log
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
FIT = ROOT / "data/s7_fit"
MARKETS = ["BTCUSDT", "XAUUSD", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT", "DOGEUSDT", "ADAUSDT", "LINKUSDT"]
FORWARD_NAME = {"XAUUSD": "XAUUSDT"}
VARIANTS = ("15m|v1_fvg", "30m|v1_fvg", "1h|v1_fvg", "15m|v2_fvg")
ENTRY, STOP, HI = "E1", "S2", 5  # horizon index 5 = 10080 min = 7 days
EXITS = {"T0.5": [0.5], "T1": [1.0], "T1.5": [1.5], "T2": [2.0], "T3": [3.0], "T4": [4.0], "L1-2-3": [1.0, 2.0, 3.0]}
STATES = ("strong_trend", "other")
DRAWS, SEED = 2000, 7


def load(period: str) -> dict[str, np.ndarray]:
    parts = []
    for m in MARKETS:
        name = FORWARD_NAME.get(m, m) if period == "forward" else m
        p = FIT / f"{name}_{period}.npz"
        if not p.exists():
            continue
        z = np.load(p)
        rows = np.isin(z["variant"], VARIANTS) & (z["entry"] == ENTRY)
        lv = np.round(z["levels"], 2)
        tp = z[f"tp_{STOP}"][rows]
        sl = z[f"sl_{STOP}"][rows]
        hmin = int(z["horizons"][HI])
        risk = z[f"risk_{STOP}"][rows]
        fill, side = z["fill"][rows], z["side"][rows]
        r_time = (z["close_at"][rows, HI] - fill) * side / risk
        cost = 2 * float(z["cost_side_bps"]) / 1e4 * fill / risk
        res = {}
        for name_x, targets in EXITS.items():
            legs = []
            for t in targets:
                k = int(np.flatnonzero(np.isclose(lv, t))[0])
                hit = (tp[:, k] < sl) & (tp[:, k] <= hmin)
                stopped = (sl <= tp[:, k]) & (sl <= hmin)
                legs.append(np.where(hit, t, np.where(stopped, -1.0, r_time)))
            res[name_x] = np.mean(legs, axis=0) - cost
        reach = {f"reach_{t}R": (tp[:, int(np.flatnonzero(np.isclose(lv, t))[0])] < sl) for t in (1.0, 2.0, 3.0)}
        strong = (z["f_adx_fill"][rows] > 25) & (z["f_trend_4h"][rows] > 0)
        parts.append({**res, **reach, "strong": strong, "ok": np.isfinite(r_time) & (risk > 0)})
    out = {k: np.concatenate([p[k] for p in parts]) for k in parts[0]}
    ok = out.pop("ok")
    return {k: v[ok] for k, v in out.items()}


def state_mask(d: dict, s: str) -> np.ndarray:
    return d["strong"] if s == "strong_trend" else ~d["strong"]


def describe(d: dict) -> dict:
    out = {}
    for s in STATES:
        m = state_mask(d, s)
        out[s] = {"n": int(m.sum()), **{k: float(d[k][m].mean()) for k in ("reach_1.0R", "reach_2.0R", "reach_3.0R")},
                  **{x: float(d[x][m].mean()) for x in EXITS}}
    out["all"] = {"n": int(len(d["strong"])), **{x: float(d[x].mean()) for x in EXITS}}
    return out


def policy_r(d: dict, choice: dict[str, str]) -> np.ndarray:
    return np.where(d["strong"], d[choice["strong_trend"]], d[choice["other"]])


def main() -> None:
    data = {p: load(p) for p in ("development", "validation", "forward")}
    out: dict = {"describe": {p: describe(d) for p, d in data.items()}}
    for p, desc in out["describe"].items():
        print(f"\n== {p}")
        for s, v in desc.items():
            reach = "  ".join(f"{k}={v[k]:.0%}" for k in ("reach_1.0R", "reach_2.0R", "reach_3.0R") if k in v)
            print(f"  {s:13s} n={v['n']:5d} {reach}")
            print("      " + "  ".join(f"{x}:{v[x]:+.3f}" for x in EXITS))
    dev = out["describe"]["development"]
    a = {s: max(EXITS, key=lambda x: dev[s][x]) for s in STATES}
    b_exit = max(EXITS, key=lambda x: dev["all"][x])
    b = dict.fromkeys(STATES, b_exit)
    out["policy_A"], out["policy_B"] = a, b
    print(f"\nPolicy A (by state, chosen on development): {a}   Policy B (one exit): {b_exit}")
    rng = np.random.default_rng(SEED)
    for p, d in data.items():
        ra, rb = policy_r(d, a), policy_r(d, b)
        diff = ra - rb
        boots = [diff[rng.integers(0, len(diff), len(diff))].mean() for _ in range(DRAWS)]
        out[p] = {"n": int(len(diff)), "mean_A": float(ra.mean()), "mean_B": float(rb.mean()), "total_A": float(ra.sum()),
                  "total_B": float(rb.sum()), "diff": float(diff.mean()), "diff_ci95": [float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5))]}
        print(f"  {p:11s} n={len(diff):5d} A {ra.mean():+.3f} ({ra.sum():+.1f} R)  B {rb.mean():+.3f} ({rb.sum():+.1f} R)  "
              f"A-B {diff.mean():+.3f} CI {out[p]['diff_ci95']}")
    v = out["validation"]
    ok = a != b and v["diff_ci95"][0] > 0 and v["mean_A"] > 0
    out["verdict"] = "SUPPORTED" if ok else "NOT SUPPORTED"
    print("\nVERDICT:", out["verdict"])
    (ROOT / "data/research/exits_by_regime.json").write_text(json.dumps(out, indent=1))
    with open(ROOT / "data/research/exits_by_regime_eval.log", "a") as fh:
        fh.write(f"{datetime.now(UTC).isoformat()} verdict={out['verdict']} A={a} B={b_exit} val_diff={v['diff']:+.4f} ci={v['diff_ci95']} val_A={v['mean_A']:+.4f}\n")


if __name__ == "__main__":
    main()
