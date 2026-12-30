"""Company results and past report dates from SEC filings (data.sec.gov, free)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from typing import Any

import httpx

from ..clock import NY
from ..thresholds import MAX_DAYS_BETWEEN

REVENUE = ("RevenueFromContractWithCustomerExcludingAssessedTax", "RevenuesNetOfInterestExpense", "Revenues", "SalesRevenueNet")
SOURCE = "SEC 8-K"
MIN_DAYS_BETWEEN = 78  # since 2021 the first ten stocks' reports were 79 or more days apart, and other releases came at most 77 days after a report


class Sec:
    """The SEC asks automated clients to identify themselves; set SEC_USER_AGENT to something it can reach."""

    def __init__(self, user_agent: str, transport: httpx.AsyncBaseTransport | None = None):
        self.http = httpx.AsyncClient(base_url="https://data.sec.gov", headers={"User-Agent": user_agent}, timeout=30, transport=transport)

    async def fundamentals(self, cik: int) -> list[dict[str, Any]]:
        r = await self.http.get(f"/api/xbrl/companyfacts/CIK{cik:010d}.json")
        r.raise_for_status()
        return parse_facts(r.json())

    async def filings(self, cik: int, since: date) -> list[dict[str, Any]]:
        """Every 8-K since a day: news that a company must report, with the kinds of news in it."""
        r = await self.http.get(f"/submissions/CIK{cik:010d}.json")
        r.raise_for_status()
        doc = r.json()["filings"]
        out = parse_filings(doc["recent"])
        if min(doc["recent"]["filingDate"], default="") > since.isoformat():  # a bank files a thousand papers in days
            for page in doc.get("files", []):
                if page["filingTo"] >= since.isoformat():
                    await asyncio.sleep(0.15)  # the SEC allows ten requests a second
                    r = await self.http.get(f"/submissions/{page['name']}")
                    r.raise_for_status()
                    out += parse_filings(r.json())
        first = datetime(since.year, since.month, since.day, tzinfo=NY).timestamp()
        return [x for x in out if x["ts"] >= first]

    async def report_dates(self, cik: int, known: Iterable[dict[str, Any]] = (), limit: int = 24) -> list[dict[str, Any]]:
        """The last `limit` earnings reports, newest first. `known` are the ones found before.

        The first page holds a company's newest thousand or so filings. A bank files that many in days, so older
        pages are read until the list has no hole. With the earlier finds at hand that is only a few pages.
        """
        r = await self.http.get(f"/submissions/CIK{cik:010d}.json")
        r.raise_for_status()
        doc = r.json()["filings"]
        found = {x["day"]: x for x in known} | {x["day"]: x for x in parse_releases(doc["recent"])}
        since = min(doc["recent"]["filingDate"], default="")
        for page in sorted(doc.get("files", []), key=lambda p: p["filingTo"], reverse=True):
            if _complete(real_reports(found.values())[:limit], limit, since):
                break
            await asyncio.sleep(0.15)  # the SEC allows ten requests a second
            r = await self.http.get(f"/submissions/{page['name']}")
            r.raise_for_status()
            found |= {x["day"]: x for x in parse_releases(r.json())}
            since = page["filingFrom"]
        return real_reports(found.values())[:limit]

    async def all_reports(self, ciks: tuple[int, ...], known: Iterable[dict[str, Any]] = (), limit: int = 24) -> list[dict[str, Any]]:
        """The same for a stock whose company was replaced by another one."""
        found = {x["day"]: x for x in known}
        for cik in ciks:
            found |= {x["day"]: x for x in await self.report_dates(cik, found.values(), limit)}
        return sorted(found.values(), key=lambda x: x["day"], reverse=True)[:limit] if len(ciks) > 1 else list(found.values())[:limit]


def parse_facts(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """Quarterly and yearly revenue, EPS and net margin."""
    facts = doc.get("facts", {}).get("us-gaap", {})

    def series(tag: str, unit: str) -> dict[tuple[str, date], float]:
        out: dict[tuple[str, date], tuple[str, float]] = {}
        for x in facts.get(tag, {}).get("units", {}).get(unit, []):
            if "start" not in x or not x.get("form", "").startswith(("10-K", "10-Q")):
                continue
            end = date.fromisoformat(x["end"])
            days = (end - date.fromisoformat(x["start"])).days
            kind = "Q" if 80 <= days <= 100 else "FY" if 350 <= days <= 380 else None
            if kind and x["filed"] >= out.get((kind, end), ("", 0.0))[0]:  # the latest filing corrects earlier ones
                out[(kind, end)] = (x["filed"], float(x["val"]))
        return {k: v for k, (_, v) in out.items()}

    revenue: dict[tuple[str, date], float] = {}
    for tag in reversed(REVENUE):
        revenue.update(series(tag, "USD"))
    eps = series("EarningsPerShareDiluted", "USD/shares")
    income = series("NetIncomeLoss", "USD")
    rows = []
    for (kind, end), rev in sorted(revenue.items(), key=lambda kv: kv[0][1]):
        inc = income.get((kind, end))
        rows.append({"period": f"FY{end.year}" if kind == "FY" else f"{end:%Y-%m} Q", "end_date": end, "revenue": rev,
                     "eps": eps.get((kind, end)), "net_margin": inc / rev if inc is not None and rev else None, "source": "SEC"})
    quarters = [r for r in rows if r["period"].endswith("Q")][-20:]
    return [r for r in rows if r["period"].startswith("FY")][-6:] + quarters


def parse_filings(page: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"id": f"f{number}", "ts": int(datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()), "items": items}
            for form, number, items, at in zip(page["form"], page["accessionNumber"], page["items"], page["acceptanceDateTime"], strict=True) if form == "8-K"]


def parse_releases(page: dict[str, Any]) -> list[dict[str, Any]]:
    """Every 8-K with item 2.02, results of operations. That is each earnings report, and some other news."""
    out: dict[date, dict[str, Any]] = {}
    for form, items, at in zip(page["form"], page["items"], page["acceptanceDateTime"], strict=True):
        if form == "8-K" and "2.02" in items.split(","):
            t = datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone(NY)
            out.setdefault(t.date(), {"day": t.date(), "time": t.strftime("%H:%M"), "confirmed": True, "source": SOURCE})
    return list(out.values())


def real_reports(releases: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The earnings reports among the releases, newest first.

    Tesla files its car deliveries, and others an early warning, under the same item some weeks before the report.
    So the last release of each calendar quarter is the report. In the newest quarter the report may still be to come:
    there a release counts only if it is far enough from the report before it.
    """
    last: dict[tuple[int, int], dict[str, Any]] = {}
    for r in sorted(releases, key=lambda r: r["day"]):
        last[r["day"].year, (r["day"].month - 1) // 3] = r
    out = list(last.values())
    if len(out) > 1 and (out[-1]["day"] - out[-2]["day"]).days < MIN_DAYS_BETWEEN:
        out.pop()
    return out[::-1]


def _complete(reports: list[dict[str, Any]], limit: int, since: str) -> bool:
    """Whether filings from before `since` cannot add a report."""
    days = [r["day"] for r in reports]
    return (len(days) == limit and since <= (days[0] + timedelta(days=MIN_DAYS_BETWEEN)).isoformat()
            and all((a - b).days <= MAX_DAYS_BETWEEN["earnings"] for a, b in zip(days, days[1:], strict=False)))
