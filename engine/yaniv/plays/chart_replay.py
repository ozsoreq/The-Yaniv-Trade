"""What the chart reader decided on past days, as trades of an amount of money that works in the night strategy at night."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from ..clock import session
from ..costs import FeeTable
from . import replay
from .account import finished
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


def run(record: Record, start: date, end: date, money: float, table: dict[str, Any], doubled: bool = False, style: str = "charts", nights: Path | None = None) -> dict[str, tuple[list[dict], list[dict]]]:
    """`nights` is the folder of the night strategy. Without what it learned there are only the trades of the day."""
    fees = FeeTable(table, stress=2.0 if doubled else 1.0)


    def of(d: date, rows: list[list[Any]]) -> Callable[[float], list[dict[str, Any]]]:
        return lambda money: [t for _, *x in rows if (t := of_trade(style, d, *x, money, fees))]

    held = replay.nights_of(nights, start, end) if nights else {}
    out = replay.share(held, style, {d: of(d, rows) for d, rows in record.days(start, end, style).items()}, money, fees)
    return out if held else {style: out[style]}
