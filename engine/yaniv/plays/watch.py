"""Ideas that looked good on past years, but not clearly enough to trust them with money, not even pretend money.

Each is written down on every new trading day, beside what the night strategy made, and never changed afterwards. Only
days count that nobody had seen when the idea was found. None of this buys or sells anything.

- **cash**: stay out on weak evenings, when the model likes its best stocks less than on four of five evenings of the last two years.
- **vote**: three models that learned three different goals choose the stocks together.
- **fade**: bet against stocks that rose strongly the day before and open still higher. That needs borrowed shares, which are not
  always there, and nobody tells us for free whether they are.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from . import ranker, weights
from .features import Panel, Rows, rolling_mean
from .funds import FUNDS
from .night import KEEP, MONEY, Past

EVENINGS, FIFTH = 500, 0.2
GOALS = ("next", "value", "alpha")
JUMP = 0.10  # a night further than this counts as this much when a model learns from how much was made
SEEN_DAYS, SEEN_LEAST = 120, 60  # nights that say how much a stock moves with the market
STOCKS, CHEAPEST = 1000, 5.0  # the fade: among so many of the most traded stocks, and none below this price
ROSE, HIGHER, MOST = (0.10, 1.0), (0.02, 0.5), 5  # by how much they rose the day before, by how much higher they open, and how many are taken
FADE_COST = 2e-3  # a guess for both orders, with the wide gaps right after the open. Borrowing costs more on top


def value_goal(made: np.ndarray, start: np.ndarray) -> np.ndarray:
    """How much more or less than the middle stock of its night, on a scale that is the same for calm and for wild nights."""
    out = np.full(len(made), np.nan, np.float32)
    for a, b in zip(start[:-1].tolist(), start[1:].tolist(), strict=True):
        y = made[a:b]
        if np.isfinite(y).sum() > 1:
            c = np.clip(y - np.nanmedian(y), -JUMP, JUMP)
            out[a:b] = c / max(float(np.nanstd(c)), 1e-9) / 3.5
    return out


def alpha_goal(nights: np.ndarray, rows: Rows) -> np.ndarray:
    """The place of each stock in its night, without what it only made because the whole market rose or fell. `nights` are from
    the close of each day to the next open."""
    made = nights[rows.day, rows.stock]
    listed = np.zeros(nights.shape, bool)
    listed[rows.day, rows.stock] = True
    ended = np.full(nights.shape, np.nan, np.float32)  # the night that ended on that day, which is known in the evening
    ended[1:] = nights[:-1]
    with np.errstate(all="ignore"):
        n = np.where(listed & np.isfinite(ended), ended, 0)
        market = n.sum(1, keepdims=True) / np.maximum((n != 0).sum(1, keepdims=True), 1)
        m = np.where(np.isfinite(ended), market, np.nan).astype(np.float32)
        mean = lambda x: rolling_mean(x, SEEN_DAYS, SEEN_LEAST)  # noqa: E731
        both = (mean(ended * m) - mean(ended) * mean(m)) / (mean(m * m) - mean(m) ** 2)
    moves = np.clip(0.3 + 0.7 * both, 0, 4)[rows.day, rows.stock]
    moves = np.where(np.isfinite(moves), moves, 1)
    of_night = np.zeros(len(made), np.float32)
    for a, b in zip(rows.start[:-1].tolist(), rows.start[1:].tolist(), strict=True):
        if np.isfinite(made[a:b]).any():
            of_night[a:b] = np.nanmean(made[a:b])
    return ranker.ranked(made - moves * of_night, rows.start)


def fades(p: Panel, first: int) -> dict[int, list[tuple[str, float]]]:
    """For each day from `first` on: the stocks that were sold short at the open and bought back at the close, and what each made."""
    company = ~np.isin(p.names, list(FUNDS))
    out = {}
    with np.errstate(all="ignore"):
        for t in range(max(first, 21), len(p.days)):
            usd = np.where(company, np.nan_to_num(p.raw_c[t - 20:t] * p.v[t - 20:t]).sum(0), 0)
            often = np.zeros(len(usd), bool)
            often[np.argsort(-usd, kind="stable")[:STOCKS]] = True
            rose, higher = p.c[t - 1] / p.c[t - 2] - 1, p.o[t] / p.c[t - 1] - 1
            ok = often & (usd > 0) & (p.raw_c[t - 1] >= CHEAPEST) & (rose >= ROSE[0]) & (rose <= ROSE[1]) & (higher >= HIGHER[0]) & (higher <= HIGHER[1]) & np.isfinite(p.c[t])
            best = sorted(np.flatnonzero(ok).tolist(), key=lambda j: -higher[j])[:MOST]
            out[t] = [(str(p.names[j]), float(1 - p.c[t, j] / p.o[t, j] - FADE_COST)) for j in best]
    return out


class Watch:
    def __init__(self, folder: Path, past: Past, recipe: dict[str, Any], record: Path, name: str):
        """`record` has the models of the night strategy of each year, and `name` is that of its recipe and code."""
        self.file, self.past, self.recipe, self.record = folder / "watch.json", past, recipe, record
        every = folder / "lab" / "watch"
        self.models = every / name
        for old in every.glob("*"):
            if old != self.models:
                shutil.rmtree(old)
        try:
            self.doc = json.loads(self.file.read_text())
        except (OSError, ValueError):
            self.doc = {"began": str(past.days[-1]), "nights": {}, "fades": {}}  # that day is known already, so it starts with the next one

    def _score(self, a: int, b: int, models: list) -> np.ndarray:
        return ranker.score(models, self.past.seen(self.past.rows.of(a, b)), self.recipe)

    def _picks(self, a: int, b: int, score: np.ndarray) -> np.ndarray:
        """Days from a to b × KEEP: the rows that the night strategy would buy with these scores."""
        p = self.past
        part = p.rows.of(a, b)
        start = p.rows.start[a:b + 1] - part.start
        s = weights.joined(score, p.own()[0][part.start - p.first_row:part.stop - p.first_row], start, self.recipe["own"])
        picks = ranker.best(s, start, KEEP, (p.price[part] <= MONEY / self.recipe["stocks"]) & p.company[part])
        return np.where(picks >= 0, picks + part.start, -1)

    def _liked(self, a: int, b: int, models: list) -> np.ndarray:
        """How much the model liked what it would buy on each evening: the average score."""
        s, base = self._score(a, b, models), self.past.rows.start[a]
        picks = self._picks(a, b, s)[:, :self.recipe["stocks"]]
        got = picks >= 0
        return np.where(got, s[np.maximum(picks - base, 0)], 0).sum(1) / np.maximum(got.sum(1), 1)

    def _voted(self, year: int, a: int, b: int, models: list) -> np.ndarray:
        """What the evenings from a to b made with the stocks that three goals choose together."""
        p = self.past
        start = p.rows.start[a:b + 1] - p.rows.start[a]
        total = np.nan_to_num(ranker.ranked(self._score(a, b, models), start))
        for goal in GOALS[1:]:
            more = ranker.load(self.models, f"{goal}-{year}", self.recipe)
            if more is None:
                g = value_goal(p.nights[p.rows.day, p.rows.stock], p.rows.start) if goal == "value" else alpha_goal(p.nights, p.rows)
                more = ranker.fit(p.rows, g, p.folds[year][0], {**self.recipe, "goal": "next"}, year)
                ranker.save(more, self.models, f"{goal}-{year}")
            total += np.nan_to_num(ranker.ranked(self._score(a, b, more), start))
        return p.returns(self.recipe, self._picks(a, b, total))

    def update(self, panel: Callable[[], Panel]) -> None:
        """Write down every day since it began whose result is known. What was written before stays as it is."""
        p, first = self.past, min((a for a, _ in self.past.folds.values()), default=0)
        for year, (a, b) in p.folds.items():
            new = [t for t in range(a, b - 1) if str(p.days[t]) > self.doc["began"] and str(p.days[t]) not in self.doc["nights"]]  # the last evening has no next open yet
            if not new or (models := ranker.load(self.record, str(year), self.recipe)) is None:
                continue
            a, b = new[0], new[-1] + 1
            made, vote = p.returns(self.recipe, self._picks(a, b, self._score(a, b, models))), self._voted(year, a, b, models)
            since = max(first, a - EVENINGS)
            liked = self._liked(since, b, models)
            for t in new:
                if np.isfinite(made[t - a]) and np.isfinite(vote[t - a]):
                    before = liked[max(0, t - since - EVENINGS):t - since]
                    weak = len(before) > 20 and bool(liked[t - since] < np.quantile(before, FIFTH))
                    self.doc["nights"][str(p.days[t])] = {"made": round(float(made[t - a]), 6), "vote": round(float(vote[t - a]), 6), "weak": weak}
        prices = panel()
        for t, rows in fades(prices, int(np.searchsorted(prices.days, np.datetime64(self.doc["began"]), side="right"))).items():
            self.doc["fades"].setdefault(str(prices.days[t]), [[n, round(x, 6)] for n, x in rows])
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.doc))
        tmp.replace(self.file)

    def report(self) -> dict[str, Any]:
        """Each idea beside what the night strategy made on the same nights, in percent of the money that worked."""
        nights, days = list(self.doc["nights"].values()), list(self.doc["fades"].values())
        shorts = [x for rows in days for _, x in rows]
        return {"began": self.doc["began"], "nights": len(nights), "made": _sum([n["made"] for n in nights]), "vote": _sum([n["vote"] for n in nights]),
                "weak": sum(n["weak"] for n in nights), "cash": _sum([0.0 if n["weak"] else n["made"] for n in nights]),
                "days": len(days), "fades": len(shorts), "fade_each": round(sum(shorts) / len(shorts) * 100, 3) if shorts else None}


def _sum(xs: list[float]) -> float:
    """What came out of them one after the other, in percent."""
    return round((float(np.prod([1 + x for x in xs])) - 1) * 100, 2)
