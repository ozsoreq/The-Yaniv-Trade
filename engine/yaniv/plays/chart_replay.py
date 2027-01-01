"""What the chart reader decided on past days, as trades of an amount of money that works in the night strategy at night."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from ..clock import session
from ..costs import FeeTable
from . import replay
from .account import buys, finished, free
from .chart_bars import Record
from .charts import PLACES, STYLE
from .live_model import LIVE
from .live_model import PLACES as LIVE_PLACES
from .minutes import loss


@dataclass(frozen=True)
class Way:
    """A way of deciding by day that has money of its own."""

    key: str  # under what its days and trades are saved
    night: str  # and its nights
    name: str
    places: int  # equal parts of the money
    reason: str  # why it buys
    signal: str  # what the number is that is kept with each trade
    why: dict[str, tuple[str, str]]  # it sells
    quiet: str  # said on a day without a trade
    nearest: bool = False  # buys the number of whole shares that is nearest to its part, if there is money for it, and not the one below


ALWAYS = {"end": ("end of day", "Sold at the end of the day"), "stopped": ("kill switch", "Sold because the kill switch was pressed")}
CHARTS = Way(STYLE, "nightc", "The chart reader", PLACES, "the market leaned up", "lean",
             {**ALWAYS, "wrong": ("went wrong", "The price went half a usual day the wrong way"), "balance": ("market in balance", "The market came back into balance")}, "The market never leaned up clearly")
LIVE_MODEL = Way(LIVE, "nightl", "The live model", LIVE_PLACES, "the model expected a rise", "expected_bps", {**ALWAYS, "faded": ("no rise expected", "The model expected no further rise")}, "It never expected clearly more than a trade costs", nearest=True)


def of_trades(d: date, rows: list[list[Any]], money: float, fees: FeeTable, way: Way = CHARTS) -> list[dict[str, Any] | None]:
    """What was bought on a day, in the order in which it was bought, as trades. Each gets one place of the money, or what is
    free at that moment when that is less. None for one that did not buy a share."""
    t, out = session(d).open_ts, []
    for market, enter, leave, entry, exit_, why, signal in rows:
        part, there = money / way.places, free(money, [x for x in out if x], t + enter * 60)
        n = buys(entry, min(part, there))
        if way.nearest and part - n * entry > entry / 2 and buys(entry, there) > n:
            n += 1
        out.append(finished(way.key, market, 1, n, (t + enter * 60, entry), (t + leave * 60, exit_), fees, loss=loss(market), reason=way.reason, exit_reason=way.why[why][0],
                            exit_text=way.why[why][1], signals={way.signal: signal}) if n else None)
    return out


def run(record: Record, start: date, end: date, money: float, table: dict[str, Any], doubled: bool = False, nights: Path | None = None, way: Way = CHARTS) -> dict[str, tuple[list[dict], list[dict]]]:
    """`nights` is the folder of the night strategy. Without what it learned there are only the trades of the day."""
    fees = FeeTable(table, stress=2.0 if doubled else 1.0)

    def of(d: date, rows: list[list[Any]]) -> Callable[[float], list[dict[str, Any]]]:
        return lambda money: [t for t in of_trades(d, rows, money, fees, way) if t]

    held = replay.nights_of(nights, start, end) if nights else {}
    out = replay.share(held, way.key, {d: of(d, rows) for d, rows in record.days(start, end).items()}, money, fees)
    return out if held else {way.key: out[way.key]}
