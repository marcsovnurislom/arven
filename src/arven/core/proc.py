"""Running small helper programs (``git``) without a console window.

The live and web processes run under ``pythonw.exe`` (no console). On Windows every console program they start gets a
console window of its own, so each ``git rev-parse`` call flashed a black window on the owner's screen
(2026-11-24: the live tick asked git for the commit on every market tick and every data refresh).
``CREATE_NO_WINDOW`` stops that; elsewhere the flag does not exist and 0 is passed.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Sequence

NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def run_hidden(cmd: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
    """``subprocess.run`` with captured text output, no ``check``, and no console window on Windows."""
    return subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout, check=False,
                          stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
