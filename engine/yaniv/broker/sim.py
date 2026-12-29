"""The built-in pretend broker, used by Test and Paper.

Buys pay the ask and sells receive the bid, plus slippage, fees and a short delay. An order larger
than the shares on offer is only partly filled. When a stop and a target could both have filled in
the same second, the stop is assumed.

A single trade report can be seconds old or from outside the exchanges, at a price nobody could sell at any more. So a
report only sets off a stop when it is close to the prices on offer before or after it.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from ..costs import FeeTable
from ..model import LONG, BrokerEvent, BrokerPosition, EntryOrder, Sec

STRAY_BPS = 3.0  # a trade report this far (or two spreads, if more) beyond the prices on offer is a stray one
MAX_QUOTE_AGE_S = 2  # an older quote is not a price anyone trades at, for example during a halt
UNSOLD_PENALTY = 0.01  # a position that could not be sold is booked this much worse than its last price


@dataclass(slots=True)
class _Order:
    o: EntryOrder
    filled: int = 0
    status: str = "live"  # live | cancelling | done


@dataclass(slots=True)
class _Position:
    trade_id: str
    symbol: str
    side: int
    qty: int
    avg: float
    stop: float | None
    target: float | None
    since: int
    exit_qty: int = 0
    exit_ts: int = 0


class SimBroker:
    is_real_money = False

    def __init__(self, fees: FeeTable, cash: float = 10_000.0, delay_s: int = 1, name: str = "pretend broker"):
        self.name = name
        self.fees = fees
        self.cash = cash
        self.delay_s = delay_s
        self.ts = 0
        self.orders: dict[str, _Order] = {}
        self.pos: dict[str, _Position] = {}
        self.last: dict[str, Sec] = {}
        self.before: dict[str, Sec] = {}  # the prices one step earlier
        self.last_ts: dict[str, int] = {}
        self.log: dict[str, list[BrokerEvent]] = {}  # every fill, by trade
        self.events: list[BrokerEvent] = []
        self.sent = 0  # entry orders accepted
        self.received: Counter[str] = Counter()  # by trade ID, to prove that nothing is resent
        # Practice emergency: replies are lost until the engine looks the order up
        self.mute = False
        self._muted: list[BrokerEvent] = []

    # -- calls from the engine -----------------------------------------------------------------

    def submit_entry(self, order: EntryOrder) -> None:
        self.received[order.trade_id] += 1
        if order.trade_id in self.orders:
            self._emit(BrokerEvent("reject", order.trade_id, self.ts, info="duplicate order ID"))
            return
        self.sent += 1
        self.orders[order.trade_id] = _Order(order)

    def cancel_entry(self, trade_id: str) -> None:
        o = self.orders.get(trade_id)
        if o and o.status == "live":
            o.status = "cancelling"

    def amend_stop(self, trade_id: str, stop: float) -> None:
        if p := self.pos.get(trade_id):
            p.stop = stop

    def exit_market(self, trade_id: str, qty: int) -> None:
        if p := self.pos.get(trade_id):
            p.exit_qty = min(p.qty, qty)
            p.exit_ts = self.ts

    def lookup(self, trade_id: str) -> None:
        o = self.orders.get(trade_id)
        self.events.append(BrokerEvent("lookup", trade_id, self.ts, info="found" if o else "unknown",
                                       qty=o.filled if o else 0))
        # The broker's own record is complete, so anything we missed is replayed
        found = [e for e in self._muted if e.trade_id == trade_id]
        self._muted = [e for e in self._muted if e.trade_id != trade_id]
        self.events += found

    def cancel_all(self) -> None:
        for o in self.orders.values():
            if o.status == "live":
                o.status = "cancelling"

    def positions(self) -> list[BrokerPosition]:
        return [BrokerPosition(p.trade_id, p.symbol, p.side, p.qty, p.avg, p.stop, p.target) for p in self.pos.values()]

    def history(self, trade_id: str) -> list[BrokerEvent]:
        self.events = [e for e in self.events if e.trade_id != trade_id]
        self._muted = [e for e in self._muted if e.trade_id != trade_id]
        o = self.orders.get(trade_id)
        over = [BrokerEvent("done", trade_id, self.ts)] if o and o.status == "done" else []
        return self.log.get(trade_id, []) + over

    def adopt(self, trade_id: str, p: BrokerPosition) -> None:
        self.pos[trade_id] = _Position(trade_id, p.symbol, p.side, p.qty, p.avg_price, p.stop, p.target, self.ts)

    def close_out(self) -> None:
        """Pretend money only: end every order and book every open position at its last price. A price
        that is no longer fresh gets a penalty, because the real one would probably have been worse."""
        self.mute = False
        self.events += self._muted
        self._muted = []
        for tid, o in self.orders.items():
            if o.status != "done":
                o.status = "done"
                self._emit(BrokerEvent("done", tid, self.ts, info="cancelled"))
        for p in list(self.pos.values()):
            s = self.last.get(p.symbol)
            touch = p.avg if s is None else s.bid if p.side == LONG else s.ask
            if s is None:
                s = Sec(touch, touch, touch, touch, 0, 0, 0, 0, 0, touch, touch, 0, 0, 0)
            if s.age + self.ts - self.last_ts.get(p.symbol, 0) > MAX_QUOTE_AGE_S:
                touch *= 1 - p.side * UNSOLD_PENALTY
            self._fill(p.trade_id, p.symbol, -p.side, p.qty, touch, s, "exit")

    def equity(self) -> float:
        total = self.cash
        for p in self.pos.values():
            s = self.last.get(p.symbol)
            px = p.avg if s is None else s.bid if p.side == LONG else s.ask
            total += p.side * p.qty * px
        return total

    def drain(self) -> list[BrokerEvent]:
        out, self.events = self.events, []
        return out

    # -- the pretend market ----------------------------------------------------------------------

    def _emit(self, e: BrokerEvent) -> None:
        (self._muted if self.mute else self.events).append(e)

    def on_second(self, ts: int, secs: dict[str, Sec]) -> None:
        """Match resting orders against this second's prices. Called before the trader sees the second."""
        self.ts = ts
        self.before = {s: self.last.get(s, x) for s, x in secs.items()}
        self.last.update(secs)
        self.last_ts.update(dict.fromkeys(secs, ts))
        for tid in list(self.pos):
            p = self.pos[tid]
            s = secs.get(p.symbol)
            if s is not None:
                self._work_position(p, s)
        for tid in [t for t, o in self.orders.items() if o.status != "done"]:
            o = self.orders[tid]
            if ts < o.o.ts + self.delay_s:
                continue
            self._work_entry(o, secs.get(o.o.symbol))

    def _work_entry(self, o: _Order, s: Sec | None) -> None:
        order = o.o
        if self.ts == order.ts + self.delay_s:
            self._emit(BrokerEvent("ack", order.trade_id, self.ts))
        if s is not None and s.age <= MAX_QUOTE_AGE_S:
            buy = order.side == LONG
            touch, size = (s.ask, s.asz) if buy else (s.bid, s.bsz)
            base = touch + order.side * self.fees.table["slippage_per_share"]
            if (base <= order.limit) if buy else (base >= order.limit):
                qty = min(order.qty - o.filled, max(1, int(size)))
                self._fill(order.trade_id, order.symbol, order.side, qty, touch, s, "entry", order)
                o.filled += qty
        if o.filled >= order.qty or o.status == "cancelling":
            o.status = "done"
            self._emit(BrokerEvent("done", order.trade_id, self.ts,
                                   info="filled" if o.filled >= order.qty else "cancelled"))

    def _work_position(self, p: _Position, s: Sec) -> None:
        if self.ts <= p.since or s.age > MAX_QUOTE_AGE_S:
            return
        long = p.side == LONG
        touch = s.bid if long else s.ask
        if p.stop is not None:
            b = self.before.get(p.symbol, s)
            room = max(2 * (s.ask - s.bid), touch * STRAY_BPS / 1e4)
            if long:
                hit = s.bid <= p.stop or (s.n and s.l <= p.stop and p.stop >= min(s.bid, b.bid) - room)
            else:
                hit = s.ask >= p.stop or (s.n and s.h >= p.stop and p.stop <= max(s.ask, b.ask) + room)
            if hit:
                worse = min(p.stop, touch) if long else max(p.stop, touch)
                self._fill(p.trade_id, p.symbol, -p.side, p.qty, worse, s, "stop")
                return
        if p.target is not None and ((touch >= p.target) if long else (touch <= p.target)):
            size = max(1, int(s.bsz if long else s.asz))
            self._fill(p.trade_id, p.symbol, -p.side, min(p.qty, size), p.target, s, "target", limit=True)
            if p.trade_id not in self.pos:
                return
        if p.exit_qty and self.ts >= p.exit_ts + self.delay_s:
            size = max(1, int(s.bsz if long else s.asz))
            qty = min(p.exit_qty, p.qty, size)
            p.exit_qty -= qty
            self._fill(p.trade_id, p.symbol, -p.side, qty, touch, s, "exit")

    def _fill(self, tid: str, symbol: str, direction: int, qty: int, touch: float, s: Sec, leg: str,
              order: EntryOrder | None = None, limit: bool = False) -> None:
        """`direction` is +1 when buying. `touch` is the price before slippage."""
        half = (s.ask - s.bid) / 2
        mid = touch - direction * half
        # Under doubled costs we pay the extra spread and slippage on top of the real fill
        stressed_touch = mid + direction * half * self.fees.stress
        slip = 0.0 if limit else self.fees.slippage
        price = round(stressed_touch + direction * slip, 4)
        charges = self.fees.side_fees(price, qty, direction < 0)
        self.cash -= direction * price * qty + sum(charges.values())
        p = self.pos.get(tid)
        if leg == "entry":
            if p is None:
                assert order is not None
                self.pos[tid] = _Position(tid, symbol, order.side, qty, price, order.stop, order.target, self.ts)
            else:
                p.avg = (p.avg * p.qty + price * qty) / (p.qty + qty)
                p.qty += qty
        else:
            assert p is not None
            p.qty -= qty
            if p.qty == 0:
                del self.pos[tid]
        e = BrokerEvent("fill", tid, self.ts, leg, qty, price, bid=mid - half * self.fees.stress, ask=mid + half * self.fees.stress)
        self.log.setdefault(tid, []).append(e)
        self._emit(e)
