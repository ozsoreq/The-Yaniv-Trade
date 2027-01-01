"""Ranks the stocks shortly before the close, in a process of its own, so that nothing else has to wait for it.

    python -m yaniv.plays.tonight <folder>

Reads tonight.json with the prices of today, and says the best stocks on stdout as JSON.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from . import ranker
from .calm import calm
from .features import TAIL, Panel, build
from .night import MONEY, brake, how_many
from .prices import FUNDS, GUIDE, Prices

SAY = 60  # how many of the best are told


def rank(folder: Path, day: date, rows: dict[str, list[float]]) -> dict[str, Any]:
    """`rows` has for each stock the open and the price now on the scale of the stored prices, and the price as traded."""
    current = json.loads((folder / "model" / "model.json").read_text())
    recipe = current["recipe"]
    models = ranker.load(folder / "model", current["name"], recipe)
    assert models
    prices = Prices(folder / "days")
    years = prices.years()
    p = prices.panel(years[-3] if len(years) > 2 else years[0]).tail(TAIL)
    before = p.days < np.datetime64(day)
    p = Panel(p.days[before], p.names, *(x[before] for x in (p.o, p.h, p.l, p.c, p.raw_c, p.v)))
    now = np.full((3, len(p.names)), np.nan, np.float32)
    at = {n: i for i, n in enumerate(p.names.tolist())}
    for s, row in rows.items():
        if s in at:
            now[:, at[s]] = row
    # Today's row. Its high, low and volume are never looked at
    grown = Panel(np.append(p.days, np.datetime64(day)), p.names, *(np.vstack([x, y[None]]) for x, y in ((p.o, now[0]), (p.h, now[1]), (p.l, now[1]), (p.c, now[1]), (p.raw_c, now[2]), (p.v, now[1] * np.nan))))
    r = build(grown, first=len(grown.days) - 1)
    price = now[2][r.stock]
    s = ranker.score(models, r.x, recipe)
    top = ranker.best(s, np.array([0, len(s)]), SAY, price <= MONEY / recipe["stocks"])[0]
    top = top[top >= 0]
    fund = prices.one(GUIDE, grown.days)
    weak, wild = float(brake(fund)[-1]), float(calm(fund)[-1])
    return {"day": day.isoformat(), "stocks": how_many(recipe["stocks"], weak * wild), "ranked": len(s), "share": round(weak * wild, 4), "weak": weak < 1, "wild": wild < 1, "model": current["name"],
            "best": [{"symbol": str(p.names[r.stock[i]]), "score": round(float(s[i]), 5), "price": round(float(price[i]), 4)} for i in top]}


def ask(prices: Prices, day: date) -> list[str]:
    """The stocks that are worth a price today: those that were among the most traded lately."""
    p = prices.panel(prices.years()[-2] if len(prices.years()) > 1 else prices.years()[-1])
    usd = np.nanmean(np.where(np.isfinite(p.v), p.raw_c * p.v, np.nan)[-25:], axis=0)
    order = np.argsort(-np.where(np.isfinite(usd), usd, -1))
    return [str(p.names[i]) for i in order[:1300] if usd[i] > 0 and p.names[i] not in FUNDS]


def main() -> None:
    os.nice(5)
    folder = Path(sys.argv[1])
    job = json.loads((folder / "tonight.json").read_text())
    print(json.dumps(rank(folder, date.fromisoformat(job["day"]), job["rows"])), flush=True)


if __name__ == "__main__":
    main()
