"""Would holding strong stocks for weeks have made money, on ten years of daily prices?

    python -m yaniv.slow_search <folder>

Each rule looks at the prices after a close and trades at the next open:

- fund:    holds an index fund of the S&P 500 all the time. This is what every other rule has to beat
- all:     holds the hundred most traded stocks evenly
- best10:  of those hundred, the ten that rose most over the past year, without the last month
- best20:  the same with twenty
- learned: the ten that a model likes best, which learned only from earlier years

Each also runs with a brake: half is sold while the fund is clearly below its average of 200 days.

Stocks are picked again every 21 trading days. The day on which that starts changes the result by luck, so everything
is run from four start days and averaged. The hundred are chosen by what was known then, from a list with companies that
have disappeared or shrunk since. Without those, the past looks better than it was.
"""

from __future__ import annotations

import json
import os
import sys
import warnings
from pathlib import Path
from typing import Any

import numpy as np

from .backtest.runner import t_value

VERSION = 1  # change it when a result of before no longer compares
FUND = "SPY"
MOST_TRADED = 100
TRADED_DAYS = 60  # how far back "most traded" looks
YEAR, MONTH = 252, 21
STARTS = (0, 5, 10, 15)
COST_BPS = 5.0  # for each purchase and each sale. Ours cost about 2, but these trades fill at the open
BRAKE_DAYS, BRAKE_BAND, BRAKED = 200, 0.02, 0.5
LEARN_DAYS = 2 * YEAR  # before the model picks anything
LEARN_EVERY = 5
AHEAD = 21
RULES = ("fund", "all", "best10", "best20", "learned")
PICKED = ("best10", "best20", "learned")
FLATTERED = 7.0  # points a year that a list of today's stocks can add. Measured by others for this kind of rule
CLEAR = 2.0  # points a year that a rule must be ahead when the companies that are gone are in the list
ENOUGH_GONE = 0.75
NEEDED_T = 2.0
WRONG = 2.0  # a price that triples overnight is an error in the data
SHAPE = {"max_depth": 3, "eta": 0.05, "min_child_weight": 200, "subsample": 0.7, "lambda": 20.0, "objective": "reg:squarederror", "base_score": 0.0, "tree_method": "hist", "max_bin": 64, "seed": 7, "nthread": 2}
ROUNDS = 120


class Prices:
    """Opening and closing prices, adjusted for splits and dividends. Every row is a day, every column a stock."""

    def __init__(self, x: np.ndarray, symbols: list[str], failed: list[str]):
        self.symbols = symbols
        self.open, self.close, volume = (x[k].astype(np.float64) for k in range(3))
        self.days, self.n = self.close.shape
        self.real = np.isfinite(self.close)
        self.last = self.close.copy()  # the newest known price
        for t in range(1, self.days):
            self.last[t] = np.where(self.real[t], self.close[t], self.last[t - 1])
        self.night, self.day = np.zeros_like(self.last), np.zeros_like(self.last)
        both = np.isfinite(self.open[1:]) & self.real[1:] & np.isfinite(self.last[:-1])
        self.night[1:] = np.where(both, self.open[1:] / self.last[:-1] - 1, 0)
        self.night[self.night > WRONG] = 0
        self.day = np.where(np.isfinite(self.open) & self.real, self.close / self.open - 1, 0)
        for s in failed:  # its shares became worthless, or nearly
            i = symbols.index(s)
            if self.real[:, i].any() and (end := int(np.flatnonzero(self.real[:, i])[-1])) < self.days - 1:
                self.night[end + 1, i] = -1
        usd = np.nancumsum(self.close * volume, axis=0)
        self.traded = usd - np.concatenate([np.zeros((TRADED_DAYS, self.n)), usd[:-TRADED_DAYS]])
        self.fund = symbols.index(FUND)
        f = self.last[:, self.fund]
        total = np.cumsum(np.r_[0, f])
        self.start = YEAR + 1
        self.calm = np.ones(self.days, bool)
        for t in range(BRAKE_DAYS, self.days):
            mean = (total[t + 1] - total[t + 1 - BRAKE_DAYS]) / BRAKE_DAYS
            self.calm[t] = f[t] > mean * (1 - BRAKE_BAND) if self.calm[t - 1] else f[t] > mean * (1 + BRAKE_BAND)

    def pool(self, t: int, only: np.ndarray | None = None) -> np.ndarray:
        """The most traded stocks as of day `t` that have a year of prices."""
        ok = self.real[t] & np.isfinite(self.last[t - YEAR])
        ok[self.fund] = False
        if only is not None:
            ok &= only
        best = np.argsort(-np.where(ok, self.traded[t], -1), kind="stable")[:MOST_TRADED]
        return best[ok[best]]

    def rise(self, t: int) -> np.ndarray:
        return self.last[t - MONTH] / self.last[t - YEAR] - 1


def trade(p: Prices, choose: Any, brake: bool, start: int, first: int) -> tuple[np.ndarray, float]:
    """The result of each day from `first` on, and how much of the money is traded in an average month."""
    w, out = np.zeros(p.n), np.zeros(p.days)
    plan: np.ndarray | None = None
    held: np.ndarray | None = None
    moved = 0.0
    for t in range(first, p.days):
        night = w * p.night[t]
        a = 1 + night.sum()
        w = (w + night) / a
        cost = 0.0
        if plan is not None:
            size = float(np.abs(plan - w).sum())
            cost, moved, w, plan = size * COST_BPS / 1e4, moved + size, plan, None
        day = w * p.day[t]
        b = 1 + day.sum()
        w = (w + day) / b
        out[t] = a * (1 - cost) * b - 1
        due = held is None or (t - first - start) % MONTH == 0
        if due:
            held = choose(t)
        if due or (brake and p.calm[t] != p.calm[t - 1]):
            assert held is not None
            plan = held * (BRAKED if brake and not p.calm[t] else 1.0)
            if np.abs(plan - w).sum() < 1e-3:
                plan = None  # it already holds this
    return out[first + 1:], moved / 2 / max((p.days - first) / MONTH, 1)


def evenly(p: Prices, stocks: np.ndarray) -> np.ndarray:
    w = np.zeros(p.n)
    w[stocks] = 1 / max(1, len(stocks))
    return w


def rising(p: Prices, k: int, only: np.ndarray | None = None) -> Any:
    def choose(t: int) -> np.ndarray:
        pool = p.pool(t, only)
        return evenly(p, pool[np.argsort(-p.rise(t)[pool], kind="stable")[:k]])
    return choose


def learned(p: Prices, k: int) -> tuple[Any, int]:
    """Picks what a model likes best. Every year it learns again, only from moves that were over by then."""
    import xgboost as xgb

    step = np.zeros_like(p.last)
    step[1:] = np.log(p.last[1:] / p.last[:-1])
    square = np.nancumsum(step**2, axis=0)

    def known(t: int, i: np.ndarray) -> np.ndarray:
        wild = np.sqrt((square[t, i] - square[t - 60, i]) / 60) + 1e-4
        def back(a: int, b: int = 0) -> np.ndarray:
            return np.log(p.last[t - b, i] / p.last[t - a, i]) / (wild * (a - b)**0.5)
        high = np.nanmax(p.last[t - YEAR:t + 1, i], axis=0)
        month = np.log(p.last[t, i] / p.last[t - MONTH, i])
        return np.stack([back(1), back(5), back(21), back(63), back(126, 21), back(252, 21), np.log(p.last[t, i] / high) / wild, wild, month - month.mean(), np.full(len(i), month.mean())], 1)

    first = YEAR + LEARN_DAYS
    models: dict[int, Any] = {}
    rows = {t: p.pool(t) for t in range(YEAR + 1, p.days - AHEAD, LEARN_EVERY)}
    for at in range(first, p.days, YEAR):
        x, y = [], []
        for t, i in rows.items():
            if t + AHEAD < at and len(i) > 10:
                move = p.last[t + AHEAD, i] / p.last[t, i]
                x.append(known(t, i))
                y.append(np.argsort(np.argsort(move)) / (len(i) - 1) - 0.5)  # its place among the others
        if x:
            models[at] = xgb.train(SHAPE, xgb.DMatrix(np.concatenate(x), label=np.concatenate(y)), ROUNDS)

    def choose(t: int) -> np.ndarray:
        pool = p.pool(t)
        m = models[max(a for a in models if a <= t)]
        return evenly(p, pool[np.argsort(-m.predict(xgb.DMatrix(known(t, pool))), kind="stable")[:k]])
    return choose, first


def a_year(r: np.ndarray) -> float:
    return round((float(np.prod(1 + r)) ** (YEAR / max(len(r), 1)) - 1) * 100, 1)


def worst_fall(r: np.ndarray) -> float:
    e = np.cumprod(np.r_[1, 1 + r])
    return round(float((e / np.maximum.accumulate(e) - 1).min()) * 100, 1)


def halves(r: np.ndarray) -> list[np.ndarray]:
    return [r[:len(r) // 2], r[len(r) // 2:]]


def months(r: np.ndarray) -> np.ndarray:
    n = len(r) // MONTH
    return np.log1p(r[len(r) - n * MONTH:]).reshape(n, MONTH).sum(1)


def judge(r: np.ndarray, against: list[np.ndarray], clear: float) -> dict[str, Any]:
    """How far a rule was ahead of the others, in points a year, and whether that counts."""
    ahead = [round(a_year(r) - a_year(x), 1) for x in against]
    parts = [round(a_year(a) - a_year(b), 1) for x in against for a, b in zip(halves(r), halves(x), strict=True)]
    score = min(t_value((months(r) - months(x)).tolist()) for x in against)
    good = min(ahead) >= clear and min(parts) > 0
    return {"ahead_of_fund": ahead[0], "ahead_of_all": ahead[1], "worst_half": min(parts), "score": score, "verdict": "pays" if good and score >= NEEDED_T else "maybe" if good else "no"}


def study(job: dict[str, Any], say: Any = lambda **_: None) -> dict[str, Any]:
    with warnings.catch_warnings(), np.errstate(all="ignore"):
        warnings.simplefilter("ignore", RuntimeWarning)
        return _study(job, say)


def _study(job: dict[str, Any], say: Any) -> dict[str, Any]:
    with np.load(job["prices"]) as z:
        days, symbols = z["days"].tolist(), z["symbols"].tolist()
        p = Prices(z["x"], symbols, [s for s in job["failed"] if s in symbols])
    model, late = learned(p, 10)
    say(step="Trying rules on ten years of prices", done=1, total=len(RULES) + 1, left=0)
    fund = np.zeros(p.n)
    fund[p.fund] = 1
    choose = {"fund": lambda t: fund, "all": lambda t: evenly(p, p.pool(t)), "best10": rising(p, 10), "best20": rising(p, 20), "learned": model}
    gone, found = len(job["gone"]), sum(s in symbols for s in job["gone"])
    clear = CLEAR if gone and found >= ENOUGH_GONE * gone else FLATTERED
    year = np.array([int(d[:4]) for d in days])
    ran: dict[tuple[str, bool], np.ndarray] = {}
    out: dict[str, Any] = {}
    for n, rule in enumerate(RULES):
        out[rule] = {}
        first = late if rule == "learned" else p.start
        for brake in (False, True):
            each, moved = zip(*(trade(p, choose[rule], brake, s, first) for s in STARTS), strict=True)
            r = ran[rule, brake] = np.mean(each, axis=0)
            when = year[-len(r):]
            out[rule]["brake" if brake else "plain"] = {
                "year_pct": a_year(r), "worst_fall_pct": worst_fall(r), "halves": [a_year(x) for x in halves(r)], "range": [min(map(a_year, each)), max(map(a_year, each))],
                "by_year": {str(y): round((float(np.prod(1 + r[when == y])) - 1) * 100, 1) for y in np.unique(when).tolist()}, "traded_pct": round(float(np.mean(moved)) * 100),
                **(judge(r, [ran["fund", brake][-len(r):], ran["all", brake][-len(r):]], clear) if rule in PICKED else {}),
            }
        say(step="Trying rules on ten years of prices", done=n + 2, total=len(RULES) + 1, left=0)
    today = np.array([s not in job["gone"] and s not in job["shrunk"] for s in symbols])
    flattered = np.mean([trade(p, rising(p, 10, today), False, s, p.start)[0] for s in STARTS], axis=0)
    t = p.days - 1
    now = rising(p, 10)(t)
    pool = p.pool(t)
    rise = p.rise(t)
    return {
        "version": VERSION, "source": job["source"], "from": days[p.start], "to": days[-1], "newest": days[-1], "learned_from": days[late], "halves_at": days[p.start + 1 + (p.days - p.start - 1) // 2],
        "stocks": int(p.real.any(0).sum()) - 1, "most_traded": MOST_TRADED, "gone": gone, "gone_found": found, "clear": clear, "cost_bps": COST_BPS, "needs_score": NEEDED_T, "rules": out,
        "flattered_pct": a_year(flattered), "now": {"picks": [{"symbol": symbols[i], "rise_pct": round(float(rise[i]) * 100)} for i in sorted(np.flatnonzero(now), key=lambda i: -rise[i])], "of": len(pool), "calm": bool(p.calm[t])},
    }


def main() -> None:
    os.nice(10)

    def say(**m: Any) -> None:
        print(json.dumps(m), flush=True)

    say(result=study(json.loads((Path(sys.argv[1]) / "job.json").read_text()), say))


if __name__ == "__main__":
    main()
