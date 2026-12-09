"""ARVEN Lab - one run of the research factory (docs/stage_lab.md).

Reads the exported S7 trades of every market (development / validation / forward; never the sealed test), builds the
arm-time features, generates hypotheses (G1 automatic, G2 the online model, proposals from config/lab/proposals.yaml),
runs the new ones through stages A -> B -> C, re-judges everything incubating, appends every check to
data/lab/ledger.jsonl and writes data/lab/report.html (+ a copy on the Desktop).

Usage: PYTHONPATH=src .venv/Scripts/python.exe scripts/lab/run_lab.py [--no-desktop]
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import numpy as np
import yaml

from arven.core.config import load_config
from arven.core.live_config import load_live_config
from arven.core.macro_config import load_macro_events
from arven.data.reader import open_readonly
from arven.lab import entries as le
from arven.lab import features as lf
from arven.lab import pipeline, report
from arven.lab.hypotheses import OnlineRidge, generate_g1, rule_from_dict
from arven.lab.ledger import Ledger
from arven.trade_context import load_tf_bars

sys.path.insert(0, str(Path(__file__).resolve().parent))
from spot_klines import ROOT as SPOT_ROOT  # noqa: E402
from spot_klines import load as load_spot  # noqa: E402
from spot_klines import load_ohlc as load_spot_ohlc  # noqa: E402

PRE_END_MS = int(datetime(2020, 1, 1, tzinfo=UTC).timestamp() * 1000)  # stage P: the untouched prehistory ends here

LAB = Path(os.environ.get("ARVEN_LAB_DIR", "data/lab"))  # a scratch dir for a dry run; the real ledger lives in data/lab
PROPOSALS = Path("config/lab/proposals.yaml")


def open_db(path: Path):
    for _ in range(90):
        try:
            return open_readonly(path)
        except duckdb.IOException:  # another process holds the file for a moment
            time.sleep(10)
    return open_readonly(path)


def build_rows(data_dir: Path, models: list[str]) -> tuple[list[dict], dict]:
    events = load_macro_events()
    app = load_config()
    con = open_db(app.data.database_path)
    rows: list[dict] = []
    info: dict[str, str] = {}
    try:
        for market, (root, symbols) in lf.market_roots(data_dir).items():
            files = lf.trade_files(root, models)
            if not files:
                continue
            bars = lf.MarketBars(load_tf_bars(con, symbols, "1h", lf.H1_MS), load_tf_bars(con, symbols, "4h", 4 * lf.H1_MS))
            mrows = lf.build_rows(market, files, bars, events)
            rows += mrows
            fwd = [r["exit_ms"] for r in mrows if r["period"] == "forward"]
            info[market] = f"{len(mrows)} сделок, последняя живая закрыта {report._d(max(fwd)) if fwd else '-'}"
    finally:
        con.close()
    return rows, info


def splits() -> dict[str, tuple[int, int]]:
    d = yaml.safe_load(Path("config/splits.yaml").read_text(encoding="utf-8"))

    def ms(s: str) -> int:
        return int(datetime.fromisoformat(s).replace(tzinfo=UTC).timestamp() * 1000)

    return {"development": (ms(d["development"]["start"]), ms(d["development"]["end"])),
            "validation": (ms(d["validation"]["start"]), ms(d["validation"]["end"])),
            "forward": (ms(d["forward_start"]), 2**62)}


def build_world(now_ms: int) -> list[le.Market]:
    """1h bars, funding and the live cost profile of every market (the same roots as the S7 rows)."""
    live = load_live_config()
    profile = {"BTCUSDT": live.cost_profile} | {m.instrument: m.cost_profile for m in live.markets}
    perp = {"XAUUSD": "XAUUSDT", "XAGUSD": "XAGUSDT"}
    periods = splits()
    app = load_config()
    con = open_db(app.data.database_path)
    world = []
    try:
        for name, (_, symbols) in lf.market_roots(Path("data")).items():
            bars: dict[int, tuple] = {}
            for sym in symbols:
                for r in con.execute("SELECT open_time_ms, open, high, low, close FROM ohlcv WHERE symbol = ? AND timeframe = '1h' "
                                     "AND is_complete ORDER BY open_time_ms", [sym]).fetchall():
                    bars[int(r[0])] = r[1:]
            if len(bars) < 500:
                continue
            t = np.array(sorted(bars), dtype=np.int64)
            ohlc = np.array([bars[k] for k in t.tolist()], dtype=float)
            fsym = perp.get(name, name)
            f = con.execute("SELECT funding_time_ms, available_at_ms, funding_rate FROM funding_rates WHERE symbol = ? "
                            "ORDER BY funding_time_ms", [fsym]).fetchall()
            prof = profile.get(fsym) or profile.get(name)
            costs = le.Costs.from_profile(yaml.safe_load(Path("config", prof).read_text(encoding="utf-8")))
            st, so = load_spot(name) if (SPOT_ROOT / name).is_dir() else (np.zeros(0, dtype=np.int64), np.zeros(0))
            world.append(le.Market(name=name, klass=lf.market_class(name), t=t, o=ohlc[:, 0], h=ohlc[:, 1], l=ohlc[:, 2], c=ohlc[:, 3],
                                   costs=costs, periods=periods, f_time=np.array([x[0] for x in f], dtype=np.int64),
                                   f_avail=np.array([x[1] for x in f], dtype=np.int64), f_rate=np.array([x[2] for x in f], dtype=float),
                                   now_ms=now_ms, spot_t=st, spot_o=so))
    finally:
        con.close()
    return world


def build_prehistory() -> list[le.Market]:
    """Stage P (stage_lab section 13): Binance spot 1h bars before 2020-01-01 of every crypto market that has them;
    perpetual cost profile (costs.yaml); funding assumed at the profile's rate (1 bp per 8 h, a long pays)."""
    prof = yaml.safe_load(Path("config/costs.yaml").read_text(encoding="utf-8"))
    costs = le.Costs.from_profile(prof)
    rate = float(prof["funding"]["assumed_rate_bps"]) / 1e4
    world = []
    for d in sorted(SPOT_ROOT.iterdir()) if SPOT_ROOT.is_dir() else []:
        t, ohlc = load_spot_ohlc(d.name)
        keep = t < PRE_END_MS
        if keep.sum() < 24 * 120:  # under ~4 months: nothing to test
            continue
        t, ohlc = t[keep], ohlc[keep]
        ft = np.arange((t[0] // (8 * 3_600_000) + 1) * 8 * 3_600_000, PRE_END_MS, 8 * 3_600_000, dtype=np.int64)
        world.append(le.Market(name=d.name, klass="crypto", t=t, o=ohlc[:, 0], h=ohlc[:, 1], l=ohlc[:, 2], c=ohlc[:, 3],
                               costs=costs, periods={"prehistory": (0, PRE_END_MS)}, f_time=ft, f_avail=ft,
                               f_rate=np.full(len(ft), rate), now_ms=PRE_END_MS))
    return world


def frozen_cuts(rows: list[dict]) -> list[float]:
    """Tercile cuts fitted on development once and then frozen (data/lab/cuts.json)."""
    f = LAB / "cuts.json"
    if f.exists():
        return json.loads(f.read_text(encoding="utf-8"))["range_atr"]
    cuts = lf.fit_cuts(rows)
    LAB.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"range_atr": cuts, "fitted_on": "development", "time": datetime.now(UTC).isoformat()}), encoding="utf-8")
    return cuts


def proposals() -> list:
    if not PROPOSALS.exists():
        return []
    data = yaml.safe_load(PROPOSALS.read_text(encoding="utf-8")) or {}
    return [rule_from_dict(p, source="proposal") for p in data.get("proposals") or []]


def main() -> int:
    t0 = time.time()
    commit = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False).stdout.strip() or None
    models = sorted(s.id for s in load_live_config().strategies if s.kind == "s7")
    rows, info = build_rows(Path("data"), models)
    lf.apply_cuts(rows, frozen_cuts(rows))
    rows = lf.sort_rows(rows)
    now_ms = int(time.time() * 1000)
    world = build_world(now_ms)
    hyps = [*proposals(), OnlineRidge(), *generate_g1(rows, models), *le.generate_entries()]  # a proposal equal to a G1 rule keeps its source
    seen: dict[str, object] = {}
    for h in hyps:
        seen.setdefault(h.id, h)
    ledger = Ledger.load(LAB / "ledger.jsonl")
    summary = pipeline.run(rows, list(seen.values()), ledger, now_ms, commit, world=world, prehistory_world=build_prehistory(),
                           periods=splits())
    summary |= {"time_ms": now_ms, "commit": commit, "seconds": round(time.time() - t0, 1)}
    (LAB / "last_run.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    page = report.render(summary, ledger, now_ms, info)
    (LAB / "report.html").write_text(page, encoding="utf-8")
    if "--no-desktop" not in sys.argv:
        desk = Path.home() / "Desktop"
        if desk.is_dir():
            (desk / "ARVEN_Lab_report.html").write_text(page, encoding="utf-8")
    c = summary["counts"]
    print(f"lab run: rows {summary['rows']}, hypotheses {len(seen)} (new {c['new']}), M={summary['m_total']}, "
          f"A pass {c['A_pass']}, B pass {c['B_pass']}, C pass {c['C_pass']}, ideas incubating {summary['k_total']} "
          f"({summary['k_registered']} variants), watch list {summary['k_watch']}, {summary['seconds']} s")
    for x in summary["incubating"]:
        print(f"  {x['status']:9s} {x.get('role', ''):9s} n={x.get('n', 0):4d} mean={x.get('mean_r') or 0:+.3f}  {x['describe']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
