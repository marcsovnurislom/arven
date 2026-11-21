"""Request counter and limit forecast for the free-plan data proxy (``arven.data.proxy_usage``) - hand-computed cases."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta

import pytest

from arven.core.config import ProxyUsageConfig
from arven.core.live_config import LiveConfig
from arven.data.download import Downloader, RetryPolicy
from arven.data.proxy_usage import (
    UsageMeter,
    all_clear,
    format_usage,
    load_usage,
    usage_report,
    warning_due,
)
from arven.live.loop import LoopDeps, LoopState, poll_once

CFG = ProxyUsageConfig(requests_limit=1000, cpu_seconds_limit=100.0, cpu_ms_per_request=50.0, window_days=10, warn_at=(0.7, 0.9))
NOW = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
BASE = "https://proxy.example"


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _data(days: dict[str, int], started: datetime) -> dict:
    return {"started_ms": _ms(started), "days": days}


def test_meter_counts_only_the_configured_prefix_per_utc_day(tmp_path):
    m = UsageMeter()
    m.record(f"{BASE}/fapi/v1/time")  # not configured yet: never counted
    m.configure(BASE + "/")
    m.record(f"{BASE}/fapi/v1/klines?symbol=BTCUSDT", now=NOW)
    m.record(f"{BASE}/fapi/v1/klines?symbol=ETHUSDT", now=NOW)
    m.record(f"{BASE}/futures/data/openInterestHist", now=NOW + timedelta(hours=13))  # next UTC day
    m.record("https://api.telegram.org/bot/x", now=NOW)
    m.record("https://proxy.example.evil/fapi", now=NOW)  # a different host with the same prefix text
    assert m.pending() == {"2026-11-20": 2, "2026-11-21": 1}

    path = tmp_path / "live" / "proxy_usage.json"
    m.flush(path, now=NOW)
    m.record(f"{BASE}/fapi/v1/time", now=NOW)
    data = m.flush(path, now=NOW + timedelta(hours=1))
    assert data["days"] == {"2026-11-20": 3, "2026-11-21": 1}
    assert data["started_ms"] == _ms(NOW)  # the first flush, kept
    assert load_usage(path) == data and m.pending() == {}


def test_every_download_attempt_is_counted(monkeypatch):
    import urllib.error

    from arven.data import download, proxy_usage

    m = UsageMeter()
    m.configure(BASE)
    monkeypatch.setattr(download, "METER", m)
    monkeypatch.setattr(proxy_usage, "METER", m)

    def opener(request, timeout):
        raise urllib.error.URLError("blocked")

    d = Downloader(RetryPolicy(3, 1.0, 0.0, 1.0, 0.0), opener=opener, sleep=lambda s: None)
    with pytest.raises(download.DownloadError):
        d.fetch_bytes(f"{BASE}/fapi/v1/time")
    assert sum(m.pending().values()) == 3  # each retry is one more invocation on the proxy


def test_report_rate_from_complete_days_and_no_shortfall():
    # tracking began on the 15th (a partial day, not used for the rate); the last 3 full days: 60, 50, 40 -> 50/day
    days = {"2026-11-15": 5, "2026-11-16": 50, "2026-11-17": 40, "2026-11-18": 50, "2026-11-19": 60, "2026-11-20": 30}
    r = usage_report(_data(days, datetime(2026, 11, 15, 18, tzinfo=UTC)), NOW, CFG)
    assert r.used == 235 and r.per_day == pytest.approx(50.0)
    assert r.projected == pytest.approx(500.0)
    # CPU: 235 x 50 ms = 11.75 s of 100 s; requests 23.5% of 1000 -> CPU 11.75% is not the tighter one
    assert r.cpu_seconds == pytest.approx(11.75) and r.fraction == pytest.approx(0.235)
    assert r.projected_fraction == pytest.approx(0.5)
    assert r.runs_out_on is None and r.tracked_since == date(2026, 11, 15)
    assert all_clear(r, CFG.warn_at)


def test_report_forecasts_the_day_the_tighter_limit_runs_out():
    cfg = CFG.model_copy(update={"cpu_seconds_limit": 25.0})  # now 25 s / 50 ms = 500 requests: CPU is the cap
    days = {"2026-11-17": 100, "2026-11-18": 100, "2026-11-19": 100, "2026-11-20": 40}
    r = usage_report(_data(days, datetime(2026, 11, 16, 23, tzinfo=UTC)), NOW, cfg)
    assert r.used == 340 and r.per_day == pytest.approx(100.0)
    # 500 - 340 = 160 left at 100/day -> 2 days
    assert r.runs_out_on == date(2026, 11, 22)
    assert r.fraction == pytest.approx(340 * 0.05 / 25.0)  # 0.68


def test_report_extrapolates_the_first_partial_day_and_handles_no_data():
    r = usage_report(_data({"2026-11-20": 50}, NOW - timedelta(hours=2)), NOW, CFG)
    assert r.per_day == pytest.approx(600.0)  # 50 in 2 h -> 600 per day
    assert r.runs_out_on == date(2026, 11, 22)  # (1000 - 50) / 600 -> 2 days
    empty = usage_report({"days": {}}, NOW, CFG)
    assert empty.used == 0 and empty.per_day == 0 and empty.runs_out_on is None and empty.tracked_since is None
    assert "ещё не начался" in format_usage(empty, "ru")


def test_report_counts_only_the_rolling_window():
    days = {"2026-11-10": 999, "2026-11-11": 7, "2026-11-20": 3}  # the 10-day window is 11th..20th
    r = usage_report(_data(days, datetime(2026, 11, 1, tzinfo=UTC)), NOW, CFG)
    assert r.used == 10


def test_warnings_one_per_threshold_then_the_forecast():
    def rep(used_today: int, per_day: int) -> object:
        days = {"2026-11-17": per_day, "2026-11-18": per_day, "2026-11-19": per_day, "2026-11-20": used_today}
        return usage_report(_data(days, datetime(2026, 11, 16, tzinfo=UTC)), NOW, CFG)

    warned: list[str] = []
    low = rep(10, 10)
    assert all_clear(low, CFG.warn_at) and warning_due(low, CFG.warn_at, warned) is None
    r = rep(450, 110)  # used 780 = 78%, and 110/day x 10 > 1000 -> forecast too
    assert warning_due(r, CFG.warn_at, warned) == "used:0.7"
    warned.append("used:0.7")
    assert warning_due(r, CFG.warn_at, warned) == "forecast"
    warned.append("forecast")
    assert warning_due(r, CFG.warn_at, warned) is None
    r = rep(620, 110)  # 950 = 95%
    assert warning_due(r, CFG.warn_at, warned) == "used:0.9"


def test_format_says_when_the_limit_runs_out():
    days = {"2026-11-17": 110, "2026-11-18": 110, "2026-11-19": 110, "2026-11-20": 40}
    r = usage_report(_data(days, datetime(2026, 11, 16, tzinfo=UTC)), NOW, CFG)
    text = format_usage(r, "ru")
    assert r.runs_out_on == date(2026, 11, 26)  # (1000 - 370) / 110 = 5.7 -> 6 days
    assert "370 из 1 000" in text and "ЛИМИТ ЗАКОНЧИТСЯ" in text and r.runs_out_on.isoformat() in text
    assert "LIMIT RUNS OUT" in format_usage(r, "en")


def test_config_rejects_bad_thresholds():
    with pytest.raises(ValueError):
        ProxyUsageConfig(requests_limit=1, cpu_seconds_limit=1, cpu_ms_per_request=1, window_days=30, warn_at=(1.5,))


def test_loop_warns_once_per_key_and_rearms_when_clear(tmp_path):
    reports = []
    queued: list[str] = []

    def deps() -> LoopDeps:
        return LoopDeps(live_tick=lambda now: None, legacy_tick=None, send_telegram=None, poll_commands=None,
                        queue_system=None, queue_daily_summary=None,
                        proxy_usage=lambda now: reports[-1], queue_proxy_warning=lambda key, r: queued.append(key),
                        proxy_warn_at=CFG.warn_at)

    def report(used: int) -> object:
        return usage_report(_data({"2026-11-20": used}, datetime(2026, 11, 1, tzinfo=UTC)), NOW, CFG)

    live, state, log = LiveConfig(), LoopState(), tmp_path / "log.jsonl"
    state.done_through_ms = 10**15  # no tick due: only the proxy check matters here
    for used in (750, 760, 100, 720):
        reports.append(report(used))
        asyncio.run(poll_once(live, deps(), state, NOW, log))
    assert queued == ["used:0.7", "used:0.7"]  # once, re-armed after usage fell under every threshold
