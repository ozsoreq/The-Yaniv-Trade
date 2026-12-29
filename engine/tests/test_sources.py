"""Outside formats: Alpaca paging, DXLink, SEC, BLS and Bank of Israel."""

import asyncio
from datetime import date

import httpx

from yaniv.clock import iso_utc, session
from yaniv.feed.alpaca import AlpacaHistory, completeness, parse_ts
from yaniv.feed.dxlink import DxLinkFeed
from yaniv.model import Sec as Bar
from yaniv.sources import calendars, fx
from yaniv.sources.sec import Sec, parse_facts, parse_releases, real_reports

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
    page = _page(("8-K", "2.02,9.01", "2026-11-19T21:21:12.000Z"), ("8-K", "5.02", "2026-11-01T21:00:00.000Z"),
                 ("10-Q", "", "2026-11-20T21:00:00.000Z"), ("8-K/A", "2.02", "2026-11-25T21:00:00.000Z"))
    assert parse_releases(page) == [{"day": date(2026, 11, 19), "time": "16:21", "confirmed": True, "source": "SEC 8-K"}]


def _page(*filings):
    return {"form": [f[0] for f in filings], "items": [f[1] for f in filings], "acceptanceDateTime": [f[2] for f in filings],
            "filingDate": [f[2][:10] for f in filings]}


def _release(day):
    return {"day": date.fromisoformat(day), "time": "16:10", "confirmed": True, "source": "SEC 8-K"}


def test_deliveries_and_early_warnings_are_not_earnings():
    # Tesla's real filings, with the car deliveries at the start of each quarter
    tesla = ["2026-10-02", "2026-07-22", "2026-07-02", "2026-04-22", "2026-04-02", "2026-01-28", "2026-01-02", "2025-10-22"]
    days = lambda xs: [r["day"].isoformat() for r in real_reports(map(_release, xs))]  # noqa: E731
    assert days(tesla) == ["2026-07-22", "2026-04-22", "2026-01-28", "2025-10-22"]  # the third quarter's report is still to come
    assert days(["2026-10-21", *tesla])[0] == "2026-10-21"
    assert days(["2022-05-25", "2022-08-08", "2022-08-24", "2022-11-16"]) == ["2022-11-16", "2022-08-24", "2022-05-25"]  # Nvidia's warning
    assert days(["2026-04-29", "2026-02-05"]) == ["2026-04-29", "2026-02-05"]  # Amazon, 83 days
    assert days(["2025-04-24", "2025-02-04"]) == ["2025-04-24", "2025-02-04"]  # Google, 79 days, the shortest


def test_older_filings_are_read_until_no_report_is_missing():
    days = ["2026-10-13", "2026-07-14", "2026-04-14", "2026-01-13", "2025-10-14"]
    filing = lambda d: ("8-K", "2.02,9.01", d + "T10:30:00.000Z")  # noqa: E731
    pages = {f"p{i}.json": _page(("424B2", "", d + "T10:00:00.000Z"), filing(d)) for i, d in enumerate(days)}
    main = {"filings": {"recent": _page(("424B2", "", "2026-12-23T10:00:00.000Z")),
                        "files": [{"name": f"p{i}.json", "filingFrom": d, "filingTo": d} for i, d in enumerate(days)]}}
    asked = []

    def answer(req):
        name = req.url.path.rsplit("/", 1)[1]
        asked.append(name)
        return httpx.Response(200, json=pages.get(name, main))

    async def go(known):
        asked.clear()
        rows = await Sec("test", httpx.MockTransport(answer)).report_dates(1, known, limit=4)
        return [r["day"].isoformat() for r in rows], len(asked) - 1

    assert asyncio.run(go([])) == (days[:4], 4)
    assert asyncio.run(go([_release(d) for d in days[:4]])) == (days[:4], 0)  # nothing new since: one request
    assert asyncio.run(go([_release(d) for d in days[1:]])) == (days[:4], 1)  # the newest was missed
    assert asyncio.run(go([_release(d) for d in (days[0], days[1], days[3], days[4])])) == (days[:4], 3)  # a hole


def test_bls_calendar():
    ics = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART;TZID=US-Eastern:20270113T083000\r\nSUMMARY:Consumer Price\r\n  Index\r\nEND:VEVENT\r\n"
           "BEGIN:VEVENT\r\nDTSTART:20270309T150000Z\r\nSUMMARY:Employment Situation\r\nEND:VEVENT\r\n"
           "BEGIN:VEVENT\r\nDTSTART:20270309T150000Z\r\nSUMMARY:Metropolitan Area Employment\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    assert [(r["kind"], r["day"], r["time"]) for r in calendars.parse_ics(ics)] == [
        ("cpi", date(2027, 1, 13), "08:30"), ("jobs", date(2027, 3, 9), "10:00")]


def test_fx():
    text = "SERIES_CODE,TIME_PERIOD,OBS_VALUE\nRER_USD_ILS,2027-01-11,3.21\nRER_USD_ILS,2027-01-12,\n"
    assert fx.parse(text) == {date(2027, 1, 11): 3.21}
