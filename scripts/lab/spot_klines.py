"""Binance SPOT 1h klines for the lab's funding-carry basis (docs/stage_lab.md section 12).

Downloads the public monthly (and, for the current month, daily) kline archives from https://data.binance.vision into
data/raw/binance_spot/1h/<SYMBOL>/ - research data only, never written into the database (spot and perp share symbol
names there). Idempotent: an archive already on disk is not fetched again (except the current month's daily files,
which are re-checked). Note: Binance spot archives use microsecond timestamps from 2025-01-01; :func:`load` handles both.

Usage: .venv/Scripts/python.exe scripts/lab/spot_klines.py [SYMBOL ...]
"""

from __future__ import annotations

import csv
import io
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np

BASE = "https://data.binance.vision/data/spot"
ROOT = Path(__file__).resolve().parents[2] / "data" / "raw" / "binance_spot" / "1h"
SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT", "DOGEUSDT", "ADAUSDT", "LINKUSDT")
START = date(2017, 7, 1)  # Binance spot opened 2017-07; earlier months simply 404


def _get(url: str, dest: Path) -> bool:
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "arven-research/1.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
            zipfile.ZipFile(io.BytesIO(data)).testzip()
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            return True
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return False
            time.sleep(2 + attempt * 3)
        except (urllib.error.URLError, TimeoutError, zipfile.BadZipFile):
            time.sleep(2 + attempt * 3)
    return False


def download(symbol: str) -> tuple[int, int]:
    today = datetime.now(UTC).date()
    got = missing = 0
    m = START
    while (m.year, m.month) < (today.year, today.month):
        name = f"{symbol}-1h-{m.year}-{m.month:02d}.zip"
        dest = ROOT / symbol / name
        marker = ROOT / symbol / "missing" / (name + ".404")
        if not dest.exists() and not marker.exists():
            if _get(f"{BASE}/monthly/klines/{symbol}/1h/{name}", dest):
                got += 1
            else:
                missing += 1
                if date(m.year, m.month, 1) < today.replace(day=1) - timedelta(days=62):  # old month: will never appear
                    marker.parent.mkdir(parents=True, exist_ok=True)
                    marker.write_text("404", encoding="utf-8")
        m = (m.replace(day=28) + timedelta(days=4)).replace(day=1)
    d = today.replace(day=1)
    while d < today:
        name = f"{symbol}-1h-{d.isoformat()}.zip"
        dest = ROOT / symbol / "daily" / name
        if not dest.exists() and _get(f"{BASE}/daily/klines/{symbol}/1h/{name}", dest):
            got += 1
        d += timedelta(days=1)
    return got, missing


def load(symbol: str, root: Path = ROOT) -> tuple[np.ndarray, np.ndarray]:
    """(open_time_ms, open) of every stored spot 1h bar, ascending, de-duplicated."""
    t, ohlc = load_ohlc(symbol, root)
    return t, ohlc[:, 0] if len(t) else np.zeros(0)


def load_ohlc(symbol: str, root: Path = ROOT) -> tuple[np.ndarray, np.ndarray]:
    """(open_time_ms, [open, high, low, close]) of every stored spot 1h bar, ascending, de-duplicated."""
    rows: dict[int, tuple[float, float, float, float]] = {}
    for f in sorted((root / symbol).rglob("*.zip")):
        with zipfile.ZipFile(f) as z:
            for name in z.namelist():
                for rec in csv.reader(io.TextIOWrapper(z.open(name), encoding="utf-8")):
                    if not rec or not rec[0].isdigit():
                        continue  # header line in some archives
                    t = int(rec[0])
                    if t > 10**14:  # microseconds (2025+ archives)
                        t //= 1000
                    rows[t] = (float(rec[1]), float(rec[2]), float(rec[3]), float(rec[4]))
    t = np.array(sorted(rows), dtype=np.int64)
    return t, np.array([rows[k] for k in t.tolist()], dtype=float).reshape(-1, 4)


if __name__ == "__main__":
    for s in sys.argv[1:] or SYMBOLS:
        g, miss = download(s)
        print(f"{s}: downloaded {g}, not available {miss}", flush=True)
