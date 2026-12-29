"""The phase 2 test: fit on the past, trade the following weeks, move forward, repeat.

Every traded day comes after all days its weights were fitted on. The last `holdout` days are also
kept apart from choosing settings: they are only replayed when the gate is evaluated, and each look is
written down.
"""

from __future__ import annotations

import multiprocessing
import os
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import date
from typing import Any

from ..costs import TRADING_DAYS_PER_MONTH, FeeTable
from ..market.events import CalendarEvent
from ..store.files import BarStore
from ..strategy.fit import Sample, collect_day, fit_like
from ..strategy.model import Weights
from ..thresholds import (
    GATE_TRADES,
    GATE_UNSEEN_DAYS,
    MAX_COMBINATIONS,
    SAME_DECISIONS,
    UNSEEN_T,
    UNSEEN_TRADES,
)
from .runner import DayResult, run_day, summarize, t_value


@dataclass(frozen=True)
class Job:
    root: str
    days: tuple[date, ...]
    settings: dict
    instructions: dict
    events: tuple[CalendarEvent, ...]


def _collect(job: Job, day: date) -> list[Sample]:
    store = BarStore(job.root)
    return collect_day(day, store.load(day), store.profiles_before(day, list(job.days)), job.settings,
                       job.instructions, job.events)


def _replay(job: Job, day: date, table: dict, fees: dict, stress: float, cash: float) -> DayResult:
    store = BarStore(job.root)
    return run_day(day, store.load(day), store.profiles_before(day, list(job.days)), job.settings, job.instructions,
                   Weights(table), FeeTable(fees, stress=stress), job.events, cash)


def workers() -> int:
    return max(1, min((os.cpu_count() or 2) - 1, 12))


def process_pool(n: int | None = None) -> ProcessPoolExecutor:
    """Fresh processes, because copying one that has threads (the recorder, the API) can lock up."""
    return ProcessPoolExecutor(n or workers(), mp_context=multiprocessing.get_context("spawn"))


def walk_forward(store: BarStore, days: list[date], settings: dict, instructions: dict, fees: dict,
                 events: list[CalendarEvent], *, train: int = 120, step: int = 20, cash: float = 10_000.0,
                 stresses: tuple[float, ...] = (1.0, 2.0), holdout: int = GATE_UNSEEN_DAYS, model: str = "ridge",
                 progress: Callable[[str], None] = lambda _: None) -> dict[float, list[DayResult]]:
    """Out-of-sample day results for each cost level.

    Weights are refitted every `step` days on the days before, but never on the last `holdout` days,
    so those stay completely untouched. `model` is the kind that is fitted, the one that will trade. Each day starts from the same money. That keeps days
    independent, so they can run in parallel.
    """
    if len(days) <= train:
        raise ValueError(f"Need more than {train} days to learn from; have {len(days)}.")
    job = Job(str(store.root), tuple(store.days()), settings, instructions, tuple(events))
    out: dict[float, list[DayResult]] = {s: [] for s in stresses}
    with process_pool() as pool:
        progress(f"Reading signals from {len(days)} days")
        samples = dict(zip(days, pool.map(_collect, [job] * len(days), days, chunksize=2), strict=True))
        plans = []
        for a in range(train, len(days), step):
            if a == train or a <= len(days) - holdout:
                w = fit_like(model, [x for d in days[a - train:a] for x in samples[d]])
            plans += [(d, w.table) for d in days[a:a + step]]
        for stress in stresses:
            progress(f"Trading {len(plans)} unseen days at {stress:g}× costs")
            futures = [pool.submit(_replay, job, d, t, fees, stress, cash) for d, t in plans]
            out[stress] = [f.result() for f in futures]
    return out


def final_weights(store: BarStore, days: list[date], settings: dict, instructions: dict, events: list[CalendarEvent],
                  train: int, model: str = "ridge") -> tuple[Weights, date, date]:
    """The weights that go live: made like every other stretch of the test, on the newest `train` days."""
    job = Job(str(store.root), tuple(store.days()), settings, instructions, tuple(events))
    last = days[-train:]
    with process_pool() as pool:
        samples = pool.map(_collect, [job] * len(last), last, chunksize=2)
        return fit_like(model, [x for day in samples for x in day]), last[0], last[-1]


def evaluate_gate(results: dict[float, list[DayResult]], fees: dict, *, start_money: float, source: str,
                  combinations: int, holdout: int = GATE_UNSEEN_DAYS, calendar: str | None = None) -> dict[str, Any]:
    """Check the phase 2 gate. The unseen days are the last `holdout` ones. `source` names every source used,
    and `calendar` says what is missing from the calendar of news and earnings, if anything."""
    normal, doubled = results[1.0], results[2.0]
    allsum = summarize(normal, start_money)
    held, held2 = summarize(normal[-holdout:], start_money), summarize(doubled[-holdout:], start_money)
    months = len(normal[-holdout:]) / TRADING_DAYS_PER_MONTH
    running = FeeTable(fees).running_monthly() * months
    t = t_value([d.net for d in normal[-holdout:]])
    checks = [
        _check("Real market data on every day", not {"synthetic", "unknown"} & set(source.split(", ")), f"source: {source}"),
        _check("News and earnings dates known for every day", not calendar, calendar or "none missing"),
        _check(f"At least {GATE_TRADES} trades", allsum["trades"] >= GATE_TRADES, f"{allsum['trades']} trades"),
        _check(f"At least {GATE_UNSEEN_DAYS} days never used for tuning", held["days"] >= GATE_UNSEEN_DAYS, f"{held['days']} days"),
        _check(f"At least {UNSEEN_TRADES} trades on those days", held["trades"] >= UNSEEN_TRADES, f"{held['trades']} trades"),
        _check("Profit after costs on those days", held["net"] > 0, f"${held['net']:,.2f}"),
        _check("That profit is too steady to be luck", t >= UNSEEN_T, f"score {t:.1f}, needs {UNSEEN_T:g}"),
        _check("That profit covers the running cost", held["net"] > running, f"${held['net']:,.2f} against ${running:,.2f}"),
        _check("No loss when the same trades cost double", held2["net"] >= 0 and held2["trades"] >= max(1, SAME_DECISIONS * held["trades"]),
               f"${held2['net']:,.2f} on {held2['trades']} trades"),
        _check(f"No more than {MAX_COMBINATIONS} setting combinations tried", combinations <= MAX_COMBINATIONS, f"{combinations} tried"),
    ]
    return {"passed": all(c["ok"] for c in checks), "checks": checks, "all_unseen": allsum, "holdout": held,
            "holdout_doubled": held2, "t_value": t, "source": source,
            "days": [{"day": d.day.isoformat(), "net": round(d.net, 2), "trades": len(d.trades)} for d in normal]}


def _check(name: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}
