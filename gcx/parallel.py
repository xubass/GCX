"""Resource-based limits. Sampling is local, nonblocking and opt-in."""
from __future__ import annotations

import ctypes
import os
import time

DEFAULT_LIMIT = 3
AUTO_MAX = 10
MAX_CONCURRENT = 32


class _MemoryStatus(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                ("total", ctypes.c_uint64), ("available", ctypes.c_uint64),
                ("other", ctypes.c_uint64 * 5)]


def system_counters():
    """Return cumulative idle/total CPU time, memory load and available bytes."""
    if os.name != "nt":
        raise OSError("Windows performance counters unavailable")
    kernel = ctypes.windll.kernel32
    idle, system, user = (ctypes.c_uint64() for _ in range(3))
    memory = _MemoryStatus()
    memory.length = ctypes.sizeof(memory)
    if not (kernel.GetSystemTimes(ctypes.byref(idle), ctypes.byref(system), ctypes.byref(user))
            and kernel.GlobalMemoryStatusEx(ctypes.byref(memory))):
        raise OSError("Unable to sample system resources")
    # Windows includes idle time in the system counter.
    return idle.value, system.value + user.value, memory.load, memory.available


class AutoLimit:
    """Raise slowly under sustained demand. Reductions only affect new starts."""
    INTERVAL = 5

    def __init__(self):
        self.next_check = 0
        self.previous = None
        self.quiet = 0
        self.status = dict(cpu=None, memory=None, unavailable=False)

    def adjust(self, limit, busy, waiting):
        now = time.monotonic()
        if now < self.next_check:
            return limit
        self.next_check = now + self.INTERVAL
        try:
            idle, total, memory, available = system_counters()
        except (OSError, AttributeError):
            self.previous = None
            self.quiet = 0
            self.status = dict(cpu=None, memory=None, unavailable=True)
            return DEFAULT_LIMIT

        cpu = None
        if self.previous:
            idle_delta = idle - self.previous[0]
            elapsed = total - self.previous[1]
            if 0 <= idle_delta <= elapsed and elapsed > 0:
                cpu = round(100 * (elapsed - idle_delta) / elapsed)
        self.previous = idle, total
        self.status = dict(cpu=cpu, memory=memory, unavailable=False)

        gib = 1024**3
        high = memory >= 90 or available < gib or (cpu is not None and cpu >= 90)
        spare = memory <= 75 and available >= 2*gib and cpu is not None and cpu <= 65
        demand = (waiting and busy >= limit) or limit < DEFAULT_LIMIT
        self.quiet = self.quiet + 1 if spare and demand and limit < AUTO_MAX else 0
        if memory >= 96 or available < gib//2:
            return 1
        if high:
            return max(1, limit-1)
        if not busy and not waiting and limit > DEFAULT_LIMIT:
            return DEFAULT_LIMIT
        if self.quiet >= 2:
            self.quiet = 0
            return limit + 1
        return limit
