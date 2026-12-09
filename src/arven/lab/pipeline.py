"""One lab run: new hypotheses through stages A -> B -> C, registration for incubation, and the forward verdict of
everything incubating or watched. Every check is written to the ledger before the next stage looks at the data.

The forward verdict (docs/stage_lab.md section 14): one LEAD hypothesis per idea carries the verdict, at a few calendar
looks fixed when it was registered; the other registered variants of the idea are shown but decide nothing.

Two kinds of hypotheses share one ledger (and so one M and one K):
* filters on S7 trades (:class:`~arven.lab.hypotheses.Rule`, :class:`~arven.lab.hypotheses.OnlineRidge`) - judged
  against the S7 trades they drop (stage A) and against random selections (stage B);
* entry families (:class:`~arven.lab.entries.EntryRule`) - their own trades, judged against zero (stage A) and against
  random entries with the same holding time (stage B).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from arven.lab import evaluate as ev
from arven.lab import today
from arven.lab.entries import H1, EntryRule, Market
from arven.lab.hypotheses import OnlineRidge, Rule
from arven.lab.ledger import Ledger


WATCH_SIZE = 5  # + the online model (docs/stage_lab.md section 10)
REFINES = {"funding_carry_b": "funding_carry"}  # family -> the simpler model of the same idea it replaces (section 12)
TAIL_RISK = ("entry:funding_carry",)  # ideas with rare large losses: a stricter level (evaluate.TAIL_FACTOR, section 14)
S7_MAIN = "s7_v2"  # the S7 version shown on its own in the per-class table (section 16)
FINAL = ("SUPPORTED", "RETIRED")


def budget(h: Any) -> str:
    return getattr(h, "budget", "explore")


def _event(h: Any, stage: str, result: dict[str, Any], now_ms: int, commit: str | None) -> dict[str, Any]:
    return {"time_ms": now_ms, "commit": commit, "id": h.id, "source": h.source, "budget": budget(h), "describe": h.describe(),
            "spec": h.spec, "stage": stage, "result": result}


def curve(v: View, points: int = 160) -> list[list[float]]:
    """Cumulative net R of the trades the hypothesis takes, over every period, thinned to about ``points`` points:
    [[arm_ms, cumulative R, period index]] with periods development 0, validation 1, forward 2."""
    take = v.scope & v.keep
    if not take.any():
        return []
    arm, net, per = v.arm[take], v.net[take], v.period[take]
    order = np.argsort(arm, kind="stable")
    arm, cum, per = arm[order], np.cumsum(net[order]), per[order]
    code = {"development": 0, "validation": 1, "forward": 2}
    step = max(1, len(arm) // points)
    idx = sorted(set(range(0, len(arm), step)) | {len(arm) - 1})
    return [[int(arm[i]), round(float(cum[i]), 3), code.get(per[i], 3)] for i in idx]


def is_price_entry(h: Any) -> bool:
    """Entry hypotheses that need only prices (section 13): not the funding families."""
    return isinstance(h, EntryRule) and not h.family.startswith("funding")


def watch_group(h: Any) -> str:
    """Near-identical variants share a group; the watch list takes at most one per group."""
    if isinstance(h, EntryRule):
        return f"entry:{h.family}"
    if isinstance(h, Rule):
        return f"rule:{','.join(sorted(f for f, _ in h.where))}|{','.join(sorted(h.scope))}"
    return f"other:{type(h).__name__}"


def idea_group(h: Any) -> str:
    """Variants of one idea share a group, and a group gets one lead (section 14)."""
    if isinstance(h, EntryRule):
        return f"entry:{REFINES.get(h.family, h.family)}"
    return watch_group(h)


def hold_hours(h: Any) -> float | None:
    return float(h.hold) if isinstance(h, EntryRule) else None


def grace_ms(h: Any) -> int:
    """How long after a look's date its trades have surely closed: the holding time + a day; S7 trades 31 days."""
    return (h.hold + 24) * H1 if isinstance(h, EntryRule) else ev.S7_GRACE_MS


def s7_by_class(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """S7 results per market class and period, for the main version and for all versions together (section 16)."""
    out = []
    for label, only in ((S7_MAIN, S7_MAIN), ("все версии S7", None)):
        for klass in ("crypto", "metals", "fx"):
            cell: dict[str, Any] = {"scope": label, "class": klass}
            for period in ("development", "validation", "forward"):
                x = np.array([r["net_r"] for r in rows if r.get("market_class") == klass and r["period"] == period
                              and (only is None or r.get("model") == only)], dtype=float)
                cell[period] = {"n": int(len(x)), "mean_r": ev._mean(x), "total_r": float(x.sum()) if len(x) else 0.0}
            out.append(cell)
    return out


def select_watch(hypotheses: Sequence[Any], ledger: Ledger, size: int = WATCH_SIZE) -> list[Any]:
    """The online model + the ``size`` lowest stage-A p among hypotheses not incubating, with a positive kept mean,
    no condition on ``market`` and at most one per group (section 10)."""
    registered = ledger.registered()
    picked: list[Any] = [h for h in hypotheses if isinstance(h, OnlineRidge)]
    groups: set[str] = set()
    ranked = []
    for h in hypotheses:
        a = ledger.last(h.id, "A")
        if a is None or h.id in registered or isinstance(h, OnlineRidge):
            continue
        if isinstance(h, Rule) and any(f == "market" for f, _ in h.where):
            continue
        if a["result"]["mean_r"] is None or a["result"]["mean_r"] <= 0:
            continue
        ranked.append((a["result"]["p"], h.id, h))
    for _, _, h in sorted(ranked, key=lambda x: (x[0], x[1])):
        g = watch_group(h)
        if g in groups:
            continue
        groups.add(g)
        picked.append(h)
        if len(picked) >= size + 1:
            break
    return picked


@dataclass
class View:
    """A hypothesis seen through its rows: arrays aligned with ``rows``; ``scope`` = the trades it is about."""

    rows: Sequence[dict[str, Any]]
    period: np.ndarray
    arm: np.ndarray
    net: np.ndarray
    stress: np.ndarray
    exit: np.ndarray
    scope: np.ndarray
    keep: np.ndarray


def _arrays(rows: Sequence[dict[str, Any]]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    return (np.array([r["period"] for r in rows], dtype=object), np.array([r["arm_ms"] for r in rows], dtype=np.int64),
            np.array([r["net_r"] for r in rows], dtype=float), np.array([r["stress_extra_r"] for r in rows], dtype=float),
            np.array([r["exit_ms"] for r in rows], dtype=np.int64))


def run(rows: Sequence[dict[str, Any]], hypotheses: Sequence[Any], ledger: Ledger, now_ms: int,
        commit: str | None = None, world: Sequence[Market] = (), prehistory_world: Sequence[Market] = (),
        periods: dict[str, tuple[int, int]] | None = None) -> dict[str, Any]:
    """``rows`` are time-sorted S7 lab rows of every period (never the sealed test); ``world`` the markets for entry
    families; ``periods`` the split (name -> [start, end) ms), used only to measure how often a hypothesis trades.
    Returns a summary for the report."""
    s7 = _arrays(rows)
    periods = periods or (world[0].periods if world else None)
    by_id = {h.id: h for h in hypotheses}
    new = [h for h in hypotheses if h.id not in ledger.ids("A")]
    m_by = {b: ledger.m_total((h.id for h in new if budget(h) == b), budget=b) for b in ("explore", "primary")}
    m_total = m_by["explore"]
    views: dict[str, View] = {}

    def view(h: Any) -> View:
        if h.id not in views:
            if isinstance(h, EntryRule):
                own = h.trades(world)
                ones = np.ones(len(own), dtype=bool)
                views[h.id] = View(own, *_arrays(own), ones, ones)
            else:
                scope, keep = h.masks(rows)
                views[h.id] = View(rows, *s7, scope, keep)
        return views[h.id]

    counts = {"new": len(new), "A_pass": 0, "B_pass": 0, "C_pass": 0}
    for h in new:
        v = view(h)
        entry = isinstance(h, EntryRule)
        dev = v.scope & (v.period == "development")
        m_h = m_by[budget(h)]
        a = ev.stage_a_entry(v.net[dev], m_h, v.arm[dev] // ev.WEEK_MS) if entry else ev.stage_a(v.net[dev], v.keep[dev], m_h)
        ledger.append(_event(h, "A", a, now_ms, commit))
        if not a["pass"]:
            continue
        counts["A_pass"] += 1
        if ledger.last(h.id, "B") is not None:  # never validate the same idea twice
            continue
        val = v.scope & (v.period == "validation")
        if entry:
            kept_rows = [r for r, k in zip(v.rows, val, strict=True) if k]
            b = ev.stage_b_entry(v.net[val], v.stress[val], h.control_p95(world, kept_rows, "validation"))
        else:
            b = ev.stage_b(v.net[val], v.stress[val], v.keep[val])
        ledger.append(_event(h, "B", b, now_ms, commit))
        if not b["pass"]:
            continue
        counts["B_pass"] += 1
        seen = v.scope & (v.period == "forward") & (v.arm < now_ms)
        c = ev.stage_c(v.net[seen], v.keep[seen])
        ledger.append(_event(h, "C", c, now_ms, commit))
        if not c["pass"]:
            continue
        counts["C_pass"] += 1
        ledger.append(_event(h, "registered", {"registered_ms": now_ms}, now_ms, commit))

    # watch list: chosen once (the first run after it was added), then judged on trades after its time
    if not ledger.watched():
        for h in select_watch(hypotheses, ledger):
            ledger.append(_event(h, "watch", {"watched_ms": now_ms}, now_ms, commit))
    # owner additions (proposals with watch: true): watched from the run they first appear, judged only on later trades
    already = ledger.watched()
    for h in hypotheses:
        if getattr(h, "watch", False) and h.id not in already:
            ledger.append(_event(h, "watch", {"watched_ms": now_ms, "added": "owner"}, now_ms, commit))
    registered, watched = ledger.registered(), ledger.watched()

    # stage P (section 13): the untouched 2017-2019 prehistory, once per price-based entry hypothesis that is incubating
    # or watched; a negative prehistory retires it
    prehistory = []
    if prehistory_world:
        p_ids = [hid for hid in sorted(set(registered) | set(watched)) if hid in by_id and is_price_entry(by_id[hid])]
        k_p = len(set(p_ids) | ledger.ids("P"))
        for hid in p_ids:
            if ledger.last(hid, "P") is not None:
                continue
            h = by_id[hid]
            pre = h.trades(prehistory_world)
            r = np.array([x["net_r"] for x in pre])
            weeks = np.array([x["arm_ms"] for x in pre], dtype=np.int64) // ev.WEEK_MS
            res = ev.stage_p(r, weeks, k_p, h.control_p95(prehistory_world, pre, "prehistory") if pre else float("nan"))
            ledger.append(_event(h, "P", res, now_ms, commit))
            if res["status"] == "fail":
                retire = {"n": 0, "mean_r": None, "total_r": 0.0, "status": "RETIRED", "reason": "prehistory 2017-2019 negative"}
                if hid in registered:
                    ledger.append(_event(h, "verdict", retire, now_ms, commit))
                if hid in watched:
                    ledger.append(_event(h, "watch_verdict", retire, now_ms, commit))
    for e in ledger.events:
        if e["stage"] == "P":
            prehistory.append({"id": e["id"], "describe": e["describe"], **e["result"]})

    def final(hid: str, stage: str) -> bool:
        e = ledger.last(hid, stage)
        return e is not None and e["result"].get("status") in FINAL

    def rate(h: Any, start_ms: int) -> float | None:
        """Trades a month in the forward period already seen before ``start_ms`` (validation if that is under 3 months);
        counts only, no results - it decides whether the hypothesis can be tested at all."""
        if not periods:
            return None
        v = view(h)
        take = v.scope & v.keep
        months = (start_ms - periods["forward"][0]) / ev.MONTH_MS
        if months >= 3:
            return float((take & (v.period == "forward") & (v.arm < start_ms)).sum() / months)
        a, b = periods["validation"]
        return float((take & (v.period == "validation")).sum() / ((b - a) / ev.MONTH_MS))

    def testable(h: Any, r: float | None) -> bool:
        return (r is None or r >= ev.MIN_RATE_PER_MONTH) and bool(ev.usable_looks(ev.block_weeks(hold_hours(h))))

    def plan_of(h: Any, start_ms: int, share: float | None) -> dict[str, Any]:
        b = ev.block_weeks(hold_hours(h))
        return {"start_ms": int(start_ms), "alpha_total": share, "block_weeks": b, "looks": ev.usable_looks(b), "grace_ms": grace_ms(h),
                "tail_factor": ev.TAIL_FACTOR if idea_group(h) in TAIL_RISK else 1.0}

    # leads (section 14): one per idea, chosen once from the registered variants that can be tested - the lowest
    # week-clustered p on validation; a simplified model never leads when its refinement is registered too
    leads = ledger.stage_map("lead")
    led_groups = {e["result"]["group"] for e in leads.values()}
    groups: dict[str, list[Any]] = {}
    for hid in registered:
        h = by_id.get(hid)
        if h is not None and not final(hid, "verdict") and idea_group(h) not in led_groups:
            groups.setdefault(idea_group(h), []).append(h)
    picks = []
    for g in sorted(groups):
        refined = {REFINES[h.family] for h in groups[g] if isinstance(h, EntryRule) and h.family in REFINES}
        scored = []
        for h in groups[g]:
            if isinstance(h, EntryRule) and h.family in refined:
                continue
            v = view(h)
            val = v.scope & v.keep & (v.period == "validation")
            scored.append((ev.clustered_p(v.net[val], v.arm[val] // ev.WEEK_MS), h.id, h, rate(h, registered[h.id]["result"]["registered_ms"])))
        able = [x for x in scored if testable(x[2], x[3])]
        if able:
            picks.append((g, min(able, key=lambda x: (x[0], x[1])), scored))
    share = ev.alpha_slots(len(leads), len(picks))
    for g, (p_val, _, h, r), scored in picks:
        ledger.append(_event(h, "lead", plan_of(h, registered[h.id]["result"]["registered_ms"], share)
                             | {"group": g, "rate_per_month": r, "validation_p": p_val,
                                "candidates": {x[1]: {"validation_p": x[0], "rate_per_month": x[3]} for x in scored}}, now_ms, commit))
    leads = ledger.stage_map("lead")

    # watch list (section 14): a hypothesis too slow to be tested is withdrawn before any result is read and takes no slot
    plans = ledger.stage_map("watch_plan")
    fresh = [hid for hid in watched if hid not in plans and hid in by_id and not final(hid, "watch_verdict")]
    rates = {hid: rate(by_id[hid], watched[hid]["result"]["watched_ms"]) for hid in fresh}
    able_ids = [hid for hid in fresh if testable(by_id[hid], rates[hid])]
    share = ev.alpha_slots(sum(1 for e in plans.values() if e["result"]["alpha_total"]), len(able_ids))
    for hid in fresh:
        h, ok = by_id[hid], hid in able_ids
        ledger.append(_event(h, "watch_plan", plan_of(h, watched[hid]["result"]["watched_ms"], share if ok else None)
                             | {"rate_per_month": rates[hid], "testable": ok}, now_ms, commit))
        if not ok:
            why = (f"не проверяема: {rates[hid]:.1f} сделки в месяц, 60 сделок не набрать за 24 месяца"
                   if rates[hid] is not None and rates[hid] < ev.MIN_RATE_PER_MONTH else "не проверяема: слишком длинное удержание")
            ledger.append(_event(h, "watch_verdict", {"n": 0, "mean_r": None, "total_r": 0.0, "status": "RETIRED", "reason": why},
                                 now_ms, commit))
    plans = ledger.stage_map("watch_plan")

    def looks(h: Any, plan: dict[str, Any], look_stage: str, verdict_stage: str) -> dict[str, Any]:
        """Hold every look that is due and not yet in the ledger (a held look is never recomputed); return the running
        numbers, the looks held so far and when the next one is."""
        v = view(h)
        take = v.scope & v.keep & (v.period == "forward") & (v.arm >= plan["start_ms"])
        net, arm, exit_ = v.net[take], v.arm[take], v.exit[take]
        usable = plan["looks"]
        alpha = plan["alpha_total"] / len(usable) / plan["tail_factor"]
        out: dict[str, Any] = {"n": int(take.sum()), "mean_r": ev._mean(net), "total_r": float(net.sum()) if take.any() else 0.0,
                               "status": "RUNNING", "alpha_look": alpha}
        held = {e["result"]["week"]: e["result"] for e in ledger.events if e["id"] == h.id and e["stage"] == look_stage}
        for k, w in enumerate(usable):
            if w not in held:
                due = plan["start_ms"] + w * ev.WEEK_MS + plan["grace_ms"]
                if now_ms < due:
                    out["next_look_ms"] = due
                    break
                held[w] = ev.look_result(net, arm, exit_, plan["start_ms"], w, plan["block_weeks"], alpha, plan["grace_ms"],
                                         last=k == len(usable) - 1)
                ledger.append(_event(h, look_stage, held[w], now_ms, commit))
            if held[w]["status"] != "RUNNING":
                out |= {"status": held[w]["status"], "reason": held[w]["reason"]}
                ledger.append(_event(h, verdict_stage, {"n": held[w]["n"], "mean_r": held[w]["mean_r"], "total_r": held[w]["total_r"],
                                                        "status": held[w]["status"], "reason": held[w]["reason"], "week": w},
                                     now_ms, commit))
                break
        return out | {"looks": [held[w] for w in usable if w in held]}

    def today_of(h: Any, state: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(h, EntryRule) or state["status"] != "RUNNING" or not world:
            return {}
        return {"family": h.family, "positions": today.positions(h, world), "practical": today.practical(h, world)}

    incubating = []
    for hid, reg in sorted(registered.items(), key=lambda kv: kv[1]["time_ms"]):
        h = by_id.get(hid)
        base = {"id": hid, "describe": reg["describe"], "registered_ms": reg["result"]["registered_ms"],
                "role": "lead" if hid in leads else "secondary"} | ({"plan": leads[hid]["result"]} if hid in leads else {})
        prev = ledger.last(hid, "verdict")
        if prev is not None and prev["result"]["status"] in FINAL:
            incubating.append(base | prev["result"])
            continue
        if h is None:  # the hypothesis left the generator / proposals: keep its last state, do not re-evaluate
            incubating.append(base | {"status": "ORPHAN", "n": 0, "mean_r": None})
            continue
        v = view(h)
        if hid in leads:
            state = looks(h, leads[hid]["result"], "look", "verdict")
        else:  # a secondary variant: shown, never judged
            after = v.scope & v.keep & (v.period == "forward") & (v.arm >= reg["result"]["registered_ms"])
            state = {"n": int(after.sum()), "mean_r": ev._mean(v.net[after]), "total_r": float(v.net[after].sum()) if after.any() else 0.0,
                     "status": "SECONDARY"}
        incubating.append(base | state | {"describe": h.describe(), "curve": curve(v)} | today_of(h, state))

    watching = []
    for hid, w in sorted(watched.items(), key=lambda kv: (kv[1]["time_ms"], kv[0])):
        h = by_id.get(hid)
        base = {"id": hid, "describe": w["describe"], "watched_ms": w["result"]["watched_ms"]} | (
            {"plan": plans[hid]["result"]} if hid in plans else {})
        prev = ledger.last(hid, "watch_verdict")
        if prev is not None and prev["result"]["status"] in FINAL:
            watching.append(base | prev["result"])
            continue
        if h is None or hid not in plans:
            watching.append(base | {"status": "ORPHAN", "n": 0, "mean_r": None})
            continue
        state = looks(h, plans[hid]["result"], "watch_look", "watch_verdict")
        watching.append(base | state | {"curve": curve(view(h))} | today_of(h, state))

    shown = ("registered", "lead", "look", "verdict", "watch", "watch_plan", "watch_look", "watch_verdict", "P", "B")
    return {"m_total": m_total, "m_primary": m_by["primary"], "k_total": len(leads), "k_registered": len(registered),
            "k_watch": sum(1 for e in plans.values() if e["result"]["alpha_total"]), "counts": counts,
            "incubating": incubating, "watching": watching, "prehistory": prehistory, "s7_by_class": s7_by_class(rows),
            "changes": [{"stage": e["stage"], "describe": e["describe"], "result": e["result"]} for e in ledger.events
                        if e["time_ms"] == now_ms and e["stage"] in shown],
            "rows": {p: int((s7[0] == p).sum()) for p in ("development", "validation", "forward")}}
