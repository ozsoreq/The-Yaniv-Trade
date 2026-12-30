"""Replays both strategies on any past days, from what the nightly learning wrote down.

The night picks of every year come from a model that knew only the years before it, and what the day strategy trades in
a year was chosen from the years before as well. So a replay takes seconds, and shows what the strategies would have
done, not what is known today.
"""

from __future__ import annotations

import json
import math
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from ..clock import next_trading_day, session
from ..costs import FeeTable
from . import trend
from .account import NIGHT_LOSS, finished, shares, summary
from .lab import key
from .minutes import loss
from .night import read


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


def night(folder: Path, start: date, end: date, money: float, fees: FeeTable) -> tuple[list[dict], list[dict]]:
    """Days and trades. A night belongs to the day on which it is sold."""
    found = night_records(folder)
    if not found:
        return [], []
    recipe, r = found
    days, trades = [], []
    all_price, all_made, all_names = (r[k].tolist() for k in ("price", "made", "names"))  # one number at a time is slow to take from an array
    for i in np.flatnonzero((r["days"] >= np.datetime64(start)) & (r["days"] <= np.datetime64(end))).tolist():
        evening = r["days"][i].astype("datetime64[D]").item()
        morning = next_trading_day(evening)
        use = np.flatnonzero(np.isfinite(r["price"][i]))[:recipe["stocks"]]
        if morning > end or not len(use) or not np.isfinite(r["made"][i, use]).any():
            continue
        use = use.tolist()
        price = [all_price[i][j] for j in use]
        t0, t1 = session(evening).close_ts, session(morning).open_ts
        today = []
        for j, p, n in zip(use, price, shares(price, money * float(r["brake"][i])), strict=True):
            made = all_made[i][j]
            if n and math.isfinite(made):
                today.append(finished("night", all_names[i][j], 1, n, (t0, p), (t1, p * (1 + made)), fees, loss=NIGHT_LOSS, reason="among the best of the evening", exit_reason="next open", exit_text="Sold at the open"))
        days.append(summary(morning, money, today))
        money = days[-1]["end_equity"]
        trades += today
    return days, trades


def day(folder: Path, start: date, end: date, money: float, fees: FeeTable) -> tuple[list[dict], list[dict]]:
    rules = day_rules(folder)
    if not rules:
        return [], []
    with np.load(folder / "day.npz") as z:
        r = {k: z[k] for k in z.files}
    use = (r["day"] >= np.datetime64(start)) & (r["day"] <= np.datetime64(end))
    by_day: dict[date, list[tuple[str, trend.Move]]] = {}
    for i in np.flatnonzero(use).tolist():
        move = trend.Move(0, *(int(r[k][i]) for k in ("side", "enter", "leave")), float(r["entry"][i]), float(r["exit"][i]), False)
        by_day.setdefault(r["day"][i].item(), []).append((str(r["market"][i]), move))
    days, trades = [], []
    for d in r["days"][(r["days"] >= np.datetime64(start)) & (r["days"] <= np.datetime64(end))].tolist():
        n = len(rules["chosen"][str(d.year)])
        today = [t for m, x in by_day.get(d, []) if (t := of_move(m, x, d, money / n, fees))]
        days.append(summary(d, money, today))
        money = days[-1]["end_equity"]
        trades += sorted(today, key=lambda t: t["entry_ts"])
    return days, trades


def of_move(market: str, x: trend.Move, d: date, money: float, fees: FeeTable) -> dict[str, Any] | None:
    """One move of the day strategy as a trade for this much money."""
    n = int(money // x.entry)
    if not n:
        return None
    t = session(d).open_ts
    last = x.leave == trend.MARKS - 1
    word = "rise" if x.side > 0 else "fall"
    return finished("day", market, x.side, n, (t + (x.enter + 1) * trend.MARK_MIN * 60, x.entry), (t + (x.leave + 1) * trend.MARK_MIN * 60, x.exit), fees, loss=loss(market),
                    reason=f"an unusually strong {word} for this time of day", exit_reason="end of day" if last else "move faded", exit_text="Closed at the end of the day" if last else f"The {word} faded")


def run(folder: Path, start: date, end: date, money: float, table: dict[str, Any], doubled: bool = False) -> dict[str, tuple[list[dict], list[dict], float]]:
    """The days and trades of both strategies, each with its own money."""
    fees = FeeTable(table, stress=2.0 if doubled else 1.0)
    return {play: (*fn(folder, start, end, money, fees), money) for play, fn in (("night", night), ("day", day))}


def fund(folder: Path) -> dict[str, float]:
    """The closes of an index fund, to compare with."""
    try:
        with np.load(folder / "fund.npz") as z:
            return dict(zip(z["days"].astype(str).tolist(), z["close"].tolist(), strict=True))
    except OSError:
        return {}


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
