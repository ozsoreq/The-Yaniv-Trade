"""What the chart reader decided on past days, as trades of an amount of money."""

from __future__ import annotations

from datetime import date
from typing import Any

from ..clock import session
from ..costs import FeeTable
from .account import finished, summary
from .chart_bars import Record
from .charts import KINDS, PLACES
from .minutes import loss

WHY = {
    "end": ("end of day", "Closed at the end of the day"),
    "time": ("five minutes over", "Closed after five minutes"),
    "wrong": ("chart was wrong", "The price went back through the level"),
    "charts": ("other charts turned", "The other charts did not agree any more"),
    "stopped": ("kill switch", "Closed because the kill switch was pressed"),
}


def of_trade(style: str, d: date, market: str, side: int, kind: str, enter: int, leave: int, entry: float, exit_: float, why: str, agree: float, money: float, fees: FeeTable) -> dict[str, Any] | None:
    """A trade with one place of the money, or None when that does not buy a share."""
    n = int(money / PLACES // entry)
    if not n:
        return None
    t = session(d).open_ts
    return finished(style, market, side, n, (t + enter * 60, entry), (t + leave * 60, exit_), fees, loss=loss(market), reason=KINDS[kind][1 if side > 0 else 2],
                    exit_reason=WHY[why][0], exit_text=WHY[why][1], signals={"agree": agree})


def run(record: Record, start: date, end: date, money: float, table: dict[str, Any], doubled: bool = False, style: str = "charts") -> dict[str, tuple[list[dict], list[dict]]]:
    fees = FeeTable(table, stress=2.0 if doubled else 1.0)
    days: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []
    for d, rows in record.days(start, end, style).items():
        mine = [t for _, *x in rows if (t := of_trade(style, d, *x, money, fees))]
        days.append(summary(d, money, mine))
        trades += mine
        money = days[-1]["end_equity"]
    return {style: (days, trades)}
