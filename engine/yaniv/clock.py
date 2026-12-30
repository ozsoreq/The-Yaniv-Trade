"""New York market time: sessions, holidays and early closes.

The engine works in New York time throughout. Timestamps are integer epoch seconds (UTC).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
ISRAEL = ZoneInfo("Asia/Jerusalem")

REGULAR_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
EARLY_CLOSE = time(13, 0)
EXTENDED_OPEN = time(8, 0)
EXTENDED_CLOSE = time(18, 0)

# One-off closures that no rule predicts.
SPECIAL_CLOSURES = {date(2018, 12, 5), date(2025, 1, 9)}  # National days of mourning


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    last = nxt - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _easter(year: int) -> date:
    a, b, c = year % 19, year // 100, year % 100
    d, e = divmod(b, 4)
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month, day = divmod(h + ell - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _observed(d: date) -> date:
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


@lru_cache(maxsize=64)
def holidays(year: int) -> dict[date, str]:
    out = {
        _nth_weekday(year, 1, 0, 3): "Martin Luther King Jr. Day",
        _nth_weekday(year, 2, 0, 3): "Presidents' Day",
        _easter(year) - timedelta(days=2): "Good Friday",
        _last_weekday(year, 5, 0): "Memorial Day",
        _observed(date(year, 7, 4)): "Independence Day",
        _nth_weekday(year, 9, 0, 1): "Labor Day",
        _nth_weekday(year, 11, 3, 4): "Thanksgiving",
        _observed(date(year, 12, 25)): "Christmas",
    }
    if year >= 2022:  # the market was open on this day before
        out[_observed(date(year, 6, 19))] = "Juneteenth"
    new_year = date(year, 1, 1)
    # NYSE does not observe a Saturday New Year's Day on the preceding Friday.
    if new_year.weekday() != 5:
        out[_observed(new_year)] = "New Year's Day"
    for d in SPECIAL_CLOSURES:
        if d.year == year:
            out[d] = "Special closure"
    return out


@lru_cache(maxsize=64)
def early_closes(year: int) -> set[date]:
    days = {_nth_weekday(year, 11, 3, 4) + timedelta(days=1)}
    for d in (date(year, 7, 3), date(year, 12, 24)):
        if d.weekday() < 5 and d not in holidays(year):
            days.add(d)
    return days


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in holidays(d.year)


def next_trading_day(d: date) -> date:
    d += timedelta(days=1)
    while not is_trading_day(d):
        d += timedelta(days=1)
    return d


def previous_trading_day(d: date) -> date:
    d -= timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def trading_days(start: date, end: date) -> list[date]:
    out, d = [], start
    while d <= end:
        if is_trading_day(d):
            out.append(d)
        d += timedelta(days=1)
    return out


def ny_ts(d: date, t: time) -> int:
    return int(datetime.combine(d, t, tzinfo=NY).timestamp())


def ny_datetime(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, NY)


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def ny_today() -> date:
    return datetime.now(NY).date()


@dataclass(frozen=True, slots=True)
class Session:
    """One regular trading session. `open_ts` and `close_ts` are epoch seconds."""

    day: date
    open_ts: int
    close_ts: int

    @property
    def seconds(self) -> int:
        return self.close_ts - self.open_ts

    @property
    def is_early_close(self) -> bool:
        return self.seconds < 6 * 3600

    def ny_seconds(self, ts: int) -> int:
        """Seconds since New York midnight. Sessions never contain a clock change."""
        return 34200 + ts - self.open_ts

    def minute(self, ts: int) -> int:
        return max(0, min(389, (ts - self.open_ts) // 60))


@lru_cache(maxsize=1024)
def session(d: date) -> Session:
    close = EARLY_CLOSE if d in early_closes(d.year) else REGULAR_CLOSE
    return Session(d, ny_ts(d, REGULAR_OPEN), ny_ts(d, close))


def parse_hhmm(value: str) -> int:
    """'15:50' -> seconds since midnight."""
    h, m = value.split(":")
    return int(h) * 3600 + int(m) * 60
