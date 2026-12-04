"""S7-U - pre-registered evaluation (2026-12-03). Rule written and FROZEN before any run; see
``docs/strategy_s7_unified.md`` for the full pre-registration (hypothesis, success rule, periods, baselines).

S7-U = the live S7 v2 drawing rules on 1h, keeping only setups whose side agrees with the 4h trend (the last closed 4h
bar's close vs its EMA50). The gate is the shared ``arven.engine.s7_trend.TrendGate`` - the SAME object the live loop
uses in ``arven.live.strategies.S7Strategy`` when a config has ``trend_ema`` (CLAUDE.md rule 8, one code path). The
drawing/entry/stop/TP come straight from the ``s7_u`` config in ``config/live.yaml`` (single source of truth; the
test ``tests/unit/test_s7_trend.py::test_s7u_is_s7v2_drawing_plus_tf_and_gate`` pins that it equals s7_v2 + tf + gate).

Configurations (docs/strategy_s7_unified.md §3-§4). Verdict rests on the **baseline** alone; the three secondary
variants are reported only:
  - s7_u            baseline: 1h, v2 drawing, 4h-EMA50 trend gate.
  - s7_u_tf30       V-TF30: the baseline on 30m.
  - s7_u_adx        V-ADX: baseline + an ADX(14) gate on the setup timeframe, band [20, 30).
  (V-FITEXIT - the asymmetric Fit-A exit - is a config-only variant of kind ``s7_fit``; evaluated separately, not here.)

SUCCESS RULE (fixed now; docs/strategy_s7_unified.md §5), on the evaluation period pooled across markets, CFD costs:
  SUPPORTED only if ALL of
    (1) >= 60 closed trades (else INCONCLUSIVE, no verdict);
    (2) total net R > 0;
    (3) mean net R above the random-entry control's 95th percentile (scripts/s7_study.random_control, same geometry);
    (4) total net R stays > 0 under the CFD spread x4 stress.
  Otherwise NOT SUPPORTED. No parameter is changed after seeing the result; a new idea gets a new id and a new spec.

EVALUATION PERIOD (docs/strategy_s7_unified.md §6):
  - primary, binding: go-forward paper from the registration date - only setups armed at/after REGISTERED_MS count
    (amendment A1, 2026-12-04: the live loop back-filled s7_u from 2026-07-01, a period already read; excluded);
  - secondary, one-shot: 2025-01-01..2026-07-01 IF data/s7_study/evaluations.log confirms it was never read for S7
    selection (otherwise not used). The sealed final test is never touched (CLAUDE.md rule 3).

Every run appends to data/s7_study/evaluations.log. Register the frozen script (sha256 + commit) BEFORE any run:
  PYTHONPATH=src python scripts/research/s7_unified.py --register
Run / verdict:
  ARVEN_DB_WAIT_SECONDS=300 PYTHONPATH=src python scripts/research/s7_unified.py <INSTRUMENT> [periods...] [--variant V]
  PYTHONPATH=src python scripts/research/s7_unified.py --verdict
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import s7_all_trades_export as ex  # noqa: E402

from arven.core.live_config import load_live_config  # noqa: E402
from arven.core.timeframes import Timeframe  # noqa: E402
from arven.engine.s7_trend import TrendGate  # noqa: E402
from arven.features.indicators import adx  # noqa: E402
from arven.live.review import forward_review  # noqa: E402
from arven.live.strategies import S7_TFS  # noqa: E402

PREREG_LOG = Path("data/research/s7_unified_prereg.log")
EVAL_LOG = Path("data/s7_study/evaluations.log")
RESULT = Path("data/research/s7_unified.json")
MIN_TRADES = 60  # §5(1)
# Amendment A1 (2026-12-04, docs/strategy_s7_unified.md §11): the binding forward counts only setups ARMED at or after
# the first registration (2026-12-03T15:44:45Z). 2026-07-01..registration was read while designing S7-U (TF/ADX cut),
# so it is excluded; the live loop back-filled 63 s7_u signals there on its first tick - they stay stored, never counted.
REGISTERED_MS = 1796312685000  # 2026-12-03T15:44:45Z
ADX_BAND = (20.0, 30.0)  # §4 V-ADX, exploratory

# model id -> (config id in live.yaml, extra setup filter besides the 4h-trend gate)
VARIANTS = {"s7_u": ("s7_u", None), "s7_u_tf30": ("s7_u", "tf30"), "s7_u_adx": ("s7_u", "adx")}
HISTORY = ["BTCUSDT", "XAUUSD", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT", "DOGEUSDT", "ADAUSDT", "LINKUSDT"]
FORWARD = HISTORY[:1] + ["XAUUSDT"] + HISTORY[2:] + ["XAGUSDT", "EURUSD", "GBPUSD"]


def config_for(model: str) -> dict:
    cfg_id, extra = VARIANTS[model]
    cfg = dict(next(s.params for s in load_live_config().strategies if s.id == cfg_id))
    if extra == "tf30":
        cfg["tf"] = "30m"
    return cfg


def keep_for(d: ex.Data, model: str, cfg: dict):
    """The extra setup filter passed to ``ex.export``: the shared 4h-trend gate, plus (V-ADX) an ADX band.

    The 4h-trend gate is ``arven.engine.s7_trend.TrendGate`` over this market's 4h bars - identical to the live loop.
    """
    h4 = d.bars[Timeframe.H4]
    gate = TrendGate(h4.open_time_ms, h4.close, h4.complete, Timeframe.H4.ms, int(cfg["trend_ema"]))
    _, extra = VARIANTS[model]
    if extra != "adx":
        return lambda s, arm: gate.aligned(s.side, arm)
    b = d.bars[S7_TFS[cfg["tf"]]]
    adx_tf = adx(b.high, b.low, b.close, 14)  # ADX(14) on the setup timeframe, value at each bar's close

    def keep(s, arm):  # noqa: ANN001
        if not gate.aligned(s.side, arm):
            return False
        a = adx_tf[s.arm_index]
        return bool(np.isfinite(a) and ADX_BAND[0] <= a < ADX_BAND[1])

    return keep


def out_dir(instrument: str) -> Path:
    folder = ex.OUT_AS.get(instrument, instrument)
    return Path("data/s7_study") if instrument == "BTCUSDT" else Path("data/markets") / folder / "s7_study"


def run(instrument: str, periods: list[str], models: list[str]) -> None:
    d_out = out_dir(instrument)
    d_out.mkdir(parents=True, exist_ok=True)
    index_path = d_out / "trades_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
    for period in periods:
        d = ex.Data(instrument, period)
        if len(d.m) == 0:
            print(f"{instrument} {period}: no data", flush=True)
            continue
        for model in models:
            cfg = config_for(model)
            s = ex.export(d, instrument, model, cfg, period, d_out, keep=keep_for(d, model, cfg))
            index[f"{model}|{period}"] = {"model": model, "period": period,
                                          **{k: s[k] for k in ("trades", "setups", "win_rate", "total_r", "mean_r", "profit_factor")},
                                          "account_return": s["account"]["return"], "max_drawdown": s["account"]["max_drawdown"]}
            print(f"{instrument} {period} {model}: {s['trades']} trades, {s['total_r']:+.1f} R", flush=True)
    index_path.write_text(json.dumps(index, indent=1), encoding="utf-8")


def counted(trades: list[dict], period: str) -> list[float]:
    """Net R of the trades that count: on ``forward`` only those armed at/after registration (amendment A1)."""
    if period != "forward":
        return [t["net_r"] for t in trades]
    return [t["net_r"] for t in trades if t["arm_time_ms"] >= REGISTERED_MS]


def pooled(period: str, markets: list[str], model: str) -> list[float]:
    rs: list[float] = []
    for inst in markets:
        f = out_dir(inst) / f"trades_{model}_{period}.json"
        if f.exists():
            rs += counted(json.loads(f.read_text(encoding="utf-8"))["trades"], period)
    return rs


def verdict() -> None:
    """Apply §5 to the baseline s7_u on the forward (binding) period, pooled across markets.

    (1)-(2) and the mean-R CI are computed here; (3) the random-entry control and (4) the spread-x4 stress are run from
    the per-market trade files by ``scripts/s7_study.random_control`` / a x4-cost re-export when the forward reaches
    MIN_TRADES - until then the verdict is INCONCLUSIVE and no claim is made.
    """
    rs = pooled("forward", FORWARD, "s7_u")
    review = forward_review(rs, min_closed=MIN_TRADES) | {"total_r": float(sum(rs))}
    secondary = {m: (lambda r: forward_review(r, min_closed=MIN_TRADES) | {"total_r": float(sum(r))})(pooled("forward", FORWARD, m))
                 for m in ("s7_u_tf30", "s7_u_adx")}
    if review["n"] < MIN_TRADES:
        verdict_str = "INCONCLUSIVE"
    else:
        ok = review["total_r"] > 0 and review["ci_low"] is not None and review["ci_low"] > 0
        verdict_str = ("SUPPORTED (pending control + stress §5.3-4)" if ok else "NOT SUPPORTED")
    out = {"baseline": review, "secondary": secondary, "verdict": verdict_str,
           "note": "§5(3) random-entry control and §5(4) spread-x4 stress are applied once n >= 60 (see the spec)."}
    commit = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False).stdout.strip()
    EVAL_LOG.parent.mkdir(parents=True, exist_ok=True)
    with EVAL_LOG.open("a", encoding="utf-8") as fh:
        fh.write(f"{datetime.now(UTC).isoformat()} s7_u forward n={review['n']} mean={review['mean_r']} "
                 f"total_r={review['total_r']:.3f} ci=[{review['ci_low']}, {review['ci_high']}] verdict={verdict_str} commit={commit}\n")
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    RESULT.write_text(json.dumps(out, indent=1, default=float), encoding="utf-8")
    print(json.dumps(out, indent=1, default=float))


TEST_MARKETS = HISTORY + ["XAGUSD", "EURUSD", "GBPUSD"]
TEST_REASON = ("S7-U one-shot evaluation on the sealed test, pre-registered in docs/strategy_s7_unified.md (amendment A2, "
               "owner's go 2026-12-04); baseline s7_u + reported variants, random control, cost stress")
CONTROL_DRAWS = 200  # §7, seed 7 (scripts/s7_study.SEED)


def _control_outs(trades: list[dict]) -> list:
    """The exported trades as the minimal outcome objects ``s7_study.random_control`` reads (status, legs[0])."""
    from types import SimpleNamespace as NS

    outs = []
    for t in trades:
        risk = abs(t["entry"] - t["stop"])
        ladder = tuple((x - t["entry"]) * t["side"] / risk for x in t["targets"])
        outs.append(NS(status="trade", legs=[NS(entry_price=t["entry"], stop=t["stop"], ladder_r=ladder)]))
    return outs


def run_test(period: str = "test", markets: list[str] | None = None) -> None:
    """Amendment A2: the ONE run on the sealed test (2025-01-01..2026-07-01). Every market's access is logged by the
    split guard before its data is read. Per market: the baseline and the variants (base costs), the baseline under the
    cost stress, and the baseline's random-entry control. Then §5 is applied to the pooled baseline. Never re-run."""
    import s7_study

    markets = markets or TEST_MARKETS
    smoke = period != "test"  # a code check on already-seen data: no verdict, nothing logged
    per_market: dict[str, dict] = {}
    for inst in markets:
        d = ex.Data(inst, period, sealed_reason=None if smoke else TEST_REASON)
        if len(d.m) == 0:
            per_market[inst] = {"note": "no data"}
            print(f"{inst} {period}: no data", flush=True)
            continue
        d_out = out_dir(inst)
        d_out.mkdir(parents=True, exist_ok=True)
        rec: dict = {}
        for model in VARIANTS:
            cfg = config_for(model)
            rec[model] = ex.export(d, inst, model, cfg, period, d_out, keep=keep_for(d, model, cfg))
        cfg = config_for("s7_u")
        rec["s7_u_stress"] = ex.export(d, inst, "s7_u", cfg, period, d_out, keep=keep_for(d, "s7_u", cfg), stress=True, tag="_stress")
        trades = json.loads((d_out / f"trades_s7_u_{period}.json").read_text(encoding="utf-8"))["trades"]
        rec["control"] = (s7_study.random_control(type("S", (), {"market": d.m, "app": d.app})(), _control_outs(trades), d.costs, CONTROL_DRAWS)
                          if trades else None)
        rec["stress_multiplier"] = d.costs.slippage.stress_multiplier
        if rec["control"]:  # per-draw means (plain floats) for the pooled control
            rec["control"] = {**rec["control"], "means": [float(x) for x in rec["control"]["means"]]}
        per_market[inst] = {k: ({kk: vv for kk, vv in v.items() if kk != "account"} if isinstance(v, dict) and "trades" in v else v)
                            for k, v in rec.items()}
        print(f"{inst} {period}: s7_u {rec['s7_u']['trades']} trades {rec['s7_u']['total_r']:+.1f} R; stress {rec['s7_u_stress']['total_r']:+.1f} R",
              flush=True)

    def pool(model: str, tag: str = "") -> list[float]:
        rs: list[float] = []
        for inst in markets:
            f = out_dir(inst) / f"trades_{model}_{period}{tag}.json"
            if f.exists():
                rs += [t["net_r"] for t in json.loads(f.read_text(encoding="utf-8"))["trades"]]
        return rs

    base, stress = pool("s7_u"), pool("s7_u", "_stress")
    review = forward_review(base, min_closed=MIN_TRADES) | {"total_r": float(sum(base))}
    # pooled control (§7): draw k of the pool = the trade-weighted mean of every market's draw k; then mean and p95
    ctl = [(len(json.loads((out_dir(i) / f"trades_s7_u_{period}.json").read_text(encoding="utf-8"))["trades"]), np.array(m["control"]["means"]))
           for i, m in per_market.items() if m.get("control")]
    w = sum(n for n, _ in ctl)
    pooled_draws = sum(n * np.where(np.isnan(a), np.nanmean(a), a) for n, a in ctl) / w if w else None
    control = ({"draws": CONTROL_DRAWS, "seed": 7, "mean": float(pooled_draws.mean()), "p95": float(np.percentile(pooled_draws, 95))}
               if w else None)
    checks = {"1_min_trades": review["n"] >= MIN_TRADES, "2_total_r_positive": review["total_r"] > 0,
              "3_mean_above_control_p95": bool(control and review["mean_r"] is not None and review["mean_r"] > control["p95"]),
              "4_stress_total_positive": sum(stress) > 0}
    verdict_str = "INCONCLUSIVE" if not checks["1_min_trades"] else ("SUPPORTED" if all(checks.values()) else "NOT SUPPORTED")
    secondary = {m: (lambda r: forward_review(r, min_closed=MIN_TRADES) | {"total_r": float(sum(r))})(pool(m)) for m in ("s7_u_tf30", "s7_u_adx")}
    out = {"period": "test (sealed) 2025-01-01..2026-07-01", "baseline": review, "stress_total_r": float(sum(stress)),
           "control_pooled": control, "checks": checks, "verdict": verdict_str, "secondary": secondary, "per_market": per_market}
    if smoke:
        print(json.dumps({k: v for k, v in out.items() if k != "per_market"}, indent=1, default=float))
        return
    commit = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False).stdout.strip()
    with EVAL_LOG.open("a", encoding="utf-8") as fh:
        fh.write(f"{datetime.now(UTC).isoformat()} s7_u SEALED TEST n={review['n']} mean={review['mean_r']} total_r={review['total_r']:.3f} "
                 f"ci=[{review['ci_low']}, {review['ci_high']}] stress_total={sum(stress):.3f} control_p95={control and control['p95']} "
                 f"verdict={verdict_str} commit={commit}\n")
    Path("data/research/s7_unified_test.json").write_text(json.dumps(out, indent=1, default=float), encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if k != "per_market"}, indent=1, default=float))


def register() -> None:
    """Freeze this script before any run: log its sha256 + the git commit to data/research/s7_unified_prereg.log."""
    digest = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    commit = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False).stdout.strip()
    PREREG_LOG.parent.mkdir(parents=True, exist_ok=True)
    line = f"{datetime.now(UTC).isoformat()} s7_unified.py sha256={digest} commit={commit}\n"
    with PREREG_LOG.open("a", encoding="utf-8") as fh:
        fh.write(line)
    print("registered:", line.strip())


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--register"]:
        register()
    elif args == ["--verdict"]:
        verdict()
    elif args == ["--sealed-test"]:
        run_test()
    elif args[:1] == ["--smoke"]:  # code check on an already-seen period, e.g. --smoke validation BTCUSDT
        run_test(args[1], args[2:] or ["BTCUSDT"])
    else:
        variant = None
        if "--variant" in args:
            i = args.index("--variant")
            variant = args[i + 1]
            args = args[:i] + args[i + 2:]
        models = [variant] if variant else list(VARIANTS)
        run(args[0], args[1:] or ["development", "validation", "forward"], models)
