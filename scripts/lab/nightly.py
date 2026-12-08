"""ARVEN Lab nightly run (scheduled task "ARVEN Lab"; docs/stage_lab.md section 6).

1. fresh candles for every enabled market: ``arven [--instrument X] live tick --no-telegram`` (skipped while the
   always-on live loop is running - it refreshes the data itself);
2. re-export each market's forward S7 trades (``scripts/s7_all_trades_export.py <market> forward``);
3. the lab run (``scripts/lab/run_lab.py``): new hypotheses, incubation verdicts, the report on the Desktop.

Every step is a separate process with a time limit, so one failure or memory growth cannot stop the rest. Nothing is
sent to Telegram. Log: data/lab/nightly.log.

Usage: .venv/Scripts/python.exe scripts/lab/nightly.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
LOG = ROOT / "data" / "lab" / "nightly.log"
HEARTBEAT = ROOT / "data" / "live" / "heartbeat.json"


def log(msg: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(f"{datetime.now(UTC).isoformat(timespec='seconds')} {msg}\n")


def step(name: str, args: list[str], timeout_s: int) -> bool:
    env = os.environ | {"PYTHONPATH": "src", "ARVEN_DB_WAIT_SECONDS": "900", "PYTHONIOENCODING": "utf-8"}
    t0 = time.time()
    try:
        p = subprocess.run([PY, *args], cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout_s, check=False,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # no console windows at night
        tail = (p.stdout + p.stderr).strip().splitlines()[-4:]
        log(f"{name}: exit {p.returncode} in {time.time() - t0:.0f}s | " + " / ".join(tail)[:600])
        return p.returncode == 0
    except subprocess.TimeoutExpired:
        log(f"{name}: TIMEOUT after {timeout_s}s")
        return False


def live_loop_running() -> bool:
    """The always-on loop writes its heartbeat every poll; a fresh, non-stopped heartbeat means it is up."""
    try:
        hb = json.loads(HEARTBEAT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return time.time() * 1000 - float(hb.get("checked_at_ms", 0)) < 10 * 60_000 and hb.get("status") != "stopped"


def markets() -> list[str]:
    sys.path.insert(0, str(ROOT / "src"))
    from arven.core.live_config import load_live_config

    live = load_live_config(ROOT / "config")
    return ["BTCUSDT", *[m.instrument for m in live.enabled_markets()]]


def main() -> int:
    os.chdir(ROOT)
    log("=== nightly start")
    ms = markets()
    if live_loop_running():
        log("live loop is running - it refreshes the candles itself; data step skipped")
    else:
        for m in ms:
            step(f"tick {m}", ["-m", "arven", *([] if m == "BTCUSDT" else ["--instrument", m]), "live", "tick", "--no-telegram"], 1800)
    for m in ms:
        step(f"export {m}", ["scripts/s7_all_trades_export.py", m, "forward"], 2400)
    step("spot klines", ["scripts/lab/spot_klines.py"], 1800)  # the carry basis (stage_lab section 12)
    ok = step("lab", ["scripts/lab/run_lab.py"], 3600)
    log(f"=== nightly end ({'ok' if ok else 'lab FAILED'})")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
