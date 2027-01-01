"""The learning of the live model, and what it did on every past day.

Every past year is decided by models that learned only from the days before it. At the start of each month the models
for it learn from all days until then.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from ..clock import next_trading_day
from . import live_model
from .chart_bars import SINCE, Bars, Record, days_before
from .live_model import (
    CLOCKS,
    HISTORY,
    MINUTES,
    Before,
    expected,
    fit,
    goal,
    load,
    marks,
    name_for,
    past_day,
    save,
)

THREADS = min(4, os.cpu_count() or 1)
Tell = Callable[[str, float], None]


@dataclass
class Days:
    """Past days with what was known at each look and what followed."""

    days: np.ndarray
    opens: np.ndarray  # days × markets × minutes
    usual: np.ndarray  # days × markets
    facts: list[np.ndarray]  # for each clock: days × markets × looks × facts
    made: list[np.ndarray]


def read(bars: Bars, first: str, tell: Tell = lambda step, share: None) -> Days:
    """All days from this month on."""
    months = [m for m in bars.months() if m >= first]
    before, markets = Before(bars.markets), len(bars.markets)
    warm = days_before(bars.days_of(months[0])[0], HISTORY) if months else []
    for month in sorted({f"{d:%Y-%m}" for d in warm}):
        for _, x in bars.arrays(month, set(warm)):
            before.add(x)
    n = sum(len(bars.days_of(m)) for m in months)
    at = [marks(c) for c in CLOCKS]
    out = Days(np.zeros(n, "datetime64[D]"), np.zeros((n, markets, MINUTES), np.float32), np.zeros((n, markets), np.float32),
               [np.zeros((n, markets, len(a), len(live_model.NAMES)), np.float32) for a in at], [np.zeros((n, markets, len(a)), np.float32) for a in at])
    i = 0
    for k, month in enumerate(months):
        for d, x in bars.arrays(month):
            out.days[i], out.opens[i], out.usual[i] = np.datetime64(d), x[:, :, 0], before.usual
            for c, a in enumerate(at):
                out.facts[c][i], out.made[c][i] = before.facts(x, a), goal(x, before.usual, a)
            before.add(x)
            i += 1
        tell("Looking at every minute of the charts", (k + 1) / len(months))
    return out


class LiveRecord(Record):
    """What the live model did on every past day, one file for each month."""

    def code(self) -> str:
        return live_model.CODE

    def write(self, x: Days, models: Path, markets: tuple[str, ...], tell: Tell = lambda step, share: None) -> int:
        """Every month that is new or has grown."""
        self.folder.mkdir(parents=True, exist_ok=True)
        months = x.days.astype("datetime64[M]").astype(str)
        todo, done, now = [m for m in np.unique(months).tolist() if m >= f"{SINCE:%Y-%m}"], 0, (None, None)
        for k, month in enumerate(todo):
            use = np.flatnonzero(months == month)
            old = self._read(month)
            if (old and len(old["days"]) == len(use)) or not (name := name_for(models, month)):
                continue
            if now[0] != name:
                now = name, load(models, name)
            says = [expected(now[1][c], x.facts[c][use]) * x.usual[use][:, :, None] for c in range(len(CLOCKS))]
            days = x.days[use].tolist()
            trades = [[d.isoformat(), *t.row()] for i, d in enumerate(days) for t in sorted(past_day(markets, x.opens[use[i]], [s[i] for s in says]), key=lambda t: t.enter)]
            tmp = self.folder / f"new-{month}.tmp"
            tmp.write_text(json.dumps({"code": self.code(), "days": [d.isoformat() for d in days], "trades": trades}))
            tmp.replace(self._file(month))
            done += 1
            tell("Trying the live model on past days", (k + 1) / len(todo))
        return done


def wanted(newest: date) -> list[str]:
    """The months before which models learn: each January of the years that are shown, and the month of the next trading day."""
    now = next_trading_day(newest)
    return sorted({*(f"{y}-01" for y in range(SINCE.year, now.year + 1)), f"{now:%Y-%m}"})


def update(folder: Path, bars: Bars, tell: Tell = lambda step, share: None) -> dict[str, Any]:
    """Learn what has to be learned and write down the new days."""
    months, newest = bars.months(), bars.newest()
    if not newest or months[0] > f"{bars.first:%Y-%m}":  # what learns from a part of the past would stay
        return {"learned": [], "months": 0}
    models, record = folder / "models", LiveRecord(folder / "live")
    there = live_model.names(models)
    missing = [n for n in wanted(newest) if n not in there and n > months[0]]
    first = months[0] if missing else max(months[-1], f"{SINCE:%Y-%m}")
    if not missing:  # a month that was not finished yet, or was read by another code
        first = min((m for m in months if m >= f"{SINCE:%Y-%m}" and len((record._read(m) or {"days": ()})["days"]) != len(bars.days_of(m))), default="")
        if not first:
            return {"learned": [], "months": 0}
    x = read(bars, first, tell)
    learned = []
    for k, name in enumerate(missing):
        past = x.days < np.datetime64(f"{name}-01")
        if sum(int(np.isfinite(m[past]).sum()) for m in x.made) < live_model.LEAST:
            continue
        save(models, name, [fit(x.facts[c][past], x.made[c][past], THREADS) for c in range(len(CLOCKS))])
        learned.append(name)
        tell("Teaching the live model year after year", (k + 1) / len(missing))
    for old in models.iterdir() if models.exists() else ():
        if old.name != live_model.CODE:
            for f in old.iterdir():
                f.unlink()
            old.rmdir()
    return {"learned": learned, "months": record.write(x, models, bars.markets, tell)}
