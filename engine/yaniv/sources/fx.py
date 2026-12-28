"""Bank of Israel dollar rates, for the shekel trade records."""

from __future__ import annotations

import csv
import io
from datetime import date

import httpx

URL = "https://edge.boi.gov.il/FusionEdgeServer/sdmx/v2/data/dataflow/BOI.STATISTICS/EXR/1.0/RER_USD_ILS"


async def usd_ils(start: date, end: date, transport: httpx.AsyncBaseTransport | None = None) -> dict[date, float]:
    async with httpx.AsyncClient(timeout=30, transport=transport, follow_redirects=True) as c:
        r = await c.get(URL, params={"startperiod": start.isoformat(), "endperiod": end.isoformat(), "format": "csv"})
        r.raise_for_status()
        return parse(r.text)


def parse(text: str) -> dict[date, float]:
    return {date.fromisoformat(row["TIME_PERIOD"]): float(row["OBS_VALUE"])
            for row in csv.DictReader(io.StringIO(text)) if row.get("OBS_VALUE")}
