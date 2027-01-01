"""The night strategy on past days: buy the stocks that the model likes best at the close, sell them at the next open.

Every year is judged by a model that learned only from the years before it. That is what the lab compares, what the
Test screen shows, and what tonight's choice is made with.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from . import ranker
from .features import Panel, Rows, build, eligible

FIRST = 2019  # the first year that is judged. Three years before it are the least to learn from
MONEY = 10_000  # one share of a stock must fit into its part of this
KEEP = 60  # picks that are written down for each evening
COST = 5e-4  # of the money, for buying in the closing auction and selling in the opening one. Fees are part of it
BRAKE_DAYS = 200
BEST = 2 / 3  # of the stocks that the lab judges a recipe by are bought, the best ones. The fewer, the more each night makes, and the more it swings
LEAST = 10  # stocks that are bought, however little of the money is used
BRAKED = 0.5  # the share of the money that is used while the market is below its average of 200 days


def how_many(stocks: int, share: float) -> int:
    """The stocks that are bought in an evening that uses this share of the money. With less money there are fewer, so
    that one share of each still fits into its part."""
    return max(min(LEAST, stocks), round(stocks * BEST * share))


def brake(close: np.ndarray) -> np.ndarray:
    """How much of the money may be used each evening, from the closes of an index fund up to the day before."""
    out = np.ones(len(close), np.float32)
    total = np.cumsum(np.insert(close.astype(np.float64), 0, 0))
    for t in range(BRAKE_DAYS + 1, len(close)):
        mean = (total[t] - total[t - BRAKE_DAYS]) / BRAKE_DAYS
        out[t] = BRAKED if close[t - 1] < mean else 1.0
    return out


class Past:
    """All evenings since 2016 with what was known and what followed."""

    def __init__(self, load: Callable[[], Panel], fund: Callable[[np.ndarray], np.ndarray], tell: Callable[[float], None] = lambda share: None):
        """`load` gives all prices, and `fund` the closes of an index fund on given days. Loaded here, so that nothing else keeps them in memory."""
        panel = load()
        panel = panel.only(np.flatnonzero(eligible(panel).any(0)))
        self.days = panel.days
        self.names = panel.names
        self.brake = brake(fund(panel.days))
        self.nights = ranker.nights(panel.o, panel.c)
        self.rows: Rows = build(panel, tell=lambda i, n: tell(i / n))
        self.price = panel.raw_c[self.rows.day, self.rows.stock]
        self.made = self.nights[self.rows.day, self.rows.stock]
        self._goals: dict[str, np.ndarray] = {}
        years = self.days.astype("datetime64[Y]").astype(int) + 1970
        self.folds = {int(y): (int(np.flatnonzero(years == y)[0]), int(np.flatnonzero(years == y)[-1]) + 1) for y in np.unique(years) if y >= FIRST}

    def goal(self, kind: str) -> np.ndarray:
        if kind not in self._goals:
            self._goals[kind] = ranker.goal(kind, self.nights, self.rows)
        return self._goals[kind]

    def judge(self, recipe: dict[str, Any], year: int, models: list) -> np.ndarray:
        """Days of the year × KEEP: the rows it likes best and that the money can buy."""
        a, b = self.folds[year]
        part = self.rows.of(a, b)
        s = ranker.score(models, self.rows.x[part], recipe)
        start = self.rows.start[a:b + 1] - part.start
        picks = ranker.best(s, start, KEEP, self.price[part] <= MONEY / recipe["stocks"])
        return np.where(picks >= 0, picks + part.start, -1)

    def returns(self, recipe: dict[str, Any], picks: np.ndarray) -> np.ndarray:
        """What each night made after costs, with the same money in each stock. The brake is left out, because it is the same for all recipes."""
        top = picks[:, :recipe["stocks"]]
        made = np.where(top >= 0, self.made[np.maximum(top, 0)], np.nan)
        known = np.isfinite(made)
        with np.errstate(all="ignore"):
            return np.where(known.sum(1) >= recipe["stocks"] // 2, np.where(known, made, 0).sum(1) / known.sum(1) - COST, np.nan)

    def fit(self, recipe: dict[str, Any], before: int, seed: int) -> list:
        return ranker.fit(self.rows, self.goal(recipe["goal"]), before, recipe, seed)


class Record:
    """What one recipe did on all judged evenings, on disk. New evenings are added with the model of their year."""

    def __init__(self, folder: Path, past: Past, recipe: dict[str, Any]):
        self.folder, self.past, self.recipe = folder, past, recipe

    def update(self, tell: Callable[[float], None] = lambda share: None) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        folds = self.past.folds
        for n, (year, (a, b)) in enumerate(folds.items()):
            days = self.past.days[a:b]
            path = self.folder / f"{year}.npz"
            if path.exists():
                with np.load(path) as z:
                    if len(z["days"]) == len(days) and bool(z["over"]):
                        continue
            models = ranker.load(self.folder, str(year), self.recipe)
            if models is None:
                models = self.past.fit(self.recipe, a, year)
                ranker.save(models, self.folder, str(year))
            self.add(year, self.past.judge(self.recipe, year, models))
            tell((n + 1) / len(folds))

    def add(self, year: int, picks: np.ndarray) -> None:
        p = self.past
        a, b = p.folds[year]
        some = np.maximum(picks, 0)
        tmp = self.folder / f"new-{year}.tmp"
        with open(tmp, "wb") as f:
            np.savez_compressed(
                f, days=p.days[a:b], over=b < len(p.days), made=np.where(picks >= 0, p.made[some], np.nan), price=np.where(picks >= 0, p.price[some], np.nan),
                names=np.where(picks >= 0, p.names[p.rows.stock[some]], ""), returns=p.returns(self.recipe, picks), brake=p.brake[a:b])
        tmp.replace(self.folder / f"{year}.npz")

    def series(self) -> np.ndarray:
        """The nightly returns of all judged evenings, as far as they are known."""
        return read(self.folder)["returns"]


def read(folder: Path) -> dict[str, np.ndarray]:
    """Everything that a record holds, all years in one."""
    parts = []
    for path in sorted(folder.glob("2*.npz")):
        with np.load(path) as z:
            parts.append({k: z[k] for k in ("days", "made", "price", "names", "returns", "brake")})
    return {k: np.concatenate([p[k] for p in parts]) for k in parts[0]} if parts else {}
