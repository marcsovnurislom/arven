"""One lab run: new hypotheses through stages A -> B -> C, registration for incubation, and verdicts on everything
incubating. Every check is written to the ledger before the next stage looks at the data.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np

from arven.lab import evaluate as ev
from arven.lab.hypotheses import Hypothesis
from arven.lab.ledger import Ledger


def _event(h: Hypothesis, stage: str, result: dict[str, Any], now_ms: int, commit: str | None) -> dict[str, Any]:
    return {"time_ms": now_ms, "commit": commit, "id": h.id, "source": h.source, "describe": h.describe(), "spec": h.spec,
            "stage": stage, "result": result}


def run(rows: Sequence[dict[str, Any]], hypotheses: Sequence[Hypothesis], ledger: Ledger, now_ms: int,
        commit: str | None = None) -> dict[str, Any]:
    """``rows`` are time-sorted lab rows of every period (never the sealed test). Returns a summary for the report."""
    period = np.array([r["period"] for r in rows])
    arm = np.array([r["arm_ms"] for r in rows], dtype=np.int64)
    net = np.array([r["net_r"] for r in rows])
    stress = np.array([r["stress_extra_r"] for r in rows])
    dev, val, fwd = period == "development", period == "validation", period == "forward"
    by_id = {h.id: h for h in hypotheses}
    new = [h for h in hypotheses if h.id not in ledger.ids("A")]
    m_total = ledger.m_total(h.id for h in new)
    masks: dict[str, tuple[np.ndarray, np.ndarray]] = {}

    def mask(h: Hypothesis) -> tuple[np.ndarray, np.ndarray]:
        if h.id not in masks:
            masks[h.id] = h.masks(rows)
        return masks[h.id]

    counts = {"new": len(new), "A_pass": 0, "B_pass": 0, "C_pass": 0}
    for h in new:
        scope, keep = mask(h)
        a = ev.stage_a(net[scope & dev], keep[scope & dev], m_total)
        ledger.append(_event(h, "A", a, now_ms, commit))
        if not a["pass"]:
            continue
        counts["A_pass"] += 1
        if ledger.last(h.id, "B") is not None:  # never validate the same idea twice
            continue
        b = ev.stage_b(net[scope & val], stress[scope & val], keep[scope & val])
        ledger.append(_event(h, "B", b, now_ms, commit))
        if not b["pass"]:
            continue
        counts["B_pass"] += 1
        seen = scope & fwd & (arm < now_ms)
        c = ev.stage_c(net[seen], keep[seen])
        ledger.append(_event(h, "C", c, now_ms, commit))
        if not c["pass"]:
            continue
        counts["C_pass"] += 1
        ledger.append(_event(h, "registered", {"registered_ms": now_ms}, now_ms, commit))

    registered = ledger.registered()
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
        scope, keep = mask(h)
        after = scope & keep & fwd & (arm >= reg["result"]["registered_ms"])
        v = ev.incubation(net[after], k_total)
        if prev is None or prev["result"] != v:
            ledger.append(_event(h, "verdict", v, now_ms, commit))
        incubating.append({"id": hid, "describe": h.describe(), "registered_ms": reg["result"]["registered_ms"], **v})

    return {"m_total": m_total, "k_total": k_total, "counts": counts, "incubating": incubating,
            "rows": {"development": int(dev.sum()), "validation": int(val.sum()), "forward": int(fwd.sum())}}
