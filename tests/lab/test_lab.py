"""ARVEN Lab: hand-computed checks, causality (no look-ahead) and the ledger's once-only rules."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from arven.lab import evaluate as ev
from arven.lab import features as lf
from arven.lab import pipeline
from arven.lab.hypotheses import OnlineRidge, Rule, generate_g1, rule_from_dict
from arven.lab.ledger import Ledger
from arven.trade_context import TfBars

H = 3_600_000


def row(i: int, period: str, net: float, model: str = "s7_1h", **feat: str) -> dict:
    base = {f: "x" for f in lf.FEATURES}
    base |= {"model": model, "market": "BTCUSDT", "market_class": "crypto", "trend_4h": "with the trade", "side": "long"}
    base |= feat
    return {"key": f"k{i}", "period": period, "arm_ms": i * H, "entry_ms": i * H, "exit_ms": i * H + H // 2, "net_r": net,
            "stress_extra_r": 0.0, "range_atr_value": 1.0, **base}


# --- rules ---------------------------------------------------------------------------------------------------------

def test_rule_masks_only_exclude_and_scope() -> None:
    rows = [row(0, "development", 1, trend_4h="with the trade"), row(1, "development", -1, trend_4h="against the trade"),
            row(2, "development", 1, model="s7_4h", trend_4h="with the trade")]
    only = Rule(scope=("s7_1h",), where=(("trend_4h", ("with the trade",)),), action="only")
    scope, keep = only.masks(rows)
    assert scope.tolist() == [True, True, False] and keep.tolist() == [True, False, False]
    excl = Rule(scope=("*",), where=(("trend_4h", ("with the trade",)),), action="exclude")
    scope, keep = excl.masks(rows)
    assert scope.tolist() == [True, True, True] and keep.tolist() == [False, True, False]


def test_rule_id_ignores_order_and_source() -> None:
    a = Rule(scope=("*",), where=(("weekday", ("Sat", "Sun")), ("side", ("long",))), action="exclude", source="g1")
    b = rule_from_dict({"scope": "*", "where": {"side": "long", "weekday": ["Sun", "Sat"]}, "action": "exclude"}, "proposal")
    assert a.id == b.id


def test_rule_rejects_unknown_feature() -> None:
    with pytest.raises(ValueError):
        Rule(scope=("*",), where=(("future_return", ("up",)),), action="only")


def test_g1_values_come_from_development_only() -> None:
    rows = [row(0, "development", 1, session="00-07 Asia"), row(1, "development", 1, session="13-21 US"),
            row(2, "validation", 1, session="21-24 late")]
    values = {r.where[0][1][0] for r in generate_g1(rows, ["s7_1h"]) if r.where[0][0] == "session"}
    assert values == {"00-07 Asia", "13-21 US"}


# --- online model: learns only from trades closed before the decision ----------------------------------------------

def _ml_rows(n: int, seed: int = 1) -> list[dict]:
    rng = np.random.default_rng(seed)
    out = []
    for i in range(n):
        side = "long" if rng.random() < 0.5 else "short"
        r = row(i, "development", float(rng.normal(0.3 if side == "long" else -0.3, 1.0)), side=side)
        r["exit_ms"] = r["arm_ms"] + int(rng.integers(1, 6)) * H  # exits overlap later arms
        out.append(r)
    return out


def test_online_ridge_is_causal() -> None:
    rows = _ml_rows(160)
    m = OnlineRidge(burn_in=40)
    p = m.predictions(rows)
    for i in (60, 100, 150):
        changed = [dict(r) for r in rows]
        for r in changed:
            if r["exit_ms"] >= rows[i]["arm_ms"]:  # not closed yet at row i's decision: must not matter
                r["net_r"] = 50.0
        assert m.predictions(changed)[i] == pytest.approx(p[i])


def test_online_ridge_burn_in_keeps_nothing_and_learns_the_side() -> None:
    rows = _ml_rows(600)
    m = OnlineRidge(burn_in=100)
    p = m.predictions(rows)
    closed = np.array([sum(r["exit_ms"] < x["arm_ms"] for r in rows) for x in rows])
    assert np.isnan(p[closed < 100]).all() and not np.isnan(p[closed >= 100]).any()
    _, keep = m.masks(rows)
    late = np.arange(len(rows)) > 300
    sides = np.array([r["side"] for r in rows])
    assert keep[late & (sides == "long")].mean() > 0.9 and keep[late & (sides == "short")].mean() < 0.1


# --- features: no look-ahead ----------------------------------------------------------------------------------------

def _bars(n: int, tf: int, seed: int) -> TfBars:
    rng = np.random.default_rng(seed)
    close = 100 + np.cumsum(rng.normal(0, 1, n))
    return TfBars(tf, np.arange(n, dtype=np.int64) * tf, close + 1.0, close - 1.0, close)


def _truncate(b: TfBars, t: int) -> TfBars:
    k = b.closed_by(t)
    return TfBars(b.tf_ms, b.open_time_ms[:k], b.high[:k], b.low[:k], b.close[:k])


def test_features_use_only_bars_closed_by_arm_time(tmp_path: Path) -> None:
    h1, h4 = _bars(24 * 90, H, 3), _bars(6 * 90, 4 * H, 4)
    arm = 24 * 70 * H + H // 3  # mid-bar: the bar in progress must not count
    trade = {"id": "t1", "side": 1, "arm_time_ms": arm, "entry_time_ms": arm + H, "exit_time_ms": arm + 5 * H, "net_r": 0.5,
             "entry": 100.0, "stop": 98.0, "level0": {"price": 97.0}, "level1": {"price": 103.0}, "touches": [1, 2, 3, 4],
             "smc_zones": [{"kind": "fvg"}, {"kind": "order_block"}]}
    d = tmp_path / "s7_study"
    d.mkdir()
    f = d / "trades_s7_1h_validation.json"
    f.write_text(json.dumps({"costs": {}, "trades": [trade]}), encoding="utf-8")
    full = lf.build_rows("BTCUSDT", [("s7_1h", "validation", f)], lf.MarketBars(h1, h4), [])
    cut = lf.build_rows("BTCUSDT", [("s7_1h", "validation", f)], lf.MarketBars(_truncate(h1, arm), _truncate(h4, arm)), [])
    assert full == cut
    assert full[0]["touches"] == "4+" and full[0]["has_fvg"] == "yes" and full[0]["zones"] == "2+"


def test_cuts_are_fitted_on_development_only() -> None:
    rows = [row(i, "development", 0) | {"range_atr_value": float(i)} for i in range(60)]
    val = [row(100 + i, "validation", 0) | {"range_atr_value": 1000.0 + i} for i in range(60)]
    assert lf.fit_cuts(rows) == lf.fit_cuts(rows + val)


def test_trade_files_never_read_sealed_test_or_stress(tmp_path: Path) -> None:
    d = tmp_path / "s7_study"
    d.mkdir()
    for name in ("trades_s7_1h_development.json", "trades_s7_1h_test.json", "trades_s7_1h_test_stress.json",
                 "trades_s7_u_forward.json", "trades_development.json", "trades_s7_1h_forward_stress.json"):
        (d / name).write_text("{}", encoding="utf-8")
    got = [(m, p) for m, p, _ in lf.trade_files(tmp_path, ["s7_1h", "s7_u"])]
    assert sorted(got) == [("s7_1h", "development"), ("s7_u", "forward")]


def test_stress_extra_r_hand_computed() -> None:
    costs = {"slippage": {"fixed_bps": 1.25, "stress_multiplier": 4.0}}
    assert lf.stress_extra_r(costs, 100.0, 99.0) == pytest.approx(3 * 1.25 * 2 / 1e4 * 100)


# --- statistics -------------------------------------------------------------------------------------------------------

def test_stage_a_needs_size_sign_and_corrected_significance() -> None:
    noise = np.random.default_rng(5).normal(0, 1, 300)
    r = np.r_[np.full(150, 0.3), np.full(150, -0.3)] + noise - np.r_[noise[:150].mean() * np.ones(150), noise[150:].mean() * np.ones(150)]
    keep = np.r_[np.ones(150, bool), np.zeros(150, bool)]
    assert ev.stage_a(r, keep, 1000)["pass"]
    assert not ev.stage_a(r, keep, 10**9)["pass"]  # the same split fails once enough hypotheses were tried
    small = np.r_[np.ones(50, bool), np.zeros(250, bool)]
    assert not ev.stage_a(r, small, 1)["pass"]  # 50 kept < 100


def test_random_control_is_deterministic_and_sensible() -> None:
    r = np.arange(100, dtype=float)
    assert ev.random_p95(r, 10) == ev.random_p95(r, 10)
    assert 49.5 < ev.random_p95(r, 10) < 70


def test_incubation_statuses() -> None:
    assert ev.incubation(np.full(20, 1.0), 1)["status"] == "RUNNING"
    good = np.tile([1.5, -1.0, 1.0], 25)  # mean +0.5, n 75
    assert ev.incubation(good, 1)["status"] == "SUPPORTED"
    bad = np.tile([-1.0, -1.0, 0.5], 12)
    assert ev.incubation(bad, 1)["status"] == "RETIRED"


# --- pipeline + ledger --------------------------------------------------------------------------------------------------

def _world() -> list[dict]:
    rows = []
    i = 0
    for period, n in (("development", 400), ("validation", 200), ("forward", 120)):
        for k in range(n):
            good = k % 2 == 0
            rows.append(row(i, period, (0.6 if good else -0.8) + (0.05 if k % 4 < 2 else -0.05),
                            trend_4h="with the trade" if good else "against the trade"))
            i += 1
    return rows


def test_pipeline_runs_once_registers_and_counts_only_later_trades(tmp_path: Path) -> None:
    rows = _world()
    h = Rule(scope=("*",), where=(("trend_4h", ("with the trade",)),), action="only", source="proposal")
    dull = Rule(scope=("*",), where=(("side", ("long",)),), action="exclude", source="proposal")
    reg_ms = rows[600 + 60]["arm_ms"]  # registered in the middle of the forward period
    led = Ledger.load(tmp_path / "ledger.jsonl")
    s = pipeline.run(rows, [h, dull], led, reg_ms)
    assert s["counts"] == {"new": 2, "A_pass": 1, "B_pass": 1, "C_pass": 1} and s["k_total"] == 1
    inc = s["incubating"][0]
    assert inc["n"] == 30  # forward rows 660..719 armed at/after registration, half kept
    n_events = len(led.events)
    again = pipeline.run(rows, [h, dull], Ledger.load(tmp_path / "ledger.jsonl"), reg_ms + 1)
    assert again["counts"]["new"] == 0 and again["m_total"] == 2
    led2 = Ledger.load(tmp_path / "ledger.jsonl")
    assert [e["stage"] for e in led2.events[n_events:]] == []  # same verdict: nothing new appended
    assert sum(e["stage"] == "B" for e in led2.events) == 1
