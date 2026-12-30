"""What someone who looks for the cause of a problem needs to see: the last log lines, also those from before a
restart, and how much memory and disk is left."""

from __future__ import annotations

import hashlib
import logging
import os
import platform
import shutil
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

LOG = "engine.log"
LOG_BYTES = 1024 * 1024  # and as much again of what came before
LINES = 400
STARTED = time.time()

HERE = Path(__file__).parent
CODE = hashlib.sha256(b"".join(p.read_bytes() for p in sorted(HERE.rglob("*.py")))).hexdigest()[:12]  # shows which version runs


def keep_log(folder: Path) -> None:
    """Write the log to the disk as well, because a crash or a new version takes the output of the server with it."""
    folder.mkdir(parents=True, exist_ok=True)
    h = RotatingFileHandler(folder / LOG, maxBytes=LOG_BYTES, backupCount=1, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    h.addFilter(lambda r: not (r.name == "uvicorn.error" and ("WebSocket" in str(r.msg) or "connection " in str(r.msg))))  # who opened a screen, with their address
    for name in ("", "uvicorn"):  # which does not pass its messages on
        logging.getLogger(name).addHandler(h)
    logging.getLogger(__name__).info("the engine starts, version %s", CODE)


def last_lines(folder: Path, most: int = LINES) -> list[str]:
    lines: list[str] = []
    for name in (f"{LOG}.1", LOG):
        try:
            lines += (folder / name).read_text("utf-8", "replace").splitlines()
        except OSError:
            continue
    return [x[:1000] for x in lines[-most:]]


def _table(path: str) -> dict[str, int]:
    """Megabytes from a file such as /proc/meminfo. Empty where there is none."""
    try:
        rows = (line.split() for line in Path(path).read_text().splitlines())
        return {r[0].rstrip(":"): int(r[1]) // 1024 for r in rows if len(r) == 3 and r[2] == "kB"}
    except OSError:
        return {}


def _size(path: Path) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:  # it was just replaced
                continue
    return total


def machine(folder: Path) -> dict[str, Any]:
    disk, all_, mine = shutil.disk_usage(folder), _table("/proc/meminfo"), _table("/proc/self/status")
    parts = {p.name: round((_size(p) if p.is_dir() else p.stat().st_size) / 1e6, 1) for p in sorted(folder.iterdir())}
    return {
        "code": CODE, "python": platform.python_version(), "up_minutes": round((time.time() - STARTED) / 60),
        "processors": os.cpu_count(), "load": [round(x, 2) for x in os.getloadavg()] if hasattr(os, "getloadavg") else None,
        "memory_mb": {"total": all_.get("MemTotal"), "free": all_.get("MemAvailable"), "engine": mine.get("VmRSS"), "engine_most": mine.get("VmHWM")},
        "disk_mb": {"total": round(disk.total / 1e6), "free": round(disk.free / 1e6), "used_by": parts},
    }
