"""The strategy-check page (tools/strategy_check.html): its numbers must agree with the lab's own (arven.lab.evaluate).

The page's statistics live between the ``core:start`` / ``core:end`` markers and run here under Node. The bootstrap uses
a different random generator than numpy, so p-values are compared within the bootstrap's own noise, everything else exactly.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from arven.lab import evaluate as ev

PAGE = Path(__file__).resolve().parents[2] / "tools" / "strategy_check.html"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node is not installed: the page's JavaScript cannot be run here")
H, DAY, WEEK = 3_600_000, 24 * 3_600_000, ev.WEEK_MS


def js(tmp_path: Path, expr: str, payload: object = None) -> object:
    """Evaluate ``expr`` (with ``input`` = payload) after the page's core script; numbers come back as JSON."""
    core = PAGE.read_text(encoding="utf-8").split("/* core:start */")[1].split("/* core:end */")[0]
    f = tmp_path / "core.js"
    f.write_text(core + "\nconst input = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n"
                 "const keep = (k, v) => v instanceof Float64Array ? undefined : (typeof v === 'number' && !isFinite(v) ? String(v) : v);\n"
                 f"process.stdout.write(JSON.stringify(({expr}), keep));\n", encoding="utf-8")
    r = subprocess.run([NODE, str(f)], input=json.dumps(payload), capture_output=True, text=True, encoding="utf-8", timeout=120, check=False)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def trades(seed: int, n: int, days: float, mean: float, sd: float = 1.0) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    t = np.sort(rng.integers(0, int(days * DAY), n)) + 1_700_000_000_000
    return t.astype(np.int64), np.round(rng.normal(mean, sd, n), 3)


def as_input(t: np.ndarray, r: np.ndarray) -> list[dict]:
    return [{"t": int(a), "r": float(b)} for a, b in zip(t, r, strict=True)]


@pytest.mark.parametrize("block", [1, 2, 3])
def test_blocks_and_plain_numbers_match_the_lab(tmp_path: Path, block: int) -> None:
    t, r = trades(1, 240, 430, 0.15)
    a = js(tmp_path, f"analyse(input, {{blockWeeks: {block}, draws: 2000}})", as_input(t, r))
    blocks = int((t[-1] - t[0]) // (block * WEEK)) + 1
    x = ev.block_totals(r, t, int(t[0]), blocks, block)
    assert a["blocks"] == blocks and a["blockTotals"] == pytest.approx(x.tolist()) and a["n"] == 240
    assert a["total"] == pytest.approx(r.sum()) and a["mean"] == pytest.approx(r.mean()) and a["winShare"] == pytest.approx((r > 0).mean())
    assert a["meanBlock"] == pytest.approx(x.mean()) and a["se"] == pytest.approx(x.std(ddof=1) / np.sqrt(blocks))
    assert a["t"] == pytest.approx(x.mean() / (x.std(ddof=1) / np.sqrt(blocks)))
    curve = np.cumsum(r)
    assert a["maxDrawdown"] == pytest.approx(float((np.maximum.accumulate(np.r_[0.0, curve]) - np.r_[0.0, curve]).max()))
    first = t <= t[0] + (t[-1] - t[0]) / 2
    assert [h["n"] for h in a["half"]] == [int(first.sum()), int((~first).sum())]
    assert a["half"][1]["total"] == pytest.approx(r[~first].sum())
    top = int(np.ceil(240 * 0.05))
    assert a["top"] == top and a["withoutTop"] == pytest.approx(r.sum() - np.sort(r)[-top:].sum())


@pytest.mark.parametrize(("seed", "mean"), [(2, 0.0), (3, 0.12), (4, 0.45), (5, -0.4)])
def test_bootstrap_p_agrees_with_the_lab_within_its_own_noise(tmp_path: Path, seed: int, mean: float) -> None:
    t, r = trades(seed, 200, 400, mean)
    a = js(tmp_path, "analyse(input, {blockWeeks: 1, draws: 40000})", as_input(t, r))
    blocks = int((t[-1] - t[0]) // WEEK) + 1
    lab = ev.bootstrap_t(ev.block_totals(r, t, int(t[0]), blocks, 1), 0.05)
    for mine, theirs in ((a["pPos"], lab["p_pos"]), (a["pNeg"], lab["p_neg"])):
        assert mine == pytest.approx(theirs, abs=4 * np.sqrt(theirs * (1 - theirs) / 40000) + 0.002)
    assert a["lower"] == pytest.approx(lab["lower"], abs=0.08 * a["se"]) and a["upper95"] == pytest.approx(lab["upper95"], abs=0.08 * a["se"])


def test_verdicts(tmp_path: Path) -> None:
    def verdict(t: np.ndarray, r: np.ndarray, **opts: object) -> str:
        return js(tmp_path, f"analyse(input, {json.dumps({'draws': 8000} | opts)})", as_input(t, r))["verdict"]

    assert verdict(*trades(6, 40, 300, 1.0)) == "few"  # under 60 trades, however good
    assert verdict(*trades(6, 200, 60, 1.0)) == "few"  # 200 trades in 9 weeks: too few independent periods
    assert verdict(*trades(7, 200, 400, 0.0)) == "luck"
    assert verdict(*trades(8, 200, 400, -0.5)) == "loss"
    assert verdict(*trades(9, 200, 400, 0.5)) == "candidate" and verdict(*trades(9, 200, 400, 0.5), fresh=True) == "passed"
    t, r = trades(10, 200, 400, 0.17)  # significant for one attempt, not for twenty
    one, twenty = (js(tmp_path, f"analyse(input, {{tried: {k}, fresh: true, draws: 20000}})", as_input(t, r)) for k in (1, 20))
    assert 0.0025 < one["pPos"] < 0.05 and one["verdict"] == "passed" and twenty["verdict"] == "luck"
    assert twenty["alpha"] == pytest.approx(0.0025)
    costly = js(tmp_path, "analyse(input, {cost: 0.5, fresh: true, draws: 8000})", as_input(*trades(9, 200, 400, 0.5)))
    assert costly["total"] == pytest.approx(trades(9, 200, 400, 0.5)[1].sum() - 100) and costly["verdict"] == "luck"


def test_reads_the_usual_table_formats(tmp_path: Path) -> None:
    read = "(() => { const t = parseTable(input), c = guessColumns(t), b = buildTrades(t, c); return {cols: c, header: t.header, trades: b.trades, skipped: b.skipped}; })()"
    semi = js(tmp_path, read, "дата;результат\n05.01.2026 14:30;1,5\n06.01.2026 09:15;-1\n\n31.01.2026;−0,25\nитого;;\n")
    assert [x["r"] for x in semi["trades"]] == [1.5, -1.0, -0.25] and semi["skipped"] == 1
    assert semi["trades"][0]["t"] == 1767623400000 and semi["trades"][2]["t"] == 1769817600000  # 2026-01-05 14:30, 2026-01-31 00:00 UTC
    tabs = js(tmp_path, read, "2026-01-05 14:30\tBTCUSDT\t1 250,50 $\n2026-01-06 09:15\tETHUSDT\t(300)\n")
    assert tabs["header"][0] == "Столбец 1" and [x["r"] for x in tabs["trades"]] == [1250.5, -300.0]
    plain = js(tmp_path, read, "2026-01-05 14:30 1.5R\n2026-01-06 09:15 -1R\n")  # no delimiter: the last word is the result
    assert [x["r"] for x in plain["trades"]] == [1.5, -1.0]
    usa = js(tmp_path, read, "date,pnl\n01/13/2026,10\n02/01/2026,-5\n")  # 13 cannot be a month: the column is month-first
    assert [x["t"] for x in usa["trades"]] == [1768262400000, 1769904000000]  # 13 Jan and 1 Feb 2026
    export = ("Trade #,Type,Date/Time,Price USDT,Profit USDT,Profit %,Cum. Profit USDT\n"
              "1,Exit Long,2026-01-07 10:00,105,50,5.0,50\n1,Entry Long,2026-01-05 10:00,100,50,5.0,50\n"
              "2,Exit Short,2026-01-09 10:00,103,-30,-3.0,20\n2,Entry Short,2026-01-08 10:00,100,-30,-3.0,20\n")
    tv = js(tmp_path, read, export)  # two rows per trade: one trade each, dated by its entry, the percent column preferred
    assert tv["header"][tv["cols"]["result"]] == "Profit %" and [x["r"] for x in tv["trades"]] == [5.0, -3.0]
    assert [x["t"] for x in tv["trades"]] == [1767607200000, 1767866400000]
    for raw, want in (("1 234,5", 1234.5), ("1,234.5", 1234.5), ("−2.5%", -2.5), ("+0.75R", 0.75), ("abc", None), ("", None)):
        got = js(tmp_path, "(v => isNaN(v) ? null : v)(parseNumber(input))", raw)
        assert got == want


def test_the_two_examples_teach_what_they_claim(tmp_path: Path) -> None:
    run = "(d => analyse(demoTrades(d.seed, d.count, d.winShare, d.days), {tried: d.tried, fresh: d.fresh}))(DEMO[input])"
    luck, edge = js(tmp_path, run, "luck"), js(tmp_path, run, "edge")
    # a strategy with no edge at all (38.5 % wins of 1.6 R against 1 R losses) that looks good: profit, both halves up,
    # "significant" for a single attempt - and still luck once the 20 tried variants are counted
    assert 0.385 * 1.6 - 0.615 == pytest.approx(0.0, abs=0.002)
    assert luck["total"] > 25 and luck["half"][0]["total"] > 0 and luck["half"][1]["total"] > 0 and luck["withoutTop"] > 0
    assert luck["alpha"] < luck["pPos"] < 0.05 and luck["verdict"] == "luck"
    assert edge["verdict"] == "passed" and edge["pPos"] < edge["alpha"] == pytest.approx(0.05 / 3)
