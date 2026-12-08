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
import yaml

from arven.core.config import load_config
from arven.core.live_config import load_live_config
from arven.core.macro_config import load_macro_events
from arven.data.reader import open_readonly
from arven.lab import features as lf
from arven.lab import pipeline, report
from arven.lab.hypotheses import OnlineRidge, generate_g1, rule_from_dict
from arven.lab.ledger import Ledger
from arven.trade_context import load_tf_bars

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
    hyps = [*proposals(), OnlineRidge(), *generate_g1(rows, models)]  # a proposal equal to a G1 rule keeps its source
    seen: dict[str, object] = {}
    for h in hyps:
        seen.setdefault(h.id, h)
    ledger = Ledger.load(LAB / "ledger.jsonl")
    now_ms = int(time.time() * 1000)
    summary = pipeline.run(rows, list(seen.values()), ledger, now_ms, commit)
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
          f"A pass {c['A_pass']}, B pass {c['B_pass']}, C pass {c['C_pass']}, incubating {summary['k_total']}, {summary['seconds']} s")
    for x in summary["incubating"]:
        print(f"  {x['status']:9s} n={x.get('n', 0):4d} mean={x.get('mean_r') or 0:+.3f}  {x['describe']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
