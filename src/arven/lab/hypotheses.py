"""Hypotheses: which S7 trades to take. Every hypothesis turns time-sorted lab rows into two masks - which rows are in
its scope (the trades it is about) and which of those it keeps.

* :class:`Rule` - a scope (S7 models, or all) + conditions on arm-time features (AND across features, OR within one)
  + ``only`` (keep the matching trades) or ``exclude`` (drop them). Pure, no fitting.
* :class:`OnlineRidge` - "learns on every trade": a ridge regression of net R on one-hot features, refitted from the
  trades **closed before** each decision (exit time < arm time). It keeps a trade when the predicted R > 0, and keeps
  nothing until ``burn_in`` trades have closed (NO_TRADE is the default).

The id of a hypothesis is the sha256 of its canonical spec, so the same idea is never checked twice under two names.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from arven.lab.features import FEATURES

ALL = "*"


def _hid(spec: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:12]


@dataclass(frozen=True)
class Rule:
    scope: tuple[str, ...]  # S7 model ids, or ("*",)
    where: tuple[tuple[str, tuple[str, ...]], ...]  # (feature, allowed values), AND across features
    action: str  # "only" | "exclude"
    source: str = "g1"
    note: str = ""
    watch: bool = False  # owner asked to put it on the watch list (section 10); not part of the spec or id

    def __post_init__(self) -> None:
        if self.action not in ("only", "exclude"):
            raise ValueError(f"action must be only/exclude, not {self.action!r}")
        for feat, values in self.where:
            if feat not in FEATURES:
                raise ValueError(f"unknown feature {feat!r}")
            if not values:
                raise ValueError(f"no values for {feat!r}")

    @property
    def spec(self) -> dict[str, Any]:
        return {"kind": "rule", "scope": sorted(self.scope), "action": self.action,
                "where": {f: sorted(v) for f, v in sorted(self.where)}}

    @property
    def id(self) -> str:
        return _hid(self.spec)

    def describe(self) -> str:
        scope = "все версии S7" if ALL in self.scope else ", ".join(self.scope)
        cond = " и ".join(f"{f} = {' / '.join(v)}" for f, v in self.where)
        verb = "брать только если" if self.action == "only" else "не брать если"
        return f"[{scope}] {verb} {cond}"

    def masks(self, rows: Sequence[dict[str, Any]]) -> tuple[np.ndarray, np.ndarray]:
        scope = np.array([ALL in self.scope or r["model"] in self.scope for r in rows], dtype=bool)
        match = np.array([all(r.get(f) in v for f, v in self.where) for r in rows], dtype=bool)
        keep = scope & (match if self.action == "only" else ~match)
        return scope, keep


def rule_from_dict(d: dict[str, Any], source: str) -> Rule:
    scope = d.get("scope", ALL)
    scope_t = (scope,) if isinstance(scope, str) else tuple(scope)
    where = tuple((f, (v,) if isinstance(v, str) else tuple(v)) for f, v in d["where"].items())
    return Rule(scope=scope_t, where=where, action=d.get("action", "only"), source=source, note=d.get("note", ""),
                watch=bool(d.get("watch", False)))


@dataclass(frozen=True)
class OnlineRidge:
    """Expected-R model refitted on every closed trade. Fixed now, never tuned: lambda 10, target clipped to [-2, 4]."""

    features: tuple[str, ...] = tuple(f for f in FEATURES if f != "model") + ("model",)
    lam: float = 10.0
    clip: tuple[float, float] = (-2.0, 4.0)
    burn_in: int = 300
    source: str = "g2"
    note: str = field(default="самообучающаяся модель: переобучается после закрытия каждой сделки")

    @property
    def spec(self) -> dict[str, Any]:
        return {"kind": "ml_online_ridge", "features": sorted(self.features), "lam": self.lam, "clip": list(self.clip),
                "burn_in": self.burn_in}

    @property
    def id(self) -> str:
        return _hid(self.spec)

    def describe(self) -> str:
        return f"[все версии S7] самообучающаяся модель ожидаемого R (ridge, λ={self.lam:g}), брать если прогноз > 0"

    def design(self, rows: Sequence[dict[str, Any]]) -> np.ndarray:
        """One-hot design matrix with an intercept. The vocabulary is every (feature, value) pair seen in ``rows`` -
        a column that is all zero before a value first appears has no effect on earlier fits (ridge keeps it at 0)."""
        vocab = sorted({(f, str(r.get(f))) for r in rows for f in self.features})
        col = {k: i + 1 for i, k in enumerate(vocab)}
        x = np.zeros((len(rows), len(vocab) + 1))
        x[:, 0] = 1.0
        for i, r in enumerate(rows):
            for f in self.features:
                x[i, col[(f, str(r.get(f)))]] = 1.0
        return x

    def predictions(self, rows: Sequence[dict[str, Any]]) -> np.ndarray:
        """Causal predicted R for each row (nan before burn-in): the fit uses exactly the rows with exit_ms < arm_ms."""
        n = len(rows)
        x = self.design(rows)
        y = np.clip(np.array([r["net_r"] for r in rows]), *self.clip)
        arm = np.array([r["arm_ms"] for r in rows])
        exit_ = np.array([r["exit_ms"] for r in rows])
        order = np.argsort(exit_, kind="stable")
        d = x.shape[1]
        xtx, xty = np.zeros((d, d)), np.zeros(d)
        reg = self.lam * np.eye(d)
        reg[0, 0] = 0.0  # the intercept is not shrunk
        out = np.full(n, np.nan)
        j, seen = 0, 0
        for i in np.argsort(arm, kind="stable"):
            while j < n and exit_[order[j]] < arm[i]:
                k = order[j]
                xtx += np.outer(x[k], x[k])
                xty += x[k] * y[k]
                j += 1
                seen += 1
            if seen >= self.burn_in:
                beta = np.linalg.solve(xtx + reg, xty)
                out[i] = float(x[i] @ beta)
        return out

    def masks(self, rows: Sequence[dict[str, Any]]) -> tuple[np.ndarray, np.ndarray]:
        p = self.predictions(rows)
        return np.ones(len(rows), dtype=bool), np.nan_to_num(p, nan=-1.0) > 0


Hypothesis = Rule | OnlineRidge


def generate_g1(rows: Sequence[dict[str, Any]], models: Sequence[str]) -> list[Rule]:
    """Every single-feature value x scope (each model, and all models) x only / exclude, for values seen in development.
    ``model`` is not a condition inside a model's own scope; ``market`` only in the all-models scope."""
    dev = [r for r in rows if r["period"] == "development"]
    out: dict[str, Rule] = {}
    for scope in [ALL, *sorted(models)]:
        for feat in FEATURES:
            if feat == "model" and scope != ALL:
                continue
            values = sorted({r.get(feat) for r in dev if (scope == ALL or r["model"] == scope)} - {None, "unknown"})
            if len(values) < 2:
                continue
            for v in values:
                for action in ("only", "exclude"):
                    r = Rule(scope=(scope,), where=((feat, (v,)),), action=action)
                    out[r.id] = r
    return list(out.values())
