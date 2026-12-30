"""Step 3: the risk gate. It decides the size of every trade and can block any order.

The limits in ALWAYS_ON have no checkbox. Settings can make them stricter, never looser.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class AlwaysOn:
    daily_loss_pct: float = 1.0
    max_position_pct: float = 25.0
    max_open_positions: int = 3
    max_trades_per_day: int = 100
    max_price_age_s: int = 2
    max_orders_per_minute: int = 20
    max_risk_pct: float = 0.10
    account_stop_pct: float = 5.0  # fall from the highest point that ends live trading


ALWAYS_ON = AlwaysOn()


@dataclass(slots=True)
class Verdict:
    qty: int
    why: str = ""  # reason for refusing, empty when approved
    limit: str = ""  # which always-on limit refused it, if one did


class RiskGate:
    def __init__(self, limits: AlwaysOn = ALWAYS_ON, *, live: bool = False, position_cap_usd: float | None = None):
        self.limits = limits
        self.live = live
        self.position_cap_usd = position_cap_usd  # e.g. $750 in the small live trial
        self.order_times: deque[int] = deque()
        self.rejections: dict[str, int] = {}

    # -- sanity checks -----------------------------------------------------------------------

    def count_order(self, ts: int) -> None:
        self.order_times.append(ts)

    def too_many_orders(self, ts: int) -> bool:
        while self.order_times and self.order_times[0] <= ts - 60:
            self.order_times.popleft()
        return len(self.order_times) >= self.limits.max_orders_per_minute

    def sanity(self, *, ts: int, qty: int, price: float, price_age: int, equity: float) -> str | None:
        """Final check on any opening order, independent of how its size was worked out."""
        if price_age > self.limits.max_price_age_s:
            return f"price is {price_age} seconds old"
        if not isinstance(qty, int) or qty < 1:
            return "order size is not a whole number of shares"
        if not price > 0:
            return "price is not valid"
        if qty * price > equity * self.limits.max_position_pct / 100 * 1.001:
            return "order is larger than the position limit"
        if self.too_many_orders(ts):
            return f"more than {self.limits.max_orders_per_minute} orders in a minute"
        return None

    # -- permission and size -----------------------------------------------------------------

    def approve(self, *, ts: int, price: float, price_age: int, stop_dist: float, cost_per_share: float,
                equity: float, day_start_equity: float, day_pnl: float, open_positions: int, exposure: float,
                trades_today: int, group_open: int, group_limit: int | None, risk_pct: float | None,
                size_pct: float, leverage: float, stop_on: bool, stopped: str | None = None, most_trades: int | None = None) -> Verdict:
        lim = self.limits
        if stopped:
            return self._no(stopped, "stopped")
        if day_pnl <= -lim.daily_loss_pct / 100 * day_start_equity:
            return self._no("daily loss limit reached", "daily_loss")
        if open_positions >= lim.max_open_positions:
            return self._no(f"already holding {open_positions} positions", "position_limits")
        if trades_today >= min(lim.max_trades_per_day, most_trades or lim.max_trades_per_day):
            return self._no(f"already made {trades_today} trades today", "position_limits")
        if group_limit is not None and group_open >= group_limit:
            return self._no("already holding enough similar stocks")

        cap = equity * lim.max_position_pct / 100
        if self.live and not stop_on:
            cap /= 2
        cap *= min(size_pct, 100) / 100
        if self.position_cap_usd is not None:
            cap = min(cap, self.position_cap_usd)
        cap = min(cap, equity * max(1.0, leverage) - exposure)
        dollars = cap
        if risk_pct is not None and stop_dist > 0:
            risk = equity * min(risk_pct, lim.max_risk_pct) / 100 * min(size_pct, 100) / 100
            dollars = min(dollars, risk / (stop_dist + cost_per_share) * price)
        qty = int(dollars // price) if dollars > 0 else 0
        if qty < 1:
            return self._no("one share is more than the allowed size")
        why = self.sanity(ts=ts, qty=qty, price=price, price_age=price_age, equity=equity)
        if why:
            return self._no(why, "sanity")
        return Verdict(qty)

    def _no(self, why: str, limit: str = "") -> Verdict:
        if limit:
            self.rejections[limit] = self.rejections.get(limit, 0) + 1
        return Verdict(0, why, limit)
