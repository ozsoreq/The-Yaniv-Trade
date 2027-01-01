"""The night strategy on past days: buy the stocks that the model likes best at the close, sell them at the next open.

Every year is judged by a model that learned only from the years before it. That is what the lab compares, what the
Test screen shows, and what tonight's choice is made with.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from . import ranker, weights
from .features import WRONG, Panel, Rows, build, eligible, traded
from .funds import FUNDS, copies
from .moments import Moments

FIRST = 2019  # the first year that is judged. Three years before it are the least to learn from
MONEY = 10_000  # one share of a stock must fit into its part of this
KEEP = 60  # picks that are written down for each evening
COST = 5e-4  # of the money, for buying in the closing auction and selling in the opening one. Fees are part of it
BRAKE_DAYS = 200
BEST = 2 / 3  # of the stocks that the lab judges a recipe by are bought, the best ones. The fewer, the more each night makes, and the more it swings
LEAST = 10  # stocks that are bought, however little of the money is used
FELL = 0.2  # a stock that fell this much on its last day is lost when it never opens again. Otherwise it was taken over or got another name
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


def outcomes(o: np.ndarray, c: np.ndarray, auction: np.ndarray) -> np.ndarray:
    """Days × stocks: what a stock that was bought at the close made when it was sold in the next opening auction there was.
    Nothing is left out: a crash counts in full, a jump that may be an error only up to a limit, and a company that failed
    overnight is a total loss. Unknown only for the last day. `auction` is the price of the auction as a share of `o`."""
    out, later = np.full(c.shape, np.nan, np.float32), np.full(c.shape[1], np.nan, np.float32)
    with np.errstate(all="ignore"):
        for t in range(len(c) - 2, -1, -1):
            later = np.where(np.isfinite(o[t + 1]), o[t + 1] * auction[t + 1], later)
            fell = c[t] / c[t - 1] - 1 <= -FELL if t else np.zeros(c.shape[1], bool)
            out[t] = np.where(np.isfinite(c[t]), np.where(np.isfinite(later), later / c[t] - 1, np.where(fell, -1, 0)), np.nan)
    return np.minimum(out, WRONG)


class Past:
    """All evenings since 2016 with what was known and what followed."""

    def __init__(self, load: Callable[[], Panel], fund: Callable[[np.ndarray], np.ndarray], tell: Callable[[float], None] = lambda share: None, moments: Moments | None = None):
        """`load` gives all prices, those of funds too, and `fund` the closes of an index fund on given days. Loaded here, so that nothing else keeps them in memory."""
        panel = load()
        years = panel.days.astype("datetime64[Y]").astype(int) + 1970
        self.folds = {int(y): (int(np.flatnonzero(years == y)[0]), int(np.flatnonzero(years == y)[-1]) + 1) for y in np.unique(years) if y >= FIRST}
        first = min((a for a, _ in self.folds.values()), default=len(years))
        company = np.flatnonzero(~np.isin(panel.names, list(FUNDS)))
        ranked = np.zeros(panel.c.shape, bool)
        ranked[:, company] = eligible(panel.only(company))
        use = np.flatnonzero(ranked.any(0))
        same = copies(panel.c, traded(panel), ranked, first)[:, use]
        panel = panel.only(use)
        self.days = panel.days
        self.names = panel.names
        self.brake = brake(fund(panel.days))
        late, auction = moments.read(panel.days, panel.names) if moments else (np.ones(panel.c.shape, np.float32), np.ones(panel.c.shape, np.float32))
        self.nights = ranker.nights(panel.o, panel.c)
        # It learns from closing prices, but the past evenings are judged as they were: with the prices of a quarter to four
        self.rows: Rows = build(panel, tell=lambda i, n: tell(i / n / 2))
        seen = build(panel, panel.c * late, first, lambda i, n: tell(0.5 + i / n / 2))
        self._seen, self._from = seen.x, int(self.rows.start[first]) if self.folds else len(self.rows.day)
        assert len(seen.day) == len(self.rows.day) - self._from
        at = self.rows.day, self.rows.stock
        self.price = (panel.raw_c * late)[at]
        self.close = panel.raw_c[at]
        self.company = ~same[at]
        self.made = outcomes(panel.o, panel.c, auction)[at]
        self._goals: dict[str, np.ndarray] = {}
        self._own: tuple[np.ndarray, np.ndarray] | None = None

    def goal(self, kind: str) -> np.ndarray:
        if kind not in self._goals:
            self._goals[kind] = ranker.goal(kind, self.nights, self.rows)
        return self._goals[kind]

    @property
    def first_row(self) -> int:
        """The first row that is judged."""
        return self._from

    def seen(self, part: slice) -> np.ndarray:
        """What was known about these judged rows when the choice was made."""
        return self._seen[part.start - self._from:part.stop - self._from]

    def own(self, tell: Callable[[float], None] = lambda share: None) -> tuple[np.ndarray, np.ndarray]:
        """What the own weights of each stock say about the judged rows, and the newest weights. The same for all recipes."""
        if self._own is None:
            first = min((a for a, _ in self.folds.values()), default=len(self.days))
            self._own = weights.learn(self.rows, self.goal("next"), first, self._seen, len(self.names), tell)
        return self._own

    def judge(self, recipe: dict[str, Any], year: int, models: list) -> np.ndarray:
        """Days of the year × KEEP: the rows it likes best and that the money can buy."""
        a, b = self.folds[year]
        part = self.rows.of(a, b)
        here = slice(part.start - self._from, part.stop - self._from)
        start = self.rows.start[a:b + 1] - part.start
        s = weights.joined(ranker.score(models, self.seen(part), recipe), self.own()[0][here], start, recipe["own"])
        picks = ranker.best(s, start, KEEP, (self.price[part] <= MONEY / recipe["stocks"]) & self.company[part])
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
                f, days=p.days[a:b], over=b < len(p.days), made=np.where(picks >= 0, p.made[some], np.nan), price=np.where(picks >= 0, p.close[some], np.nan),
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
