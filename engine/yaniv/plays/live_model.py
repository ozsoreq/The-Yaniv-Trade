"""The live model: a model that decides by day, over and over, in all 27 markets.

Every half hour it says for each market what it expects of the next hour. It buys those of which it expects clearly more
than the trade costs, keeps them while it expects any rise, and sells all of them before the close. There are three of
these clocks, ten minutes apart, each with a model and a third of the money of its own. So it decides every ten minutes.

What it knows is measured in the usual move of each market in a day, and comes from prices and volume up to that minute.
The same code makes it for the learning, for a test of past days and for Mock. It only buys.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from .charts import END, EVERY, MINUTES, RANGE_DAYS, SPLIT, Trade
from .minutes import loss

LIVE = "live"  # under what its days and trades are saved
CLOCKS = (0, 10, 20)  # minutes after the full and the half hour
EACH = 4  # markets at most that each clock holds
PLACES = EACH * len(CLOCKS)  # equal parts of the money
LAST = 344  # the last minute after which it looks
AHEAD = 60  # minutes that it looks ahead
TIMES = 2.0  # × what buying and selling costs: so much it has to expect before it buys
HISTORY = 20  # days before that it needs
SEEDS = 3  # models for each clock, whose average counts. They only differ in the days and the facts that each of them saw
ROUNDS = 150
SHAPE: dict[str, Any] = {"eta": 0.03, "max_depth": 4, "min_child_weight": 2000, "subsample": 0.5, "colsample_bytree": 0.4, "lambda": 50.0, "base_score": 0.0,
                         "objective": "reg:squarederror", "tree_method": "hist", "max_bin": 128}
MOST = 1.4  # usual days: a move further than this counts as this much when it learns
LEAST = 20_000  # hours that it must have seen before it says anything
ODD = 0.3  # a day on which a price moved this much is not learned from
GUIDE = "SPY"
CODE = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]
OWN = ("since_close", "since_open", "gap", "from_average", "from_average_of_6_days", "from_high", "from_low", "range", "busy", "last10", "last30", "last60", "last120", "lean", "lean_of_all", "usual",
       "day_before", "4_days", "19_days")
SHARED = ("since_close", "since_open", "last30", "last60")  # also of the S&P 500 fund, of the average market, and compared with that
NAMES = (*OWN, *(f"{GUIDE}_{k}" for k in SHARED), *(f"all_{k}" for k in SHARED), *(f"more_{k}" for k in SHARED), "minute")


def marks(clock: int) -> np.ndarray:
    """The minutes after which this clock looks."""
    return np.arange(EVERY - 1 + clock, LAST + 1, EVERY)


def expects_enough(market: str) -> float:
    """The rise that it must expect before it buys this market."""
    return TIMES * 2 * loss(market)


class Before:
    """What the days before say about each market. A day is added when it is over."""

    def __init__(self, markets: tuple[str, ...]):
        self.markets = markets
        n = len(markets)
        self.close = np.full((HISTORY, n), np.nan)
        self._range = np.full((RANGE_DAYS, n), np.nan)
        self._usd, self._shares = np.full((5, n), np.nan), np.full((5, n), np.nan)
        self._volume = np.full((RANGE_DAYS, n, MINUTES), np.nan, np.float32)

    def add(self, x: np.ndarray) -> None:
        """A whole day as markets × minutes × (o, h, l, c, v, vw). Unknown for a market without prices."""
        with np.errstate(all="ignore"):
            split = np.abs(x[:, 0, 0] / self.close[-1] - 1) > SPLIT
        for old in (self.close, self._usd, self._shares):  # prices before a split are on another scale
            old[:, split] = np.nan
        there = np.isfinite(x[:, 0, 0])

        def put(old: np.ndarray, new: np.ndarray) -> None:
            """A market without a day keeps the days it has."""
            old[:-1, there] = old[1:, there]
            old[-1, there] = new[there]

        put(self.close, x[:, -1, 3])
        put(self._range, x[:, :, 1].max(1) / x[:, :, 2].min(1) - 1)
        put(self._usd, (x[:, :, 4] * x[:, :, 5]).sum(1))
        put(self._shares, x[:, :, 4].sum(1))
        put(self._volume, np.cumsum(x[:, :, 4], 1))

    @property
    def usual(self) -> np.ndarray:
        """The range of a usual day of each market, as a part of its price."""
        return self._range.mean(0)

    def facts(self, x: np.ndarray, at: np.ndarray) -> np.ndarray:
        """Markets × minutes `at` × facts. `x` has this day so far, and nothing that is later than a minute changes what is said about it."""
        with np.errstate(all="ignore"):
            c, first, u = x[:, :, 3], x[:, 0, 0], self.usual[:, None]
            before = np.where(np.abs(first / self.close[-1] - 1) > SPLIT, np.nan, self.close[-1])
            close, open_ = before[:, None], first[:, None]
            usd, shares = np.cumsum(x[:, :, 4] * x[:, :, 5], 1), np.cumsum(x[:, :, 4], 1)
            average = usd / np.maximum(shares, 1)
            longer = (self._usd.sum(0)[:, None] + usd) / (self._shares.sum(0)[:, None] + shares)
            high, low = np.maximum.accumulate(c, 1)[:, at], np.minimum.accumulate(c, 1)[:, at]
            now = c[:, at]

            def last(n: int) -> np.ndarray:
                return (now / np.where(at >= n, c[:, np.maximum(at - n, 0)], open_) - 1) / u

            moved = (now / close - 1) / u
            lean = (np.sign(now - average[:, at]) + np.sign(now - close) + np.sign(now - open_)) / 6 + np.clip(moved, -1, 1) / 2
            one = np.ones(now.shape)
            own = {"since_close": moved, "since_open": (now / open_ - 1) / u, "gap": (open_ / close - 1) / u * one, "from_average": (now / average[:, at] - 1) / u,
                   "from_average_of_6_days": (now / longer[:, at] - 1) / u, "from_high": (now / high - 1) / u, "from_low": (now / low - 1) / u, "range": (high / low - 1) / u,
                   "busy": shares[:, at] / np.maximum(self._volume[:, :, at].mean(0), 1), "last10": last(10), "last30": last(30), "last60": last(60), "last120": last(120),
                   "lean": lean, "lean_of_all": _mean(lean) * one, "usual": u * one,
                   **{k: (before / self.close[-1 - n] - 1)[:, None] / u * one for k, n in (("day_before", 1), ("4_days", 4), ("19_days", HISTORY - 1))}}
            guide = self.markets.index(GUIDE) if GUIDE in self.markets else None
            shared = [own[k] for k in SHARED]
            every = [_mean(s) for s in shared]
            return np.stack([*(own[k] for k in OWN), *((s[guide] if guide is not None else np.nan) * one for s in shared), *(e * one for e in every),
                             *(s - e for s, e in zip(shared, every, strict=True)), at * one], -1).astype(np.float32)


def _mean(x: np.ndarray) -> np.ndarray:
    """Of the markets that are known."""
    known = np.isfinite(x)
    return np.where(known, x, 0).sum(0) / np.maximum(known.sum(0), 1)


def goal(x: np.ndarray, usual: np.ndarray, at: np.ndarray) -> np.ndarray:
    """Markets × minutes: what the next hour made, in usual days, bought and sold at the first price after a decision."""
    with np.errstate(all="ignore"):
        o = x[:, :, 0]
        made = (o[:, np.minimum(at + 1 + AHEAD, END)] / o[:, at + 1] - 1) / usual[:, None]
        odd = np.abs(o[:, [END]] / o[:, at + 1] - 1) > ODD
        return np.where(odd, np.nan, np.clip(made, -MOST, MOST)).astype(np.float32)


# -- the models ----------------------------------------------------------------------------------------------------------


Models = list[list[Any]]  # for each clock


def fit(facts: np.ndarray, made: np.ndarray, threads: int) -> list[Any]:
    """The models of one clock."""
    import xgboost as xgb

    ok = np.isfinite(made)
    data = xgb.QuantileDMatrix(facts[ok], made[ok], max_bin=SHAPE["max_bin"], nthread=threads)
    return [xgb.train({**SHAPE, "seed": 100 * s + 7, "nthread": threads}, data, ROUNDS) for s in range(SEEDS)]


def _path(folder: Path, name: str, clock: int, seed: int) -> Path:
    return folder / CODE / f"{name}-{clock}-{seed}.ubj"


def save(folder: Path, name: str, models: Models) -> None:
    """`name` is the month before which it learned. The last file says that all are there."""
    (folder / CODE).mkdir(parents=True, exist_ok=True)
    for clock, of_clock in zip(CLOCKS, models, strict=True):
        for s, m in enumerate(of_clock):
            path = _path(folder, name, clock, s)
            tmp = path.with_name(f"new-{path.name}")
            m.save_model(tmp)
            tmp.replace(path)


def names(folder: Path) -> list[str]:
    return sorted(p.name[:7] for p in (folder / CODE).glob(f"2*-{CLOCKS[-1]}-{SEEDS - 1}.ubj"))


def name_for(folder: Path, month: str) -> str | None:
    """The newest model that knows nothing of this month."""
    return max((n for n in names(folder) if n <= month), default=None)


def load(folder: Path, name: str) -> Models:
    import xgboost as xgb

    out: Models = []
    for clock in CLOCKS:
        out.append([])
        for s in range(SEEDS):
            m = xgb.Booster({"nthread": 1})
            m.load_model(_path(folder, name, clock, s))
            out[-1].append(m)
    return out


def expected(models: list[Any], facts: np.ndarray) -> np.ndarray:
    """What one clock expects of the next hour, in usual days. Unknown for a market without prices, or on the day of a split."""
    flat = facts.reshape(-1, facts.shape[-1])
    there = np.isfinite(flat[:, NAMES.index("since_close")])
    return np.where(there, np.mean([m.inplace_predict(flat, missing=np.nan) for m in models], axis=0), np.nan).reshape(facts.shape[:-1])


# -- the trades ----------------------------------------------------------------------------------------------------------


@dataclass
class Look:
    """What it said the last time it looked."""

    minute: int
    clock: int
    expects: dict[str, float]  # of each market, as a part of its price


class LiveDesk:
    """The trades of one day that follow from what the model expects. `says` gives that for a clock after a minute."""

    def __init__(self, says: Callable[[int, int], dict[str, float]]):
        self.says = says
        self.open: dict[tuple[str, int], Trade] = {}
        self.done: list[Trade] = []
        self.stopped = False
        self.look: Look | None = None
        self._in: list[Trade] = []
        self._out: list[tuple[tuple[str, int], str]] = []

    def add(self, minute: int, opens: dict[str, float]) -> None:
        """One finished minute, and the first price of each market in it. What the minute before decided happens at that price."""
        for key, why in self._out:
            t = self.open.pop(key)
            t.leave, t.exit, t.why = minute, opens[t.market], why
            self.done.append(t)
        for t in self._in:
            t.enter, t.entry = minute, opens[t.market]
            self.open[t.market, t.clock] = t
        self._in, self._out = [], []
        if self.stopped or minute >= END - 1:
            self._out = [(k, "stopped" if self.stopped else "end") for k in self.open]
            return
        for clock in CLOCKS:
            if EVERY - 1 + clock <= minute <= LAST and (minute + 1 - clock) % EVERY == 0:
                self._decide(minute, clock)

    def _decide(self, minute: int, clock: int) -> None:
        e = self.says(minute, clock)
        if not e:
            return
        self.look = Look(minute, clock, e)
        mine = [m for m, k in self.open if k == clock]
        stays = [m for m in mine if e.get(m, 0.0) > 0]
        self._out += [((m, clock), "faded") for m in mine if m not in stays]
        more = sorted((m for m in e if m not in stays and e[m] > expects_enough(m)), key=lambda m: expects_enough(m) - e[m])
        self._in += [Trade(m, clock, round(e[m] * 1e4, 1)) for m in more[:EACH - len(stays)]]


MINUTES_THAT_COUNT = sorted({k for c in CLOCKS for m in marks(c).tolist() for k in (m, m + 1)} | {END - 1, END})


def past_day(markets: tuple[str, ...], opens: np.ndarray, expects: list[np.ndarray]) -> list[Trade]:
    """A whole past day from the first prices of its minutes, as markets × minutes, and what each clock expected at its marks."""
    where = {(int(m), clock): (i, j) for i, clock in enumerate(CLOCKS) for j, m in enumerate(marks(clock))}

    def says(minute: int, clock: int) -> dict[str, float]:
        i, j = where[minute, clock]
        e = expects[i][:, j]
        return {m: float(e[k]) for k, m in enumerate(markets) if np.isfinite(e[k])}

    desk = LiveDesk(says)
    for minute in MINUTES_THAT_COUNT:
        desk.add(minute, {m: float(opens[k, minute]) for k, m in enumerate(markets)})
    return desk.done


class Today:
    """What the model expects during the day, from the minutes that came so far."""

    def __init__(self, folder: Path, day: date, before: Before):
        self.before, self.usual = before, before.usual
        self.at = {m: i for i, m in enumerate(before.markets)}
        self.name = name_for(folder, f"{day:%Y-%m}")
        self.models = load(folder, self.name) if self.name else None
        self.x = np.full((len(before.markets), MINUTES, 6), np.nan)

    def add(self, minute: int, bars: dict[str, tuple[float, ...]]) -> None:
        for m, row in bars.items():
            self.x[self.at[m], minute] = row

    def says(self, minute: int, clock: int) -> dict[str, float]:
        if not self.models:
            return {}
        e = expected(self.models[CLOCKS.index(clock)], self.before.facts(self.x[:, :minute + 1], np.array([minute])))[:, 0] * self.usual
        there = np.isfinite(self.x[:, minute, 3]) & np.isfinite(e)
        return {m: float(e[i]) for m, i in self.at.items() if there[i]}
