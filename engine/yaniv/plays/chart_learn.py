"""Reads all stored charts from the first to the last minute, in a process of its own.

    python -m yaniv.plays.chart_learn <folder>
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import numpy as np

from .chart_bars import Bars, Record


def main() -> None:
    os.nice(10)
    folder = Path(sys.argv[1])
    t0 = time.monotonic()

    def say(share: float) -> None:
        spent = time.monotonic() - t0
        print(json.dumps({"step": "Reading the charts of all past days", "done": round(share * 100), "total": 100, "left": spent / share - spent}), flush=True)

    bars = Bars(folder / "bars")
    if months := bars.months():  # the charts that were stored, also if others are followed now
        with np.load(bars.folder / f"{months[-1]}.npz") as z:
            bars.markets = tuple(z["markets"].tolist())
    n = Record(folder / "read").update(bars, say)
    print(json.dumps({"result": {"months": n}}), flush=True)


if __name__ == "__main__":
    main()
