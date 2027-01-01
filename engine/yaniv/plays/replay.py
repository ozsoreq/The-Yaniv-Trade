"""Replays both strategies on any past days, from what the nightly learning wrote down.

The night picks of every year come from a model that knew only the years before it, and what the day strategy trades in
a year was chosen from the years before as well. So a replay takes seconds, and shows what the strategies would have
done, not what is known today.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from ..clock import next_trading_day, previous_trading_day, session
from ..costs import FeeTable
from . import trend
from .account import NIGHT_LOSS, buys, finished, free, shares, summary
from .calm import calm
from .lab import key
from .minutes import loss
from .night import COST, how_many, read

Nights = dict[date, tuple[date, float, list[tuple[str, float, float]]]]
PARTS = 4  # of the money, one for each trade of the day strategy


def day_rules(folder: Path) -> dict[str, Any] | None:
    """The rules of the day strategy, and which markets it trades in each year."""
    path = folder / "day.json"
    return json.loads(path.read_text()) if path.exists() else None


def night_records(folder: Path) -> tuple[dict[str, Any], dict[str, np.ndarray]] | None:
    path = folder / "lab" / "night" / "lab.json"
    if not path.exists():
        return None
    recipe = json.loads(path.read_text())["use"]["recipe"]
    got = read(folder / "lab" / "night" / key(recipe))
    return (recipe, got) if got else None


def shares_of_money(folder: Path, r: dict[str, np.ndarray]) -> np.ndarray:
    """How much of the money each evening of a record uses: less while the market is weak or wild."""
    wild = dict(zip(*(z.tolist() for z in _fund(folder, calm)), strict=True))
    return r["brake"] * np.array([wild.get(d, 1.0) for d in r["days"].astype("datetime64[D]").tolist()])


def returns_of(recipe: dict[str, Any], r: dict[str, np.ndarray], share: np.ndarray) -> np.ndarray:
    """What each night of a record made of all the money, with the stocks that are really bought."""
    many = np.array([how_many(recipe["stocks"], s) for s in share.tolist()])
    made = np.where(np.arange(r["made"].shape[1]) < many[:, None], r["made"], np.nan)
    known = np.isfinite(made)
    with np.errstate(all="ignore"):
        return np.where(np.isfinite(r["returns"]), np.where(known, made, 0).sum(1) / known.sum(1) - COST, np.nan) * share


def _fund(folder: Path, of: Callable[[np.ndarray], np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    try:
        with np.load(folder / "fund.npz") as z:
            return z["days"].astype("datetime64[D]"), of(z["close"])
    except OSError:
        return np.zeros(0, "datetime64[D]"), np.zeros(0)


def nights_of(folder: Path, start: date, end: date) -> Nights:
    """For each evening whose stocks are sold on one of these days: the next morning, the share of the money that is used,
    and the picks with their price and what they made. The first one is the evening before `start`."""
    found = night_records(folder)
    if not found:
        return {}
    recipe, r = found
    share = shares_of_money(folder, r)
    price, made, names = (r[k].tolist() for k in ("price", "made", "names"))  # one number at a time is slow to take from an array
    out = {}
    for i in np.flatnonzero((r["days"] >= np.datetime64(previous_trading_day(start))) & (r["days"] < np.datetime64(end))).tolist():
        evening = r["days"][i].astype("datetime64[D]").item()
        morning = next_trading_day(evening)
        use = np.flatnonzero(np.isfinite(r["price"][i]))[:how_many(recipe["stocks"], float(share[i]))]
        if morning <= end and len(use) and np.isfinite(r["made"][i, use]).any():
            out[evening] = morning, float(share[i]), [(names[i][j], price[i][j], made[i][j]) for j in use.tolist()]
    return out


def _moves(folder: Path, start: date, end: date) -> dict[date, tuple[list[str], list[tuple[str, trend.Move]]]]:
    """For each day: the markets that are traded, the best one first, and the moves."""
    rules = day_rules(folder)
    if not rules:
        return {}
    with np.load(folder / "day.npz") as z:
        r = {k: z[k] for k in z.files}
    out: dict[date, tuple[list[str], list[tuple[str, trend.Move]]]] = {
        d: (rules["chosen"][str(d.year)], []) for d in r["days"][(r["days"] >= np.datetime64(start)) & (r["days"] <= np.datetime64(end))].tolist()}
    for i in np.flatnonzero((r["day"] >= np.datetime64(start)) & (r["day"] <= np.datetime64(end))).tolist():
        move = trend.Move(0, *(int(r[k][i]) for k in ("side", "enter", "leave")), float(r["entry"][i]), float(r["exit"][i]), False)
        out[r["day"][i].item()][1].append((str(r["market"][i]), move))
    return out


def _night(evening: date, morning: date, picks: list[tuple[str, float, float]], money: float, fees: FeeTable) -> list[dict[str, Any]]:
    t0, t1 = session(evening).close_ts, session(morning).open_ts
    return [finished("night", name, 1, n, (t0, p), (t1, p * (1 + made)), fees, loss=NIGHT_LOSS, reason="among the best of the evening", exit_reason="next open" if made > -1 else "no opening price",
                     exit_text="Sold at the open" if made > -1 else "The company failed, and all of it is lost")
            for (name, p, made), n in zip(picks, shares([p for _, p, _ in picks], money), strict=True) if n and math.isfinite(made)]


def of_day(moves: list[tuple[str, trend.Move]], order: list[str], d: date, money: float, fees: FeeTable, parts: int = PARTS) -> list[tuple[trend.Move, dict[str, Any]]]:
    """The moves of a day as trades. Each gets one of `parts` equal parts of the money, or what is free at that moment when
    that is less. Of moves that begin together, the market in which the rules worked best comes first."""
    out: list[tuple[trend.Move, dict[str, Any]]] = []
    for market, x in sorted(moves, key=lambda m: (m[1].enter, order.index(m[0]))):
        at = session(d).open_ts + (x.enter + 1) * trend.MARK_MIN * 60
        now = free(money, [t | {"exit_ts": math.inf} if o.open else t for o, t in out], at)
        if n := buys(x.entry, min(money / parts, now)):
            out.append((x, of_move(market, x, d, n, fees)))
    return out


def of_move(market: str, x: trend.Move, d: date, n: int, fees: FeeTable) -> dict[str, Any]:
    """One move of the day strategy as a trade of `n` shares."""
    t = session(d).open_ts
    last = x.leave >= trend.LAST
    return finished("day", market, x.side, n, (t + (x.enter + 1) * trend.MARK_MIN * 60, x.entry), (t + (x.leave + 1) * trend.MARK_MIN * 60, x.exit), fees, loss=loss(market),
                    reason="an unusually strong rise for this time of day", exit_reason="end of day" if last else "move faded", exit_text="Closed at the end of the day" if last else "The rise faded")


def run(folder: Path, start: date, end: date, money: float, table: dict[str, Any], doubled: bool = False, plays: tuple[str, ...] = ("night", "day")) -> dict[str, tuple[list[dict], list[dict]]]:
    """The days and trades of both strategies, which share the money: what the night made is there for the day, and the
    other way round. A night belongs to the day on which it is sold."""
    fees = FeeTable(table, stress=2.0 if doubled else 1.0)
    nights = nights_of(folder, start, end) if "night" in plays else {}
    moves = _moves(folder, start, end) if "day" in plays else {}

    def of(d: date) -> Callable[[float], list[dict[str, Any]]]:
        order, todays = moves[d]
        return lambda money: [t for _, t in of_day(todays, order, d, money, fees)]

    return share(nights, "day", {d: of(d) for d in moves}, money, fees)


def share(nights: Nights, play: str, days: dict[date, Callable[[float], list[dict[str, Any]]]], money: float, fees: FeeTable) -> dict[str, tuple[list[dict], list[dict]]]:
    """One pot of money that works by day in one strategy and at night in the other. `days` makes the trades of a day from the money."""
    out: dict[str, tuple[list[dict], list[dict]]] = {p: ([], []) for p in ("night", play)}

    def book(play: str, d: date, trades: list[dict[str, Any]]) -> None:
        nonlocal money
        out[play][0].append(summary(d, money, trades))
        out[play][1].extend(trades)
        money = out[play][0][-1]["end_equity"]

    held: list[dict[str, Any]] | None = None
    for d in sorted({*nights, *days, *(morning for morning, _, _ in nights.values())}):
        if held is not None:
            book("night", d, held)
            held = None
        if d in days:
            book(play, d, days[d](money))
        if d in nights:
            morning, share, picks = nights[d]
            held = _night(d, morning, picks, money * share, fees)
    return out


def fund(folder: Path) -> dict[str, float]:
    """The closes of an index fund, to compare with."""
    days, close = _fund(folder, lambda c: c)
    return dict(zip(days.astype(str).tolist(), close.tolist(), strict=True))


def span(folder: Path) -> tuple[date, date] | None:
    """The days that can be replayed."""
    found = night_records(folder)
    if not found or not day_rules(folder):
        return None
    days = found[1]["days"].astype("datetime64[D]")
    return days[0].item(), days[-1].item()


def years(days: np.ndarray, returns: np.ndarray) -> dict[str, float]:
    """Percent for each calendar year."""
    ok = np.isfinite(returns)
    y = days.astype("datetime64[Y]").astype(int) + 1970
    return {str(k): round(float(np.prod(1 + returns[ok & (y == k)]) - 1) * 100, 1) for k in np.unique(y)}


def facts(days: np.ndarray, returns: np.ndarray) -> dict[str, Any]:
    ok = np.isfinite(returns)
    r = returns[ok]
    if len(r) < 2:
        return {}
    worth = np.cumprod(1 + r)
    return {"from": str(days[ok][0]), "to": str(days[ok][-1]), "days": len(r), "year_pct": round(float(worth[-1] ** (252 / len(r)) - 1) * 100, 1),
            "worst_fall_pct": round(float((worth / np.maximum.accumulate(np.maximum(worth, 1)) - 1).min()) * 100, 1), "won_pct": round(float((r > 0).mean()) * 100, 1),
            "bps": round(float(r.mean()) * 1e4, 1), "worst_day_pct": round(float(r.min()) * 100, 1), "by_year": years(days[ok], r)}
