import os
import platform
import threading
import time

import psutil

# The CPU load is measured between two readings. Waiting for the second one
# held every /api/status request (every 5 s) for 150 ms; instead each call
# reads the load since the previous call, without waiting.
MIN_SAMPLE_SECONDS = 0.5
_cpu_lock = threading.Lock()
_cpu = {"value": None, "at": 0.0}


def _start_measuring():
    psutil.cpu_percent(interval=None)  # the first reading only starts the clock
    _cpu["at"] = time.monotonic()


def cpu_percent():
    """CPU load since the last reading, without blocking. Readings closer
    together than MIN_SAMPLE_SECONDS repeat the last value (too short to
    measure); the very first one waits briefly once."""
    with _cpu_lock:
        now = time.monotonic()
        since = now - _cpu["at"]
        if since >= MIN_SAMPLE_SECONDS:
            _cpu["value"] = psutil.cpu_percent(interval=None)
            _cpu["at"] = now
        elif _cpu["value"] is None:
            # Right after startup: no earlier reading to compare with.
            time.sleep(MIN_SAMPLE_SECONDS - since)
            _cpu["value"] = psutil.cpu_percent(interval=None)
            _cpu["at"] = time.monotonic()
        return _cpu["value"]


_start_measuring()


def get_system_stats():
    memory = psutil.virtual_memory()
    disk = psutil.disk_usage(os.path.abspath(os.sep))
    return {
        "cpu_percent": cpu_percent(),
        "ram_percent": memory.percent,
        "ram_used_gb": round((memory.total - memory.available) / (1024 ** 3), 1),
        "ram_total_gb": round(memory.total / (1024 ** 3), 1),
        "disk_percent": disk.percent,
        "platform": platform.system(),
        "computer": platform.node() or "Local computer"
    }
