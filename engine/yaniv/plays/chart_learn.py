"""Reads all stored charts from the first to the last minute, and lets the live model learn from them, in a process of its own.

    python -m yaniv.plays.chart_learn <folder>
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import numpy as np

from . import live_learn
from .chart_bars import Bars, Record


def main() -> None:
    os.nice(10)
    folder = Path(sys.argv[1])
    t0 = time.monotonic()

    def say(step: str, share: float) -> None:
        print(json.dumps({"step": step, "done": round(share * 100), "total": 100, "left": 0.0}), flush=True)

    bars = Bars(folder / "bars")
    if months := bars.months():  # the charts that were stored, also if others are followed now
        with np.load(bars.folder / f"{months[-1]}.npz") as z:
            bars.markets = tuple(z["markets"].tolist())
    n = Record(folder / "read").update(bars, lambda share: say("Reading the charts of all past days", share))
    live = live_learn.update(folder, bars, say)
    print(json.dumps({"result": {"months": n, "live": live, "seconds": round(time.monotonic() - t0)}}), flush=True)


if __name__ == "__main__":
    main()
