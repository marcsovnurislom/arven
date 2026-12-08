"""The lab's fixed checks (docs/stage_lab.md section 4). Pure functions over arrays of net R; seeded, deterministic.

Stage A (development): enough kept trades, kept mean > 0, and kept-minus-rest significant at a Bonferroni level over
every hypothesis ever checked. Stage B (validation, once): kept mean > 0 also under stress costs and above the 95th
percentile of random selections of the same size. Stage C (already-seen forward): not negative. Incubation (forward
trades armed after registration): supported / retired / running by a bootstrap interval of the mean.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

SEED = 7
A_MIN, A_ALPHA = 100, 0.05
B_MIN, B_DRAWS = 50, 2000
C_MIN = 20
INC_SUPPORT_MIN, INC_FUTILITY_MIN, INC_MAX, INC_ALPHA, INC_BOOT = 60, 30, 300, 0.05, 4000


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


def bootstrap_bounds(x: np.ndarray, lower_q: float, upper_q: float, draws: int = INC_BOOT, seed: int = SEED,
                     groups: np.ndarray | None = None) -> tuple[float, float]:
    """Bootstrap interval of the mean; with ``groups`` whole clusters (weeks) are resampled, not single trades."""
    rng = np.random.default_rng(seed)
    if groups is None:
        means = x[rng.integers(0, len(x), size=(draws, len(x)))].mean(axis=1)
    else:
        _, inv = np.unique(groups, return_inverse=True)
        g = inv.max() + 1
        sums, cnts = np.bincount(inv, weights=x, minlength=g), np.bincount(inv, minlength=g).astype(float)
        pick = rng.integers(0, g, size=(draws, g))
        means = sums[pick].sum(axis=1) / cnts[pick].sum(axis=1)
    return float(np.quantile(means, lower_q)), float(np.quantile(means, upper_q))


def incubation(kept: np.ndarray, k_total: int, weeks: np.ndarray | None = None) -> dict[str, Any]:
    """Verdict on forward trades armed after registration: SUPPORTED / RETIRED / RUNNING (week-clustered bootstrap)."""
    n = len(kept)
    out: dict[str, Any] = {"n": int(n), "mean_r": _mean(kept), "total_r": float(kept.sum()) if n else 0.0, "status": "RUNNING"}
    if n < INC_FUTILITY_MIN:
        return out
    alpha = INC_ALPHA / max(1, k_total)
    low, _ = bootstrap_bounds(kept, alpha, 0.5, groups=weeks)
    _, high90 = bootstrap_bounds(kept, 0.05, 0.95, groups=weeks)
    out |= {"lower_bound": low, "alpha": alpha, "upper90": high90}
    if n >= INC_SUPPORT_MIN and low > 0:
        out["status"] = "SUPPORTED"
    elif high90 < 0 or n >= INC_MAX:
        out["status"] = "RETIRED"
    return out
