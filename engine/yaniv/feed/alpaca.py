"""Past trades and quotes from Alpaca's free plan (all US exchanges, once they are 15 minutes old).

Used for testing, for the daily completeness check, and by feed/delayed.py for Mock without a broker. Never for real money.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import orjson

from ..clock import session
from ..market.bars import BarBuilder
from ..model import Sec
from ..store.files import RAW_DAYS, BarStore
from ..universe import ALL_SYMBOLS

log = logging.getLogger(__name__)

BASE = "https://data.alpaca.markets"
PER_MINUTE = 190  # the free plan allows 200
PAGE = 10_000
NEWS_PAGE = 50  # the most that Alpaca gives at once
PART_S = 120  # save unfinished stock-days this often. Each time costs a tenth of a second of a small server
RAW_FREE_BYTES = 2 * 1024**3  # raw events are a spare copy, so a small disk goes without them
SHARES_SINCE = date(2025, 11, 3)  # quote sizes were in lots of 100 before this date
# Sale conditions that do not reflect the current price: average-price, late, prior-reference,
# derivatively priced, official open/close and extended-hours prints.
NOT_CURRENT = frozenset("BCGHMNPQRTUVWZ479")


def parse_ts(t: str, base: dict[str, int]) -> float:
    """'2027-01-11T14:30:00.012345678Z' to epoch seconds. Much faster than datetime for millions of rows."""
    d = t[:10]
    if d not in base:
        base[d] = int(datetime.fromisoformat(d).replace(tzinfo=UTC).timestamp())
    frac = t[19:-1]
    return base[d] + int(t[11:13]) * 3600 + int(t[14:16]) * 60 + int(t[17:19]) + (float(frac) if frac else 0.0)


class AlpacaHistory:
    def __init__(self, key: str, secret: str, transport: httpx.AsyncBaseTransport | None = None, per_minute: int = PER_MINUTE):
        self.http = httpx.AsyncClient(base_url=BASE, headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}, timeout=60,
                                      transport=transport)
        self._gap = 60 / per_minute
        self._next = 0.0
        self.requests = 0

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        for attempt in range(8):
            now = time.monotonic()
            at = max(now, self._next)
            self._next = at + self._gap
            await asyncio.sleep(at - now)
            self.requests += 1
            try:
                r = await self.http.get(path, params=params)
            except httpx.TransportError:
                await asyncio.sleep(2**attempt)
                continue
            if r.status_code == 429 or r.status_code >= 500:
                await asyncio.sleep(min(60, 2**attempt * 2))
                continue
            if r.status_code in (401, 403):
                raise PermissionError(f"Alpaca refused the request: {r.text[:200]}")
            r.raise_for_status()
            return orjson.loads(r.content)
        raise ConnectionError("Alpaca did not answer after several tries")

    async def pages(self, kind: str, symbol: str, start: int, end: int) -> AsyncIterator[list[dict]]:
        """`kind` is trades or quotes, sorted by time."""
        async for page in self._multi(kind, symbol, start, end):
            if rows := page.get(symbol):
                yield rows

    async def window(self, kind: str, symbols: tuple[str, ...], start: int, end: int) -> dict[str, list[dict]]:
        """All trades or quotes of several stocks from `start` up to `end`, each stock's sorted by time."""
        out: dict[str, list[dict]] = {}
        async for page in self._multi(kind, ",".join(symbols), start, end):
            for s, rows in page.items():
                out.setdefault(s, []).extend(rows)
        return out

    async def _multi(self, kind: str, symbols: str, start: int, end: int) -> AsyncIterator[dict[str, list[dict]]]:
        params = {"symbols": symbols, "start": _iso(start), "end": _iso(end), "limit": PAGE, "feed": "sip", "sort": "asc"}
        while True:
            d = await self._get(f"/v2/stocks/{kind}", params)
            yield d.get(kind) or {}
            if not d.get("next_page_token"):
                return
            params["page_token"] = d["next_page_token"]

    async def bars(self, symbols: tuple[str, ...], timeframe: str, start: str, end: str, adjustment: str | None = None, asof: str | None = None) -> dict[str, list[dict]]:
        """`asof` is a day on which the companies had these symbols, for those that are gone since."""
        out: dict[str, list[dict]] = {s: [] for s in symbols}
        params = {"symbols": ",".join(symbols), "timeframe": timeframe, "start": start, "end": end, "limit": PAGE, "feed": "sip",
                  "adjustment": adjustment or ("split" if timeframe == "1Day" else "raw"), "sort": "asc", **({"asof": asof} if asof else {})}
        while True:
            d = await self._get("/v2/stocks/bars", params)
            for s, rows in (d.get("bars") or {}).items():
                out[s] += rows
            if not d.get("next_page_token"):
                return out
            params["page_token"] = d["next_page_token"]

    async def bars_of_known(self, symbols: tuple[str, ...], *args: Any, **more: Any) -> dict[str, list[dict]]:
        """The same, without the names that Alpaca does not know. One of those makes it refuse all of them."""
        try:
            return await self.bars(symbols, *args, **more)
        except httpx.HTTPStatusError as e:
            if e.response.status_code not in (400, 422):
                raise
            if len(symbols) == 1:
                return {}
            half = len(symbols) // 2
            return {**await self.bars_of_known(symbols[:half], *args, **more), **await self.bars_of_known(symbols[half:], *args, **more)}

    async def openings(self, symbols: tuple[str, ...], start: int, end: int) -> dict[str, float]:
        """The price of the opening auction, as traded. Of several exchanges, the one where most shares changed hands."""
        out: dict[str, tuple[float, float]] = {}
        async for page in self._multi("auctions", ",".join(symbols), start, end):
            for s, days in page.items():
                for x in (x for d in days for x in d.get("o") or ()):
                    if x["p"] > 0 and x["s"] > out.get(s, (0.0, 0.0))[0]:
                        out[s] = x["s"], x["p"]
        return {s: p for s, (_, p) in out.items()}

    async def news(self, symbols: tuple[str, ...], start: int, end: int) -> list[dict[str, Any]]:
        """Benzinga's articles about these stocks, by the time they were first published. Without their text."""
        out: list[dict[str, Any]] = []
        params = {"symbols": ",".join(symbols), "start": _iso(start), "end": _iso(end), "limit": NEWS_PAGE, "sort": "asc", "include_content": "false"}
        while True:
            d = await self._get("/v1beta1/news", params)
            for a in d.get("news") or []:
                tagged = a.get("symbols") or []
                ts = int(datetime.fromisoformat(a["created_at"].replace("Z", "+00:00")).timestamp())
                out += [{"id": f"a{a['id']}", "symbol": s, "ts": ts, "kind": "article", "title": (a.get("headline") or "")[:300], "items": "", "tagged": len(tagged)}
                        for s in dict.fromkeys(tagged) if s in symbols]
            if not d.get("next_page_token"):
                return out
            params["page_token"] = d["next_page_token"]

    async def build_day(self, day: date, symbol: str, extended: bool = False, keep_raw: bool = True,
                        part: Path | None = None) -> tuple[list[tuple[int, Sec]], dict[str, dict[str, list]]]:
        """One stock-day of one-second bars, plus the raw rows if they are to be kept.

        With `part`, the work so far is saved there every two minutes, and a stopped download goes on from it.
        """
        s = session(day)
        start, end = (s.open_ts - 5400, s.close_ts + 7200) if extended else (s.open_ts, s.close_ts)
        lot = 1 if day >= SHARES_SINCE else 100
        b = BarBuilder()
        out: list[tuple[int, Sec]] = []
        raw: dict[str, dict[str, list]] = {"trades": {"t": [], "p": [], "s": []},
                                           "quotes": {"t": [], "bp": [], "bs": [], "ap": [], "as": []}}
        begin = start
        if part and (saved := _read_part(part)) and start < saved["next"] < end:
            begin, out = saved["next"], [(ts, Sec(*x)) for ts, x in saved["bars"]]
            b.restore(saved["builder"])
        kept_at = time.monotonic()
        # The builder already holds the quote that stood when the saved part ended
        quotes = _Rows(self.pages("quotes", symbol, start - 60 if begin == start else begin, end), thin, raw["quotes"] if keep_raw else None)
        trades = _Rows(self.pages("trades", symbol, begin, end), None, raw["trades"] if keep_raw else None)
        for sec in range(begin, end):
            if part and time.monotonic() - kept_at > PART_S:
                kept_at = time.monotonic()
                _write_part(part, {"next": sec, "builder": b.state(), "bars": [(ts, x.to_list()) for ts, x in out]})
            edge = sec + 1
            while quotes.known < edge:
                await quotes.more()
            while trades.known < edge:
                await trades.more()
            feed(b, quotes, trades, edge, lot)
            if (bar := b.close_second(sec)) is not None:
                out.append((sec, bar))
        return out, raw

    async def download(self, store: BarStore, days: list[date], *, symbols: tuple[str, ...] = ALL_SYMBOLS, today: date,
                       extended: bool = False, keep_raw: bool = True, parallel: int = 4, on_done=None) -> int:
        """Fetch every missing stock-day. Stop it any time; it continues where it left off."""
        todo = [(d, s) for d in days for s in symbols if not store.has(d, s)]
        gate = asyncio.Semaphore(parallel)
        done = 0

        async def one(d: date, s: str) -> None:
            nonlocal done
            async with gate:
                raw_too = keep_raw and (today - d).days <= RAW_DAYS and shutil.disk_usage(store.root).free > RAW_FREE_BYTES
                # Raw rows are too large to save halfway, so those stock-days start again after a stop
                part = None if raw_too or extended else store.root / "parts" / f"{d}-{s}.json"
                bars, raw = await self.build_day(d, s, extended, raw_too, part)
                if not bars:
                    log.warning("%s %s: no data", d, s)
                    return
                await asyncio.to_thread(store.write, d, s, bars, "alpaca")
                if part:
                    part.unlink(missing_ok=True)
                if raw_too:
                    for kind, cols in raw.items():
                        await asyncio.to_thread(store.write_raw, d, s, kind, cols)
                done += 1
                if on_done:
                    on_done(d, s, done, len(todo), self.requests)

        async with asyncio.TaskGroup() as tg:
            for d, s in todo:
                tg.create_task(one(d, s))
        return done


def _write_part(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(orjson.dumps(doc))
    tmp.replace(path)


def _read_part(path: Path) -> dict[str, Any] | None:
    try:
        return orjson.loads(path.read_bytes())
    except (OSError, ValueError):
        return None


Timed = list[tuple[float, dict]]


def timed(rows: list[dict]) -> Timed:
    """Rows with their time in epoch seconds. Thousands share a second, so each second is worked out once."""
    base: dict[str, int] = {}
    seconds: dict[str, int] = {}
    out = []
    for r in rows:
        t = r["t"]
        sec = seconds.get(key := t[:19])
        if sec is None:
            sec = seconds[key] = int(parse_ts(key + "Z", base))
        out.append((sec + float(t[19:-1] or 0), r))
    return out


def thin(rows: list[dict]) -> Timed:
    """Only the last quote of each tenth of a second, which is the most that the live feed sends. Order flow adds up every quote, so more quotes give more flow."""
    kept: dict[str, dict] = {}
    for r in rows:
        t = r["t"]
        # 2027-01-11T14:30:00.1 names the tenth. Without a fraction it is the first one.
        kept[t[:21] if len(t) > 20 else t[:19] + ".0"] = r
    return timed(list(kept.values()))


class _Rows:
    """The rows of one kind, page after page. Every row before `known` is here."""

    def __init__(self, pages: AsyncIterator[list[dict]], thinned: Callable[[list[dict]], Timed] | None, raw: dict[str, list] | None):
        self.pages, self.thinned, self.raw = pages, thinned, raw
        self.rows: Timed = []
        self.at = 0
        self.known = 0.0
        self._held: list[dict] = []  # the last quote, which the next page may still replace

    async def more(self) -> None:
        page = await anext(self.pages, None)
        del self.rows[:self.at]
        self.at = 0
        if page is None:
            self.known = float("inf")
            self.rows += timed(self._held)
            self._held = []
            return
        if self.raw is not None:
            for t, r in timed(page):
                self.raw["t"].append(t)
                for k, v in self.raw.items():
                    if k != "t":
                        v.append(float(r[k]))
        if self.thinned:
            rows = self.thinned(self._held + page)
            self._held = [rows.pop()[1]]
            self.known = timed(self._held)[0][0]
        else:
            rows = timed(page)
            self.known = rows[-1][0]
        self.rows += rows


def feed(b: BarBuilder, quotes: _Rows, trades: _Rows, edge: float, lot: int) -> None:
    """Give the builder everything before `edge` in the order of time, a quote before a trade of the same moment."""
    q, tr, i, j = quotes.rows, trades.rows, quotes.at, trades.at
    nq, nt = len(q), len(tr)
    while True:
        qt = q[i][0] if i < nq else edge
        tt = tr[j][0] if j < nt else edge
        if qt < edge and qt <= tt:
            r = q[i][1]
            b.quote(qt, r["bp"], r["ap"], r["bs"] * lot, r["as"] * lot)
            i += 1
        elif tt < edge:
            r = tr[j][1]
            if NOT_CURRENT.isdisjoint(r.get("c") or ()):
                b.trade(tt, r["p"], r["s"])
            j += 1
        else:
            break
    quotes.at, trades.at = i, j


def flow_strength(live: dict[int, Sec], full: dict[int, Sec]) -> float | None:
    """How much ten-second order flow swings in our own recording against Alpaca's copy. 1 is equal."""
    both = sorted(live.keys() & full.keys())
    if len(both) < 600:
        return None
    a, b = (np.convolve([x[t].ofi for t in both], np.ones(10), "valid").std() for x in (live, full))
    return round(float(a / b), 3) if b else None


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


async def completeness(alpaca: AlpacaHistory, day: date, live: dict[str, dict[int, Sec]]) -> dict[str, dict[str, float]]:
    """Compare a day of live bars with Alpaca's free copy of the same day, minute by minute."""
    s = session(day)
    full = await alpaca.bars(tuple(live), "1Min", _iso(s.open_ts), _iso(s.close_ts - 1))
    out = {}
    for sym, secs in live.items():
        minutes: dict[int, float] = {}
        for ts, x in secs.items():
            minutes[ts // 60] = minutes.get(ts // 60, 0) + x.v
        theirs = {int(datetime.fromisoformat(b["t"].replace("Z", "+00:00")).timestamp()) // 60: b["v"] for b in full[sym]}
        # Compare only minutes in which we were connected from start to end
        common = [m for m in theirs if m in minutes]
        ours, total = sum(minutes[m] for m in common), sum(theirs[m] for m in common)
        out[sym] = {"live_volume": ours, "full_volume": total, "coverage": ours / total if total else 0.0,
                    "missing_minutes": sum(1 for m in theirs if not minutes.get(m))}
    return out
