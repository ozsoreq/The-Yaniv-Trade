"""Economic dates loaded on first run. The daily refresh replaces the coming ones with the publishers' own calendars.

Past dates are the days on which each report really came out, so that long tests pause where Live would have:
- Fed: decision days from federalreserve.gov/monetarypolicy/fomccalendars.htm and the 2026 FOMC press releases.
- Prices: bls.gov/schedule/2024 to /2026, and the release archive (bls.gov/bls/news-release/cpi.htm).
- Jobs: the same schedules and bls.gov/cps/publications/release-calendar.htm.
- The government shutdowns moved some of them (bls.gov/bls/2025-lapse-revised-release-dates.htm and
  bls.gov/bls/092025-cpi-reschedule-notice.htm). September 2025 prices came out on October 24 and jobs on November 20;
  the October 2025 reports were cancelled; November 2025 jobs came on December 16 and prices on December 18;
  January 2026 jobs came on February 11 and prices on February 13.

Fed: the revised 2027 schedule published on November 12, 2026 (federalreserve.gov). The October 26-27
meeting is a strategy meeting without a policy decision, so it is left out.
Prices and jobs: the Bureau of Labor Statistics 2027 schedule (bls.gov), first quarter.
"""

from datetime import date

_PAST_FED = [
    (2024, 12, 18),
    (2025, 1, 29), (2025, 3, 19), (2025, 5, 7), (2025, 6, 18), (2025, 7, 30), (2025, 9, 17), (2025, 10, 29), (2025, 12, 10),
    (2026, 1, 28), (2026, 3, 18), (2026, 4, 29), (2026, 6, 17), (2026, 7, 29), (2026, 9, 16), (2026, 10, 28), (2026, 12, 9),
]
_PAST_CPI = [
    (2024, 12, 11),
    (2025, 1, 15), (2025, 2, 12), (2025, 3, 12), (2025, 4, 10), (2025, 5, 13), (2025, 6, 11), (2025, 7, 15), (2025, 8, 12),
    (2025, 9, 11), (2025, 10, 24), (2025, 12, 18),
    (2026, 1, 13), (2026, 2, 13), (2026, 3, 11), (2026, 4, 10), (2026, 5, 12), (2026, 6, 10), (2026, 7, 14), (2026, 8, 12),
    (2026, 9, 11), (2026, 10, 14), (2026, 11, 10), (2026, 12, 10),
]
_PAST_JOBS = [
    (2024, 12, 6),
    (2025, 1, 10), (2025, 2, 7), (2025, 3, 7), (2025, 4, 4), (2025, 5, 2), (2025, 6, 6), (2025, 7, 3), (2025, 8, 1),
    (2025, 9, 5), (2025, 11, 20), (2025, 12, 16),
    (2026, 1, 9), (2026, 2, 11), (2026, 3, 6), (2026, 4, 3), (2026, 5, 8), (2026, 6, 5), (2026, 7, 2), (2026, 8, 7),
    (2026, 9, 4), (2026, 10, 2), (2026, 11, 6), (2026, 12, 4),
]
_FED = [(2027, 1, 27), (2027, 3, 17), (2027, 4, 28), (2027, 6, 9), (2027, 7, 28), (2027, 9, 15), (2027, 11, 17)]
_CPI = [(2027, 1, 13), (2027, 2, 11), (2027, 3, 10), (2027, 4, 13)]
# The February report is listed for March 9 at 10:00
_JOBS = [((2027, 1, 8), "08:30", False), ((2027, 2, 5), "08:30", True), ((2027, 3, 9), "10:00", True), ((2027, 4, 2), "08:30", True)]


def _row(kind: str, day: tuple, time: str, title: str, source: str, confirmed: bool = True) -> dict:
    return {"kind": kind, "day": date(*day), "time": time, "title": title, "source": source, "confirmed": confirmed,
            "symbol": None, "end_day": None}


CALENDAR: list[dict] = [
    *(_row("fed", d, "14:00", "Fed interest-rate decision", "Federal Reserve") for d in _PAST_FED + _FED),
    *(_row("cpi", d, "08:30", "Consumer price index", "BLS") for d in _PAST_CPI + _CPI),
    *(_row("jobs", d, t, "Jobs report", "BLS", ok) for d, t, ok in [*((d, "08:30", True) for d in _PAST_JOBS), *_JOBS]),
    {"kind": "deliveries", "symbol": "TSLA", "day": date(2027, 1, 2), "end_day": date(2027, 1, 5), "time": None,
     "title": "Tesla quarterly deliveries", "source": "estimate", "confirmed": False},
    {"kind": "bank_earnings", "symbol": None, "day": date(2027, 1, 13), "end_day": date(2027, 1, 15), "time": None,
     "title": "Large-bank earnings", "source": "estimate", "confirmed": False},
]
