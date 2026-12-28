"""Turns calendar events into the time windows in which a stock may not be entered."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, time

from ..capabilities import Rules
from ..clock import Session, ny_ts, previous_trading_day, session

NEWS_KINDS = {"fed": "Fed announcement", "cpi": "inflation report", "ppi": "producer price report",
              "pce": "PCE inflation report", "jobs": "jobs report"}
KINDS = {**NEWS_KINDS, "earnings": "earnings report", "retail_sales": "retail sales data",
         "bank_earnings": "large-bank earnings", "split": "stock split or share change",
         "product_launch": "product launch", "court_ruling": "court ruling", "deliveries": "quarterly deliveries",
         "export_limits": "chip export news", "other": "event"}

BY_USER = "entered by you"


@dataclass(frozen=True)
class CalendarEvent:
    kind: str
    day: date
    symbol: str | None = None
    at: time | None = None  # New York time; None when unknown
    end_day: date | None = None  # last day, for a window of possible dates
    title: str = ""
    confirmed: bool = True
    for_all: bool = False  # entered by the user for all stocks, so it pauses all of them

    @property
    def last_day(self) -> date:
        return self.end_day or self.day

    @classmethod
    def from_dict(cls, d: dict) -> CalendarEvent:
        at = d.get("time")
        return cls(d["kind"], _date(d["day"]), d.get("symbol"),
                   time.fromisoformat(at) if at else None,
                   _date(d["end_day"]) if d.get("end_day") else None, d.get("title") or "",
                   bool(d.get("confirmed", True)),
                   d.get("for_all", d.get("source") == BY_USER and not d.get("symbol")))

    def to_dict(self) -> dict:
        return {"kind": self.kind, "day": self.day.isoformat(), "symbol": self.symbol,
                "time": self.at.strftime("%H:%M") if self.at else None,
                "end_day": self.end_day.isoformat() if self.end_day else None, "title": self.title,
                "confirmed": self.confirmed, "for_all": self.for_all}


def _date(v: str | date) -> date:
    return v if isinstance(v, date) else date.fromisoformat(v)


Window = tuple[int, int, str]


def _is_after_close(e: CalendarEvent) -> bool | None:
    return None if e.at is None else e.at >= time(12, 0)


def _report_touches(e: CalendarEvent, s: Session) -> bool:
    """Is this session the report day, or the first session after an evening report?"""
    if e.day <= s.day <= e.last_day:
        return True
    return _is_after_close(e) is not False and e.last_day == previous_trading_day(s.day)


def blocks_for(symbol: str, rules: Rules, events: Iterable[CalendarEvent], s: Session) -> list[Window]:
    """All windows of session `s` in which `symbol` may not open new trades."""
    out: list[Window] = []
    whole = (s.open_ts - 6 * 3600, s.close_ts + 6 * 3600)
    avoid = set(rules.extra.get("avoid_events") or ())
    peers = set(rules.extra.get("avoid_reports_of") or ())
    for e in events:
        if e.kind == "earnings":
            if e.symbol == symbol and rules.on("earnings_block"):
                out += _earnings_windows(symbol, rules, e, s)
            elif e.symbol in peers and e.confirmed and _report_touches(e, s):
                out.append((*whole, f"{e.symbol} is reporting earnings"))
            continue
        today = e.day <= s.day <= e.last_day
        if not today:
            continue
        if e.kind in avoid and e.symbol in (None, symbol):
            out.append((*whole, f"{e.title or KINDS.get(e.kind, e.kind)} today"))
        elif e.symbol == symbol or (e.for_all and e.kind not in NEWS_KINDS):
            out.append((*whole, f"{e.title or KINDS.get(e.kind, e.kind)} today"))
        if e.kind in NEWS_KINDS and rules.on("news_block"):
            name = KINDS[e.kind]
            if e.at is None:
                out.append((*whole, f"{name} today, time unknown"))
            else:
                t = ny_ts(e.day, e.at)
                out.append((t - int(rules.get("news_block", "minutes_before") * 60),
                            t + int(rules.get("news_block", "minutes_after") * 60), name))
    return out


def _earnings_windows(symbol: str, rules: Rules, e: CalendarEvent, s: Session) -> list[Window]:
    after_open = s.open_ts + int(rules.get("earnings_block", "minutes_after_open") * 60)
    before = int(rules.get("earnings_block", "hours_before") * 3600)
    day_start, day_end = s.open_ts - 6 * 3600, s.close_ts + 6 * 3600
    if not e.confirmed or e.last_day != e.day:
        if e.day <= s.day <= e.last_day:
            return [(day_start, day_end, "earnings date not confirmed; enter it on the stock's page")]
        return []
    late = _is_after_close(e)
    if s.day == e.day:
        if late is False:  # before the open: wait until 30 minutes after this open
            return [(day_start, max(after_open, ny_ts(e.day, e.at) + 1), "earnings report this morning")]
        if late is None:
            return [(day_start, day_end, "earnings report today, time unknown")]
        return [(ny_ts(e.day, e.at) - before, day_end, "earnings report this evening")]
    if late is not False and e.day == previous_trading_day(s.day):
        return [(day_start, after_open, "reported earnings yesterday evening")]
    return []


def session_blocks(rules: dict[str, Rules], events: Iterable[CalendarEvent], day: date) -> dict[str, list[Window]]:
    events = list(events)
    s = session(day)
    return {sym: blocks_for(sym, r, events, s) for sym, r in rules.items()}


def active_block(windows: list[Window], ts: int) -> str | None:
    for a, b, why in windows:
        if a <= ts < b:
            return why
    return None
