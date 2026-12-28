"""Economic dates loaded on first run. The daily refresh replaces them with the publishers' own calendars.

Fed: the revised 2027 schedule published on November 12, 2026 (federalreserve.gov). The October 26-27
meeting is a strategy meeting without a policy decision, so it is left out.
Prices and jobs: the Bureau of Labor Statistics 2027 schedule (bls.gov), first quarter.
"""

from datetime import date

_FED = [(2027, 1, 27), (2027, 3, 17), (2027, 4, 28), (2027, 6, 9), (2027, 7, 28), (2027, 9, 15), (2027, 11, 17)]
_CPI = [(2027, 1, 13), (2027, 2, 11), (2027, 3, 10), (2027, 4, 13)]
# The February report is listed for March 9 at 10:00
_JOBS = [((2027, 1, 8), "08:30", False), ((2027, 2, 5), "08:30", True), ((2027, 3, 9), "10:00", True), ((2027, 4, 2), "08:30", True)]


def _row(kind: str, day: tuple, time: str, title: str, source: str, confirmed: bool = True) -> dict:
    return {"kind": kind, "day": date(*day), "time": time, "title": title, "source": source, "confirmed": confirmed,
            "symbol": None, "end_day": None}


CALENDAR: list[dict] = [
    *(_row("fed", d, "14:00", "Fed interest-rate decision", "Federal Reserve") for d in _FED),
    *(_row("cpi", d, "08:30", "Consumer price index", "BLS") for d in _CPI),
    *(_row("jobs", d, t, "Jobs report", "BLS", ok) for d, t, ok in _JOBS),
    {"kind": "deliveries", "symbol": "TSLA", "day": date(2027, 1, 2), "end_day": date(2027, 1, 5), "time": None,
     "title": "Tesla quarterly deliveries", "source": "estimate", "confirmed": False},
    {"kind": "bank_earnings", "symbol": None, "day": date(2027, 1, 13), "end_day": date(2027, 1, 15), "time": None,
     "title": "Large-bank earnings", "source": "estimate", "confirmed": False},
]
