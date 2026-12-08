"""One lab run: new hypotheses through stages A -> B -> C, registration for incubation, and verdicts on everything
incubating. Every check is written to the ledger before the next stage looks at the data.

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
from arven.lab.entries import EntryRule, Market
from arven.lab.hypotheses import OnlineRidge, Rule
from arven.lab.ledger import Ledger


WATCH_SIZE = 5  # + the online model (docs/stage_lab.md section 10)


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
    scope: np.ndarray
    keep: np.ndarray


def _arrays(rows: Sequence[dict[str, Any]]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    return (np.array([r["period"] for r in rows], dtype=object), np.array([r["arm_ms"] for r in rows], dtype=np.int64),
            np.array([r["net_r"] for r in rows], dtype=float), np.array([r["stress_extra_r"] for r in rows], dtype=float))


def run(rows: Sequence[dict[str, Any]], hypotheses: Sequence[Any], ledger: Ledger, now_ms: int,
        commit: str | None = None, world: Sequence[Market] = (), prehistory_world: Sequence[Market] = ()) -> dict[str, Any]:
    """``rows`` are time-sorted S7 lab rows of every period (never the sealed test); ``world`` the markets for entry
    families. Returns a summary for the report."""
    s7 = _arrays(rows)
    by_id = {h.id: h for h in hypotheses}
    new = [h for h in hypotheses if h.id not in ledger.ids("A")]
    m_by = {b: ledger.m_total((h.id for h in new if budget(h) == b), budget=b) for b in ("explore", "primary")}
    m_total = m_by["explore"]
    views: dict[str, View] = {}

    def view(h: Any) -> View:
        if h.id not in views:
            if isinstance(h, EntryRule):
                own = h.trades(world)
                p, a, n, s = _arrays(own)
                ones = np.ones(len(own), dtype=bool)
                views[h.id] = View(own, p, a, n, s, ones, ones)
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

    k_total = len(registered)
    incubating = []
    for hid, reg in sorted(registered.items(), key=lambda kv: kv[1]["time_ms"]):
        h = by_id.get(hid)
        prev = ledger.last(hid, "verdict")
        if prev is not None and prev["result"]["status"] in ("SUPPORTED", "RETIRED"):
            incubating.append({"id": hid, "describe": reg["describe"], "registered_ms": reg["result"]["registered_ms"], **prev["result"]})
            continue
        if h is None:  # the hypothesis left the generator / proposals: keep its last state, do not re-evaluate
            incubating.append({"id": hid, "describe": reg["describe"], "registered_ms": reg["result"]["registered_ms"],
                               "status": "ORPHAN", "n": 0, "mean_r": None})
            continue
        v = view(h)
        after = v.scope & v.keep & (v.period == "forward") & (v.arm >= reg["result"]["registered_ms"])
        verdict = ev.incubation(v.net[after], k_total, v.arm[after] // ev.WEEK_MS)
        if prev is None or prev["result"] != verdict:
            ledger.append(_event(h, "verdict", verdict, now_ms, commit))
        incubating.append({"id": hid, "describe": h.describe(), "registered_ms": reg["result"]["registered_ms"], **verdict,
                           "curve": curve(v)})

    k_watch = len(watched)
    watching = []
    for hid, w in sorted(watched.items(), key=lambda kv: (kv[1]["time_ms"], kv[0])):
        h = by_id.get(hid)
        prev = ledger.last(hid, "watch_verdict")
        base = {"id": hid, "describe": w["describe"], "watched_ms": w["result"]["watched_ms"]}
        if prev is not None and prev["result"]["status"] in ("SUPPORTED", "RETIRED"):
            watching.append(base | prev["result"])
            continue
        if h is None:
            watching.append(base | {"status": "ORPHAN", "n": 0, "mean_r": None})
            continue
        v = view(h)
        after = v.scope & v.keep & (v.period == "forward") & (v.arm >= w["result"]["watched_ms"])
        verdict = ev.incubation(v.net[after], k_watch, v.arm[after] // ev.WEEK_MS)
        if prev is None or prev["result"] != verdict:
            ledger.append(_event(h, "watch_verdict", verdict, now_ms, commit))
        watching.append(base | verdict | {"curve": curve(v)})

    return {"m_total": m_total, "m_primary": m_by["primary"], "k_total": k_total, "k_watch": k_watch, "counts": counts,
            "incubating": incubating, "watching": watching, "prehistory": prehistory,
            "changes": [{"stage": e["stage"], "describe": e["describe"], "result": e["result"]} for e in ledger.events
                        if e["time_ms"] == now_ms and e["stage"] in ("registered", "verdict", "watch", "watch_verdict", "P", "B")],
            "rows": {p: int((s7[0] == p).sum()) for p in ("development", "validation", "forward")}}
