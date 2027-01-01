"""What the chart reader decided on past days, as trades of an amount of money that works in the night strategy at night."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from ..clock import session
from ..costs import FeeTable
from . import replay
from .account import buys, finished, free
from .chart_bars import Record
from .charts import PLACES, STYLE
from .minutes import loss

WHY = {
    "end": ("end of day", "Sold at the end of the day"),
    "wrong": ("went wrong", "The price went half a usual day the wrong way"),
    "balance": ("market in balance", "The market came back into balance"),
    "stopped": ("kill switch", "Sold because the kill switch was pressed"),
}


def of_trades(d: date, rows: list[list[Any]], money: float, fees: FeeTable) -> list[dict[str, Any] | None]:
    """What was bought on a day, in the order in which it was bought, as trades. Each gets one place of the money, or what is
    free at that moment when that is less. None for one that did not buy a share."""
    t, out = session(d).open_ts, []
    for market, enter, leave, entry, exit_, why, lean in rows:
        n = buys(entry, min(money / PLACES, free(money, [x for x in out if x], t + enter * 60)))
        out.append(finished(STYLE, market, 1, n, (t + enter * 60, entry), (t + leave * 60, exit_), fees, loss=loss(market), reason="the market leaned up", exit_reason=WHY[why][0],
                            exit_text=WHY[why][1], signals={"lean": lean}) if n else None)
    return out


def run(record: Record, start: date, end: date, money: float, table: dict[str, Any], doubled: bool = False, nights: Path | None = None) -> dict[str, tuple[list[dict], list[dict]]]:
    """`nights` is the folder of the night strategy. Without what it learned there are only the trades of the day."""
    fees = FeeTable(table, stress=2.0 if doubled else 1.0)

    def of(d: date, rows: list[list[Any]]) -> Callable[[float], list[dict[str, Any]]]:
        return lambda money: [t for t in of_trades(d, rows, money, fees) if t]

    held = replay.nights_of(nights, start, end) if nights else {}
    out = replay.share(held, STYLE, {d: of(d, rows) for d, rows in record.days(start, end).items()}, money, fees)
    return out if held else {STYLE: out[STYLE]}
