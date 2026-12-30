"""Which small trades would have earned more than they cost, on two years of five-minute prices?

`wide_search` runs this after its own part. Every way here has fixed rules, written down before any of them was tried,
so nothing is fitted and all days count. They only buy, and hold nothing overnight. What each one bets on:

- opening:      a stock that trades far more than usual in the first five minutes keeps going the way it started
- jump:         a stock that opened much higher on heavy volume, and held it for half an hour, goes on rising
- weak_morning: a stock that rose strongly for weeks and falls this morning recovers by the close
- rebound:      a stock that falls sharply within half an hour, while the market does not, bounces back
- patient:      the same with waiting orders. They cost only the fees, but are not always filled
- fund_break:   an index fund that leaves its usual range for this time of the day goes on
- fund_rebound: an index fund that falls sharply within half an hour bounces back

Index funds are there because a trade in them costs a small part of one in a stock.
"""

from __future__ import annotations

from collections import deque
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from .backtest.runner import t_value
from .clock import previous_trading_day, session
from .wide_search import (
    FAR,
    FIELDS,
    LAST,
    OUT,
    SLOTS,
    SPLIT,
    SURE_DAYS,
    USUAL_DAYS,
    WARM_DAYS,
    Usual,
    of_day,
    read_day,
)

OPEN, HIGH, LOW, CLOSE, VOLUME, AVERAGE = range(len(FIELDS))
WAYS = ("opening", "jump", "weak_morning", "rebound", "patient", "fund_break", "fund_rebound")
NEEDED_T = 3.0
EARLY = 6  # bars. Until 10:00 a purchase costs twice as much, because prices are further apart
LOWEST_PRICE = 5.0
OPENING_PICKS, OPENING_RANGE, OPENING_STOP = 10, 14, 0.1  # stocks, days, and the stop as a share of a usual day's range
JUMP, JUMP_VOLUME, PICKS = 1.0, 2.0, 3  # in usual days, in usual volumes
STRONG_DAYS, STRONG_SHARE, WEAK = 60, 0.2, -0.75
DROP, FUND_DROP, HOUR = -3.0, -2.0, 12  # in usual half hours
WAIT, DEEPER, BACK = 3, 0.25, 0.5  # bars a waiting order stands, how much lower it is, and how much of the drop it wants back
TICK = 0.01  # a waiting order only counts as filled when the price went past it
BAND_DAYS = 14


class Book:
    """Every trade that a way made: when, what it earned before and after costs, and what the market did meanwhile."""

    def __init__(self, job: dict[str, Any]):
        self.cost = np.array([job["costs"][s] for s in job["symbols"]])
        self.fees = np.array([job["fees"][s] for s in job["symbols"]])
        self.rows: dict[str, list[tuple[int, float, float, float, int]]] = {w: [] for w in WAYS}

    def add(self, way: str, day: int, x: np.ndarray, market: int, i: int, a: int, into: float, b: int, out: float, patient: int = 0) -> None:
        """Bought in bar `a` and sold in bar `b` or when it ended. `patient` counts the waiting orders among the two."""
        gross = float(np.log(out / into)) * 1e4
        cost = (self.cost[i] * (2 - patient) + self.fees[i] * patient) / 2 + (self.cost[i] / 2 if a < EARLY else 0)
        if np.isfinite(gross):
            self.rows[way].append((day, gross, gross - cost, float(np.log(x[market, b, CLOSE] / x[market, a, OPEN])) * 1e4, b - a + 1))


def opening(x: np.ndarray, usual_first: np.ndarray, reach: np.ndarray, ok: np.ndarray) -> list[tuple[int, int, float, int, float]]:
    """Buys when the price passes the high of the first bar, and sells at a tight stop or at the end."""
    ratio = np.where(ok & (x[:, 0, CLOSE] > LOWEST_PRICE), x[:, 0, VOLUME] / usual_first, np.nan)
    out = []
    for i in np.argsort(-np.nan_to_num(ratio, nan=-1))[:OPENING_PICKS]:
        if not ratio[i] >= 1 or not x[i, 0, CLOSE] > x[i, 0, OPEN]:
            continue
        top = x[i, 0, HIGH] + TICK
        after = np.flatnonzero(x[i, 1:LAST + 1, HIGH] >= top)
        if not len(after):
            continue
        a = int(after[0]) + 1
        into = max(top, x[i, a, OPEN])
        stop = into - OPENING_STOP * reach[i]
        hit = np.flatnonzero(x[i, a:OUT + 1, LOW] <= stop)
        if len(hit):
            b = a + int(hit[0])
            out.append((i, a, into, b, stop if b == a else min(stop, x[i, b, OPEN])))
        else:
            out.append((i, a, into, OUT, x[i, OUT, CLOSE]))
    return out


def rebound(x: np.ndarray, u: Usual, market: int, ok: np.ndarray, drop: float, patient: bool) -> list[tuple[int, int, float, int, float, int]]:
    """Buys after a sharp fall and holds for an hour, or sells sooner with a waiting order. One trade in a stock at a time."""
    c = x[:, :, CLOSE]
    out = []
    free = np.zeros(len(x), int)
    fund = market < 0
    for k in range(EARLY, LAST + 1):
        fell = np.log(c[:, k] / c[:, k - 6]) - (0 if fund else np.log(c[market, k] / c[market, k - 6]))
        usual = np.sqrt(np.nansum(u.square[:, k - 5:k + 1], axis=1)) / 1e4
        for i in np.flatnonzero(ok & (fell / usual <= drop) & (fell > -SPLIT) & (free <= k)):
            end = min(k + 1 + HOUR, OUT)
            if not patient:
                out.append((i, k + 1, x[i, k + 1, OPEN], end - 1, x[i, end, OPEN], 0))
                free[i] = end
                continue
            limit = c[i, k] * (1 - DEEPER * usual[i])
            filled = np.flatnonzero(x[i, k + 1:k + 1 + WAIT, LOW] < limit - TICK)
            free[i] = k + 1 + WAIT
            if len(filled):
                a = k + 1 + int(filled[0])
                goal = limit * (1 - BACK * fell[i])
                sold = np.flatnonzero(x[i, a + 1:end, HIGH] > goal + TICK)  # not in the bar of the purchase: which came first is not known
                b = a + 1 + int(sold[0]) if len(sold) else end - 1
                out.append((i, a, limit, b, goal if len(sold) else x[i, end, OPEN], 2 if len(sold) else 1))
                free[i] = b + 1
    return out


def fund_break(x: np.ndarray, i: int, usual_gap: np.ndarray, before: float) -> list[tuple[int, int, float, int, float]]:
    """Looks every half hour. In above the usual range and the day's average price, out when it is back inside."""
    c, volume = x[i, :, CLOSE], np.nancumsum(x[i, :, VOLUME])
    average = np.nancumsum(x[i, :, AVERAGE] * x[i, :, VOLUME]) / volume
    top = max(x[i, 0, OPEN], before) * (1 + usual_gap)
    out, a = [], 0
    for k in SLOTS:
        if not a and k < LAST and c[k] > max(top[k], average[k]):
            a = k + 1
        elif a and c[k] < max(top[k], average[k]):
            out.append((i, a, x[i, a, OPEN], k, x[i, k + 1, OPEN]))
            a = 0
    if a:
        out.append((i, a, x[i, a, OPEN], OUT, c[OUT]))
    return out


def measure(job: dict[str, Any], say: Any = lambda **_: None) -> dict[str, Any]:
    folder, names, symbols = Path(job["prices"]), job["days"], job["symbols"]
    market = symbols.index("SPY")
    guides = [symbols.index(s) for s in job["guides"]]
    stock = np.ones(len(symbols), bool)
    stock[guides] = False
    book = Book(job)
    past: deque[dict[str, np.ndarray]] = deque(maxlen=USUAL_DAYS)
    firsts: deque[np.ndarray] = deque(maxlen=OPENING_RANGE)
    ranges: deque[np.ndarray] = deque(maxlen=OPENING_RANGE)
    gaps: deque[np.ndarray] = deque(maxlen=BAND_DAYS)
    level = np.zeros(len(symbols))  # how far each stock has risen, without splits
    levels: deque[np.ndarray] = deque(maxlen=STRONG_DAYS)
    before: date | None = None
    tried = []
    for n, name in enumerate(names):
        d = date.fromisoformat(name)
        s = session(d)
        if s.is_early_close:
            continue
        x = read_day(folder, name).astype(np.float64)
        t = of_day(x)
        near = before == previous_trading_day(d)
        jump = np.log(t["first"] / past[-1]["last"]) if past else np.full(len(symbols), np.nan)
        whole = np.abs(jump) < SPLIT
        if len(past) >= WARM_DAYS and len(gaps) == BAND_DAYS:
            tried.append(n)
            u = Usual(list(past))
            ok = stock & u.sure & (u.day > 0) & np.isfinite(t["close"][:, [0, OUT]]).all(1)
            day = u.day / 1e4
            for i, a, into, b, out in opening(x, np.nanmean(firsts, axis=0), np.nanmean(ranges, axis=0) * t["first"], ok):
                book.add("opening", n, x, market, i, a, into, b, out)
            k = SLOTS[0]
            busy = t["volume"][:, k] / u.volume[:, k]
            rose = ok & near & whole & (jump >= JUMP * day) & (busy >= JUMP_VOLUME) & (t["close"][:, k] > t["first"])
            for i in _most(busy, rose):
                book.add("jump", n, x, market, i, k + 1, x[i, k + 1, OPEN], OUT, x[i, OUT, CLOSE])
            if len(levels) == STRONG_DAYS:
                k = SLOTS[1]
                rise = np.where(ok, level - levels[0], np.nan)
                strong = rise >= np.nanquantile(rise, 1 - STRONG_SHARE)
                fell = (jump + np.log(t["close"][:, k] / t["first"])) / day
                for i in _most(-fell, ok & near & whole & strong & (fell <= WEAK) & (fell > -FAR)):
                    book.add("weak_morning", n, x, market, i, k + 1, x[i, k + 1, OPEN], OUT, x[i, OUT, CLOSE])
            for way in ("rebound", "patient"):
                for i, a, into, b, out, waiting in rebound(x, u, market, ok, DROP, way == "patient"):
                    book.add(way, n, x, market, i, a, into, b, out, waiting)
            fund = np.zeros(len(symbols), bool)
            fund[guides] = np.isfinite(t["close"][guides, OUT]) & u.sure[guides]
            for i, a, into, b, out, waiting in rebound(x, u, -1, fund, FUND_DROP, False):
                book.add("fund_rebound", n, x, market, i, a, into, b, out, waiting)
            for i in np.flatnonzero(fund):
                for row in fund_break(x, i, np.nanmean([g[i] for g in gaps], axis=0), past[-1]["last"][i] if near else 0.0):
                    book.add("fund_break", n, x, market, *row)
        level = level + np.where(whole, np.nan_to_num(jump), 0) + np.nan_to_num(np.log(t["last"] / t["first"]))
        levels.append(level)
        firsts.append(x[:, 0, VOLUME])
        ranges.append((t["high"] - t["low"]) / t["first"])
        gaps.append(np.abs(t["close"] / t["first"][:, None] - 1))
        past.append(t)
        before = d
        if n % 10 == 9:
            say(step="Trying small trades on past days", done=n + 1, total=len(names), left=0)
    return {"days": len(tried), "from": names[tried[0]] if tried else None, "to": names[tried[-1]] if tried else None, "needs_score": NEEDED_T, "needs_days": SURE_DAYS,
            "fund_cost_bps": round(float(book.cost[market]), 2), "ways": {w: told(np.array(r, dtype=float).reshape(-1, 5), tried) for w, r in book.rows.items()}}


def _most(by: np.ndarray, among: np.ndarray) -> list[int]:
    return [int(i) for i in np.argsort(-np.where(among, by, -np.inf))[:PICKS] if among[i]]


def told(r: np.ndarray, tried: list[int]) -> dict[str, Any]:
    """How a way did. Trades of one day rise and fall together, so days are counted, not trades."""
    if not len(r):
        return {"trades": 0, "days": 0, "verdict": "early"}
    day, gross, net, market, bars = r.T
    days, where = np.unique(day, return_inverse=True)
    count = np.bincount(where)

    def score(v: np.ndarray) -> float:
        return t_value((np.bincount(where, v) / count).tolist())
    middle = tried[len(tried) // 2]
    parts = [round(float(net[p].mean()), 2) if p.any() else None for p in (day < middle, day >= middle)]
    made, both = float(net.mean()), all(p is not None and p > 0 for p in parts)
    verdict = "early" if len(days) < SURE_DAYS else "pays" if made > 0 and both and score(net) >= NEEDED_T else "maybe" if made > 0 and both else "costs" if made <= 0 < gross.mean() and score(gross) >= NEEDED_T else "no"
    return {"trades": len(r), "days": len(days), "a_day": round(len(r) / max(len(tried), 1), 1), "minutes": round(float(np.median(bars)) * 5), "gross_bps": round(float(gross.mean()), 2),
            "net_bps": round(made, 2), "market_bps": round(float(market.mean()), 2), "right": round(float((net > 0).mean()), 4), "score": score(net), "halves": parts, "verdict": verdict}
