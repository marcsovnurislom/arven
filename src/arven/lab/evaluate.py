"""The lab's fixed checks (docs/stage_lab.md section 4). Pure functions over arrays of net R; seeded, deterministic.

Stage A (development): enough kept trades, kept mean > 0, and kept-minus-rest significant at a Bonferroni level over
every hypothesis ever checked. Stage B (validation, once): kept mean > 0 also under stress costs and above the 95th
percentile of random selections of the same size. Stage C (already-seen forward): not negative. The forward verdict
(trades armed after registration, section 14): a few calendar looks fixed in advance, block totals, studentized bootstrap.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

SEED = 7
A_MIN, A_ALPHA = 100, 0.05
B_MIN, B_DRAWS = 50, 2000
C_MIN = 20


def _mean(x: np.ndarray) -> float | None:
    return float(x.mean()) if len(x) else None


def welch_p(kept: np.ndarray, rest: np.ndarray) -> float:
    """One-sided p-value that mean(kept) > mean(rest) (Welch t, normal approximation; samples here are >= 100)."""
    if len(kept) < 2 or len(rest) < 2:
        return 1.0
    se = math.sqrt(kept.var(ddof=1) / len(kept) + rest.var(ddof=1) / len(rest))
    if se == 0:
        return 1.0 if kept.mean() <= rest.mean() else 0.0
    z = (kept.mean() - rest.mean()) / se
    return 0.5 * math.erfc(z / math.sqrt(2))


def stage_a(r: np.ndarray, keep: np.ndarray, m_total: int) -> dict[str, Any]:
    kept, rest = r[keep], r[~keep]
    p = welch_p(kept, rest)
    thr = A_ALPHA / max(1, m_total)
    ok = len(kept) >= A_MIN and kept.mean() > 0 and p < thr if len(kept) else False
    return {"pass": bool(ok), "n": int(len(kept)), "n_scope": int(len(r)), "mean_r": _mean(kept), "rest_mean_r": _mean(rest),
            "scope_mean_r": _mean(r), "p": p, "threshold": thr}


def random_p95(r: np.ndarray, k: int, draws: int = B_DRAWS, seed: int = SEED) -> float:
    """95th percentile of the mean of ``k`` trades drawn at random (without replacement) from ``r``."""
    rng = np.random.default_rng(seed)
    if k <= 0 or k >= len(r):
        return float(r.mean()) if len(r) else float("nan")
    idx = np.argsort(rng.random((draws, len(r))), axis=1)[:, :k]
    return float(np.quantile(r[idx].mean(axis=1), 0.95))


def stage_b(r: np.ndarray, stress_extra: np.ndarray, keep: np.ndarray) -> dict[str, Any]:
    kept = r[keep]
    n = len(kept)
    if n == 0:
        return {"pass": False, "n": 0, "n_scope": int(len(r)), "mean_r": None, "stress_mean_r": None, "control_p95": None,
                "scope_mean_r": _mean(r)}
    stress = float((kept - stress_extra[keep]).mean())
    p95 = random_p95(r, n)
    ok = n >= B_MIN and kept.mean() > 0 and stress > 0 and kept.mean() > p95
    return {"pass": bool(ok), "n": int(n), "n_scope": int(len(r)), "mean_r": float(kept.mean()), "stress_mean_r": stress,
            "control_p95": p95, "scope_mean_r": _mean(r)}


def stage_c(r: np.ndarray, keep: np.ndarray) -> dict[str, Any]:
    kept = r[keep]
    ok = len(kept) < C_MIN or kept.mean() >= 0
    return {"pass": bool(ok), "n": int(len(kept)), "mean_r": _mean(kept), "scope_mean_r": _mean(r),
            "note": "мало сделок - не решает" if len(kept) < C_MIN else ""}


WEEK_MS = 7 * 24 * 3_600_000


def clustered_p(r: np.ndarray, groups: np.ndarray) -> float:
    """One-sided p that the mean of ``r`` is > 0 with a cluster-robust standard error (clusters = calendar weeks):
    trades of one week on many markets are not independent evidence."""
    n = len(r)
    if n < 2:
        return 1.0
    mean = r.mean()
    _, inv = np.unique(groups, return_inverse=True)
    g = inv.max() + 1
    if g < 2:
        return 1.0
    s = np.bincount(inv, weights=r - mean)
    var = (s ** 2).sum() / n**2 * g / (g - 1)
    if var <= 0:
        return 0.0 if mean > 0 else 1.0
    return 0.5 * math.erfc((mean / math.sqrt(var)) / math.sqrt(2))


def stage_a_entry(r: np.ndarray, m_total: int, weeks: np.ndarray | None = None) -> dict[str, Any]:
    """Entry families on development: >= 100 trades, mean > 0, one-sided week-clustered p (mean > 0) < 0.05 / M."""
    n = len(r)
    p = clustered_p(r, weeks if weeks is not None else np.arange(n))
    thr = A_ALPHA / max(1, m_total)
    ok = n >= A_MIN and r.mean() > 0 and p < thr if n else False
    return {"pass": bool(ok), "n": int(n), "n_scope": int(n), "mean_r": _mean(r), "rest_mean_r": 0.0, "scope_mean_r": _mean(r),
            "p": p, "threshold": thr}


def stage_b_entry(r: np.ndarray, stress_extra: np.ndarray, control_p95: float) -> dict[str, Any]:
    """Entry families on validation: >= 50 trades, mean > 0 also under stress, above the random-entry p95."""
    n = len(r)
    if n == 0:
        return {"pass": False, "n": 0, "n_scope": 0, "mean_r": None, "stress_mean_r": None, "control_p95": control_p95, "scope_mean_r": None}
    stress = float((r - stress_extra).mean())
    ok = n >= B_MIN and r.mean() > 0 and stress > 0 and r.mean() > control_p95
    return {"pass": bool(ok), "n": int(n), "n_scope": int(n), "mean_r": float(r.mean()), "stress_mean_r": stress,
            "control_p95": control_p95, "scope_mean_r": float(r.mean())}


P_MIN = 30


def stage_p(r: np.ndarray, weeks: np.ndarray, k_total: int, control_p95: float) -> dict[str, Any]:
    """Prehistory 2017-2019 (section 13): >= 30 trades and mean > 0 -> pass; fewer -> few; else fail (retire).
    The week-clustered p and the shift-control p95 are reported, not decisive."""
    n = len(r)
    if n < P_MIN:
        status = "few"
    else:
        status = "pass" if r.mean() > 0 else "fail"
    return {"status": status, "n": int(n), "mean_r": _mean(r), "total_r": float(r.sum()) if n else 0.0,
            "p": clustered_p(r, weeks) if n >= 2 else None, "alpha": A_ALPHA / max(1, k_total),
            "control_p95": None if not np.isfinite(control_p95) else control_p95}


# --- the forward verdict (docs/stage_lab.md section 14) -------------------------------------------------------------
#
# Until 2026-12-09 a verdict was computed every night once 60 trades had closed. Looking that often lets luck through:
# on trades with no edge the old rule said SUPPORTED about 7 times more often than its level claimed
# (scripts/lab/verdict_design_sim.py peek). Now a verdict exists only at a few calendar looks fixed at registration.

LOOK_WEEKS = (26, 39, 52, 78, 104)  # weeks after registration at which a verdict may be given; nothing is decided in between
MIN_BLOCKS = 17  # a look with fewer independent blocks is not held at all: it would take a share of the level and almost
#                   never confirm (verdict_design_sim.py power: with 17 the chance to confirm a real edge is higher at every date)
LIST_ALPHA = 0.05  # chance of one false confirmation EVER in one list (incubation / watch list), shared out by alpha_slots
BT_DRAWS = 50_000
SUPPORT_MIN_TRADES, RETIRE_MIN_TRADES, RETIRE_ALPHA = 60, 30, 0.05
MIN_RATE_PER_MONTH = 2.5  # slower than this cannot collect 60 trades by the last look (24 months): not testable
MONTH_MS = int(30.4375 * 24 * 3_600_000)
S7_GRACE_MS = 31 * 24 * 3_600_000  # S7 trades: 99.6 % close within 31 days of their setup (measured 2026-12-09, 31 694 trades)
TAIL_FACTOR = 3.0  # ideas that earn a little often and can lose a lot rarely are judged at a level this many times stricter:
#                    on such results (left-skewed) the test says "edge" about 3 times too often (verdict_design_sim.py size)


def alpha_slots(used: int, batch: int, total: float = LIST_ALPHA) -> float:
    """The share of ``total`` for ONE member of a batch of ``batch`` hypotheses joining a list that already gave out
    ``used`` slots. Slot i is worth total / (i (i + 1)); all slots of all future hypotheses sum to ``total``, so the
    chance of a false confirmation stays under it however many are added later. A batch shares its slots equally."""
    if batch <= 0:
        return 0.0
    return total * (1 / (used + 1) - 1 / (used + batch + 1)) / batch


def block_weeks(hold_hours: float | None) -> int:
    """Length of one evidence block: trades armed in different blocks should hardly overlap in time. S7 trades (no fixed
    holding time, median under a day): 1 week. An entry held H hours: 1 + ceil(H / 168) weeks."""
    return 1 if not hold_hours else 1 + math.ceil(hold_hours / 168)


def usable_looks(block: int) -> list[int]:
    """The look weeks that hold at least MIN_BLOCKS whole blocks; the hypothesis's level is split over these only."""
    return [w for w in LOOK_WEEKS if w // block >= MIN_BLOCKS]


def block_totals(net: np.ndarray, arm_ms: np.ndarray, start_ms: int, blocks: int, block: int = 1) -> np.ndarray:
    """Sum of net R of the trades armed in each of the first ``blocks`` blocks of ``block`` weeks after ``start_ms``.
    A block without trades is 0: it is part of the strategy's result, not a gap."""
    k = (np.asarray(arm_ms, dtype=np.int64) - start_ms) // (block * WEEK_MS)
    ok = (k >= 0) & (k < blocks)
    return np.bincount(k[ok], weights=np.asarray(net, dtype=float)[ok], minlength=blocks).astype(float)


def bootstrap_t(x: np.ndarray, alpha: float, draws: int = BT_DRAWS, seed: int = SEED) -> dict[str, Any]:
    """Studentized bootstrap of the mean of block totals (resampling whole blocks). Unlike a plain t-test it keeps its
    level when the results are skewed - a few large wins (trend) or a few large losses (carry).
    ``p_pos`` / ``p_neg``: one-sided p that the mean is above / below zero; ``lower``: the (1 - alpha) lower bound of
    the mean block total; ``upper95``: its 95 % upper bound."""
    x = np.asarray(x, dtype=float)
    g = len(x)
    mean = float(x.mean()) if g else 0.0
    out: dict[str, Any] = {"blocks": int(g), "mean_block": mean, "p_pos": 1.0, "p_neg": 1.0, "lower": None, "upper95": None}
    if g < 2:
        return out
    se = float(x.std(ddof=1)) / math.sqrt(g)
    t_obs = mean / se if se > 0 else (math.inf if mean > 0 else -math.inf if mean < 0 else 0.0)
    rng = np.random.default_rng(seed)
    t_star = np.empty(draws)
    step = max(1, 4_000_000 // g)
    for a in range(0, draws, step):
        xb = x[rng.integers(0, g, size=(min(step, draws - a), g))]
        d = xb.mean(axis=1) - mean
        sb = xb.std(axis=1, ddof=1) / math.sqrt(g)
        with np.errstate(divide="ignore", invalid="ignore"):
            t = d / sb
        t_star[a:a + len(d)] = np.where(sb > 0, t, np.where(d > 0, np.inf, np.where(d < 0, -np.inf, 0.0)))
    out["p_pos"] = float((1 + (t_star >= t_obs).sum()) / (draws + 1))
    out["p_neg"] = float((1 + (t_star <= t_obs).sum()) / (draws + 1))
    q_hi = float(np.quantile(t_star, 1 - alpha, method="higher"))
    q_lo = float(np.quantile(t_star, RETIRE_ALPHA, method="lower"))
    out["lower"] = mean - q_hi * se if math.isfinite(q_hi) else None
    out["upper95"] = mean - q_lo * se if math.isfinite(q_lo) else None
    return out


def look_result(net: np.ndarray, arm_ms: np.ndarray, exit_ms: np.ndarray, start_ms: int, week: int, block: int, alpha: float,
                grace_ms: int, last: bool) -> dict[str, Any]:
    """One calendar look: the trades armed in the first ``week // block`` whole blocks after ``start_ms`` that closed by
    the look's date + ``grace_ms``, judged as block totals. SUPPORTED: >= 60 trades and mean > 0 at level ``alpha``.
    RETIRED: >= 30 trades and mean < 0 at the 5 % level, or this was the last look. Otherwise RUNNING to the next look."""
    blocks = week // block
    end = start_ms + blocks * block * WEEK_MS
    take = (arm_ms >= start_ms) & (arm_ms < end) & (exit_ms <= start_ms + week * WEEK_MS + grace_ms)
    r = np.asarray(net, dtype=float)[take]
    bt = bootstrap_t(block_totals(r, arm_ms[take], start_ms, blocks, block), alpha)
    n = len(r)
    status, reason = "RUNNING", ""
    if n >= SUPPORT_MIN_TRADES and bt["p_pos"] <= alpha:
        status = "SUPPORTED"
    elif n >= RETIRE_MIN_TRADES and bt["p_neg"] <= RETIRE_ALPHA:
        status, reason = "RETIRED", "результат значимо отрицательный"
    elif last:
        status, reason = "RETIRED", f"не подтвердилась к последней проверке (неделя {week})"
    return {"week": int(week), "blocks": int(blocks), "block_weeks": int(block), "n": int(n), "mean_r": _mean(r),
            "total_r": float(r.sum()) if n else 0.0, "mean_block": bt["mean_block"], "p": bt["p_pos"], "p_neg": bt["p_neg"],
            "alpha": alpha, "lower_block": bt["lower"], "upper95_block": bt["upper95"], "status": status, "reason": reason}
