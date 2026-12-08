"""Meta-strategy stage 2 - strategy rotation, pre-registered check (2026-11-25, owner: "yes, start" stage 2).

Rule written and its sha256 logged (data/research/meta_rotation_prereg.log) BEFORE any result of this rule was seen.

Why this rule and not another condition filter: condition filters (trend / ADX / volatility / weekend, docs/signal_patterns.md),
the ML veto filter (docs/ml_signal_filter.md), strategy agreement (forward, not supported) and the daily-trend S7 filter
(scripts/research/s7_v3.py) were all tested and failed. What has not been tested is whether a strategy's OWN recent
results tell when it works (equity-curve / rotation). It is deterministic, has no fitted thresholds and one parameter
chosen now (30, the project's usual minimum sample).

RULE "M30" (one rule, no variants):
  A signal of strategy s with entry time t is TAKEN only if the last 30 trades of s - pooled over all markets - whose
  EXIT time is < t (closed before the decision, no look-ahead) have mean net R > 0. Fewer than 30 such trades ->
  NOT taken (NO_TRADE is the default). Exits are exactly the strategy's own; R are net of the stored costs.

EVALUATION (fixed now):
  (A) history, deciding: the S7 trade lists of scripts/research/all_markets.py (6 S7 variants x 10 markets, CFD costs).
      The trailing window runs through development into validation (warm-up only); the VALIDATION trades decide.
      Development is reported for information.
  (B) live forward 2026-07-01 -> today, all live strategies, 12 markets (data/signals stores; exit = last update time).
      DISCLOSURE: before writing this rule the per-strategy forward totals were looked at (S6 strongly positive since
      2026-10-28), so (B) is not clean - it is a consistency check, not evidence.
  Control for each: random selection of the same number of trades PER STRATEGY from that strategy's candidates in the
  same period, 2000 draws, seed 7.
  SUPPORTED only if in (A) validation: taken >= 100 trades, mean net R of taken > 0, and above the control's 95th
  percentile; and in (B): taken mean net R > 0. Otherwise NOT SUPPORTED. No other window length is tried on these numbers.
  Sealed test (2025-01 -> 2026-07) is never read. One-at-a-time position gating is not modelled (signals independent,
  as in the live stores); costs x4 are not available per trade and not reported.

Usage: PYTHONPATH=src python scripts/research/meta_rotation.py
Output: data/research/meta_rotation.json, a line in data/research/meta_rotation_eval.log.
"""

from __future__ import annotations

import bisect
import glob
import json
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
WINDOW = 30
MIN_TAKEN = 100
DRAWS, SEED = 2000, 7
FORWARD_FROM_MS = int(datetime(2026, 7, 1, tzinfo=UTC).timestamp() * 1000)


def history_trades() -> dict[str, list[dict]]:
    """{period: [{strategy, market, entry, exit, r}]} from the all_markets research files."""
    out: dict[str, list[dict]] = {"development": [], "validation": []}
    files = glob.glob(str(ROOT / "data/research/all_markets_*.json")) + glob.glob(str(ROOT / "data/markets/*/research/all_markets_*.json"))
    for f in sorted(files):
        if "summary" in f:
            continue
        d = json.loads(Path(f).read_text())
        if d["period"] not in out:
            continue
        for sid, v in d["strategies"].items():
            for t in v["trades"]:
                out[d["period"]].append({"strategy": sid, "market": d["instrument"], "entry": t["entry_ms"], "exit": t["exit_ms"], "r": t["r"]})
    return out


def forward_trades() -> list[dict]:
    roots = [(ROOT / "data", "BTCUSDT")] + [(Path(p), Path(p).name) for p in sorted(glob.glob(str(ROOT / "data/markets/*"))) if (Path(p) / "paper").exists()]
    out: list[dict] = []
    for base, market in roots:
        summ = base / "paper" / "strategies_summary.json"
        if not summ.exists():
            continue
        exits: dict[tuple, int] = {}
        for store in glob.glob(str(base / "signals" / "*")):
            sp = Path(store)
            if not (sp / "signals.jsonl").exists():
                continue
            last: dict[str, int] = {}
            if (sp / "updates.jsonl").exists():
                for line in (sp / "updates.jsonl").read_text().splitlines():
                    if line.strip():
                        u = json.loads(line)
                        last[u["signal_id"]] = max(last.get(u["signal_id"], 0), u["time_ms"])
            for line in (sp / "signals.jsonl").read_text().splitlines():
                if line.strip():
                    s = json.loads(line)
                    if s["signal_id"] in last:
                        exits[(s["strategy_id"], s["event_time_ms"], s["side"])] = last[s["signal_id"]]
        for t in json.loads(summ.read_text())["trades"]:
            key = (t["strategy"], t["t"], t["side"])
            if t["t"] >= FORWARD_FROM_MS and t["r"] is not None and key in exits:
                out.append({"strategy": t["strategy"], "market": market, "entry": t["t"], "exit": exits[key], "r": t["r"]})
    return out


def apply_m30(trades: list[dict], warmup: list[dict] = ()) -> list[bool]:
    """Taken flags for ``trades`` (trailing history = warmup + trades, by exit time, per strategy, all markets)."""
    hist: dict[str, list[tuple[int, float]]] = {}
    for t in [*warmup, *trades]:
        hist.setdefault(t["strategy"], []).append((t["exit"], t["r"]))
    for h in hist.values():
        h.sort()
    keys = {s: [e for e, _ in h] for s, h in hist.items()}
    cums = {s: np.concatenate([[0.0], np.cumsum([r for _, r in h])]) for s, h in hist.items()}
    taken = []
    for t in trades:
        k = bisect.bisect_left(keys[t["strategy"]], t["entry"])  # exits strictly before the entry
        if k < WINDOW:
            taken.append(False)
            continue
        c = cums[t["strategy"]]
        taken.append(bool((c[k] - c[k - WINDOW]) / WINDOW > 0))
    return taken


def stats(r: list[float]) -> dict:
    a = np.asarray(r, dtype=float)
    if a.size == 0:
        return {"n": 0}
    sd = float(a.std(ddof=1)) if a.size > 1 else 0.0
    return {"n": int(a.size), "total_r": float(a.sum()), "mean_r": float(a.mean()), "win_rate": float((a > 0).mean()),
            "ci95": [float(a.mean() - 1.96 * sd / np.sqrt(a.size)), float(a.mean() + 1.96 * sd / np.sqrt(a.size))]}


def control_p95(trades: list[dict], taken: list[bool]) -> float:
    rng = np.random.default_rng(SEED)
    by: dict[str, list[float]] = {}
    want: dict[str, int] = {}
    for t, k in zip(trades, taken, strict=True):
        by.setdefault(t["strategy"], []).append(t["r"])
        want[t["strategy"]] = want.get(t["strategy"], 0) + int(k)
    means = []
    for _ in range(DRAWS):
        pick = [v for s, rs in by.items() if want[s] for v in rng.choice(rs, size=want[s], replace=False)]
        means.append(np.mean(pick) if pick else 0.0)
    return float(np.percentile(means, 95))


def report(name: str, trades: list[dict], taken: list[bool]) -> dict:
    per = {}
    for s in sorted({t["strategy"] for t in trades}):
        idx = [i for i, t in enumerate(trades) if t["strategy"] == s]
        per[s] = {"all": stats([trades[i]["r"] for i in idx]), "taken": stats([trades[i]["r"] for i in idx if taken[i]])}
    res = {"all": stats([t["r"] for t in trades]), "taken": stats([t["r"] for t, k in zip(trades, taken, strict=True) if k]),
           "skipped": stats([t["r"] for t, k in zip(trades, taken, strict=True) if not k]),
           "control_p95": control_p95(trades, taken) if any(taken) else None, "per_strategy": per}
    a, k = res["all"], res["taken"]
    print(f"\n== {name}: all n={a['n']} mean={a.get('mean_r', 0):+.3f} total={a.get('total_r', 0):+.1f} | taken n={k['n']} "
          f"mean={k.get('mean_r', 0):+.3f} total={k.get('total_r', 0):+.1f} ci={k.get('ci95')} | control p95={res['control_p95']}")
    for s, v in per.items():
        print(f"   {s:22s} all {v['all']['n']:5d} {v['all'].get('mean_r', 0):+.3f} | taken {v['taken']['n']:5d} {v['taken'].get('mean_r', 0):+.3f}")
    return res


def main() -> None:
    h = history_trades()
    dev, val = h["development"], h["validation"]
    out = {"rule": f"M{WINDOW}", "development": report("history development (info)", dev, apply_m30(dev)),
           "validation": report("history VALIDATION (deciding)", val, apply_m30(val, warmup=dev))}
    fw = forward_trades()
    out["forward"] = report("live forward 2026-07-01 -> (not clean)", fw, apply_m30(fw))
    v, f = out["validation"], out["forward"]
    ok = (v["taken"]["n"] >= MIN_TAKEN and v["taken"]["mean_r"] > 0 and v["taken"]["mean_r"] > v["control_p95"]
          and f["taken"]["n"] > 0 and f["taken"]["mean_r"] > 0)
    out["verdict"] = "SUPPORTED" if ok else "NOT SUPPORTED"
    print("\nVERDICT:", out["verdict"])
    (ROOT / "data/research/meta_rotation.json").write_text(json.dumps(out, indent=1))
    with open(ROOT / "data/research/meta_rotation_eval.log", "a") as fh:
        fh.write(f"{datetime.now(UTC).isoformat()} M{WINDOW} verdict={out['verdict']} val_taken={v['taken']['n']} "
                 f"val_mean={v['taken'].get('mean_r')} fw_taken={f['taken']['n']} fw_mean={f['taken'].get('mean_r')}\n")


if __name__ == "__main__":
    main()
