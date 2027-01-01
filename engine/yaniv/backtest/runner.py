"""Replay stored days through the same Trader that trades live, as fast as possible."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from ..broker.sim import SimBroker
from ..capabilities import resolve_all
from ..clock import session
from ..costs import FeeTable
from ..market.events import CalendarEvent, session_blocks
from ..market.profiles import Profile
from ..model import Sec
from ..store.files import BarStore
from ..strategy.model import Weights
from ..trader import Trader
from ..universe import SYMBOLS


@dataclass
class DayResult:
    day: date
    start_equity: float
    end_equity: float
    trades: list[dict[str, Any]]
    skipped: Counter
    halted: str | None = None

    @property
    def net(self) -> float:
        return self.end_equity - self.start_equity


@dataclass
class RunResult:
    days: list[DayResult] = field(default_factory=list)

    @property
    def trades(self) -> list[dict[str, Any]]:
        return [t for d in self.days for t in d.trades]

    @property
    def skipped(self) -> Counter:
        return sum((d.skipped for d in self.days), Counter())


def run_day(day: date, bars: dict[str, dict[int, Sec]], profiles: dict[str, Profile], settings: dict,
            instructions: dict, weights: Weights, fees: FeeTable, events: Iterable[CalendarEvent] = (),
            cash: float = 10_000.0, symbols: tuple[str, ...] = SYMBOLS, position_cap_usd: float | None = None,
            emit: Callable[[str, dict], None] = lambda kind, r: None) -> DayResult:
    s = session(day)
    rules = resolve_all(settings, instructions, profiles)
    broker = SimBroker(fees, cash)
    n = 0

    def new_id() -> str:
        nonlocal n
        n += 1
        return f"{day:%y%m%d}-{n:03d}"

    trader = Trader(session=s, broker=broker, rules=rules, profiles=profiles, weights=weights, fees=fees,
                    blocks=session_blocks(rules, events, day), symbols=symbols, id_factory=new_id,
                    position_cap_usd=position_cap_usd, emit=emit)
    cols = list(bars.items())
    for ts in range(trader.start_ts, trader.end_ts):
        secs = {sym: b[ts] for sym, b in cols if ts in b}
        broker.on_second(ts, secs)
        trader.on_second(ts, secs)
    if trader.trades:
        trader.close_out("could not be closed")
    return DayResult(day, cash, broker.equity(), trader.closed, trader.skipped, trader.halted)


def run_days(store: BarStore, days: list[date], settings: dict, instructions: dict, weights: Weights, fees: FeeTable,
             events: Iterable[CalendarEvent] = (), cash: float = 10_000.0, symbols: tuple[str, ...] = SYMBOLS,
             on_day=None) -> RunResult:
    """Replay several days in order, carrying the money forward."""
    out = RunResult()
    events = list(events)
    all_days = store.days()
    for day in days:
        r = run_day(day, store.load(day), store.profiles_before(day, all_days), settings, instructions, weights, fees,
                    events, cash, symbols)
        cash = r.end_equity
        out.days.append(r)
        if on_day:
            on_day(r)
    return out


def t_value(xs: list[float]) -> float:
    """The average in units of its own uncertainty. Around zero for luck; above 2 is rarely luck."""
    n = len(xs)
    if n < 2 or not any(xs):
        return 0.0
    mean = sum(xs) / n
    sd = (sum((x - mean) ** 2 for x in xs) / (n - 1)) ** 0.5
    return round(max(-99.0, min(99.0, mean / max(sd / n**0.5, 1e-9))), 2)


def summarize(days: list[DayResult], start_money: float) -> dict[str, Any]:
    """The headline numbers of a run."""
    trades = [t for d in days for t in d.trades]
    peak = equity = start_money
    drop = 0.0
    for t in sorted(trades, key=lambda t: t["exit_ts"]):
        equity += t["net"]
        peak = max(peak, equity)
        drop = max(drop, peak - equity)
    wins = sum(t["net"] > 0 for t in trades)
    return {
        "days": len(days), "trades": len(trades), "net": round(sum(t["net"] for t in trades), 2),
        "gross": round(sum(t["gross"] for t in trades), 2), "cost": round(sum(t["cost"] for t in trades), 2),
        "win_rate": round(wins / len(trades), 4) if trades else None, "largest_drop": round(drop, 2),
        "largest_drop_pct": round(drop / start_money * 100, 3), "start_money": start_money,
        "end_money": round(equity, 2),
    }
