"""This process's private (committed) memory, for the live loop's memory guard.

Why (2026-12-08): the always-on live process grew ~25 MB of native memory per market tick while its Python objects
stayed flat (tracemalloc, 8 BTC ticks) and a DuckDB memory limit did not stop it - memory the allocator never returns.
It reached ~4 GB a day and starved research runs. The live loop therefore stops itself between polls above a limit and
the scheduled task (repeats every 5 minutes, IgnoreNew) starts a fresh process.
"""

from __future__ import annotations

import os
import sys

DEFAULT_LIMIT_MB = 1500.0


def private_mb() -> float | None:
    """Private bytes of the current process in MB (Windows: PrivateUsage; elsewhere the peak RSS); None if unknown."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t), ("PrivateUsage", ctypes.c_size_t)]

        c = Counters()
        c.cb = ctypes.sizeof(Counters)
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        get_info = ctypes.windll.psapi.GetProcessMemoryInfo
        get_info.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD]
        if not get_info(k32.GetCurrentProcess(), ctypes.byref(c), c.cb):
            return None
        return c.PrivateUsage / 2**20
    try:
        import resource

        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024  # KB on Linux
    except (ImportError, OSError):
        return None


def limit_mb() -> float | None:
    """``ARVEN_LIVE_MAX_MEMORY_MB`` (default 1500; ``0`` or empty disables the guard)."""
    raw = os.environ.get("ARVEN_LIVE_MAX_MEMORY_MB", str(DEFAULT_LIMIT_MB)).strip()
    try:
        v = float(raw) if raw else 0.0
    except ValueError:
        return DEFAULT_LIMIT_MB
    return v if v > 0 else None


def over_limit(used_mb: float | None, limit: float | None) -> bool:
    return used_mb is not None and limit is not None and used_mb > limit
