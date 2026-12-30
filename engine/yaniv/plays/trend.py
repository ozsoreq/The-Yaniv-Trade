"""The day strategy: follow a move that is unusually strong for the time of day, and hold nothing overnight.

Around the open lies a band as wide as the usual move at that time of day over the last 14 days. Every half hour the
strategy looks: above the band it buys, below the band it sells short. It leaves when the price falls back into the
band or behind the average price of the day, and in any case ten minutes before the close, so that the night strategy
can use the money. It only trades what this worked for in the years before, because most ideas for a day fail on their
costs.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

MARK_MIN = 5  # prices are kept for every fifth minute
MARKS = 390 // MARK_MIN
LAST = MARKS - 3  # the mark at 15:50, after which everything is closed
START = {"every": 30, "band": 1.0, "back": 1.0, "shorts": True, "days": 14, "last": 375, "markets": 8}  # as they were published and first tested
KNOBS: dict[str, tuple] = {
    "every": (15, 20, 30, 45, 60),  # minutes between two looks
    "band": (0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.25, 1.5),  # its width, × the usual move
    "back": (0.0, 0.5, 0.75, 1.0),  # it leaves when the price is back inside this share of the band
    "shorts": (True, False),
    "days": (7, 10, 14, 20, 30),  # that say what is usual
    "last": (240, 300, 345, 375),  # the last minute at which it opens anything
    "markets": (3, 5, 8, 12, 16),  # that are traded at most. Which ones is chosen each year from the years before
}


@dataclass
class Minutes:
    """Prices inside the day as days × marks. A mark is the end of every fifth minute."""

    open: np.ndarray  # days
    close: np.ndarray  # days
    before: np.ndarray  # the close of the day before, on the same scale
    price: np.ndarray  # the last price at each mark
    fill: np.ndarray  # the first price after it
    vwap: np.ndarray  # the average price of the day up to it


def from_bars(minute: np.ndarray, o: np.ndarray, c: np.ndarray, vw: np.ndarray, v: np.ndarray) -> tuple[float, np.ndarray, np.ndarray, np.ndarray]:
    """One day of minute bars as the open and the values at each mark. What did not happen yet is unknown."""
    price, fill, vwap = (np.full(MARKS, np.nan) for _ in range(3))
    if not len(minute):
        return np.nan, price, fill, vwap
    done = np.cumsum(v)
    usd = np.cumsum(vw * v)
    for k in range(int(minute[-1] + 1) // MARK_MIN):
        i = int(np.searchsorted(minute, (k + 1) * MARK_MIN)) - 1
        if i < 0:
            continue
        price[k], vwap[k] = c[i], usd[i] / max(done[i], 1)
        fill[k] = o[i + 1] if i + 1 < len(o) else np.nan
    return float(o[0]), price, fill, vwap


def bands(m: Minutes, band: float, n: int) -> tuple[np.ndarray, np.ndarray]:
    """Days × marks: above the first is a strong rise, below the second a strong fall. `n` days say what is usual."""
    with np.errstate(all="ignore"):
        move = np.abs(m.price / m.open[:, None] - 1)
        usual = np.full(move.shape, np.nan)
        known = np.isfinite(move)
        total, count = np.cumsum(np.where(known, move, 0), axis=0, dtype=np.float64), np.cumsum(known, axis=0)
        for d in range(n, len(move)):
            a, b = (total[d - n - 1], count[d - n - 1]) if d > n else (0, 0)
            k = count[d - 1] - b
            usual[d] = np.where(k >= 0.7 * n, (total[d - 1] - a) / np.maximum(k, 1), np.nan)
        before = np.where(np.isfinite(m.before), m.before, m.open)
        up = np.maximum(m.open, before)[:, None] * (1 + band * usual)
        down = np.minimum(m.open, before)[:, None] * (1 - band * usual)
    return up, down


def positions(m: Minutes, rules: dict, stop: int = MARKS) -> np.ndarray:
    """Days × marks: 1 bought, -1 sold short, 0 nothing, as decided at that mark. From the mark `stop` on, nothing."""
    stop = min(stop, LAST)
    up, down = bands(m, rules["band"], rules["days"])
    up_in, down_in = (up, down) if rules["back"] == 1 else bands(m, rules["band"] * rules["back"], rules["days"])
    out = np.zeros(m.price.shape, np.int8)
    pos = np.zeros(len(m.price), np.int8)
    step = rules["every"] // MARK_MIN
    with np.errstate(all="ignore"):
        for k in range(step - 1, MARKS - 1):
            if (k + 1) % step == 0:
                p = m.price[:, k]
                known = np.isfinite(p) & np.isfinite(up[:, k])
                high, low = p > up[:, k], p < down[:, k]
                back = (pos > 0) & (p < np.maximum(up_in[:, k], m.vwap[:, k])) | (pos < 0) & (p > np.minimum(down_in[:, k], m.vwap[:, k]))
                new = np.where(back, 0, pos)
                if (k + 1) * MARK_MIN <= rules["last"]:
                    new = np.where(high, 1, np.where(low & rules["shorts"], -1, new))
                pos = np.where(known, new, pos).astype(np.int8)
            out[:, k] = pos if k < stop else 0
    return out


@dataclass
class Move:
    """One trade of one day. `leave` is the mark after which it was closed, or the last one for the close."""

    day: int
    side: int
    enter: int
    leave: int
    entry: float
    exit: float
    open: bool  # still running: the day is not over


def moves(m: Minutes, rules: dict, stop: int = MARKS) -> list[Move]:
    pos = positions(m, rules, stop)
    out = []
    change = np.diff(np.concatenate([np.zeros((len(pos), 1), np.int8), pos], axis=1), axis=1)
    for d in np.flatnonzero(np.any(change != 0, axis=1)).tolist():
        marks = np.flatnonzero(change[d]).tolist()
        for i, k in enumerate(marks):
            side = int(pos[d, k])
            if side == 0:
                continue
            fill = m.fill[d, k]
            if not np.isfinite(fill):
                continue  # nothing was traded after the signal yet
            leave = marks[i + 1] if i + 1 < len(marks) else None
            price = m.fill[d, leave] if leave is not None and leave < MARKS - 1 else np.nan
            if leave is None or not np.isfinite(price):
                leave = MARKS - 1
                price = m.close[d]
            running = not np.isfinite(price)
            out.append(Move(d, side, k, leave, float(fill), float(m.price[d][np.isfinite(m.price[d])][-1] if running else price), running))
    return out


def returns(m: Minutes, rules: dict, cost: float) -> tuple[np.ndarray, np.ndarray]:
    """What each day made with all the money in it, and how many trades it took. `cost` is one side, as a share."""
    r, n = np.zeros(len(m.price)), np.zeros(len(m.price))
    for x in moves(m, rules):
        r[x.day] += x.side * (x.exit / x.entry - 1) - 2 * cost
        n[x.day] += 1
    return r, n


def in_words(rules: dict, before: dict) -> str:
    """What some rules do differently from others."""
    out = []
    if rules["every"] != before["every"]:
        out.append(f"looks every {rules['every']} minutes")
    if rules["band"] != before["band"]:
        out.append(f"asks for {rules['band']:g} times the usual move")
    if rules["back"] != before["back"]:
        out.append("leaves only below the average price of the day" if rules["back"] == 0 else f"leaves inside {rules['back']:.0%} of the band")
    if rules["shorts"] != before["shorts"]:
        out.append("also sells short" if rules["shorts"] else "never sells short")
    if rules["days"] != before["days"]:
        out.append(f"takes what was usual over {rules['days']} days")
    if rules["last"] != before["last"]:
        h, m = divmod(570 + rules["last"], 60)
        out.append(f"opens nothing after {h}:{m:02d} New York")
    if rules["markets"] != before["markets"]:
        out.append(f"trades up to {rules['markets']} funds and stocks")
    return ", ".join(out) or "the same"
