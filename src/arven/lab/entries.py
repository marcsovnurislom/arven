"""New entry families for the lab (owner, 2026-12-08: "добавь новые семейства входов"): hypotheses that are whole
entry rules, not filters on S7.

Mechanics (fixed before any result was seen; docs/stage_lab.md section 9):
* 1h bars of every market (history feed + live feed merged by time). A signal is computed at the CLOSE of bar ``i``
  from bars ``<= i`` only; the trade enters at the OPEN of bar ``i + 1`` and exits at the OPEN of bar ``i + 1 + H``
  (time exit). One position at a time per market and hypothesis: a signal while a position is open is skipped.
* Result unit: R = the 1h ATR(14) at the signal bar. ``net_r = (side * (exit / entry - 1) - costs - funding) * entry / ATR``.
* Costs: the market's live cost profile (config/live.yaml ``cost_profile``) per side = taker fee + fixed slippage +
  volatility multiplier x a typical 1m range (approximated as ATR(1h) / sqrt(60)); stress adds (stress multiplier - 1) x
  the slippage per side. Perpetuals with a historical funding profile pay the recorded funding at every funding time in
  (entry, exit] (a long pays a positive rate). CFD profiles have no funding/swap (as in every ARVEN result).
* Periods by entry time: development / validation / forward (splits.yaml). A trade must exit inside its own period, so
  nothing is ever read from the sealed test window except indicator warm-up for the first forward weeks (the same as the
  live loop and the S7 forward exports); no trade is ever entered or scored there.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from arven.features import indicators as ind

H1 = 3_600_000
DAY = 24 * H1


@dataclass(frozen=True)
class Costs:
    side_bps: float  # taker fee + fixed slippage
    vol_mult: float
    fixed_bps: float
    stress_mult: float
    funding: bool

    @classmethod
    def from_profile(cls, d: dict[str, Any]) -> Costs:
        fees, slip, fund = d.get("fees", {}), d.get("slippage", {}), d.get("funding", {})
        return cls(side_bps=float(fees.get("taker_fee_bps", 0.0)) + float(slip.get("fixed_bps", 0.0)),
                   vol_mult=float(slip.get("volatility_multiplier", 0.0)), fixed_bps=float(slip.get("fixed_bps", 0.0)),
                   stress_mult=float(slip.get("stress_multiplier", 1.0)), funding=fund.get("source") == "historical")


@dataclass
class Market:
    """One market's 1h bars (ascending, complete), funding events and cost profile, plus cached indicators."""

    name: str
    klass: str
    t: np.ndarray  # bar open times, ms
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray  # noqa: E741
    c: np.ndarray
    costs: Costs
    periods: dict[str, tuple[int, int]]  # name -> [start, end) ms
    f_time: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))  # funding times
    f_avail: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))  # when each rate was known
    f_rate: np.ndarray = field(default_factory=lambda: np.zeros(0))
    now_ms: int = 0
    spot_t: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))  # spot 1h bar open times (carry basis)
    spot_o: np.ndarray = field(default_factory=lambda: np.zeros(0))  # spot 1h opens
    _cache: dict[Any, np.ndarray] = field(default_factory=dict)

    def cached(self, key: Any, fn) -> np.ndarray:  # noqa: ANN001
        if key not in self._cache:
            self._cache[key] = fn()
        return self._cache[key]

    @property
    def atr(self) -> np.ndarray:
        return self.cached("atr", lambda: ind.atr(self.h, self.l, self.c, 14, 14))

    def period_of(self, ms: int) -> str | None:
        for name, (a, b) in self.periods.items():
            if a <= ms < b:
                return name
        return None


# --- families: each returns (signal bar indices, sides) computed from bars <= i ---------------------------------------

def _sides(long_: np.ndarray, short: np.ndarray, mode: str) -> tuple[np.ndarray, np.ndarray]:
    short = short & ~long_ if mode == "both" else np.zeros_like(short)
    idx = np.flatnonzero(long_ | short)
    return idx, np.where(long_[idx], 1, -1)


def sig_tsmom(m: Market, L: int, mode: str) -> tuple[np.ndarray, np.ndarray]:
    """Daily: at the close of the 23:00 UTC bar, the sign of the last ``L`` hours' return."""
    past = ind.shift(m.c, L)
    daily = ((m.t // H1) % 24) == 23
    up, dn = daily & (m.c > past), daily & (m.c < past)
    return _sides(up, dn, mode)


def sig_donchian(m: Market, N: int, mode: str) -> tuple[np.ndarray, np.ndarray]:
    """Close breaks the highest high / lowest low of the previous ``N`` bars."""
    hi = m.cached(("hi", N), lambda: ind.shift(ind.rolling_max(m.h, N), 1))
    lo = m.cached(("lo", N), lambda: ind.shift(ind.rolling_min(m.l, N), 1))
    return _sides(m.c > hi, m.c < lo, mode)


def sig_rsi_pullback(m: Market, r: float, mode: str) -> tuple[np.ndarray, np.ndarray]:
    """Pullback in a trend: close above EMA(200) and RSI(14) < r -> long; mirror for shorts."""
    ema = m.cached(("ema", 200), lambda: ind.ema(m.c, 200, 200))
    rsi = m.cached(("rsi", 14), lambda: ind.rsi(m.c, 14, 14))
    return _sides((m.c > ema) & (rsi < r), (m.c < ema) & (rsi > 100 - r), mode)


def sig_bb_revert(m: Market, k: float, mode: str) -> tuple[np.ndarray, np.ndarray]:
    """Fade a close more than ``k`` standard deviations from its 20-bar mean."""
    mean = m.cached(("sma", 20), lambda: ind.rolling_mean(m.c, 20))
    sd = m.cached(("sd", 20), lambda: ind.rolling_std(m.c, 20))
    with np.errstate(all="ignore"):
        z = (m.c - mean) / sd
    return _sides(z < -k, z > k, mode)


def sig_session_breakout(m: Market, mode: str) -> tuple[np.ndarray, np.ndarray]:
    """Asia range (00-07 UTC bars of the day); the first 07-13 UTC close above / below it, once per day."""
    hour = (m.t // H1) % 24
    day = m.t // DAY
    n = len(m.t)
    up, dn = np.zeros(n, bool), np.zeros(n, bool)
    hi = lo = None
    cur, done = None, False
    for i in range(n):
        if day[i] != cur:
            cur, hi, lo, done = day[i], None, None, False
        if hour[i] < 7:
            hi = m.h[i] if hi is None else max(hi, m.h[i])
            lo = m.l[i] if lo is None else min(lo, m.l[i])
        elif hour[i] < 13 and hi is not None and not done:
            if m.c[i] > hi:
                up[i], done = True, True
            elif m.c[i] < lo:
                dn[i], done = True, True
    return _sides(up, dn, mode)


def sig_funding_contra(m: Market, k: float, mode: str) -> tuple[np.ndarray, np.ndarray]:
    """Fade crowded funding: z of the latest known rate against the previous 90 rates; z > k -> short, z < -k -> long.
    The signal bar is the first bar whose close is at or after the rate's ``available_at``."""
    n = len(m.t)
    up, dn = np.zeros(n, bool), np.zeros(n, bool)
    if len(m.f_rate) < 100:
        return _sides(up, dn, mode)
    r = m.f_rate
    for j in range(90, len(r)):
        prev = r[j - 90:j]
        sd = prev.std()
        if sd <= 0:
            continue
        z = (r[j] - prev.mean()) / sd
        if abs(z) <= k:
            continue
        i = int(np.searchsorted(m.t + H1, m.f_avail[j], side="left"))  # first bar closing at/after availability
        if i < n:
            (dn if z > k else up)[i] = True
    return _sides(up, dn, mode)


FAMILIES = {
    "tsmom": (sig_tsmom, "моментум: знак движения за L часов, раз в день"),
    "donchian": (sig_donchian, "пробой канала Дончиана N часов"),
    "rsi_pullback": (sig_rsi_pullback, "откат по RSI в тренде (EMA 200)"),
    "bb_revert": (sig_bb_revert, "возврат к среднему от k сигм (Боллинджер)"),
    "session_breakout": (sig_session_breakout, "пробой азиатского диапазона в Европе"),
    "funding_contra": (sig_funding_contra, "против перекоса финансирования (z > k)"),
    "funding_carry": (None, "сбор финансирования: спот лонг + фьючерс шорт (рыночно-нейтрально), R = 1 % номинала"),
    "funding_carry_b": (None, "сбор финансирования С БАЗИСОМ (реальные спотовые цены), R = 1 % номинала"),
    "xs_mom": (None, "межмонетный моментум: лонг сильнейших, шорт слабейших, раз в неделю"),
}


# --- simulation -----------------------------------------------------------------------------------------------------

def _cost_frac(m: Market, i: int, stress: bool = False) -> float:
    """Round-trip cost as a fraction of price for a signal at bar ``i`` (2 sides)."""
    atr_bps = m.atr[i] / m.c[i] * 1e4 if m.c[i] > 0 and np.isfinite(m.atr[i]) else 0.0
    slip = m.costs.fixed_bps + m.costs.vol_mult * atr_bps / math.sqrt(60)
    base = m.costs.side_bps + m.costs.vol_mult * atr_bps / math.sqrt(60)
    return 2 * ((m.costs.stress_mult - 1) * slip if stress else base) / 1e4


def _funding_frac(m: Market, entry_ms: int, exit_ms: int, side: int) -> float:
    if not m.costs.funding or len(m.f_time) == 0:
        return 0.0
    a = np.searchsorted(m.f_time, entry_ms, side="right")
    b = np.searchsorted(m.f_time, exit_ms, side="right")
    return float(side * m.f_rate[a:b].sum())


def trade_row(m: Market, i: int, side: int, hold: int) -> dict[str, Any] | None:
    """The trade of a signal at bar ``i`` held ``hold`` bars, or None when it cannot be scored (no next bars, no ATR,
    exit outside the entry's period, or the sealed test)."""
    e, x = i + 1, i + 1 + hold
    if x >= len(m.t) or not np.isfinite(m.atr[i]) or m.atr[i] <= 0:
        return None
    entry_ms, exit_ms = int(m.t[e]), int(m.t[x])
    period = m.period_of(entry_ms)
    if period is None or m.period_of(exit_ms) != period or exit_ms > m.now_ms:
        return None
    entry, exit_ = m.o[e], m.o[x]
    scale = entry / m.atr[i]
    gross = side * (exit_ / entry - 1)
    frac = gross - _cost_frac(m, i) - _funding_frac(m, entry_ms, exit_ms, side)  # net result as a fraction of the notional
    return {"key": f"{m.name}|{i}|{side}", "period": period, "arm_ms": int(m.t[i] + H1), "entry_ms": entry_ms,
            "exit_ms": exit_ms, "net_r": float(frac * scale), "stress_extra_r": float(_cost_frac(m, i, stress=True) * scale),
            "market": m.name, "market_class": m.klass, "side_i": side, "hold": hold, "net_pct": float(frac * 100)}


def simulate(m: Market, idx: np.ndarray, sides: np.ndarray, hold: int,
             pending: list[tuple[int, int]] | None = None) -> list[dict[str, Any]]:
    """One position at a time: a signal is taken only if its entry bar is at or after the previous exit bar.
    ``pending`` (optional) receives (signal bar, side) of the one trade that is open now: the first free signal whose
    exit bar is still ahead. Every later signal falls inside its holding time, so the closed trades are the same."""
    rows = []
    free_from = -1
    n = len(m.t)
    for i, s in zip(idx.tolist(), sides.tolist(), strict=True):
        if i + 1 < free_from:
            continue
        r = trade_row(m, i, int(s), hold)
        if r is not None:
            rows.append(r)
            free_from = i + 1 + hold
        elif (pending is not None and i + 1 + hold >= n and np.isfinite(m.atr[i]) and m.atr[i] > 0
              and m.period_of(int(m.t[i] + H1)) is not None):
            pending.append((i, int(s)))
            break
    return rows


def pool_array(m: Market, side: int, hold: int, period: str) -> np.ndarray:
    """net R of a trade after EVERY signal bar of the market (same side and holding), nan where it cannot be scored or
    falls outside ``period`` - the population the random-entry control draws from."""
    def build() -> np.ndarray:
        out = np.full(len(m.t), np.nan)
        a, b = m.periods[period]
        for i in np.flatnonzero((m.t >= a - H1) & (m.t < b)).tolist():
            r = trade_row(m, i, side, hold)
            if r is not None and r["period"] == period:
                out[i] = r["net_r"]
        return out
    return m.cached(("pool", side, hold, period), build)


# --- primary families (docs/stage_lab.md section 11) ---------------------------------------------------------------

SPOT_SIDE_BPS = 10.0  # Binance spot taker, VIP 0 (0.1 %); the spot leg of the carry trade
WEEK = 7 * DAY


def spot_open_at(m: Market, ms: int) -> float | None:
    """The spot 1h open at exactly ``ms`` (None if that spot bar is not stored)."""
    k = int(np.searchsorted(m.spot_t, ms))
    return float(m.spot_o[k]) if k < len(m.spot_t) and int(m.spot_t[k]) == ms else None


def carry_rows(m: Market, variant: str, thr: float, days: int, basis: bool = False,
               pending: list[tuple[int, int]] | None = None) -> list[dict[str, Any]]:
    """Delta-neutral funding carry on one perpetual: long spot + short perp. A hold enters at the first bar opening at or
    after the decision time and exits ``days`` later; it earns every funding rate in (entry, exit] (the short receives a
    positive rate) and pays 2 sides on each leg. Basis change is NOT modelled (no spot prices stored). R = 1 % notional.
    ``variant`` "always": re-enter right after each exit; "high": enter only when the mean of the last 9 known rates
    (3 days) is above ``thr``, decided at each rate's availability.
    ``basis=True`` (section 12): the hedge's price P&L is added - (spot exit / spot entry - 1) - (perp exit / perp entry - 1),
    equal notionals, opens of the entry and exit bars; a hold without both spot bars is not scored.
    ``pending`` (optional) receives (funding index, entry bar) of the hold that is open now (its exit bar is ahead)."""
    if len(m.f_rate) < 20:
        return []
    perp_side = m.costs.side_bps
    cost = 2 * (perp_side + SPOT_SIDE_BPS) / 1e4
    stress = 2 * 2 * (m.costs.stress_mult - 1) * m.costs.fixed_bps / 1e4
    hold = days * 24
    rows: list[dict[str, Any]] = []
    free_from = 0  # bar index from which a new hold may start
    for j in range(9, len(m.f_rate)):
        if variant == "high" and m.f_rate[j - 8:j + 1].mean() <= thr:
            continue
        e = int(np.searchsorted(m.t, m.f_avail[j], side="left"))
        if e < free_from:
            continue
        if e + hold >= len(m.t):
            if pending is None:
                continue
            entry_ms = int(m.t[e]) if e < len(m.t) else int(m.t[-1] + H1)
            # the spot bar of the entry: missing for good (the spot series already passed that hour) or just not downloaded yet
            no_spot = basis and e < len(m.t) and (len(m.spot_t) == 0 or (entry_ms <= int(m.spot_t[-1]) and spot_open_at(m, entry_ms) is None))
            if m.period_of(entry_ms) is None or no_spot:  # the full series would skip this hold too
                continue
            pending.append((j, e))
            break
        x = e + hold
        entry_ms, exit_ms = int(m.t[e]), int(m.t[x])
        period = m.period_of(entry_ms)
        if period is None or m.period_of(exit_ms) != period or exit_ms > m.now_ms:
            continue
        a = np.searchsorted(m.f_time, entry_ms, side="right")
        b = np.searchsorted(m.f_time, exit_ms, side="right")
        earned = float(m.f_rate[a:b].sum())
        if basis:
            se, sx = spot_open_at(m, entry_ms), spot_open_at(m, exit_ms)
            if se is None or sx is None or se <= 0:
                continue
            earned += (sx / se - 1) - (m.o[x] / m.o[e] - 1)
        rows.append({"key": f"{m.name}|carry{'b' if basis else ''}|{e}", "period": period, "arm_ms": int(m.f_avail[j]), "entry_ms": entry_ms,
                     "exit_ms": exit_ms, "net_r": (earned - cost) * 100, "stress_extra_r": stress * 100,
                     "market": m.name, "market_class": m.klass, "side_i": -1, "hold": hold, "net_pct": (earned - cost) * 100})
        free_from = x
    return rows


def xs_mom_rows(markets: Sequence[Market], L: int, k: int, mode: str, hold: int) -> list[dict[str, Any]]:
    """Cross-sectional momentum: at every Sunday 23:00 UTC bar close, rank the markets that have that bar by their last
    ``L``-hour return; long the top ``k``, short the bottom ``k`` (mode "both") and hold ``hold`` bars per leg.
    Needs at least 2k markets at that time. Legs are ordinary trades (:func:`trade_row`), one position per market."""
    stamps = sorted({int(t) for m in markets for t in m.t[((m.t // H1) % 168) == 95]})  # 1970-01-01 00:00 was a Thursday: +95 h = Sunday 23:00
    index = [{int(t): i for i, t in enumerate(m.t.tolist())} for m in markets]
    busy = [-1] * len(markets)
    rows: list[dict[str, Any]] = []
    for ts in stamps:
        cand = []
        for j, m in enumerate(markets):
            i = index[j].get(ts)
            if i is None or i < L or not np.isfinite(m.c[i - L]) or m.c[i - L] <= 0:
                continue
            cand.append((m.c[i] / m.c[i - L] - 1, j, i))
        if len(cand) < 2 * k:
            continue
        cand.sort()
        legs = [(j, i, 1) for _, j, i in cand[-k:]] + ([(j, i, -1) for _, j, i in cand[:k]] if mode == "both" else [])
        for j, i, side in legs:
            if i + 1 < busy[j]:
                continue
            r = trade_row(markets[j], i, side, hold)
            if r is not None:
                rows.append(r)
                busy[j] = i + 1 + hold
    return rows


@dataclass(frozen=True)
class EntryRule:
    family: str
    params: tuple[tuple[str, Any], ...]  # family parameters except mode
    mode: str  # "long" | "both"
    hold: int  # bars
    scope: str  # "all" | "crypto"
    source: str = "entries"
    budget: str = "explore"  # "primary": declared with an economic reason, own significance budget (section 11)

    @property
    def spec(self) -> dict[str, Any]:
        spec = {"kind": "entry", "family": self.family, "params": dict(self.params), "mode": self.mode, "hold": self.hold,
                "scope": self.scope}
        return spec | ({"budget": self.budget} if self.budget != "explore" else {})  # explore ids stay as first logged

    @property
    def id(self) -> str:
        return hashlib.sha256(json.dumps(self.spec, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:12]

    def describe(self) -> str:
        p = ", ".join(f"{k}={v}" for k, v in self.params)
        where = "все рынки" if self.scope == "all" else "крипта"
        side = {"both": "лонг и шорт", "long": "только лонг"}.get(self.mode, "рыночно-нейтрально")
        tag = "основная, " if self.budget == "primary" else ""
        return f"[{tag}вход: {self.family}{' ' + p if p else ''}, держать {self.hold} ч, {side}, {where}] {FAMILIES[self.family][1]}"

    def markets(self, world: Sequence[Market]) -> list[Market]:
        return [m for m in world if self.scope == "all" or m.klass == "crypto"]

    def trades(self, world: Sequence[Market]) -> list[dict[str, Any]]:
        ms = self.markets(world)
        prm = dict(self.params)
        if self.family in ("funding_carry", "funding_carry_b"):
            rows = [r for m in ms for r in carry_rows(m, prm["variant"], prm["thr"], prm["days"], basis=self.family == "funding_carry_b")]
            return sorted(rows, key=lambda r: (r["arm_ms"], r["key"]))
        if self.family == "xs_mom":
            return sorted(xs_mom_rows(ms, prm["L"], prm["k"], self.mode, self.hold), key=lambda r: (r["arm_ms"], r["key"]))
        fn = FAMILIES[self.family][0]
        rows = []
        for m in ms:
            idx, sides = fn(m, **dict(self.params), mode=self.mode)
            rows += simulate(m, idx, sides, self.hold)
        return sorted(rows, key=lambda r: (r["arm_ms"], r["key"]))

    def control_p95(self, world: Sequence[Market], kept: Sequence[dict[str, Any]], period: str, draws: int = 2000,
                    seed: int = 7) -> float:
        """Random-entry control that keeps the trades' timing structure: in each draw ALL kept trades are moved by ONE
        random time offset (circular within the period) and re-scored at the new time - same market, side and holding.
        Trades that cluster in time (crypto breaks out together) stay clustered, so the control's spread is honest.
        Returns the 95th percentile of the mean net R over ``draws`` offsets."""
        if self.family in ("funding_carry", "funding_carry_b"):
            return 0.0  # the claim is "holding the carry pays after costs": the benchmark is zero (section 11)
        if not kept:
            return float("nan")
        rng = np.random.default_rng(seed)
        by_m = {m.name: m for m in world}
        a, b = next(iter(world)).periods[period]
        a = max(a, min(int(m.t[0]) for m in world))  # the period as far as there are bars (prehistory starts at 0)
        b = min(b, max(m.now_ms for m in world), max(int(m.t[-1]) + H1 for m in world))
        span = b - a
        offsets = rng.integers(0, span // H1, size=draws) * H1
        sums, counts = np.zeros(draws), np.zeros(draws)
        for r in kept:
            m = by_m[r["market"]]
            pool = pool_array(m, int(r["side_i"]), self.hold, period)
            sig_ms = r["arm_ms"] - H1  # the signal bar's open time
            new = a + (sig_ms - a + offsets) % span
            i = np.clip(np.searchsorted(m.t, new, side="left"), 0, len(m.t) - 1)
            v = pool[i]
            ok = np.isfinite(v)
            sums += np.where(ok, v, 0.0)
            counts += ok
        means = np.where(counts > 0, sums / np.maximum(counts, 1), np.nan)
        return float(np.nanquantile(means, 0.95))


GRID: dict[str, list[dict[str, Any]]] = {
    "tsmom": [{"params": {"L": L}, "mode": mode, "hold": 24} for L in (72, 168, 720) for mode in ("long", "both")],
    "donchian": [{"params": {"N": N}, "mode": mode, "hold": H} for N in (72, 168, 336) for H in (24, 72) for mode in ("long", "both")],
    "rsi_pullback": [{"params": {"r": r}, "mode": mode, "hold": H} for r in (25, 30, 35) for H in (6, 12, 24) for mode in ("long", "both")],
    "bb_revert": [{"params": {"k": k}, "mode": "both", "hold": H} for k in (2.5, 3.0) for H in (4, 12, 24)],
    "session_breakout": [{"params": {}, "mode": mode, "hold": H} for H in (6, 12) for mode in ("long", "both")],
    "funding_contra": [{"params": {"k": k}, "mode": "both", "hold": H} for k in (2.0, 2.5, 3.0) for H in (8, 24, 72)],
}


PRIMARY: list[EntryRule] = (
    [EntryRule("funding_carry", (("days", d), ("thr", 0.0), ("variant", "always")), "short", d * 24, "crypto", budget="primary")
     for d in (7, 30)]
    + [EntryRule("funding_carry", (("days", d), ("thr", thr), ("variant", "high")), "short", d * 24, "crypto", budget="primary")
       for thr in (0.0001, 0.0002) for d in (7, 30)]
    + [EntryRule("xs_mom", (("L", L), ("k", 3)), mode, 168, "crypto", budget="primary") for L in (168, 720) for mode in ("both", "long")]
    + [EntryRule("donchian", (("N", N),), mode, H, scope, budget="primary")
       for N in (480, 960) for H in (240, 480) for mode in ("long", "both") for scope in ("all", "crypto")]
)


# section 12 (declared 2026-12-08, after the carry results above were seen - a robustness check of the same idea):
# the same 6 carry variants with the real spot/perp basis
PRIMARY_BASIS: list[EntryRule] = [
    EntryRule("funding_carry_b", r.params, r.mode, r.hold, r.scope, budget="primary")
    for r in PRIMARY if r.family == "funding_carry"
]


def generate_entries() -> list[EntryRule]:
    out = []
    for family, grid in GRID.items():
        scopes = ("crypto",) if family == "funding_contra" else ("all", "crypto")
        for g in grid:
            for scope in scopes:
                out.append(EntryRule(family, tuple(sorted(g["params"].items())), g["mode"], g["hold"], scope))
    return out + PRIMARY + PRIMARY_BASIS
