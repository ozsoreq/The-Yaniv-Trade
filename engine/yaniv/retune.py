"""`yaniv retune`: refit the signal weights and propose them only if they win on unseen days."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import date
from typing import Any

from . import gates
from .backtest.runner import summarize, t_value
from .backtest.walkforward import Job, _collect, _replay, process_pool
from .market.events import CalendarEvent
from .store.db import weights as weights_table
from .store.files import BarStore
from .store.repo import Repo
from .strategy.fit import fit_like, quality
from .strategy.model import family
from .thresholds import RETUNE_T, RETUNE_TRADES

UNSEEN_DAYS = 20
MIN_TRAIN_DAYS = 40


def retune(repo: Repo, store: BarStore, *, train_days: int = 120, events: Iterable[CalendarEvent] | None = None,
           parallel: int | None = None, progress: Callable[[str], None] = lambda _: None) -> dict[str, Any]:
    """Fit on older days, then replay the last 20 days with both the current and the new weights.

    The result is stored as a proposal that waits for approval, or as rejected. This never touches
    risk limits, and never switches weights by itself.
    """
    days = store.days()
    if len(days) < MIN_TRAIN_DAYS + UNSEEN_DAYS:
        raise ValueError(f"Re-tuning needs at least {MIN_TRAIN_DAYS + UNSEEN_DAYS} stored days; there are {len(days)}.")
    unseen = days[-UNSEEN_DAYS:]
    train = days[:-UNSEEN_DAYS][-train_days:]
    _, settings = repo.settings()
    _, instructions = repo.instructions()
    current, _info = repo.active_weights()
    fees = repo.fees()
    evs = tuple(events if events is not None else repo.events(train[0], unseen[-1]))
    job = Job(str(store.root), tuple(days), settings, instructions, evs)
    with process_pool(parallel) as pool:
        progress(f"Reading signals from {len(train) + len(unseen)} days")
        samples: dict[date, list] = dict(zip([*train, *unseen], pool.map(_collect, [job] * (len(train) + len(unseen)), [*train, *unseen]), strict=True))
        new = fit_like(family(current.table), [s for d in train for s in samples[d]])
        progress(f"Trading the last {UNSEEN_DAYS} days with both sets of weights")
        runs = {name: [pool.submit(_replay, job, d, w.table, fees, 1.0, 10_000.0) for d in unseen] for name, w in (("current", current), ("new", new))}
        replays = {k: [f.result() for f in v] for k, v in runs.items()}
    results = {k: summarize(v, 10_000.0) for k, v in replays.items()}
    held_back = [s for d in unseen for s in samples[d]]
    a = results["new"]
    t = t_value([x.net - y.net for x, y in zip(replays["new"], replays["current"], strict=True)])
    why = (f"Only {a['trades']} trades on those days, and {RETUNE_TRADES} are needed to judge." if a["trades"] < RETUNE_TRADES
           else "The new weights lost money." if a["net"] <= 0
           else f"The advantage could be luck: its score is {t:.1f}, and {RETUNE_T:g} is needed." if t < RETUNE_T else None)
    better = why is None
    metrics = {
        "kind": "fitted", "train_days": train_days, "gate2": gates.lineage(repo, settings, instructions, train_days, family(current.table)),
        "t_value": t, "why_not": why, "current": results["current"], "new": results["new"], "current_version": current.version,
        "fit_quality": quality(held_back, new), "training_signals": sum(len(samples[d]) for d in train),
        "unseen_from": unseen[0].isoformat(), "unseen_to": unseen[-1].isoformat(), "source": store.source(unseen[-1]),
    }
    note = (f"Made ${results['new']['net']:,.2f} on {UNSEEN_DAYS} unseen days, against ${results['current']['net']:,.2f} for the current weights." + (f" {why}" if why else ""))
    v = repo.add_version(weights_table, new.table, note, status="proposed" if better else "rejected", trained_from=train[0], trained_to=train[-1], metrics=metrics)
    repo.audit("engine", "weights proposed" if better else "new weights did not win", {"version": v, "note": note})
    return {"version": v, "better": better, "note": note, "metrics": metrics}
