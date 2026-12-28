"""tastytrade: the REST client and the real-money broker adapter.

Wire formats follow tastytrade's public API as used by the open-source `tastytrade` SDK 13.3.
Check them against the practice system (`yaniv broker check --sandbox`) before the small live trial.

Every order carries our own ID in `external-identifier`, so an order can always be found again:

    <trade>-e entry    <trade>-s stop    <trade>-t target    <trade>-x1, x2 ... exits
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

from .. import __version__
from ..model import LONG, SHORT, BrokerEvent, BrokerPosition, EntryOrder
from ..universe import SYMBOLS

log = logging.getLogger(__name__)

PROD, SANDBOX = "https://api.tastyworks.com", "https://api.cert.tastyworks.com"
STREAM, SANDBOX_STREAM = "wss://streamer.tastyworks.com", "wss://streamer.cert.tastyworks.com"
API_VERSION = "20261012"
SOURCE = f"yaniv-engine/{__version__}"
TERMINAL = {"Filled", "Cancelled", "Expired", "Rejected", "Removed", "Partially Removed"}
LEGS = {"e": "entry", "s": "stop", "t": "target", "x": "exit"}


class TastyError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class TastyClient:
    """OAuth2 access with a long-lived refresh token. Access tokens last about 15 minutes."""

    def __init__(self, client_secret: str, refresh_token: str, *, sandbox: bool = False,
                 transport: httpx.AsyncBaseTransport | None = None):
        self._secret, self._refresh = client_secret, refresh_token
        self.sandbox = sandbox
        self.stream_url = SANDBOX_STREAM if sandbox else STREAM
        headers = {"Accept": "application/json", "User-Agent": SOURCE}
        if not sandbox:  # the practice system rejects this header
            headers["Accept-Version"] = API_VERSION
        self.http = httpx.AsyncClient(base_url=SANDBOX if sandbox else PROD, headers=headers, timeout=5.0, transport=transport)
        self.token = ""
        self._expires = 0.0
        self._lock = asyncio.Lock()

    async def access_token(self) -> str:
        async with self._lock:
            if time.time() > self._expires - 60:
                r = await self.http.post("/oauth/token", json={
                    "grant_type": "refresh_token", "client_secret": self._secret, "refresh_token": self._refresh})
                if r.status_code // 100 != 2:
                    raise TastyError(r.status_code, "tastytrade refused the sign-in. Check the client secret and refresh token.")
                d = r.json()
                self.token = d["access_token"]
                self._expires = time.time() + d.get("expires_in", 900)
            return self.token

    async def call(self, method: str, path: str, **kw: Any) -> Any:
        token = await self.access_token()
        r = await self.http.request(method, path, headers={"Authorization": f"Bearer {token}"}, **kw)
        if r.status_code // 100 != 2:
            try:
                e = r.json().get("error", {})
                parts = [e.get("message", "")] + [x.get("message") or x.get("reason", "") for x in e.get("errors", [])]
                msg = "; ".join(p for p in parts if p)
            except (ValueError, AttributeError):
                msg = ""
            raise TastyError(r.status_code, msg or f"HTTP {r.status_code}")
        return r.json().get("data") if r.content else None

    async def items(self, path: str, **query: Any) -> list[dict]:
        out: list[dict] = []
        page = 0
        while True:
            token = await self.access_token()
            r = await self.http.get(path, headers={"Authorization": f"Bearer {token}"}, params={**query, "per-page": 200, "page-offset": page})
            if r.status_code // 100 != 2:
                raise TastyError(r.status_code, f"HTTP {r.status_code}")
            body = r.json()
            out += body["data"]["items"]
            page += 1
            if page >= (body.get("pagination") or {}).get("total-pages", 1):
                return out

    async def close(self) -> None:
        await self.http.aclose()


def _price(x: float) -> str:
    return f"{x:.2f}"


@dataclass
class _Trade:
    """What we know about one trade's orders at the broker."""

    id: str
    symbol: str
    side: int
    qty: int
    stop: float | None = None
    target: float | None = None
    complex_id: int | None = None
    orders: dict[str, dict] = field(default_factory=dict)  # external ID -> latest order record
    filled: int = 0
    closed: int = 0
    seen: set[str] = field(default_factory=set)  # fill IDs already reported
    exits: int = 0
    exiting: bool = False
    entry_over: bool = False
    protected: bool = False  # a stop or target for the right number of shares is working
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    log: list[BrokerEvent] = field(default_factory=list)  # every fill, for a restarted engine
    asked: dict[str, tuple[float, float]] = field(default_factory=dict)  # order tag -> quote when it was decided
    exit_quote: tuple[float, float] | None = None  # the same for the exit being placed now

    @property
    def open_qty(self) -> int:
        return self.filled - self.closed


class TastyBroker:
    """Implements `Broker`. Requests run in background tasks and answer through `drain()`."""

    name = "tastytrade"
    is_real_money = True

    def __init__(self, client: TastyClient, account: str, quote: Callable[[str], tuple[float, float]],
                 cancel_wait_s: float = 3.0):
        self.c = client
        self.account = account
        self.quote = quote
        self.cancel_wait_s = cancel_wait_s
        self.is_real_money = not client.sandbox
        self.trades: dict[str, _Trade] = {}
        self._events: list[BrokerEvent] = []
        self._positions: list[BrokerPosition] = []
        self._equity = 0.0
        self._tasks: set[asyncio.Task] = set()

    # -- Broker interface --------------------------------------------------------------------------

    def drain(self) -> list[BrokerEvent]:
        out, self._events = self._events, []
        return out

    def equity(self) -> float:
        return self._equity

    def positions(self) -> list[BrokerPosition]:
        return self._positions

    def history(self, trade_id: str) -> list[BrokerEvent]:
        t = self.trades.get(trade_id)
        if t is None:
            return []
        self._events = [e for e in self._events if e.trade_id != trade_id or e.kind not in ("fill", "done")]
        return t.log + ([BrokerEvent("done", t.id, int(time.time()))] if t.entry_over else [])

    def adopt(self, trade_id: str, p: BrokerPosition) -> None:
        t = self.trades.get(trade_id)
        if t is None:
            # Exits of an earlier day may have used x1, x2 and so on, and an ID must never repeat
            t = self.trades[trade_id] = _Trade(trade_id, p.symbol, p.side, p.qty, exits=50, entry_over=True)
        t.filled = t.closed + p.qty

    def submit_entry(self, order: EntryOrder) -> None:
        t = self.trades[order.trade_id] = _Trade(order.trade_id, order.symbol, order.side, order.qty, order.stop, order.target)
        t.asked["e"] = self.quote(t.symbol)
        self._go(self._submit(t, order), t.id)

    def cancel_entry(self, trade_id: str) -> None:
        if t := self.trades.get(trade_id):
            self._go(self._cancel_entry(t), t.id)

    def amend_stop(self, trade_id: str, stop: float) -> None:
        if t := self.trades.get(trade_id):
            self._go(self._amend(t, stop), t.id)

    def exit_market(self, trade_id: str, qty: int) -> None:
        if t := self.trades.get(trade_id):
            t.exit_quote = t.exit_quote or self.quote(t.symbol)
            self._go(self._exit(t, qty), t.id)

    def lookup(self, trade_id: str) -> None:
        self._go(self._lookup(trade_id), trade_id)

    def cancel_all(self) -> None:
        self._go(self._cancel_all(), "")

    # -- plumbing --------------------------------------------------------------------------------------

    def _go(self, coro: Coroutine, trade_id: str) -> None:
        async def run() -> None:
            try:
                await coro
            except TastyError as e:
                self._error(trade_id, str(e))
            except httpx.HTTPError as e:
                # No answer is not a "no". The trader will look the order up by its ID.
                self._error(trade_id, f"no answer from tastytrade ({type(e).__name__})")
            except Exception as e:
                log.exception("broker task failed")
                self._error(trade_id, f"internal error: {e}")

        task = asyncio.get_running_loop().create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def settle(self) -> None:
        """Wait for all requests in flight."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    def _error(self, trade_id: str, info: str) -> None:
        sym = self.trades[trade_id].symbol if trade_id in self.trades else "Account"
        self._events.append(BrokerEvent("error", trade_id, int(time.time()), info=f"{sym}: {info}"))

    def _emit(self, kind: str, trade_id: str, **kw: Any) -> None:
        self._events.append(BrokerEvent(kind, trade_id, kw.pop("ts", int(time.time())), **kw))

    # -- order messages ----------------------------------------------------------------------------------

    def _order(self, t: _Trade, tag: str, qty: int, opening: bool, **price: Any) -> dict[str, Any]:
        buy = (t.side == LONG) == opening
        action = f"{'Buy' if buy else 'Sell'} to {'Open' if opening else 'Close'}"
        o: dict[str, Any] = {
            "time-in-force": "Day", "source": SOURCE, "external-identifier": f"{t.id}-{tag}",
            "legs": [{"instrument-type": "Equity", "symbol": t.symbol, "quantity": qty, "action": action}],
        }
        if "limit" in price:
            o |= {"order-type": "Limit", "price": _price(price["limit"]), "price-effect": "Debit" if buy else "Credit"}
        elif "stop" in price:
            o |= {"order-type": "Stop", "stop-trigger": _price(price["stop"])}
        else:
            o["order-type"] = "Market"
        if not opening:
            # Without this a close that arrives after the position is gone would open a new one the other way
            o["advanced-instructions"] = {"strict-position-effect-validation": True}
        return o

    def _protection(self, t: _Trade, qty: int) -> list[dict]:
        out = []
        if t.target is not None:
            out.append(self._order(t, "t", qty, False, limit=t.target))
        if t.stop is not None:
            out.append(self._order(t, "s", qty, False, stop=t.stop))
        return out

    async def _submit(self, t: _Trade, o: EntryOrder) -> None:
        entry, guards = self._order(t, "e", t.qty, True, limit=o.limit), self._protection(t, t.qty)
        base = f"/accounts/{self.account}"
        try:
            if guards:
                kind = "OTOCO" if len(guards) == 2 else "OTO"
                d = await self.c.call("POST", f"{base}/complex-orders", json={"type": kind, "source": SOURCE, "trigger-order": entry, "orders": guards})
                placed = d["complex-order"]
                t.complex_id = placed["id"]
                records = [placed.get("trigger-order"), *placed.get("orders", [])]
            else:
                d = await self.c.call("POST", f"{base}/orders", json=entry)
                records = [d["order"]]
        except TastyError as e:
            if e.status < 500:  # a definite refusal
                t.entry_over = True
                self._emit("reject", t.id, info=str(e))
                return
            raise
        self._emit("ack", t.id)
        for r in records:
            if r:
                self.on_order(r)

    # -- what the broker tells us ----------------------------------------------------------------------------

    def on_order(self, d: dict[str, Any]) -> None:
        """One order record, from a reply or from the account stream. Repeats are harmless."""
        ext = d.get("external-identifier") or ""
        tid, _, tag = ext.rpartition("-")
        t = self.trades.get(tid)
        if t is None or not tag or tag[0] not in LEGS:
            return
        leg = LEGS[tag[0]]
        t.orders[ext] = d
        if d.get("complex-order-id") and t.complex_id is None:
            t.complex_id = int(d["complex-order-id"])
        bid, ask = self._decided_at(t, tag, d)
        for lg in d.get("legs", []):
            for f in lg.get("fills") or []:
                if f["fill-id"] in t.seen:
                    continue
                t.seen.add(f["fill-id"])
                qty = int(float(f["quantity"]))
                if leg == "entry":
                    t.filled += qty
                else:
                    t.closed += qty
                self._emit("fill", tid, leg=leg, qty=qty, price=float(f["fill-price"]), bid=bid, ask=ask, ts=_ts(f.get("filled-at")))
                t.log.append(self._events[-1])
        if d.get("status") in TERMINAL:
            if leg == "entry" and not t.entry_over:
                t.entry_over = True
                if d["status"] == "Rejected":
                    self._emit("reject", tid, info=d.get("reject-reason") or "rejected")
                else:
                    self._emit("done", tid, info=d["status"].lower())
                if t.filled >= t.qty:
                    t.protected = True  # the attached stop and target are now working
                elif t.filled:
                    self._go(self._protect_partial(t), tid)
            elif leg == "stop" and d["status"] == "Rejected" and t.open_qty and not t.exiting:
                self._error(tid, "the stop order was rejected, so the position is being closed")
                self.exit_market(tid, t.open_qty)

    @staticmethod
    def _decided_at(t: _Trade, tag: str, d: dict[str, Any]) -> tuple[float, float]:
        """The quote a fill is measured against. By the time the fill is reported the price may have moved
        already, so real slippage only shows against the moment of the decision, or the stop's own price."""
        if tag[0] in "ex":
            return t.asked.get(tag, (0.0, 0.0))
        price = float(d.get("stop-trigger") or d.get("price") or 0)
        bid, ask = t.asked.get("e", (0.0, 0.0))
        return (price, price + ask - bid) if t.side == LONG else (price - ask + bid, price)

    async def _refresh_trade(self, t: _Trade) -> None:
        for ext, d in list(t.orders.items()):
            if d.get("status") not in TERMINAL and d.get("id"):
                self.on_order({"external-identifier": ext, **await self.c.call("GET", f"/accounts/{self.account}/orders/{d['id']}")})

    async def _delete(self, path: str) -> None:
        try:
            await self.c.call("DELETE", path)
        except TastyError as e:
            if e.status not in (404, 409, 422):  # already filled, cancelled or gone
                raise

    async def _clear_guards(self, t: _Trade) -> None:
        """Cancel the stop and target and wait until the broker confirms, so nothing can sell twice."""
        if t.complex_id is not None:
            await self._delete(f"/accounts/{self.account}/complex-orders/{t.complex_id}")
            t.complex_id = None

        def working() -> list[dict]:
            return [d for ext, d in t.orders.items() if not ext.endswith("-e") and d.get("status") not in TERMINAL]

        for d in working():
            await self._delete(f"/accounts/{self.account}/orders/{d['id']}")
        end = time.monotonic() + self.cancel_wait_s
        while working() and time.monotonic() < end:
            await self._refresh_trade(t)
            if working():
                await asyncio.sleep(0.15)
        if working():
            raise TastyError(0, "the stop could not be cancelled in time; it is still protecting the position")
        t.protected = False

    async def _place_guards(self, t: _Trade) -> None:
        guards = self._protection(t, t.open_qty)
        base = f"/accounts/{self.account}"
        if len(guards) == 2:
            d = await self.c.call("POST", f"{base}/complex-orders", json={"type": "OCO", "source": SOURCE, "orders": guards})
            t.complex_id = d["complex-order"]["id"]
            records = d["complex-order"].get("orders", [])
        else:
            records = [(await self.c.call("POST", f"{base}/orders", json=g))["order"] for g in guards]
        t.protected = True
        for r in records:
            self.on_order(r)

    async def _protect_partial(self, t: _Trade) -> None:
        """The attached orders only start working once the entry fills completely. After a partial fill
        they never will, so replace them with orders for the shares we actually hold."""
        async with t.lock:
            if t.exiting or t.protected or not t.open_qty:
                return
            await self._clear_guards(t)
            if t.open_qty:
                await self._place_guards(t)

    async def _cancel_entry(self, t: _Trade) -> None:
        d = t.orders.get(f"{t.id}-e")
        if d is None or t.entry_over:
            return
        await self._delete(f"/accounts/{self.account}/orders/{d['id']}")
        await self._refresh_trade(t)

    async def _amend(self, t: _Trade, stop: float) -> None:
        async with t.lock:
            d = t.orders.get(f"{t.id}-s")
            if t.exiting or d is None or d.get("status") in TERMINAL:
                return
            old, t.stop = t.stop, stop
            body = {k: v for k, v in self._order(t, "s", t.open_qty, False, stop=stop).items() if k != "legs"}
            try:
                r = await self.c.call("PUT", f"/accounts/{self.account}/orders/{d['id']}", json=body)
            except TastyError as e:
                t.stop = old  # the earlier stop is still in place, which is safe
                self._error(t.id, f"could not move the stop ({e}); the earlier stop stays")
                return
            self.on_order({"external-identifier": f"{t.id}-s", **(r.get("order", r) if r else {})})

    async def _exit(self, t: _Trade, qty: int) -> None:
        async with t.lock:
            if t.open_qty <= 0:
                return
            t.exiting = True
            try:
                await self._clear_guards(t)
                qty = min(qty, t.open_qty)  # the stop may have filled while it was being cancelled
                working = [d for ext, d in t.orders.items() if "-x" in ext and d.get("status") not in TERMINAL]
                if qty > 0 and not working:
                    t.exits += 1
                    t.asked[f"x{t.exits}"] = t.exit_quote or (0.0, 0.0)
                    d = await self.c.call("POST", f"/accounts/{self.account}/orders", json=self._order(t, f"x{t.exits}", qty, False))
                    t.exit_quote = None
                    self.on_order(d["order"])
                if t.open_qty > qty:  # part of the position keeps running
                    t.exiting = False
                    left = t.filled - t.closed - (0 if t.orders[f"{t.id}-x{t.exits}"].get("status") == "Filled" else qty)
                    keep, t.filled = t.filled, t.closed + left
                    try:
                        await self._place_guards(t)
                    finally:
                        t.filled = keep
            except Exception:
                t.exiting = False
                raise

    async def _lookup(self, trade_id: str) -> None:
        found = [d for d in await self.c.items(f"/accounts/{self.account}/orders/live")
                 if (d.get("external-identifier") or "").rpartition("-")[0] == trade_id]
        t = self.trades.get(trade_id)
        if t is None and found:
            t = self._rebuild(trade_id, found)
        for d in found:
            self.on_order(d)
        self._emit("lookup", trade_id, info="found" if found else "unknown", qty=t.filled if t else 0)

    async def _cancel_all(self) -> None:
        """Cancel every order this engine placed. Orders placed by hand are left alone."""
        for t in self.trades.values():
            if t.open_qty:
                continue  # closing the position cancels its stop first
            if t.complex_id is not None:
                await self._delete(f"/accounts/{self.account}/complex-orders/{t.complex_id}")
            await self._cancel_entry(t)

    # -- start and restart -------------------------------------------------------------------------------------

    def _rebuild(self, trade_id: str, orders: list[dict]) -> _Trade:
        entry = next((d for d in orders if d["external-identifier"].endswith("-e")), orders[0])
        leg = entry["legs"][0]
        buy = leg["action"].startswith("Buy")
        is_entry = entry["external-identifier"].endswith("-e")
        t = _Trade(trade_id, leg["symbol"], LONG if buy == is_entry else SHORT, int(float(leg["quantity"])))
        for d in orders:
            tag = d["external-identifier"].rpartition("-")[2]
            if tag == "s" and d.get("stop-trigger") and d.get("status") not in TERMINAL:
                t.stop = float(d["stop-trigger"])
            elif tag == "t" and d.get("price") and d.get("status") not in TERMINAL:
                t.target = float(d["price"])
            elif tag.startswith("x"):
                t.exits = max(t.exits, int(tag[1:] or 0))
        self.trades[trade_id] = t
        return t

    async def load(self) -> None:
        """Read real balances, positions and today's orders. Runs before the engine does anything else."""
        await self.refresh_equity()
        orders = await self.c.items(f"/accounts/{self.account}/orders/live")
        ours: dict[str, list[dict]] = {}
        for d in orders:
            tid, _, tag = (d.get("external-identifier") or "").rpartition("-")
            if tid and tag and tag[0] in LEGS:
                ours.setdefault(tid, []).append(d)
        for tid, ds in ours.items():
            self._rebuild(tid, ds)
            for d in ds:
                self.on_order(d)
        self._events.clear()  # the trader asks for these with history()
        held = {p["symbol"]: p for p in (await self.c.call("GET", f"/accounts/{self.account}/positions"))["items"]
                if p["instrument-type"] == "Equity" and p["symbol"] in SYMBOLS and float(p["quantity"])}
        self._positions = []
        for sym, p in held.items():
            qty = int(float(p["quantity"]))
            side = LONG if p["quantity-direction"] == "Long" else SHORT
            t = next((x for x in self.trades.values() if x.symbol == sym and x.open_qty == qty and x.side == side), None)
            if t:
                t.protected = any(d.get("status") not in TERMINAL for e, d in t.orders.items() if e.endswith("-s"))
            self._positions.append(BrokerPosition(t.id if t else None, sym, side, qty, float(p["average-open-price"]),
                                                  t.stop if t and t.protected else None, t.target if t else None))

    async def cash_moved(self, since: datetime) -> float:
        """Dollars paid in (positive) or taken out (negative) after `since`. Trading results are not included."""
        rows = await self.c.items(f"/accounts/{self.account}/transactions", **{"type": "Money Movement", "start-date": since.date().isoformat()})
        total = 0.0
        for r in rows:
            if r.get("transaction-sub-type") in ("Deposit", "Withdrawal", "Transfer") and _ts(r.get("executed-at")) > since.timestamp():
                total += float(r["value"]) * (-1 if r.get("value-effect") == "Debit" else 1)
        return total

    async def refresh_equity(self) -> float:
        b = await self.c.call("GET", f"/accounts/{self.account}/balances")
        self._equity = float(b["net-liquidating-value"])
        return self._equity

    async def listen(self) -> None:
        """Account stream: order updates as they happen. Reconnects until cancelled."""
        import json

        import websockets

        while True:
            try:
                async with websockets.connect(self.c.stream_url) as ws:
                    async def say(action: str, **kw: Any) -> None:
                        await ws.send(json.dumps({"auth-token": f"Bearer {await self.c.access_token()}", "action": action,
                                                  "request-id": int(time.time() * 1000) % 10**9, "source": SOURCE, **kw}))

                    await say("connect", value=[self.account])
                    # Anything that happened while disconnected
                    for t in list(self.trades.values()):
                        await self._refresh_trade(t)

                    async def beat() -> None:
                        while True:
                            await asyncio.sleep(15)
                            await say("heartbeat")

                    beating = asyncio.create_task(beat())
                    try:
                        async for raw in ws:
                            m = json.loads(raw)
                            if m.get("status") == "error":
                                raise ConnectionError(m.get("message", "account stream error"))
                            if m.get("type") == "Order":
                                self.on_order(m["data"])
                    finally:
                        beating.cancel()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("account stream dropped: %s", e)
                await asyncio.sleep(1)


def _ts(v: str | None) -> int:
    if not v:
        return int(time.time())
    return int(datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp())
