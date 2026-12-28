"""Company results and past report dates from SEC filings (data.sec.gov, free)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import httpx

from ..clock import NY

REVENUE = ("RevenueFromContractWithCustomerExcludingAssessedTax", "RevenuesNetOfInterestExpense", "Revenues", "SalesRevenueNet")


class Sec:
    """The SEC asks automated clients to identify themselves; set SEC_USER_AGENT to something it can reach."""

    def __init__(self, user_agent: str, transport: httpx.AsyncBaseTransport | None = None):
        self.http = httpx.AsyncClient(base_url="https://data.sec.gov", headers={"User-Agent": user_agent}, timeout=30, transport=transport)

    async def fundamentals(self, cik: int) -> list[dict[str, Any]]:
        r = await self.http.get(f"/api/xbrl/companyfacts/CIK{cik:010d}.json")
        r.raise_for_status()
        return parse_facts(r.json())

    async def report_dates(self, cik: int, limit: int = 24) -> list[dict[str, Any]]:
        r = await self.http.get(f"/submissions/CIK{cik:010d}.json")
        r.raise_for_status()
        return parse_reports(r.json())[:limit]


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


def parse_reports(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """Past earnings releases: 8-K filings with item 2.02, newest first."""
    f = doc["filings"]["recent"]
    out, seen = [], set()
    for form, items, at in zip(f["form"], f["items"], f["acceptanceDateTime"], strict=True):
        if form != "8-K" or "2.02" not in items:
            continue
        t = datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone(NY)
        if t.date() in seen:
            continue
        seen.add(t.date())
        out.append({"day": t.date(), "time": t.strftime("%H:%M"), "confirmed": True, "source": "SEC 8-K"})
    return out
