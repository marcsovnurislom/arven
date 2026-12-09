"""Why the forward verdict changed on 2026-12-09 (docs/stage_lab.md section 14): error rates measured on simulated data.

    peek   the old rule gave a verdict every night ("peeking"): how often a hypothesis with NO edge is ever SUPPORTED;
    size   one look on G block totals with no edge: how often each candidate test says "edge" at the level it claims
           (plain t-test, percentile bootstrap, studentized bootstrap), for several shapes of the block results;
    power  the adopted rule on the current hypotheses' own validation blocks: chance of a false SUPPORTED when the
           blocks are re-centred to zero, and of a true one if the future looked like validation.

Deterministic (seed 7). Usage: PYTHONPATH=src .venv/Scripts/python.exe scripts/lab/verdict_design_sim.py peek|size|power
"""

from __future__ import annotations

import math
import sys
import time
from statistics import NormalDist

import numpy as np

SEED = 7
B = 1999  # bootstrap draws inside the simulation (the lab itself uses evaluate.BT_DRAWS)


def t_ppf(p: float, df: int) -> float:
    """Student t quantile (Hill's expansion; accurate to ~0.01 for df >= 7, enough for a size check)."""
    z = NormalDist().inv_cdf(p)
    g1 = (z**3 + z) / 4
    g2 = (5 * z**5 + 16 * z**3 + 3 * z) / 96
    g3 = (3 * z**7 + 19 * z**5 + 17 * z**3 - 15 * z) / 384
    g4 = (79 * z**9 + 776 * z**7 + 1482 * z**5 - 1920 * z**3 - 945 * z) / 92160
    return z + g1 / df + g2 / df**2 + g3 / df**3 + g4 / df**4


def skewed(rng: np.random.Generator, size: tuple[int, ...] | int) -> np.ndarray:
    """Zero-mean, right-skewed (skewness about 3.3): many small losses, a few large wins."""
    return rng.lognormal(0.0, 0.75, size) - math.exp(0.75**2 / 2)


def shape_blocks(name: str, rng: np.random.Generator, s: int, g: int) -> np.ndarray:
    """``s`` paths of ``g`` block totals with a true mean of exactly zero."""
    if name == "normal":
        return rng.normal(0.0, 1.0, (s, g))
    if name in ("trend: right-skewed, half the blocks empty", "carry: left-skewed, every block trades"):
        trend = name.startswith("trend")
        n = np.where(rng.random((s, g)) < 0.5, 0, 1 + rng.poisson(2.0, (s, g))) if trend else np.full((s, g), 3)
        common = skewed(rng, (s, g))
        own = np.zeros((s, g))
        for k in range(1, int(n.max()) + 1):  # the sum of n idiosyncratic parts
            own += np.where(n >= k, skewed(rng, (s, g)), 0.0)
        total = 0.7 * common * n + 0.7 * own
        return total if trend else -total
    if name == "s7-like: ~10 trades a block, -1 R or +1.5 R":
        n = rng.poisson(10.0, (s, g))
        wins = rng.binomial(n, 0.4)
        return wins * 1.5 - (n - wins) * 1.0
    raise ValueError(name)


SHAPES = ("normal", "trend: right-skewed, half the blocks empty", "carry: left-skewed, every block trades",
          "s7-like: ~10 trades a block, -1 R or +1.5 R")


def hall_w(d: np.ndarray, sd0: np.ndarray, m3: np.ndarray, g: int) -> np.ndarray:
    """Hall's (1992) skewness-removing transform of the studentized mean: with T = d / sd0 (sd0 with divisor n) and the
    sample skewness k = m3 / sd0^3,  W = sqrt(n) (T + k T^2 / 3 + k^2 T^3 / 27 + k / (6 n)). Monotone in T."""
    with np.errstate(divide="ignore", invalid="ignore"):
        t = d / sd0
        k = m3 / sd0**3
        w = math.sqrt(g) * (t + k * t * t / 3 + k * k * t**3 / 27 + k / (6 * g))
    return np.where(sd0 > 0, w, np.where(d > 0, np.inf, np.where(d < 0, -np.inf, 0.0)))


def tests_reject(x: np.ndarray, alpha: float, rng: np.random.Generator, chunk: int = 96, only_bt: bool = False) -> dict[str, np.ndarray]:
    """For every path (row of ``x``): does each test claim mean > 0 at level ``alpha``?"""
    s, g = x.shape
    mean, sd = x.mean(1), x.std(1, ddof=1)
    se = sd / math.sqrt(g)
    with np.errstate(divide="ignore", invalid="ignore"):
        t_obs = np.where(se > 0, mean / se, np.where(mean > 0, np.inf, np.where(mean < 0, -np.inf, 0.0)))
    boot_t, pct, hall = np.zeros(s, bool), np.zeros(s, bool), np.zeros(s, bool)
    w_obs = hall_w(mean, x.std(1), ((x - mean[:, None]) ** 3).mean(1), g)
    for a in range(0, s, chunk):
        xs = x[a:a + chunk].astype(np.float32)
        xb = xs[:, rng.integers(0, g, size=(B, g))]  # (paths, draws, g): the same resampling plan for one chunk of paths
        mb, sb = xb.mean(2), xb.std(2, ddof=1) / math.sqrt(g)
        d = mb - mean[a:a + chunk, None]
        with np.errstate(divide="ignore", invalid="ignore"):
            ts = np.where(sb > 0, d / sb, np.where(d > 0, np.inf, np.where(d < 0, -np.inf, 0.0)))
        boot_t[a:a + chunk] = (1 + (ts >= t_obs[a:a + chunk, None]).sum(1)) / (B + 1) <= alpha
        if only_bt:
            continue
        pct[a:a + chunk] = (1 + (mb <= 0).sum(1)) / (B + 1) <= alpha  # the percentile lower bound is above zero
        cb = xb - mb[:, :, None]
        ws = hall_w(d, np.sqrt((cb * cb).mean(2)), (cb * cb * cb).mean(2), g)
        hall[a:a + chunk] = (1 + (ws >= w_obs[a:a + chunk, None]).sum(1)) / (B + 1) <= alpha
    return {"t-test": t_obs > t_ppf(1 - alpha, g - 1), "percentile bootstrap": pct, "bootstrap-t": boot_t, "bootstrap-t + Hall": hall}


def part_peek() -> None:
    print("PEEK - the old rule: a verdict every night from 60 to 300 trades, level 0.05 / 9 = 0.0056 each time")
    rng = np.random.default_rng(SEED)
    z_crit = NormalDist().inv_cdf(1 - 0.05 / 9)
    s = 100_000
    for label, draw in (("normal trades", lambda: rng.normal(0, 1, (s, 300))), ("right-skewed trades", lambda: skewed(rng, (s, 300)))):
        x = draw()
        n = np.arange(1, 301)
        csum, csq = np.cumsum(x, 1), np.cumsum(x * x, 1)
        mean = csum / n
        var = (csq - n * mean**2) / np.maximum(n - 1, 1)
        with np.errstate(divide="ignore", invalid="ignore"):
            z = mean / np.sqrt(var / n)
        z = z[:, 59:]
        once = (z[:, -1] > z_crit).mean()
        ever = (z > z_crit).any(1).mean()
        five = (z[:, [0, 60, 120, 180, 240]] > z_crit).any(1).mean()
        print(f"  {label:22s} one look at 300: {once:.4f}   five looks (60,120,..,300): {five:.4f}   every trade from 60 to 300: {ever:.4f}"
              f"   = {ever / (0.05 / 9):.1f} x the claimed 0.0056")


def part_size(quick: bool = False) -> None:
    s = 20_000
    print(f"SIZE - one look, no edge, {s} paths per cell: share of paths where the test claims an edge (it should be <= the level)")
    for alpha in ((1 / 300,) if quick else (1 / 300, 1 / 120)):
        print(f" level {alpha:.4f}")
        for shape in SHAPES:
            print(f"  {shape}")
            for g in ((13, 17, 26) if quick else (8, 13, 17, 26, 39)):
                rng = np.random.default_rng(SEED + g)
                x = shape_blocks(shape, rng, s, g)
                r = tests_reject(x, alpha, rng)
                print(f"    blocks {g:3d}: " + "   ".join(f"{k} {v.mean():.4f} ({v.mean() / alpha:.1f}x)" for k, v in r.items()), flush=True)


def part_power() -> None:
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import run_lab as rl

    from arven.core.live_config import load_live_config
    from arven.lab import entries as le
    from arven.lab import evaluate as ev
    from arven.lab import features as lf
    from arven.lab.hypotheses import OnlineRidge, generate_g1
    from arven.lab.ledger import Ledger

    models = sorted(st.id for st in load_live_config().strategies if st.kind == "s7")
    rows, _ = rl.build_rows(Path("data"), models)
    lf.apply_cuts(rows, rl.frozen_cuts(rows))
    rows = lf.sort_rows(rows)
    world = rl.build_world(int(time.time() * 1000))
    hyps: dict[str, object] = {}
    for h in [*rl.proposals(), OnlineRidge(), *generate_g1(rows, models), *le.generate_entries()]:
        hyps.setdefault(h.id, h)
    led = Ledger.load(rl.LAB / "ledger.jsonl")
    plans = {e["id"]: e["result"] for e in led.events if e["stage"] in ("lead", "watch_plan") and e["result"].get("alpha_total")}
    va, vb = rl.splits()["validation"]
    fa, fb = rl.splits()["forward"][0], int(time.time() * 1000)
    per = np.array([r["period"] for r in rows], dtype=object)
    arm = np.array([r["arm_ms"] for r in rows], dtype=np.int64)
    net = np.array([r["net_r"] for r in rows], dtype=float)
    print("POWER - the rule on each hypothesis's own blocks, resampled into 104-week futures: chance of SUPPORTED by each look")
    for hid, plan in plans.items():
        h = hyps.get(hid)
        if h is None:
            continue
        if isinstance(h, le.EntryRule):
            tr = h.trades(world)
            a, n = np.array([r["arm_ms"] for r in tr], dtype=np.int64), np.array([r["net_r"] for r in tr], dtype=float)
            p = np.array([r["period"] for r in tr], dtype=object)
        else:
            scope, keep = h.masks(rows)
            a, n, p = arm[scope & keep], net[scope & keep], per[scope & keep]
        b = plan["block_weeks"]
        val = ev.block_totals(n[p == "validation"], a[p == "validation"], va, int((vb - va) // (b * ev.WEEK_MS)), b)
        fwd = ev.block_totals(n[p == "forward"], a[p == "forward"], fa, int((fb - fa) // (b * ev.WEEK_MS)), b)
        sk = float(((val - val.mean()) ** 3).mean() / val.std() ** 3) if val.std() > 0 else 0.0
        print(f"  {hid[:6]} {h.describe()[:100]}\n      blocks of {b} w; validation: {len(val)} blocks, mean {val.mean():+.2f} R, skewness {sk:+.1f}; "
              f"seen forward: {len(fwd)} blocks, mean {fwd.mean() if len(fwd) else 0:+.2f} R", flush=True)
        seen_looks: list[list[int]] = []
        for min_blocks in (13, 17, 26):
            looks = [w // b for w in ev.LOOK_WEEKS if w // b >= min_blocks]
            if not looks or looks in seen_looks:
                continue
            seen_looks.append(looks)
            alpha = plan["alpha_total"] / len(looks) / plan.get("tail_factor", 1.0)
            line = f"      min {min_blocks} blocks -> looks at {looks} blocks, level {alpha:.4f} each:"
            for label, src, s in (("no edge", val - val.mean(), 4000), ("as validation", val, 2000), ("as seen forward", fwd, 2000)):
                if len(src) < 8:
                    continue
                rng = np.random.default_rng(SEED)
                paths = src[rng.integers(0, len(src), size=(s, max(looks)))]
                hit, by_look = np.zeros(s, bool), []
                for g in looks:
                    hit |= tests_reject(paths[:, :g], alpha, rng, only_bt=True)["bootstrap-t"]
                    by_look.append(hit.mean())
                line += f"   {label}: " + " ".join(f"{x:.3f}" for x in by_look)
            print(line, flush=True)


if __name__ == "__main__":
    part = sys.argv[1] if len(sys.argv) > 1 else "size"
    t0 = time.time()
    {"peek": part_peek, "size": part_size, "quick": lambda: part_size(quick=True), "power": part_power}[part]()
    print(f"done in {time.time() - t0:.0f} s")
