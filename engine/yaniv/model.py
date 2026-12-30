"""Plain records passed between the four engine steps."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

LONG, SHORT = 1, -1


class Sec:
    """One second of one stock: the trade bar plus the last quote and the order flow inside it."""

    __slots__ = ("o", "h", "l", "c", "v", "n", "bv", "sv", "pv", "bid", "ask", "bsz", "asz", "ofi", "age")

    def __init__(self, o, h, l, c, v, n, bv, sv, pv, bid, ask, bsz, asz, ofi, age=0):  # noqa: E741
        self.o, self.h, self.l, self.c = o, h, l, c
        self.v = v  # shares traded
        self.n = n  # number of trades
        self.bv, self.sv = bv, sv  # shares bought / sold aggressively
        self.pv = pv  # dollars traded
        self.bid, self.ask, self.bsz, self.asz = bid, ask, bsz, asz
        self.ofi = ofi  # order flow summed over the second
        self.age = age  # seconds since the last quote update

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2

    def to_list(self) -> list:
        return [getattr(self, k) for k in self.__slots__]


SEC_FIELDS = Sec.__slots__


@dataclass(slots=True)
class EntryOrder:
    """A limit entry with its stop loss and profit target attached."""

    trade_id: str
    symbol: str
    side: int  # LONG or SHORT
    qty: int
    limit: float
    stop: float | None
    target: float | None
    ts: int


@dataclass(slots=True)
class BrokerEvent:
    """What the broker tells us. `kind` is ack, fill, done, reject, lookup or error."""

    kind: str
    trade_id: str
    ts: int
    leg: str = "entry"  # entry | stop | target | exit
    qty: int = 0
    price: float = 0.0
    info: str = ""
    # The quote this fill is measured against, used to split cost into spread and slippage. The pretend
    # broker gives the quote at the fill. A real broker gives the quote when the order was decided, so
    # that a price running away before the fill counts as slippage. Zero when it is not known.
    bid: float = 0.0
    ask: float = 0.0


@dataclass(slots=True)
class BrokerPosition:
    trade_id: str | None
    symbol: str
    side: int
    qty: int
    avg_price: float
    stop: float | None = None
    target: float | None = None


@dataclass(slots=True)
class Fill:
    ts: int
    leg: str
    qty: int
    price: float
    mid: float
    touch: float
    fees: dict[str, float] = field(default_factory=dict)


@dataclass(slots=True)
class Trade:
    id: str
    symbol: str
    side: int
    setup: str
    qty: int  # ordered
    limit: float
    stop0: float  # the original stop price, even when the stop loss is off
    stop: float | None
    target: float | None
    stop_dist: float
    submitted_ts: int
    expected_bps: float
    cost_bps: float
    reason: str
    signals: dict[str, float]
    settings_version: int = 0
    instructions_version: int = 0
    weights_version: int = 0
    pace: bool = False  # only made to reach the day's number of trades
    # Life of the trade
    acked: bool = False
    lookups: int = 0
    cancel_sent: int = 0
    entry_done: bool = False
    filled: int = 0
    avg_entry: float = 0.0
    entry_ts: int = 0
    closed: int = 0
    exit_reason: str = ""
    exit_sent_ts: int = 0
    exit_ts: int = 0
    partial_done: bool = False
    stop_kind: str = "stop loss"
    against_s: int = 0
    past_stop_s: int = 0
    best: float = 0.0
    fills: list[Fill] = field(default_factory=list)
    recovered: bool = False
    missing: bool = False  # after a restart: the broker no longer holds these shares

    @property
    def open_qty(self) -> int:
        return self.filled - self.closed

    @property
    def done(self) -> bool:
        return self.entry_done and self.open_qty == 0

    def notional(self) -> float:
        """Exposure, counting shares that are ordered but not filled yet."""
        pending = 0 if self.entry_done else self.qty - self.filled
        return self.open_qty * self.avg_entry + pending * self.limit

    def unrealized(self, bid: float, ask: float) -> float:
        if not self.open_qty:
            return 0.0
        px = bid if self.side == LONG else ask
        return (px - self.avg_entry) * self.side * self.open_qty

    def realized_gross(self) -> float:
        """Price profit on closed shares at actual fill prices, before fees."""
        return sum((f.price - self.avg_entry) * self.side * f.qty for f in self.fills if f.leg != "entry")

    def costs(self) -> dict[str, float]:
        """Dollar cost by type. Spread and slippage are measured against the quote midpoint."""
        out = {"spread": 0.0, "slippage": 0.0, "commission": 0.0, "clearing": 0.0, "regulatory": 0.0}
        for f in self.fills:
            direction = self.side if f.leg == "entry" else -self.side  # +1 when buying
            out["spread"] += abs(f.touch - f.mid) * f.qty
            out["slippage"] += (f.price - f.touch) * direction * f.qty
            for k, v in f.fees.items():
                out[k] += v
        return out

    def fees(self) -> float:
        return sum(sum(f.fees.values()) for f in self.fills)

    def net(self) -> float:
        return self.realized_gross() - self.fees()

    def avg_exit(self) -> float:
        q = sum(f.qty for f in self.fills if f.leg != "entry")
        return sum(f.price * f.qty for f in self.fills if f.leg != "entry") / q if q else 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Trade:
        d = dict(d)
        d["fills"] = [Fill(**f) for f in d.get("fills", [])]
        return cls(**d)

    def result(self) -> dict[str, Any]:
        """The permanent record of a finished trade."""
        costs = self.costs()
        net = self.net()
        total = sum(costs.values())
        return {
            "id": self.id, "symbol": self.symbol, "side": "long" if self.side == LONG else "short",
            "setup": self.setup, "qty": self.filled, "entry_ts": self.entry_ts, "exit_ts": self.exit_ts,
            "entry_price": round(self.avg_entry, 4), "exit_price": round(self.avg_exit(), 4),
            "exit_reason": self.exit_reason, "reason": self.reason, "pace": self.pace,
            "gross": round(net + total, 4), "costs": {k: round(v, 4) for k, v in costs.items()},
            "cost": round(total, 4), "net": round(net, 4),
            "expected_bps": round(self.expected_bps, 2), "cost_bps": round(self.cost_bps, 2),
            "signals": self.signals, "settings_version": self.settings_version,
            "instructions_version": self.instructions_version, "weights_version": self.weights_version,
            "stop": self.stop0, "target": self.target, "recovered": self.recovered,
            "fills": [{"ts": f.ts, "leg": f.leg, "qty": f.qty, "price": f.price, "mid": f.mid,
                       "touch": f.touch, "fees": f.fees} for f in self.fills],
        }
