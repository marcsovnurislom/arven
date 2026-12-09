"""ARVEN Lab entry families: no look-ahead, hand-computed trades, periods and the sealed window, funding sign."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

from arven.lab import entries as le
from arven.lab import pipeline
from arven.lab.ledger import Ledger

H = le.H1
DEV = (0, 2000 * H)
VAL = (2000 * H, 3000 * H)
FWD = (3500 * H, 2**62)  # 3000..3500 plays the sealed test window
PERIODS = {"development": DEV, "validation": VAL, "forward": FWD}
FREE = le.Costs(side_bps=0.0, vol_mult=0.0, fixed_bps=0.0, stress_mult=1.0, funding=False)


def market(n: int = 4000, seed: int = 1, costs: le.Costs = FREE, drift: float = 0.0, periods: dict | None = None, **kw) -> le.Market:
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(drift, 0.01, n)))
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.003, n)))
    lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.003, n)))
    return le.Market(name=kw.pop("name", "BTCUSDT"), klass="crypto", t=np.arange(n, dtype=np.int64) * H, o=o, h=h, l=lo, c=c,
                     costs=costs, periods=periods or PERIODS, now_ms=10**15, **kw)


def cut(m: le.Market, k: int) -> le.Market:
    keep = m.f_avail <= m.t[k - 1] + H
    return le.Market(name=m.name, klass=m.klass, t=m.t[:k], o=m.o[:k], h=m.h[:k], l=m.l[:k], c=m.c[:k], costs=m.costs,
                     periods=m.periods, f_time=m.f_time[keep], f_avail=m.f_avail[keep], f_rate=m.f_rate[keep], now_ms=m.now_ms)


def with_funding(m: le.Market, seed: int = 2) -> le.Market:
    rng = np.random.default_rng(seed)
    ft = np.arange(8, len(m.t), 8, dtype=np.int64) * H
    rate = rng.normal(0.0001, 0.0001, len(ft))
    rate[rng.integers(100, len(ft), 25)] = 0.003  # crowded spikes
    m.f_time, m.f_avail, m.f_rate = ft, ft, rate
    return m


CASES = [("tsmom", {"L": 72}), ("donchian", {"N": 72}), ("rsi_pullback", {"r": 30}), ("bb_revert", {"k": 2.5}),
         ("session_breakout", {}), ("funding_contra", {"k": 2.0})]


@pytest.mark.parametrize(("family", "params"), CASES)
def test_signals_use_only_bars_closed_by_the_signal(family: str, params: dict) -> None:
    m = with_funding(market())
    fn = le.FAMILIES[family][0]
    idx, sides = fn(m, **params, mode="both")
    assert len(idx) > 5
    for k in (800, 1500, 2600):
        ci, cs = fn(cut(m, k), **params, mode="both")
        full = [(i, s) for i, s in zip(idx.tolist(), sides.tolist(), strict=True) if i < k]
        assert full == list(zip(ci.tolist(), cs.tolist(), strict=True))


def test_trade_row_hand_computed_with_costs() -> None:
    costs = le.Costs(side_bps=6.0, vol_mult=0.0, fixed_bps=1.0, stress_mult=2.0, funding=False)
    m = market(costs=costs)
    i, hold = 500, 10
    r = le.trade_row(m, i, -1, hold)
    entry, exit_ = m.o[i + 1], m.o[i + 1 + hold]
    scale = entry / m.atr[i]
    assert r["net_r"] == pytest.approx((-(exit_ / entry - 1) - 2 * 6e-4) * scale)
    assert r["stress_extra_r"] == pytest.approx(2 * 1e-4 * scale)
    assert r["arm_ms"] == (i + 1) * H and r["entry_ms"] == (i + 1) * H and r["exit_ms"] == (i + 1 + hold) * H


def test_funding_long_pays_positive_rate() -> None:
    m = market(costs=le.Costs(0.0, 0.0, 0.0, 1.0, True))
    m.f_time = np.array([505 * H, 508 * H, 600 * H], dtype=np.int64)
    m.f_avail, m.f_rate = m.f_time, np.array([0.001, 0.002, 0.5])
    lng, sht = le.trade_row(m, 500, 1, 10), le.trade_row(m, 500, -1, 10)
    scale = m.o[501] / m.atr[500]
    gross = m.o[511] / m.o[501] - 1
    assert lng["net_r"] == pytest.approx((gross - 0.003) * scale)
    assert sht["net_r"] == pytest.approx((-gross + 0.003) * scale)


def test_trades_never_touch_the_sealed_window_or_cross_periods() -> None:
    m = market()
    assert le.trade_row(m, 2990, 1, 24) is None  # validation entry, exit inside the sealed window
    assert le.trade_row(m, 3200, 1, 5) is None  # entry inside the sealed window
    assert le.trade_row(m, 1995, 1, 24) is None  # crosses development -> validation
    assert le.trade_row(m, 3600, 1, 5)["period"] == "forward"
    m.now_ms = 3603 * H
    assert le.trade_row(m, 3600, 1, 5) is None  # not closed yet


def test_one_position_at_a_time() -> None:
    m = market()
    rows = le.simulate(m, np.array([100, 101, 105, 110, 111]), np.array([1, 1, 1, 1, 1]), 10)
    assert [r["entry_ms"] // H for r in rows] == [101, 111]


def test_random_pool_and_control_are_deterministic() -> None:
    m = market()
    rule = le.EntryRule("tsmom", (("L", 72),), "both", 24, "all")
    kept = [r for r in rule.trades([m]) if r["period"] == "validation"]
    assert rule.control_p95([m], kept, "validation") == rule.control_p95([m], kept, "validation")
    assert math.isfinite(rule.control_p95([m], kept, "validation"))


def test_grid_is_fixed_and_ids_unique() -> None:
    rules = le.generate_entries()
    assert len(rules) == 133 and len({r.id for r in rules}) == 133
    assert sum(r.budget == "primary" for r in rules) == 32


def test_pipeline_judges_entries_against_zero_and_random_entries(tmp_path: Path) -> None:
    """In a steady uptrend long-only momentum is "profitable" on development, but no better than random long entries
    with the same holding time on validation - the control must stop it."""
    long_periods = {"development": (0, 5000 * H), "validation": (5000 * H, 8000 * H), "forward": (9000 * H, 2**62)}
    up = market(n=10000, drift=0.002, periods=long_periods)
    rule = le.EntryRule("tsmom", (("L", 72),), "long", 24, "all")
    led = Ledger.load(tmp_path / "ledger.jsonl")
    s = pipeline.run([], [rule], led, 9500 * H, world=[up])
    a, b = led.last(rule.id, "A")["result"], led.last(rule.id, "B")["result"]
    assert a["pass"] and a["n"] >= 100
    assert b["mean_r"] > 0 and not b["pass"] and b["mean_r"] <= b["control_p95"]
    assert s["counts"] == {"new": 1, "A_pass": 1, "B_pass": 0, "C_pass": 0}


def test_week_clustering_does_not_count_copies_as_new_evidence() -> None:
    from arven.lab import evaluate as ev

    rng = np.random.default_rng(3)
    r = rng.normal(0.1, 1.0, 300)
    weeks = np.arange(300) // 3
    twice = np.r_[r, r]  # the same trades again on a perfectly correlated second market
    assert ev.clustered_p(twice, np.r_[weeks, weeks]) == pytest.approx(ev.clustered_p(r, weeks))
    assert ev.clustered_p(twice, np.arange(600)) < ev.clustered_p(r, weeks)  # naive counting would overstate it


def test_shift_control_keeps_cross_market_clustering() -> None:
    """Two identical markets: the control of trades doubled across them must be as wide as for one market."""
    a, b = market(seed=9, name="AAA"), market(seed=9, name="BBB")
    rule = le.EntryRule("donchian", (("N", 72),), "both", 24, "all")
    one = [r for r in rule.trades([a]) if r["period"] == "validation"]
    two = one + [dict(r, market="BBB") for r in one]
    assert rule.control_p95([a, b], two, "validation") == pytest.approx(rule.control_p95([a], one, "validation"))


def test_explore_ids_did_not_change_when_budgets_were_added() -> None:
    """The 101 exploratory entry rules were logged before budgets existed; their ids must stay the same."""
    r = le.EntryRule("donchian", (("N", 336),), "long", 72, "crypto")
    assert "budget" not in r.spec
    assert le.EntryRule("donchian", (("N", 336),), "long", 72, "crypto", budget="primary").id != r.id


def test_carry_hand_computed() -> None:
    costs = le.Costs(side_bps=6.0, vol_mult=0.0, fixed_bps=1.0, stress_mult=2.0, funding=True)
    m = market(n=3000, costs=costs)
    m.f_time = np.arange(8, 3000, 8, dtype=np.int64) * H
    m.f_avail, m.f_rate = m.f_time.copy(), np.full(len(m.f_time), 0.0001)
    rows = le.carry_rows(m, "always", 0.0, 7)
    r = rows[0]
    assert r["entry_ms"] == m.f_avail[9] and r["exit_ms"] == r["entry_ms"] + 7 * 24 * H
    n_fund = 7 * 24 // 8  # rates strictly after entry, up to and including exit
    assert r["net_r"] == pytest.approx((n_fund * 0.0001 - 2 * (6 + 10) / 1e4) * 100)
    assert rows[1]["entry_ms"] >= r["exit_ms"]  # back-to-back holds, never overlapping
    assert le.carry_rows(m, "high", 0.0002, 7) == []  # the mean rate never exceeds 2 bp


def test_xs_mom_uses_only_closed_bars_and_sunday_close() -> None:
    ms = [market(n=4000, seed=s, name=f"C{s}") for s in range(6)]
    rows = le.xs_mom_rows(ms, 168, 2, "both", 168)
    assert rows and all(((r["arm_ms"] - H) // H) % 168 == 95 for r in rows)
    k = 2500
    cut_rows = le.xs_mom_rows([cut(m, k) for m in ms], 168, 2, "both", 168)
    full = [(r["key"], r["net_r"]) for r in rows if r["exit_ms"] < k * H]
    assert full == [(r["key"], r["net_r"]) for r in cut_rows if r["exit_ms"] < k * H]


def test_primary_budget_has_its_own_m(tmp_path: Path) -> None:
    m = market()
    led = Ledger.load(tmp_path / "ledger.jsonl")
    explore = le.generate_entries()[:3]
    primary = [le.EntryRule("donchian", (("N", 480),), "long", 240, "all", budget="primary")]
    pipeline.run([], explore + primary, led, 3700 * H, world=[m])
    a = led.last(primary[0].id, "A")
    assert a["budget"] == "primary" and a["result"]["threshold"] == pytest.approx(0.05)
    assert led.last(explore[0].id, "A")["result"]["threshold"] == pytest.approx(0.05 / 3)


def test_watch_list_one_per_group_no_market_rules_and_the_online_model(tmp_path: Path) -> None:
    from arven.lab.hypotheses import OnlineRidge, Rule

    led = Ledger.load(tmp_path / "ledger.jsonl")
    hs = [le.EntryRule("donchian", (("N", n),), "long", 24, "all") for n in (72, 168, 336)]
    hs += [le.EntryRule("tsmom", (("L", 72),), "long", 24, "all"),
           Rule(scope=("*",), where=(("market", ("BTCUSDT",)),), action="only"),
           Rule(scope=("*",), where=(("session", ("13-21 US",)),), action="only"), OnlineRidge()]
    ps = [1e-5, 2e-5, 3e-5, 1e-3, 1e-9, 1e-2, 0.04]
    for h, p in zip(hs, ps, strict=True):
        led.append({"time_ms": 0, "id": h.id, "source": h.source, "describe": h.describe(), "spec": h.spec, "stage": "A",
                    "result": {"p": p, "mean_r": 0.1}})
    picked = pipeline.select_watch(hs, led)
    ids = [h.id for h in picked]
    assert ids[0] == hs[-1].id  # the online model first, always
    assert hs[0].id in ids and hs[1].id not in ids and hs[2].id not in ids  # one Donchian only (the best)
    assert hs[4].id not in ids  # no market rules (cost confound)
    assert hs[3].id in ids and hs[5].id in ids


def test_carry_with_basis_adds_the_hedge_pnl_and_skips_holds_without_spot() -> None:
    m = market(n=3000, costs=le.Costs(side_bps=6.0, vol_mult=0.0, fixed_bps=1.0, stress_mult=2.0, funding=True))
    m.f_time = np.arange(8, 3000, 8, dtype=np.int64) * H
    m.f_avail, m.f_rate = m.f_time.copy(), np.full(len(m.f_time), 0.0001)
    plain = le.carry_rows(m, "always", 0.0, 7)
    assert le.carry_rows(m, "always", 0.0, 7, basis=True) == []  # no spot bars stored
    m.spot_t = m.t.copy()
    m.spot_o = m.o * (1 + 0.001 * np.sin(np.arange(len(m.t))))  # spot = perp with a small moving basis
    with_b = le.carry_rows(m, "always", 0.0, 7, basis=True)
    r0, b0 = plain[0], with_b[0]
    e, x = r0["entry_ms"] // H, r0["exit_ms"] // H
    hedge = (m.spot_o[x] / m.spot_o[e] - 1) - (m.o[x] / m.o[e] - 1)
    assert b0["net_r"] == pytest.approx(r0["net_r"] + hedge * 100)


def test_stage_p_retires_a_registered_entry_with_a_negative_prehistory(tmp_path: Path) -> None:
    from arven.lab import evaluate as ev

    assert ev.stage_p(np.full(10, 1.0), np.arange(10), 1, 0.0)["status"] == "few"
    assert ev.stage_p(np.full(40, 0.2), np.arange(40), 1, 0.0)["status"] == "pass"
    assert ev.stage_p(np.full(40, -0.2), np.arange(40), 1, 0.0)["status"] == "fail"

    long_periods = {"development": (0, 5000 * H), "validation": (5000 * H, 8000 * H), "forward": (9000 * H, 2**62)}
    up = market(n=10000, drift=0.003, periods=long_periods)
    pricey = le.Costs(side_bps=50.0, vol_mult=0.0, fixed_bps=1.0, stress_mult=2.0, funding=False)
    down = market(n=6000, seed=4, costs=pricey, periods={"prehistory": (0, 10**15)})  # sideways, very costly
    rule = le.EntryRule("donchian", (("N", 72),), "long", 24, "all", budget="primary")
    led = Ledger.load(tmp_path / "ledger.jsonl")
    led.append({"time_ms": 0, "id": rule.id, "source": rule.source, "describe": rule.describe(), "spec": rule.spec,
                "stage": "registered", "result": {"registered_ms": 9000 * H}})
    led.append({"time_ms": 0, "id": rule.id, "source": rule.source, "describe": rule.describe(), "spec": rule.spec,
                "stage": "A", "result": {"p": 1.0, "mean_r": -1.0}})
    s = pipeline.run([], [rule], led, 9500 * H, world=[up], prehistory_world=[down])
    p = led.last(rule.id, "P")["result"]
    assert p["status"] == "fail" and p["n"] >= 30
    assert led.last(rule.id, "verdict")["result"]["status"] == "RETIRED"
    assert s["incubating"][0]["status"] == "RETIRED"
    pipeline.run([], [rule], led, 9600 * H, world=[up], prehistory_world=[down])
    assert sum(e["stage"] == "P" for e in led.events) == 1  # once only


def test_owner_watch_rule_is_added_once_and_does_not_change_the_id() -> None:
    from arven.lab.hypotheses import rule_from_dict

    d = {"scope": ["s7_v2"], "where": {"market_class": ["metals", "fx"]}, "action": "only"}
    plain, watched = rule_from_dict(d, "proposal"), rule_from_dict(d | {"watch": True}, "proposal")
    assert watched.watch and not plain.watch and watched.id == plain.id  # same idea, same id


# --- section 14: one lead per idea ------------------------------------------------------------------------------------

PERP = le.Costs(side_bps=6.0, vol_mult=0.0, fixed_bps=1.0, stress_mult=2.0, funding=True)
CARRY7 = le.EntryRule("funding_carry", (("days", 7), ("thr", 0.0), ("variant", "always")), "short", 168, "crypto", budget="primary")


def _registered(led: Ledger, rule: le.EntryRule, when: int) -> None:
    base = {"time_ms": 0, "id": rule.id, "source": rule.source, "describe": rule.describe(), "spec": rule.spec}
    led.append(base | {"stage": "A", "result": {"p": 0.001, "mean_r": 1.0, "pass": True}})
    led.append(base | {"stage": "registered", "result": {"registered_ms": when}})


def test_one_lead_per_idea_and_the_refined_model_leads(tmp_path: Path) -> None:
    m = with_funding(market(n=8000, costs=PERP))
    m.spot_t, m.spot_o = m.t.copy(), m.o * 1.0005
    basis7 = le.EntryRule("funding_carry_b", CARRY7.params, "short", 168, "crypto", budget="primary")
    basis30 = le.EntryRule("funding_carry_b", (("days", 30), ("thr", 0.0), ("variant", "always")), "short", 720, "crypto", budget="primary")
    trend = le.EntryRule("donchian", (("N", 72),), "long", 24, "all")
    reg = 3500 * H + 4 * 730 * H  # four months into the forward period
    led = Ledger.load(tmp_path / "ledger.jsonl")
    for rule in (CARRY7, basis7, basis30, trend):
        _registered(led, rule, reg)
    s = pipeline.run([], [CARRY7, basis7, basis30, trend], led, reg + H, world=[m])
    leads = led.stage_map("lead")
    assert set(leads) == {basis7.id, trend.id}  # the plain carry is the simpler model; the 30-day one trades once a month
    plan = leads[basis7.id]["result"]
    assert plan["group"] == "entry:funding_carry" and plan["tail_factor"] == 3.0 and plan["block_weeks"] == 2
    assert plan["alpha_total"] == pytest.approx((0.025 + 0.05 / 6) / 2) == leads[trend.id]["result"]["alpha_total"]
    assert plan["candidates"][basis30.id]["rate_per_month"] < 2.5 < plan["rate_per_month"]
    by = {x["id"]: x for x in s["incubating"]}
    assert by[CARRY7.id]["status"] == by[basis30.id]["status"] == "SECONDARY" and by[basis7.id]["role"] == "lead"
    assert by[basis7.id]["positions"][0]["state"] in ("open", "pending") and s["k_total"] == 2 and s["k_registered"] == 4
    pipeline.run([], [CARRY7, basis7, basis30, trend], led, reg + 2 * H, world=[m])
    assert sum(e["stage"] == "lead" for e in led.events) == 2  # chosen once


# --- section 15: what a hypothesis holds today ------------------------------------------------------------------------

@pytest.mark.parametrize("rule", [
    le.EntryRule("donchian", (("N", 72),), "long", 24, "all"), le.EntryRule("donchian", (("N", 72),), "both", 48, "all"),
    le.EntryRule("tsmom", (("L", 72),), "both", 24, "all"), CARRY7,
    le.EntryRule("funding_carry", (("days", 7), ("thr", 0.0001), ("variant", "high")), "short", 168, "crypto")])
def test_the_position_shown_today_is_the_trade_scored_later(rule: le.EntryRule) -> None:
    """Cut the data at many moments: the open (or just opening) position reported there must be exactly the trade the
    lab books once the data go on - same entry and exit times - and a flat market must have no trade across that moment."""
    from arven.lab import today

    m = with_funding(market(n=5300, costs=PERP))
    full = rule.trades([m])
    in_position = 0
    for k in range(3600, 5100, 7):
        last = k * H - H  # open time of the last closed bar of the cut series
        across = sorted((r for r in full if r["entry_ms"] <= last + H and r["exit_ms"] > last), key=lambda r: r["entry_ms"])
        (p,) = today.positions(rule, [cut(m, k)])
        if across:
            in_position += 1
            assert p["state"] == ("open" if across[0]["entry_ms"] <= last else "pending")
            assert (p["entry_ms"], p["exit_ms"]) == (across[0]["entry_ms"], across[0]["exit_ms"])
        else:
            assert p["state"] == "flat"
    assert in_position > 20


def test_open_position_is_marked_at_the_last_close() -> None:
    from arven.lab import today

    rule = le.EntryRule("donchian", (("N", 72),), "long", 24, "all")
    m = market(n=5300)  # no costs: the mark is the plain price move
    for k in range(3600, 5100, 5):
        c = cut(m, k)
        (p,) = today.positions(rule, [c])
        if p["state"] == "open":
            e = int(p["entry_ms"] // H)
            move = c.c[-1] / c.o[e] - 1
            assert p["entry"] == c.o[e] and p["last"] == c.c[-1] and p["as_of_ms"] == k * H
            assert p["net_pct"] == pytest.approx(move * 100) and p["net_r"] == pytest.approx(move * c.o[e] / c.atr[e - 1])
            return
    raise AssertionError("no open position found")


def test_a_flat_market_says_what_it_waits_for() -> None:
    from arven.lab import today

    down = market(n=5300, drift=-0.002)
    (p,) = today.positions(le.EntryRule("donchian", (("N", 72),), "long", 24, "all"), [down])
    assert p["state"] == "flat" and p["wait"] == "breakout" and p["level_up"] == down.h[-72:].max() and p["up_pct"] > 0
    quiet = with_funding(market(n=5300, costs=PERP))
    quiet.f_rate[-9:] = 0.00001
    (p,) = today.positions(le.EntryRule("funding_carry", (("days", 7), ("thr", 0.0005), ("variant", "high")), "short", 168, "crypto"), [quiet])
    assert p["state"] == "flat" and p["wait"] == "funding" and p["mean_rate_bps"] == pytest.approx(0.1) and p["thr_bps"] == pytest.approx(5.0)


def test_practical_books_closed_trades_per_month_against_buy_and_hold() -> None:
    from arven.lab import evaluate as ev
    from arven.lab import today

    world = [market(n=6000, seed=1), market(n=6000, seed=2, name="ETHUSDT")]
    rule = le.EntryRule("donchian", (("N", 72),), "long", 24, "all")
    dev = today.practical(rule, world)[0]
    trades = sorted((r for r in rule.trades(world) if r["period"] == "development"), key=lambda r: r["exit_ms"])
    months = 2000 * H / ev.MONTH_MS
    assert dev["period"] == "development" and dev["markets"] == 2 and dev["trades"] == len(trades) > 20
    assert dev["month_pct"] == pytest.approx(sum(r["net_pct"] for r in trades) / 2 / months)
    level = peak = worst = 0.0
    for r in trades:  # the closed-trade curve, half the account per market
        level += r["net_pct"] / 2
        peak = max(peak, level)
        worst = max(worst, peak - level)
    assert dev["max_dd_pct"] == pytest.approx(worst) and dev["worst_month_pct"] <= dev["month_pct"]
    hold = np.mean([(m.c[1999] / m.o[0] - 1) * 100 / months for m in world])
    assert dev["bh_month_pct"] == pytest.approx(hold) and 0 <= dev["bh_fall_pct"] < 100
    carry = today.practical(CARRY7, [with_funding(market(n=6000, costs=PERP))])
    assert carry and "bh_month_pct" not in carry[0]  # market-neutral: the baseline is zero, not buy-and-hold
