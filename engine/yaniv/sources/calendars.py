"""Economic release dates from the Bureau of Labor Statistics' public calendar file."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from ..clock import NY

BLS_ICS = "https://www.bls.gov/schedule/news_release/bls.ics"
RELEASES = {"consumer price index": ("cpi", "Consumer price index"), "employment situation": ("jobs", "Jobs report"),
            "producer price index": ("ppi", "Producer price index")}


async def bls(user_agent: str, transport: httpx.AsyncBaseTransport | None = None) -> list[dict[str, Any]]:
    async with httpx.AsyncClient(headers={"User-Agent": user_agent}, timeout=30, transport=transport, follow_redirects=True) as c:
        r = await c.get(BLS_ICS)
        r.raise_for_status()
        return parse_ics(r.text)


def parse_ics(text: str) -> list[dict[str, Any]]:
    out = []
    lines = text.replace("\r\n ", "").replace("\n ", "").splitlines()
    event: dict[str, str] | None = None
    for line in lines:
        if line == "BEGIN:VEVENT":
            event = {}
        elif line == "END:VEVENT" and event is not None:
            name = event.get("SUMMARY", "").strip().lower()
            if name in RELEASES and "DTSTART" in event:
                kind, title = RELEASES[name]
                day, at = _start(event["DTSTART"])
                out.append({"kind": kind, "title": title, "day": day, "time": at, "source": "BLS", "confirmed": True, "symbol": None,
                            "end_day": None})
            event = None
        elif event is not None and ":" in line:
            key, _, value = line.partition(":")
            event[key.partition(";")[0]] = value
    return sorted(out, key=lambda r: (r["day"], r["kind"]))


def _start(v: str) -> tuple[date, str]:
    t = datetime.strptime(v.rstrip("Z"), "%Y%m%dT%H%M%S")
    if v.endswith("Z"):
        t = t.replace(tzinfo=ZoneInfo("UTC")).astimezone(NY)
    return t.date(), t.strftime("%H:%M")
