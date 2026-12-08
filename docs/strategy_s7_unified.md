# Strategy S7-U — "Trend-filtered S7" — PRE-REGISTRATION

Status: **pre-registration only (2026-12-03). Nothing has been run. No application code exists.**
This document fixes one hypothesis, one configuration, one success rule and the evaluation period **before** any
evaluation, so the result cannot be fitted after the fact. It follows the discipline of
`docs/strategy_s7_trend_break_fib.md` §6/§10/§11 and CLAUDE.md rules 1-6, 10. S7-U gets its **own strategy id**
(`s7_u`) and its own forward journal; the existing S7 models stay unchanged for comparison. Grade: `EXPERIMENTAL`.
Paper only (CLAUDE.md rule 12). Awaiting the owner's "yes" before any code is written.

---

## 0. Кратко для владельца (TL;DR)

Из всего анализа S7 вытекает одна проверяемая мысль: **S7 — это не сигнал направления, а таймер отката внутри
тренда, и работает он на 1h, а не на 15m.** Самое устойчивое, что нашлось в данных (и на тренировке, и на экзамене,
одинаково) — на 1h сделки **по тренду 4h** дают плюс, против тренда — минус. Поэтому S7-U = живой S7 (рисовка по
твоим правилам v2) на **1h**, и **входим только по направлению тренда 4h**. Больше в базовой версии ничего не меняем.

Это **гипотеза**, а не доказательство: цифры ниже получены на уже просмотренных данных и годятся только чтобы
**задать** правило. Доказательством будет **один** прогон на данных, которых мы ещё не видели (форвард с даты
регистрации). Если не сработает по заранее записанному правилу — S7-U закрывается, и мы это признаём.

---

## 1. The hypothesis (fixed)

> **H1.** On the 1h timeframe, the S7 trend-break/fib-retest pattern has a positive expected R *only* for trades taken
> in the direction of the higher-timeframe (4h) trend; against the 4h trend its expected R is <= 0. The pattern alone,
> without the trend filter, has no edge (its post-entry path is indistinguishable from a random walk — see
> `docs/current_state.md`, 2026-11-25).

S7-U is the single operational rule that H1 implies: **run the owner's S7 (v2 drawing rules) on 1h, take only
trades aligned with the 4h trend, drop every counter-trend signal to `NO_TRADE`.** One new ingredient over the live
S7 (the 4h-trend direction gate); everything else is frozen from the live configuration.

## 2. Evidence that generated the hypothesis (SEEN data — not proof)

All numbers below come from data already examined (development 2020-01..2023-07, validation 2023-07..2025-01, and the
live paper forward 2026-07-01..2026-12-03). They motivate the rule; **they do not test it.** Sources:
`data/markets/*/paper/strategies_summary.json` (live forward, 11 markets), `data/s7_study/trades_s7_*_{dev,val}.json`
(BTC), ADX(14)/EMA50 recomputed from `data/parquet/ohlcv` (BTC bars only).

**(a) Live paper forward by timeframe, 11 markets (mean R per trade):**

| model | trades | win% | total R | mean R |
|---|---:|---:|---:|---:|
| s7_trend_break_fib (15m, live base) | 261 | 36% | -54.8 | -0.210 |
| s7_v2 (15m, owner's drawing rules) | 203 | 40% | -10.9 | -0.054 |
| s7_30m | 110 | 43% | +3.3 | +0.030 |
| s7_1h | 77 | 42% | -14.8 | -0.192 |
| s7_fit_a (1h + ADX>25 + 4h trend) | 22 | 68% | -0.3 | -0.013 |

Reading: the v2 drawing rules more than quarter the loss per trade on 15m (-0.21 -> -0.05); higher timeframes win more
often; no variant is reliably net-positive at scale. `s7_fit_a`'s earlier snapshot (+5.5 R / 81% on 26 trades,
`docs/current_state.md`) regressed to about zero as trades accumulated — a reminder that 20-30 trades prove nothing.

**(b) BTC s7 on 1h, by 4h trend and ADX(14) at entry (same direction on dev AND validation):**

| slice | dev mean R (n) | val mean R (n) |
|---|---:|---:|
| all 1h | +0.098 (31) | +0.286 (20) |
| **aligned with 4h trend** | **+0.679 (9)** | **+0.631 (10)** |
| against 4h trend | -0.140 (22) | -0.059 (10) |
| ADX >= 25 | +0.130 (10) | +0.703 (6) |
| ADX < 20 | +0.335 (10) | -0.186 (9) |

**(c) BTC s7 on 15m, same cuts — the filter does NOT carry over to 15m:**

| slice | dev mean R (n) | val mean R (n) |
|---|---:|---:|
| all 15m | +0.285 (167) | -0.030 (102) |
| ADX >= 25 | +0.127 (77) | **-0.200 (46)** |
| ADX 20-25 | +0.649 (34) | +0.577 (17) |
| aligned with 4h trend | +0.383 (71) | -0.075 (40) |

**What the evidence says, honestly.** The 4h-trend effect on 1h is the only thing that points the same way on both the
training and the exam slice (aligned >> against, both periods). It does **not** hold on 15m (there the counter-trend
side is no worse, matching the note in `docs/S7_REVIEW.md` §2). This is why S7-U is defined on **1h with the 4h-trend
gate** and not on 15m. Caveats, stated up front: BTC only; tiny groups (n = 3-10 on 1h); the fully-filtered live
version (`s7_fit_a`) is still about zero at multi-market scale. Direction confirmed, edge **not** yet demonstrated.

## 3. S7-U — the frozen configuration (baseline)

Exactly the live S7 `s7_v2` parameters (owner's drawing rules), with the timeframe set to 1h and one gate added. No
parameter here is chosen from the numbers in §2 beyond the two the hypothesis names (timeframe = 1h, gate = 4h trend).

| Item | Value | Source |
|---|---|---|
| Instrument | all live paper markets (BTC/USDT + the rest), per-market and pooled | live config |
| Timeframe `TF` | **1h** | H1 |
| Drawing / detector | **`s7_v2`** rules, frozen (`V2_CHANGES` in `scripts/research/s7_v2.py`, commit `023105e`): 3 clustered touches, straightness 0.8 ATR, FVG on break, skip leg beyond the line's first anchor, level-1 freeze 0.382, shallow zone 0.5-0.618, line from most touches | frozen, not tuned |
| **4h-trend gate (NEW)** | take a long only if 4h close > 4h EMA50 at the arming bar; a short only if 4h close < 4h EMA50; otherwise **`NO_TRADE`** | H1 |
| Entry | E3 — limit at fib 0.5 | live S7 |
| Stop | S1 — fib 0.1 | live S7 |
| Targets | TP1 fib 1.0 (50%), TP2 nearest 1.272-1.618 swing else 1.618 (30%), TP3 fib 2.0 (20%) | live S7 |
| Management | none; no breakeven | live S7 (studies found no help) |
| One trade at a time | per market, across all S7 models (existing rule) | live |
| Costs | CFD profile (primary); perp + stress reported | CLAUDE.md rule 4 |
| Risk | 1% equity per trade, measured in R | §7 of the S7 spec |

The 4h EMA50 and the trend direction are computed only from **closed** 4h bars available at the arming time (CLAUDE.md
rules 1-2; a leakage test is mandatory before any run).

## 4. Pre-registered secondary variants (reported, NOT used to select)

To keep multiple testing honest, the **verdict rests on the baseline alone** (§3). These three are each run once and
reported for insight only; none may be promoted to "the result", and each carries the same success rule applied
separately (so a win on a secondary is treated as one of four looks, not as the headline):

1. **V-TF30** — identical to baseline but `TF = 30m` (30m was the only net-positive TF in §2a).
2. **V-ADX** — baseline **plus** an ADX(14) gate on 1h: enter only if ADX is in **[20, 30)** (the "moderate trend"
   band, consistently good in §2b/§2c on seen data — explicitly exploratory, hence a band, not ">25").
3. **V-FITEXIT** — baseline but the asymmetric Fit-A exit (stop 1.5 ATR, single target 0.9 ATR) instead of the TP
   ladder, to see whether the high-win-rate profile travels to fresh data.

That is **4 configurations total** (1 baseline + 3 secondary). The report states this count (multiple testing).

## 5. Success rule (fixed BEFORE any run)

Evaluated on the evaluation period (§6), pooled across markets, under the CFD cost profile. S7-U baseline is
**SUPPORTED** if and only if **all** of:

1. **>= 60 closed trades** on the evaluation period (pooled). Fewer than 60 => **INCONCLUSIVE**, keep collecting
   forward, no verdict.
2. **Total R > 0** net of CFD costs.
3. Mean R per trade is **above the 95th percentile** of the random-entry control (§7) — the same test S7 failed in
   validation. Being inside the control's distribution => **NOT SUPPORTED**.
4. The edge is **not only a cost artefact**: total R stays > 0 under the CFD spread x4 stress. (Reported, not pass/fail,
   for the perp profile.)

If SUPPORTED, S7-U stays `EXPERIMENTAL` and continues on paper; a positive verdict is a licence to keep watching, never
a profitability claim (CLAUDE.md rule 6). If **NOT SUPPORTED**, S7-U is closed and the result recorded; per the S7
procedure, no parameter is changed after seeing the evaluation period — a new idea needs a new id, a new spec and a
period not yet used.

## 6. Evaluation period (fixed)

Development, validation and the live forward to 2026-12-03 have **all been examined** (§2), so none can test S7-U.
The clean data is:

- **Primary: go-forward paper from the registration date.** S7-U (id `s7_u`) is enabled on paper on the day this
  document and the frozen evaluation script are committed; every closed trade from that moment is counted. This is
  fully unseen and is the binding test. It accrues over months (1h trades are slower than 15m); the verdict waits for
  the 60-trade minimum.
- **Secondary, one-shot, conditional:** the slice **2025-01-01 -> 2026-07-01**, *if* `data/s7_study/evaluations.log`
  confirms it was never read for any S7 selection. Run exactly once, logged. If the log cannot confirm it is clean, this
  slice is **not** used and the verdict rests on go-forward paper alone.

The sealed final test period is **not** touched (CLAUDE.md rule 3).

## 7. Baselines (CLAUDE.md rule 6)

On the same period and costs as S7-U: **no-trade** (0 R); **buy-and-hold** over the period; and a **random-entry
control** — for every S7-U trade, 200 seeded draws (seed 7) of a same-side entry at a uniformly random 1m bar of the
period, with the same stop distance (as a fraction of price) and the same TP R-multiples/fractions, resolved by the
same 1m tracker and costs. The report gives S7-U's mean R against the control's mean and 95th percentile.

## 8. Analysed but NOT optimised (context, never a filter in this test)

Recorded per trade and reported, to understand *when* it works, without changing the rule: confluence score (0-4),
number of touches, line length, long vs short, session, ADX bucket, whether a range preceded the break, how many times
level 1 moved, and per-market results. None of these may be turned into a rule from this evaluation (that would be the
same fitting the original S7 was caught by).

## 9. Registration procedure (before the run)

1. The owner approves this spec (the stage gate; CLAUDE.md working agreement).
2. The evaluation is written as **one frozen script** (`scripts/research/s7_unified.py`) that reads only closed bars,
   with a mandatory leakage test on the 4h-trend gate and hand-checked cases for the detector parity vs `s7_v2`.
3. **Before any evaluation run**, the script's sha256 and this document's commit hash are appended to
   `data/research/s7_unified_prereg.log`; the tree is clean at that commit.
4. `s7_u` is added to the live paper config (1h, v2 rules, 4h-trend gate) and go-forward collection starts.
5. The one-shot secondary slice (§6), if confirmed clean, is run once and logged in the same file.
6. Results are written to `data/research/s7_unified.json` and summarised in `docs/current_state.md`; the verdict
   applies §5 exactly, whatever it says.

## 10. Variant log (append-only)

| Date | Change | Result | Kept? |
|---|---|---|---|
| 2026-12-03 | S7-U pre-registered: 1h, `s7_v2` drawing rules, 4h-EMA50 trend gate; success rule §5; period §6; 3 secondary variants §4 | nothing run | pending owner approval |
| 2026-12-04 | Amendment A1 (§11): forward counts only setups armed at/after 2026-12-03T15:44:45Z; script re-registered | nothing evaluated | yes (owner-approved) |
| 2026-12-04 | Amendment A2 (§12): the one-shot slice of §6 is the sealed test; owner opens it once for S7-U | see §12 / `data/research/s7_unified_test.json` | yes (owner-approved) |
| 2026-12-04 | **Sealed test, one shot (08:28-08:33 UTC, commit 04fa5cb)** | 122 trades, mean -0.172 R (95 % CI -0.39..+0.05), total -20.9 R, stress -25.9 R, control p95 +0.155 -> **NOT SUPPORTED** | no (verdict final; forward paper continues) |

## 11. Amendment A1 (2026-12-04, owner-approved) — forward start cutoff

**What happened.** On its first tick after the restart (2026-12-03 15:54 UTC) the live loop back-filled `s7_u` over
the whole live-forward history it holds: **63 signals on 12 markets, armed 2026-07-01 02:00 .. 2026-12-02 15:00 UTC,
none after registration.** That period was read while designing S7-U (§2, TF/ADX cut), so counting it would test the
hypothesis on the data that produced it. The frozen script's `verdict()` pooled the whole `forward` period and so did
**not** enforce §6 "every closed trade from that moment".

**Fix (no rule, parameter or success criterion changed).** `scripts/research/s7_unified.py` gains
`REGISTERED_MS = 1796312685000` (2026-12-03T15:44:45Z, the first registration time) and, on the `forward` period,
counts only trades with `arm_time_ms >= REGISTERED_MS`. Development/validation are unaffected. The 63 back-filled
signals stay stored (web, history) but never enter the verdict. Nothing had been evaluated before the fix
(`evaluations.log` has no `s7_u` line). The amended script is re-registered (new sha256 + commit) in
`data/research/s7_unified_prereg.log`; the first registration line stays as history.

## 12. Amendment A2 (2026-12-04, owner-approved) — the one-shot slice is the sealed test

**Correction.** §6's "secondary, one-shot" slice 2025-01-01 -> 2026-07-01 **is** the project's sealed final test
(`config/splits.yaml`, `sealed: true`); §6 also said the sealed test is not touched - a contradiction in this spec. The
owner was told this and decided (2026-12-04) to open the sealed test **once** for S7-U (CLAUDE.md rule 3: as few
times as possible, every access logged).

**Clean check, before the run.** `data/s7_study/evaluations.log` (9 lines) has no S7 evaluation of 2025-01..2026-07;
`data/backtests/sealed_test_log.jsonl` shows the sealed test opened only for Crowded Shorts (2026-10-11) and its
displays. No S7 selection ever read it.

**Run (frozen before access):** `scripts/research/s7_unified.py --sealed-test`, 12 markets (BTC, gold XAUUSD, ETH,
SOL, XRP, BNB, DOGE, ADA, LINK, silver XAGUSD, EURUSD, GBPUSD; a market without history in the period is reported
as "no data"). Each market's access is logged by the split guard before its data is read. Per market: `s7_u`,
`s7_u_tf30`, `s7_u_adx` at the market's live cost profile (BTC: CFD JustMarkets; gold/silver/forex: CFD spread;
other crypto: Binance taker - the same profiles as the forward); `s7_u` again with slippage x the profile's
`stress_multiplier` (x4 on CFD profiles, x2 on the Binance profile); and the §7 random-entry control (200 draws,
seed 7) on `s7_u`'s trades. Pooled: §5 exactly - (1) n >= 60 else INCONCLUSIVE, (2) total net R > 0, (3) mean net R
> the pooled control's 95th percentile (draw k of the pool = trade-weighted mean of every market's draw k), (4) total
net R under the stress > 0. Logged to `evaluations.log`; result in `data/research/s7_unified_test.json`. The code
path was smoke-checked on BTC validation (already seen) before the access. **Never re-run**; the go-forward paper
(§6, A1) continues regardless of the result.

### A2 result (2026-12-04, final - never re-run)

Pooled over 11 markets (silver: no history in the period). **NOT SUPPORTED** - fails §5 (2), (3) and (4):

| | n | mean R | 95 % CI | total R |
|---|---|---|---|---|
| **s7_u (baseline)** | 122 | -0.172 | -0.39 .. +0.05 | -20.9 (stress -25.9) |
| random control (pooled, 200 draws) | | mean -0.004, p95 +0.155 | | |
| s7_u_tf30 (reported) | 189 | -0.139 | -0.32 .. +0.04 | -26.3 |
| s7_u_adx (reported) | 48 | -0.089 | -0.45 .. +0.27 | -4.3 |

Per market (s7_u): BTC 13 / +0.0 R, gold 11 / +1.5, ETH 13 / -1.8, SOL 10 / +6.8, XRP 16 / -9.0, BNB 16 / -6.0,
DOGE 12 / -3.5, ADA 20 / -4.7, LINK 8 / -1.2, EURUSD 1 / -1.0, GBPUSD 2 / -2.0. The 4h-trend gate that looked
consistent on BTC development/validation (+0.68 / +0.63 R per trade aligned) did not carry to unseen data: S7-U is
worse than a random entry with the same geometry. Files: `data/research/s7_unified_test.json`, per-market
`trades_s7_u*_test*.json`; access logged in every market's `sealed_test_log.jsonl`.
