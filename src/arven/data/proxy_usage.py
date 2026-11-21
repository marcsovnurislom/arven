"""Request counter for the market-data proxy (``download.rest_base_url``), so the owner knows when its free plan runs out.

Since 2026-11-20 the Binance REST tail goes through a read-only proxy on Vercel's free Hobby plan (``deploy/vercel-proxy``;
the ISP blocks ``fapi.binance.com``). Vercel keeps usage history for only 30 minutes on Hobby and has no usage API there,
so ARVEN keeps its own: every HTTP attempt :class:`arven.data.download.Downloader` makes to the proxy is one function
invocation on Vercel, and is counted here per UTC day.

- :data:`METER` is process-wide (every ``Downloader`` reports to it); it counts only after :meth:`UsageMeter.configure`
  with the proxy's base URL, so tests and other URLs are never counted.
- :meth:`UsageMeter.flush` adds the pending counts to ``<data_dir>/live/proxy_usage.json`` (atomic replace). The live
  loop flushes every poll; other CLI commands flush at exit.
- :func:`usage_report` is pure: used in the rolling window, the daily rate, the projection and the date the limit
  would run out. Active CPU cannot be counted locally; it is estimated as requests x ``cpu_ms_per_request`` (measured
  with ``vercel metrics``).

Not counted: requests from a process that crashed before flushing, and lost increments if two processes flush at the
same instant (the live process and a manual ``arven data update``) - a small undercount, never an overcount.
"""

from __future__ import annotations

import json
import math
import os
import threading
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from arven.core.config import ProxyUsageConfig

KEEP_DAYS = 120
RATE_DAYS = 3  # the daily rate is the mean of the last few complete days


class UsageMeter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._prefix: str | None = None
        self._pending: dict[str, int] = {}

    def configure(self, base_url: str | None) -> None:
        with self._lock:
            self._prefix = base_url.rstrip("/") + "/" if base_url else None

    def record(self, url: str, now: datetime | None = None) -> None:
        prefix = self._prefix
        if prefix is None or not url.startswith(prefix):
            return
        day = (now or datetime.now(UTC)).astimezone(UTC).date().isoformat()
        with self._lock:
            self._pending[day] = self._pending.get(day, 0) + 1

    def pending(self) -> dict[str, int]:
        with self._lock:
            return dict(self._pending)

    def flush(self, path: Path, now: datetime | None = None) -> dict:
        """Add the pending counts to ``path``; returns the stored data (``{"started_ms", "days"}``)."""
        with self._lock:
            pending, self._pending = self._pending, {}
        data = load_usage(path)
        if not pending:
            return data
        if data.get("started_ms") is None:
            data["started_ms"] = int((now or datetime.now(UTC)).timestamp() * 1000)
        days: dict[str, int] = data.setdefault("days", {})
        for day, n in pending.items():
            days[day] = int(days.get(day, 0)) + n
        for old in sorted(days)[:-KEEP_DAYS]:
            del days[old]
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
        return data


METER = UsageMeter()


def usage_path(data_dir: Path) -> Path:
    return data_dir / "live" / "proxy_usage.json"


def load_usage(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"days": {}}
    except (OSError, ValueError):
        return {"days": {}}


@dataclass(frozen=True, slots=True)
class UsageReport:
    used: int  # requests in the rolling window ending today
    window_days: int
    limit: int
    per_day: float  # recent requests per day (0 when nothing is known yet)
    cpu_ms_per_request: float
    cpu_seconds_limit: float
    runs_out_on: date | None  # None: at this rate the limit is never reached
    tracked_since: date | None

    @property
    def cpu_seconds(self) -> float:
        return self.used * self.cpu_ms_per_request / 1000

    @property
    def fraction(self) -> float:
        """The tighter of the two limits, as a share used (1.0 = exhausted)."""
        return max(self.used / self.limit, self.cpu_seconds / self.cpu_seconds_limit)

    @property
    def projected(self) -> float:
        return self.per_day * self.window_days

    @property
    def projected_fraction(self) -> float:
        return max(self.projected / self.limit, self.projected * self.cpu_ms_per_request / 1000 / self.cpu_seconds_limit)


def usage_report(data: dict, now: datetime, cfg: ProxyUsageConfig) -> UsageReport:
    days = {k: int(v) for k, v in (data.get("days") or {}).items()}
    today = now.astimezone(UTC).date()
    used = sum(days.get((today - timedelta(days=i)).isoformat(), 0) for i in range(cfg.window_days))
    started = datetime.fromtimestamp(data["started_ms"] / 1000, UTC) if data.get("started_ms") else None
    first_full = started.date() + timedelta(days=1) if started else None
    full = [today - timedelta(days=i) for i in range(1, RATE_DAYS + 1)]
    full = [d for d in full if first_full is not None and d >= first_full]
    if full:
        per_day = sum(days.get(d.isoformat(), 0) for d in full) / len(full)
    elif started is not None:  # no complete day yet: extrapolate what was counted since tracking began
        hours = max((now - started).total_seconds() / 3600, 1.0)
        per_day = sum(days.values()) / hours * 24
    else:
        per_day = 0.0
    # the tighter limit, in requests (Active CPU converted with the measured cost of one request)
    cap = cfg.requests_limit if cfg.cpu_ms_per_request <= 0 else min(
        cfg.requests_limit, cfg.cpu_seconds_limit * 1000 / cfg.cpu_ms_per_request)
    if used >= cap:
        runs_out = today
    elif per_day * cfg.window_days > cap:  # conservative: ignores old days leaving the rolling window
        runs_out = today + timedelta(days=math.ceil((cap - used) / per_day))
    else:
        runs_out = None
    return UsageReport(used=used, window_days=cfg.window_days, limit=cfg.requests_limit, per_day=per_day,
                       cpu_ms_per_request=cfg.cpu_ms_per_request, cpu_seconds_limit=cfg.cpu_seconds_limit,
                       runs_out_on=runs_out, tracked_since=started.date() if started else None)


def _n(x: float) -> str:
    return f"{round(x):,}".replace(",", " ")


def format_usage(r: UsageReport, lang: str = "ru") -> str:
    """Two lines for the owner: what was used, and whether the limit lasts."""
    cpu_min, cpu_lim = r.cpu_seconds / 60, r.cpu_seconds_limit / 60
    if lang == "ru":
        line1 = (f"Прокси Vercel за {r.window_days} дн.: {_n(r.used)} из {_n(r.limit)} запросов ({r.used / r.limit:.0%}), "
                 f"процессор ~{cpu_min:.0f} из {cpu_lim:.0f} мин ({r.cpu_seconds / r.cpu_seconds_limit:.0%}, оценка).")
        if r.tracked_since is None:
            return line1 + "\nСчёт ещё не начался (запросов к прокси не было)."
        pace = f"Темп ~{_n(r.per_day)}/сутки -> за {r.window_days} дн. ~{_n(r.projected)} ({r.projected_fraction:.0%} лимита)."
        if r.runs_out_on is None:
            verdict = "Лимита хватит."
        else:
            left = (r.runs_out_on - datetime.now(UTC).date()).days
            verdict = f"ЛИМИТ ЗАКОНЧИТСЯ примерно {r.runs_out_on.isoformat()} (через {max(left, 0)} дн.)."
        return f"{line1}\n{pace} {verdict} Учёт с {r.tracked_since.isoformat()}."
    line1 = (f"Vercel proxy, last {r.window_days} days: {_n(r.used)} of {_n(r.limit)} requests ({r.used / r.limit:.0%}), "
             f"CPU ~{cpu_min:.0f} of {cpu_lim:.0f} min ({r.cpu_seconds / r.cpu_seconds_limit:.0%}, estimate).")
    if r.tracked_since is None:
        return line1 + "\nNot counting yet (no proxy requests)."
    verdict = "The limit lasts." if r.runs_out_on is None else f"LIMIT RUNS OUT around {r.runs_out_on.isoformat()}."
    return (f"{line1}\nRate ~{_n(r.per_day)}/day -> ~{_n(r.projected)} per {r.window_days} days "
            f"({r.projected_fraction:.0%} of the limit). {verdict} Counting since {r.tracked_since.isoformat()}.")


def warning_due(r: UsageReport, warn_at: tuple[float, ...], warned: list[str]) -> str | None:
    """The key of a warning not yet sent (a threshold crossed, or a forecast that the limit runs out), else None.
    ``warned`` is reset by the caller when :func:`all_clear` holds."""
    for level in sorted(warn_at, reverse=True):
        if r.fraction >= level:
            if f"used:{level:g}" not in warned:
                return f"used:{level:g}"
            break
    if r.runs_out_on is not None and "forecast" not in warned:
        return "forecast"
    return None


def all_clear(r: UsageReport, warn_at: tuple[float, ...]) -> bool:
    return r.runs_out_on is None and r.fraction < min(warn_at, default=1.0)


__all__ = ["METER", "UsageMeter", "UsageReport", "all_clear", "format_usage", "load_usage", "usage_path", "usage_report",
           "warning_due"]
