"""Step 1: turn raw trades and quotes into one-second bars.

The same builder serves live prices and downloaded history, so tests and live trading see
identical bars.
"""

from __future__ import annotations

from ..model import Sec


def order_flow(pb0: float, qb0: float, pa0: float, qa0: float, pb: float, qb: float, pa: float, qa: float) -> float:
    """Order-flow imbalance of one quote update (Cont, Kukanov and Stoikov).

    P is price and q the shares waiting; b is the bid, a the ask, 0 the previous quote.
    """
    e = 0.0
    if pb >= pb0:
        e += qb
    if pb <= pb0:
        e -= qb0
    if pa <= pa0:
        e -= qa
    if pa >= pa0:
        e += qa0
    return e


class BarBuilder:
    """Accumulates the events of one stock and hands out one `Sec` per second."""

    __slots__ = ("bid", "ask", "bsz", "asz", "last", "quote_ts", "_o", "_h", "_l", "_v", "_n", "_bv", "_sv",
                 "_pv", "_ofi", "_prev_trade", "_tick")

    def __init__(self) -> None:
        self.bid = self.ask = self.bsz = self.asz = 0.0
        self.last = 0.0
        self.quote_ts = 0.0
        self._prev_trade = 0.0
        self._tick = 0
        self._reset()

    def state(self) -> list:
        """Everything it knows between two seconds, to go on after a stop."""
        return [getattr(self, k) for k in self.__slots__]

    def restore(self, state: list) -> None:
        for k, v in zip(self.__slots__, state, strict=True):
            setattr(self, k, v)

    def _reset(self) -> None:
        self._o = self._h = self._l = None
        self._v = self._n = 0
        self._bv = self._sv = self._pv = self._ofi = 0.0

    def quote(self, ts: float, bid: float, ask: float, bsz: float, asz: float) -> None:
        # Drop one-sided, locked-out or crossed quotes; they are not tradable prices.
        if not (0 < bid < ask) or (ask - bid) / bid > 0.05:
            return
        if self.bid:
            self._ofi += order_flow(self.bid, self.bsz, self.ask, self.asz, bid, bsz, ask, asz)
        self.bid, self.ask, self.bsz, self.asz = bid, ask, bsz, asz
        self.quote_ts = ts

    def trade(self, ts: float, price: float, size: float, side: int | None = None) -> None:
        """`side` is +1 for a buyer-initiated trade, -1 for seller-initiated, None to infer it."""
        if price <= 0 or size <= 0:
            return
        # A print far from the quote is a late or special-condition report, not the current price.
        if self.bid and abs(price / ((self.bid + self.ask) / 2) - 1) > 0.02:
            return
        if side is None:
            side = self._infer_side(price)
        if self._prev_trade and price != self._prev_trade:
            self._tick = 1 if price > self._prev_trade else -1
        self._prev_trade = self.last = price
        if self._o is None:
            self._o = self._h = self._l = price
        else:
            self._h = max(self._h, price)
            self._l = min(self._l, price)
        self._v += size
        self._n += 1
        self._pv += price * size
        if side > 0:
            self._bv += size
        elif side < 0:
            self._sv += size

    def _infer_side(self, price: float) -> int:
        """Lee-Ready: compare with the midpoint, then with the previous trade."""
        if self.bid:
            mid = (self.bid + self.ask) / 2
            if price > mid:
                return 1
            if price < mid:
                return -1
        if self._prev_trade and price != self._prev_trade:
            return 1 if price > self._prev_trade else -1
        return self._tick

    def close_second(self, second: int) -> Sec | None:
        """The bar for `second`, covering events in [second, second + 1). None before the first quote."""
        if not self.bid:
            self._reset()
            return None
        last = self.last or (self.bid + self.ask) / 2
        o = self._o if self._o is not None else last
        h = self._h if self._h is not None else last
        low = self._l if self._l is not None else last
        age = max(0, int(second + 1 - self.quote_ts))
        s = Sec(o, h, low, last, self._v, self._n, self._bv, self._sv, self._pv,
                self.bid, self.ask, self.bsz, self.asz, self._ofi, age)
        self._reset()
        return s
