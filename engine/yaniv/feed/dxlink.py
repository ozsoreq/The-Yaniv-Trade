"""Live quotes and trades from tastytrade's DXLink stream."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import websockets

from ..market.bars import BarBuilder
from ..model import Sec

log = logging.getLogger(__name__)

VERSION = "0.1-DXF-JS/0.3.0"
CHANNEL = 1
FIELDS = {
    "Quote": ["eventType", "eventSymbol", "bidPrice", "askPrice", "bidSize", "askSize"],
    "TimeAndSale": ["eventType", "eventSymbol", "time", "price", "size", "aggressorSide", "validTick", "type"],
}
SIDES = {"BUY": 1, "SELL": -1}
DELAYED_S = 60  # trades older than this on arrival mean the account gets delayed prices


def _num(x: Any) -> float:
    try:
        f = float(x)
    except (TypeError, ValueError):
        return 0.0
    return f if f == f and abs(f) != float("inf") else 0.0


class DxLinkFeed:
    """Keeps one BarBuilder per symbol up to date. `take(second)` hands out finished one-second bars."""

    def __init__(self, symbols: tuple[str, ...], credentials: Callable[[], Awaitable[tuple[str, str]]],
                 aggregation_s: float = 0.1):
        self.symbols = symbols
        self.credentials = credentials  # returns (websocket address, token)
        self.aggregation_s = aggregation_s
        self.builders = {s: BarBuilder() for s in symbols}
        self.last_event = 0.0
        self.lag_s = 0.0
        self.connected = False
        self.error: str | None = None
        self._fields: dict[str, list[str]] = dict(FIELDS)

    @property
    def delayed(self) -> bool:
        return self.lag_s > DELAYED_S

    def quote(self, symbol: str) -> tuple[float, float]:
        b = self.builders[symbol]
        return b.bid, b.ask

    def take(self, second: int) -> dict[str, Sec]:
        """Bars for a finished second. Empty when nothing arrived at all, which counts as silence."""
        if self.last_event < second or self.delayed:
            for b in self.builders.values():
                b.close_second(second)
            return {}
        out = {}
        for s, b in self.builders.items():
            if (sec := b.close_second(second)) is not None:
                out[s] = sec
        return out

    async def run(self) -> None:
        wait = 0.5
        while True:
            try:
                await self._session()
                wait = 0.5
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.error = str(e) or type(e).__name__
                log.warning("price stream dropped: %s", self.error)
            self.connected = False
            await asyncio.sleep(wait)
            wait = min(wait * 2, 10)

    async def _session(self) -> None:
        url, token = await self.credentials()
        async with websockets.connect(url, ping_interval=None, max_size=None) as ws:
            async def say(**m: Any) -> None:
                await ws.send(json.dumps(m))

            await say(type="SETUP", channel=0, version=VERSION, keepaliveTimeout=60, acceptKeepaliveTimeout=60)

            async def keepalive() -> None:
                while True:
                    await asyncio.sleep(25)
                    await say(type="KEEPALIVE", channel=0)

            alive = asyncio.create_task(keepalive())
            try:
                async for raw in ws:
                    m = json.loads(raw)
                    match m.get("type"):
                        case "FEED_DATA":
                            self.on_data(m["data"])
                        case "AUTH_STATE" if m["state"] == "UNAUTHORIZED":
                            await say(type="AUTH", channel=0, token=token)
                        case "AUTH_STATE" if m["state"] == "AUTHORIZED":
                            await say(type="CHANNEL_REQUEST", channel=CHANNEL, service="FEED", parameters={"contract": "AUTO"})
                        case "CHANNEL_OPENED":
                            await say(type="FEED_SETUP", channel=CHANNEL, acceptAggregationPeriod=self.aggregation_s,
                                      acceptDataFormat="COMPACT", acceptEventFields=FIELDS)
                            await say(type="FEED_SUBSCRIPTION", channel=CHANNEL, reset=True,
                                      add=[{"type": t, "symbol": s} for s in self.symbols for t in FIELDS])
                            self.connected, self.error = True, None
                        case "FEED_CONFIG" if m.get("eventFields"):
                            self._fields.update(m["eventFields"])
                        case "ERROR":
                            raise ConnectionError(m.get("message") or m.get("error") or "price stream error")
                        case "CHANNEL_CLOSED":
                            raise ConnectionError("the price channel was closed")
            finally:
                alive.cancel()

    def on_data(self, data: list[Any], now: float | None = None) -> None:
        """COMPACT format: ["Quote", [v1, v2, ...], "TimeAndSale", [...]], values laid end to end."""
        now = now or time.time()
        if data and isinstance(data[0], dict):
            for e in data:
                self._event(e, now)
            return
        for kind, values in zip(data[::2], data[1::2], strict=False):
            names = self._fields.get(kind)
            if not names:
                continue
            n = len(names)
            for i in range(0, len(values) - n + 1, n):
                self._event(dict(zip(names, values[i:i + n], strict=True)) | {"eventType": kind}, now)

    def _event(self, e: dict[str, Any], now: float) -> None:
        b = self.builders.get(e.get("eventSymbol", ""))
        if b is None:
            return
        self.last_event = now
        if e["eventType"] == "Quote":
            b.quote(now, _num(e["bidPrice"]), _num(e["askPrice"]), _num(e["bidSize"]), _num(e["askSize"]))
        elif e["eventType"] == "TimeAndSale" and e.get("type") in (None, "NEW", 0, "0") and e.get("validTick") is not False:
            lag = now - _num(e["time"]) / 1000
            # The first events after subscribing can be old, so follow the lag smoothly
            self.lag_s = lag if self.lag_s == 0 else self.lag_s * 0.9 + lag * 0.1
            b.trade(now, _num(e["price"]), _num(e["size"]), SIDES.get(e.get("aggressorSide", "")))
