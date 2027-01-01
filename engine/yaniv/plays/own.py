"""What the rules come to for each market on the next day. All of them share one rule, but every distance in it is a multiple of
what is usual for the market itself on its last days, so a calm fund gets a narrow stop and a jumpy stock a wide one."""

from __future__ import annotations

from typing import Any

import numpy as np

from . import trend
from .charts import FUNDS, LEAD, RANGE_DAYS, WRONG
from .minutes import Inside, loss
from .prices import Prices

NOON = (12 * 60 - 570) // trend.MARK_MIN - 1  # the mark at which the rise is told that the day strategy needs


def table(prices: Prices, inside: Inside, rules: dict[str, Any], chosen: list[str]) -> list[dict[str, Any]]:
    """For each market, in percent: what is usual, what the rules make of it, and the same as it was a day earlier."""
    years = prices.years()
    p = prices.panel(years[-2] if len(years) > 1 else years[0], companies=False)
    at = {n: i for i, n in enumerate(p.names.tolist())}
    own, out = inside.own(rules), []
    for j, (m, x) in enumerate(inside.markets.items()):
        if m not in at:
            continue
        with np.errstate(all="ignore"):
            ranges = p.h[:, at[m]] / p.l[:, at[m]] - 1
            moves = np.abs(x.price[:, NOON] / x.open - 1)
        ranges, moves = ranges[np.isfinite(ranges)], moves[np.isfinite(moves)]
        row: dict[str, Any] = {"market": m, "cost": round(loss(m) * 1e4, 2), "charts": m in FUNDS, "day": m in chosen}
        for name, back in (("now", 0), ("before", 1)):
            usual, noon = (float(np.mean(v[len(v) - back - n:len(v) - back])) * 100 if len(v) >= n + back else None for v, n in ((ranges, RANGE_DAYS), (moves, rules["days"])))
            band = float(own[len(own) - 1 - back, j, 0])
            row[name] = {"usual": _round(usual), "needs": _round(usual and usual * LEAD) if m in FUNDS else None, "stop": _round(usual and usual * WRONG) if m in FUNDS else None,
                         "rise": _round(noon and noon * band), "times": round(band, 3)}
        out.append(row)
    return out


def _round(x: float | None) -> float | None:
    return None if x is None else round(x, 3)
