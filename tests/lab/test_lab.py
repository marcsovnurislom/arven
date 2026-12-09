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


def test_alpha_slots_never_add_up_to_more_than_the_budget() -> None:
    assert ev.alpha_slots(0, 1) == pytest.approx(0.025) and ev.alpha_slots(1, 1) == pytest.approx(0.05 / 6)
    assert ev.alpha_slots(0, 2) == pytest.approx((0.025 + 0.05 / 6) / 2)  # a batch shares its slots equally
    assert sum(ev.alpha_slots(k, 1) for k in range(10_000)) < 0.05  # however many hypotheses are ever added
    assert ev.alpha_slots(3, 0) == 0.0


def test_blocks_follow_the_holding_time_and_short_looks_are_dropped() -> None:
    assert [ev.block_weeks(h) for h in (None, 72, 168, 240, 720)] == [1, 2, 2, 3, 6]
    assert ev.usable_looks(1) == [26, 39, 52, 78, 104] and ev.usable_looks(2) == [39, 52, 78, 104]
    assert ev.usable_looks(3) == [52, 78, 104] and ev.usable_looks(6) == [104] and ev.usable_looks(7) == []


def test_block_totals_keep_empty_blocks_and_ignore_trades_outside() -> None:
    w = ev.WEEK_MS
    arm = np.array([-1, 0, w - 1, 2 * w, 5 * w + 3, 6 * w], dtype=np.int64) + 10 * w
    net = np.array([9.0, 1.0, 2.0, 4.0, -3.0, 9.0])
    assert ev.block_totals(net, arm, 10 * w, 6).tolist() == [3.0, 0.0, 4.0, 0.0, 0.0, -3.0]  # before the start and week 6: out
    assert ev.block_totals(net, arm, 10 * w, 3, block=2).tolist() == [3.0, 4.0, -3.0]


def test_bootstrap_t_is_deterministic_and_reads_the_sign() -> None:
    rng = np.random.default_rng(3)
    up, flat = rng.normal(1.0, 1.0, 30), rng.normal(0.0, 1.0, 30)
    a, b = ev.bootstrap_t(up, 0.005, draws=4000), ev.bootstrap_t(up, 0.005, draws=4000)
    assert a == b and a["p_pos"] < 0.005 and a["p_neg"] > 0.99 and a["lower"] > 0
    assert ev.bootstrap_t(-up, 0.005, draws=4000)["p_neg"] < 0.005
    f = ev.bootstrap_t(flat, 0.005, draws=4000)
    assert f["p_pos"] > 0.05 and f["lower"] < 0 < f["upper95"]
    assert ev.bootstrap_t(np.zeros(20), 0.005, draws=500)["p_pos"] == 1.0  # nothing happened: no evidence either way
    assert ev.bootstrap_t(np.array([1.0]), 0.005)["p_pos"] == 1.0


def test_look_counts_only_its_own_blocks_and_closed_trades() -> None:
    w, grace = ev.WEEK_MS, 5 * 24 * H
    arm = np.repeat(np.arange(40, dtype=np.int64), 3) * w + H  # three trades in each of 40 weeks
    net = np.tile([1.5, -0.5, 0.8], 40) + np.repeat(np.linspace(-0.2, 0.2, 40), 3)
    exit_ = arm + 2 * 24 * H
    good = ev.look_result(net, arm, exit_, 0, 26, 1, 0.005, grace, last=False)
    assert good["n"] == 78 and good["blocks"] == 26 and good["status"] == "SUPPORTED" and good["p"] <= 0.005
    assert good["total_r"] == pytest.approx(net[:78].sum()) and good["mean_block"] == pytest.approx(net[:78].sum() / 26)
    late = exit_.copy()
    late[:30] = 26 * w + grace + 1  # still open when the look is held: not counted, and too few are left to confirm
    cut_short = ev.look_result(net, arm, late, 0, 26, 1, 0.005, grace, last=False)
    assert cut_short["n"] == 48 and cut_short["status"] == "RUNNING"
    assert ev.look_result(-net, arm, exit_, 0, 26, 1, 0.005, grace, last=False)["status"] == "RETIRED"
    zero = np.tile([0.5, -0.5, 0.0], 40)
    assert ev.look_result(zero, arm, exit_, 0, 26, 1, 0.005, grace, last=False)["status"] == "RUNNING"
    end = ev.look_result(zero, arm, exit_, 0, 39, 1, 0.005, grace, last=True)
    assert end["status"] == "RETIRED" and "последней проверке" in end["reason"]
    wide = ev.look_result(net, arm, exit_, 0, 39, 3, 0.005, grace, last=False)  # blocks of 3 weeks: 13 blocks, 117 trades
    assert wide["blocks"] == 13 and wide["n"] == 117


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


WEEK = ev.WEEK_MS


def _forward_world(reg_ms: int, weeks: int, net: float) -> list[dict]:
    """Development and validation that pass A and B, then ``weeks`` weeks after ``reg_ms``: three kept trades a week
    with result ``net`` (+- 0.1, summing to exactly 3 * net) and one dropped trade."""
    rows = _world()[:600]
    i = 100_000
    for w in range(weeks):
        for k in range(4):
            kept = k < 3
            r = row(i, "forward", net + 0.1 * ((w + k) % 3 - 1) if kept else -0.8,
                    trend_4h="with the trade" if kept else "against the trade")
            r["arm_ms"] = r["entry_ms"] = reg_ms + w * WEEK + (k + 1) * 24 * H
            r["exit_ms"] = r["arm_ms"] + 6 * H
            rows.append(r)
            i += 1
    return rows


TREND = Rule(scope=("*",), where=(("trend_4h", ("with the trade",)),), action="only", source="proposal")


def test_forward_verdict_only_at_the_planned_looks(tmp_path: Path) -> None:
    reg = 1000 * H
    rows = _forward_world(reg, 30, 0.6)
    led = Ledger.load(tmp_path / "ledger.jsonl")
    inc = pipeline.run(rows, [TREND], led, reg)["incubating"][0]
    due = reg + 26 * WEEK + ev.S7_GRACE_MS
    assert inc["role"] == "lead" and inc["status"] == "RUNNING" and inc["next_look_ms"] == due
    assert inc["plan"]["alpha_total"] == pytest.approx(0.025) and inc["plan"]["looks"] == [26, 39, 52, 78, 104]
    inc = pipeline.run(rows, [TREND], led, due - 1)["incubating"][0]  # 90 winning trades are in the data: still no verdict
    assert inc["status"] == "RUNNING" and inc["n"] == 90 and not led.ids("look")
    inc = pipeline.run(rows, [TREND], led, due)["incubating"][0]
    look = led.last(TREND.id, "look")["result"]
    assert look["week"] == 26 and look["n"] == 78 and look["status"] == "SUPPORTED" and look["p"] <= look["alpha"] == pytest.approx(0.005)
    assert inc["status"] == "SUPPORTED" and led.last(TREND.id, "verdict")["result"]["status"] == "SUPPORTED"
    n_events = len(led.events)
    for r in rows:  # the data change afterwards: a look that was held is never recomputed
        if r["period"] == "forward":
            r["net_r"] = -1.0
    again = pipeline.run(rows, [TREND], Ledger.load(tmp_path / "ledger.jsonl"), due + WEEK)
    assert again["incubating"][0]["status"] == "SUPPORTED" and len(Ledger.load(tmp_path / "ledger.jsonl").events) == n_events


def test_forward_verdict_retires_a_loser_early_and_a_flat_one_at_the_last_look(tmp_path: Path) -> None:
    reg = 1000 * H
    led = Ledger.load(tmp_path / "loser.jsonl")
    rows = _forward_world(reg, 30, -0.6)
    pipeline.run(rows, [TREND], led, reg)
    inc = pipeline.run(rows, [TREND], led, reg + 26 * WEEK + ev.S7_GRACE_MS)["incubating"][0]
    assert inc["status"] == "RETIRED" and "отрицательный" in inc["reason"]

    led = Ledger.load(tmp_path / "flat.jsonl")
    rows = _forward_world(reg, 110, 0.0)
    pipeline.run(rows, [TREND], led, reg)
    inc = pipeline.run(rows, [TREND], led, reg + 104 * WEEK + ev.S7_GRACE_MS)["incubating"][0]
    assert [e["result"]["week"] for e in led.events if e["stage"] == "look"] == [26, 39, 52, 78, 104]
    assert inc["status"] == "RETIRED" and "последней проверке" in inc["reason"]


def test_a_watch_hypothesis_too_slow_to_test_is_withdrawn_and_takes_no_slot(tmp_path: Path) -> None:
    periods = {"development": (0, 400 * H), "validation": (400 * H, 600 * H), "forward": (600 * H, 2**62)}
    rows = _world()[:600]
    for d in range(180):  # six months of forward history, a trade a day; one in thirty comes right after a release
        r = row(50_000 + d, "forward", 0.1, news="within 2 h after a release" if d % 30 == 0 else "no release near")
        r["arm_ms"] = r["entry_ms"] = 600 * H + d * 24 * H
        r["exit_ms"] = r["arm_ms"] + H
        rows.append(r)
    start = 600 * H + 180 * 24 * H
    fast = Rule(scope=("*",), where=(("news", ("no release near",)),), action="only", source="proposal")
    slow = Rule(scope=("*",), where=(("news", ("within 2 h after a release",)),), action="only", source="proposal")
    led = Ledger.load(tmp_path / "ledger.jsonl")
    for h in (fast, slow):
        base = {"time_ms": 0, "id": h.id, "source": h.source, "describe": h.describe(), "spec": h.spec}
        led.append(base | {"stage": "A", "result": {"p": 0.5, "mean_r": 0.1, "pass": False}})
        led.append(base | {"stage": "watch", "result": {"watched_ms": start}})
    s = pipeline.run(rows, [fast, slow], led, start, periods=periods)
    plans = led.stage_map("watch_plan")
    assert plans[fast.id]["result"]["testable"] and plans[fast.id]["result"]["alpha_total"] == pytest.approx(0.025)
    assert plans[fast.id]["result"]["rate_per_month"] == pytest.approx(174 / (180 * 24 * H / ev.MONTH_MS))
    assert not plans[slow.id]["result"]["testable"] and plans[slow.id]["result"]["alpha_total"] is None
    assert led.last(slow.id, "watch_verdict")["result"]["status"] == "RETIRED" and s["k_watch"] == 1
    states = {x["id"]: x["status"] for x in s["watching"]}
    assert states == {fast.id: "RUNNING", slow.id: "RETIRED"}
    pipeline.run(rows, [fast, slow], led, start + H, periods=periods)
    assert len(led.stage_map("watch_plan")) == 2 and sum(e["stage"] == "watch_plan" for e in led.events) == 2  # planned once


def test_s7_by_class_splits_results_by_market_class_and_period() -> None:
    rows = [row(1, "forward", 1.0, model="s7_v2", market_class="fx"), row(2, "forward", -3.0, model="s7_v2", market_class="crypto"),
            row(3, "forward", -1.0, model="s7_1h", market_class="crypto"), row(4, "development", 2.0, model="s7_v2", market_class="fx")]
    cells = {(c["scope"], c["class"]): c for c in pipeline.s7_by_class(rows)}
    assert cells[("s7_v2", "fx")]["forward"] == {"n": 1, "mean_r": 1.0, "total_r": 1.0}
    assert cells[("s7_v2", "crypto")]["forward"]["total_r"] == -3.0 and cells[("все версии S7", "crypto")]["forward"]["n"] == 2
    assert cells[("s7_v2", "metals")]["validation"] == {"n": 0, "mean_r": None, "total_r": 0.0}
