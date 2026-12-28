"""Outside formats: Alpaca paging, DXLink, SEC, BLS and Bank of Israel."""

from datetime import date

import httpx

from yaniv.clock import iso_utc, session
from yaniv.feed.alpaca import AlpacaHistory, completeness, parse_ts
from yaniv.feed.dxlink import DxLinkFeed
from yaniv.model import Sec as Bar
from yaniv.sources import calendars, fx
from yaniv.sources.sec import parse_facts, parse_reports

DAY = date(2027, 1, 11)


def test_parse_ts():
    assert parse_ts("2027-01-11T14:30:00Z", {}) == session(DAY).open_ts
    assert abs(parse_ts("2027-01-11T14:30:01.250000001Z", {}) - session(DAY).open_ts - 1.25) < 1e-6


def fake_alpaca(size_scale=1):
    o = session(DAY).open_ts

    def at(s, frac):
        return iso_utc(o + s)[:-1] + f".{frac}Z"

    quotes = [
        {"t": iso_utc(o - 5), "bp": 100.00, "bs": 5 * size_scale, "ap": 100.02, "as": 5 * size_scale, "c": ["R"]},
        {"t": at(0, 5), "bp": 100.01, "bs": 7 * size_scale, "ap": 100.02, "as": 5 * size_scale},
        {"t": at(1, 1), "bp": 100.03, "bs": 7 * size_scale, "ap": 100.02, "as": 5 * size_scale},  # crossed: ignored
    ]
    trades = [
        {"t": at(0, 6), "p": 100.02, "s": 30, "c": ["@"]}, {"t": at(0, 7), "p": 100.01, "s": 10, "c": ["@", "I"]},
        {"t": at(2, 1), "p": 90.0, "s": 999, "c": ["@", "W"]},  # average-price print: ignored
        {"t": at(3, 1), "p": 100.02, "s": 5, "c": ["@"]},
    ]
    pages = {"quotes": [quotes[:2], quotes[2:]], "trades": [trades[:3], trades[3:]]}

    def handle(req):
        kind = req.url.path.rpartition("/")[2]
        p = dict(req.url.params)
        assert p["feed"] == "sip" and p["limit"] == "10000"
        n = int(p.get("page_token", 0))
        nxt = str(n + 1) if n + 1 < len(pages[kind]) else None
        return httpx.Response(200, json={kind: {"NVDA": pages[kind][n]}, "next_page_token": nxt})

    return AlpacaHistory("k", "s", httpx.MockTransport(handle), per_minute=100_000)


async def test_alpaca_builds_bars():
    bars, raw = await fake_alpaca().build_day(DAY, "NVDA")
    o = session(DAY).open_ts
    assert bars[0][0] == o and len(bars) == 23400
    b = bars[0][1]
    assert (b.o, b.h, b.l, b.c, b.v, b.bv, b.sv) == (100.02, 100.02, 100.01, 100.01, 40, 30, 10)
    assert (b.bid, b.bsz, b.ofi) == (100.01, 7, 7.0 - 5 + 5)  # better bid: +7; unchanged ask: -5 +5
    assert bars[1][1].bid == 100.01 and bars[2][1].v == 0 and bars[3][1].v == 5
    assert bars[10][1].age >= 9
    assert len(raw["trades"]["t"]) == 4


async def test_completeness():
    o = session(DAY).open_ts
    live = {"NVDA": {o + i: Bar(1, 1, 1, 1, 9, 1, 0, 0, 9, 1, 1.01, 1, 1, 0) for i in range(120)}}

    def handle(req):
        return httpx.Response(200, json={"bars": {"NVDA": [{"t": iso_utc(o + 60 * m), "v": 600} for m in range(3)]}, "next_page_token": None})

    a = AlpacaHistory("k", "s", httpx.MockTransport(handle), per_minute=100_000)
    r = (await completeness(a, DAY, live))["NVDA"]
    assert r["coverage"] == 0.9 and r["missing_minutes"] == 1


def test_dxlink_compact_events():
    async def creds():
        return "", ""

    f = DxLinkFeed(("NVDA", "SPY"), creds)
    f.on_data(["Quote", ["Quote", "NVDA", 141.82, 141.83, 900.0, 300.0, "Quote", "SPY", 690.0, 690.01, 100, 100]], now=1000.1)
    f.on_data(["TimeAndSale", ["TimeAndSale", "NVDA", 1000100, 141.83, 50, "BUY", True, "NEW",
                               "TimeAndSale", "NVDA", 1000100, 141.82, 20, "SELL", True, "NEW",
                               "TimeAndSale", "NVDA", 1000100, 141.82, 999, "SELL", False, "NEW"]], now=1000.2)
    f.on_data(["Quote", ["Quote", "NVDA", "NaN", 141.83, 1, 1]], now=1000.3)
    got = f.take(1000)
    n = got["NVDA"]
    assert (n.bid, n.ask, n.v, n.bv, n.sv) == (141.82, 141.83, 70, 50, 20)
    assert f.take(1001) == {}, "a second without any event is silence"
    # Prices that arrive 15 minutes late must never be traded on
    for _ in range(60):
        f.on_data(["TimeAndSale", ["TimeAndSale", "NVDA", 100_000, 141.8, 5, "BUY", True, "NEW"]], now=1002.0)
    assert f.delayed and f.take(1002) == {}


def test_sec_parsing():
    def fact(start, end, val, filed="2026-02-01", form="10-K"):
        return {"start": start, "end": end, "val": val, "filed": filed, "form": form}

    doc = {"facts": {"us-gaap": {
        "Revenues": {"units": {"USD": [fact("2025-01-01", "2025-12-31", 90, "2026-02-01"), fact("2025-01-01", "2025-12-31", 100, "2026-03-01"),
                                       fact("2025-10-01", "2025-12-31", 30), fact("2025-07-01", "2025-12-31", 55)]}},
        "NetIncomeLoss": {"units": {"USD": [fact("2025-01-01", "2025-12-31", 25)]}},
        "EarningsPerShareDiluted": {"units": {"USD/shares": [fact("2025-01-01", "2025-12-31", 1.5)]}}}}}
    rows = {r["period"]: r for r in parse_facts(doc)}
    assert set(rows) == {"FY2025", "2025-12 Q"}
    assert rows["FY2025"]["revenue"] == 100 and rows["FY2025"]["net_margin"] == 0.25 and rows["FY2025"]["eps"] == 1.5
    subs = {"filings": {"recent": {"form": ["8-K", "8-K", "10-Q"], "items": ["2.02,9.01", "5.02", ""],
                                   "acceptanceDateTime": ["2026-11-19T21:21:12.000Z", "2026-11-01T21:00:00.000Z", "2026-11-20T21:00:00.000Z"]}}}
    assert parse_reports(subs) == [{"day": date(2026, 11, 19), "time": "16:21", "confirmed": True, "source": "SEC 8-K"}]


def test_bls_calendar():
    ics = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART;TZID=US-Eastern:20270113T083000\r\nSUMMARY:Consumer Price\r\n  Index\r\nEND:VEVENT\r\n"
           "BEGIN:VEVENT\r\nDTSTART:20270309T150000Z\r\nSUMMARY:Employment Situation\r\nEND:VEVENT\r\n"
           "BEGIN:VEVENT\r\nDTSTART:20270309T150000Z\r\nSUMMARY:Metropolitan Area Employment\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    assert [(r["kind"], r["day"], r["time"]) for r in calendars.parse_ics(ics)] == [
        ("cpi", date(2027, 1, 13), "08:30"), ("jobs", date(2027, 3, 9), "10:00")]


def test_fx():
    text = "SERIES_CODE,TIME_PERIOD,OBS_VALUE\nRER_USD_ILS,2027-01-11,3.21\nRER_USD_ILS,2027-01-12,\n"
    assert fx.parse(text) == {date(2027, 1, 11): 3.21}
