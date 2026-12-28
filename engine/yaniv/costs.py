"""What a trade costs, and the monthly bill. Every price sits in one dated table (`fee_rates`)."""

from __future__ import annotations

import copy
from collections.abc import Iterable
from typing import Any

TRADING_DAYS_PER_MONTH = 21

# Prices from the design document, gathered December 28, 2026. Confirm before paying for anything.
DEFAULT_FEES: dict[str, Any] = {
    "applies_from": "2026-12-28",
    "active_broker": "tastytrade",
    "brokers": {
        "tastytrade": {"label": "tastytrade", "commission_per_share": 0.0, "commission_min": 0.0,
                       "clearing_per_share": 0.0008, "data_monthly": 0.0},
        "alpaca": {"label": "Alpaca", "commission_per_share": 0.0, "commission_min": 0.0,
                   "clearing_per_share": 0.0, "data_monthly": 99.0},
        "ibkr_tiered": {"label": "Interactive Brokers, tiered", "commission_per_share": 0.0035,
                        "commission_min": 0.35, "clearing_per_share": 0.0, "data_monthly": 4.5,
                        "note": "Exchange fees come on top."},
        "ibkr_fixed": {"label": "Interactive Brokers, fixed", "commission_per_share": 0.005, "commission_min": 1.0,
                       "clearing_per_share": 0.0, "data_monthly": 4.5},
    },
    "regulatory": {"sec_per_million": 20.60, "finra_per_share": 0.000195, "finra_max": 9.79},
    "slippage_per_share": 0.01,
    "hosting": {"server_monthly": 4.0, "database_monthly": 0.0, "interface_monthly": 0.0, "storage_monthly": 1.0,
                "server_hourly": 0.02, "storage_gb_monthly": 0.015},
    "tax_pct": 25.0,
}


class FeeTable:
    """Known fees plus the slippage assumption. `stress` multiplies every cost, for the doubled-cost test."""

    def __init__(self, table: dict[str, Any] | None = None, broker: str | None = None, stress: float = 1.0):
        self.table = copy.deepcopy(table or DEFAULT_FEES)
        self.broker = broker or self.table["active_broker"]
        self.stress = stress
        b, r = self.table["brokers"][self.broker], self.table["regulatory"]
        self._com, self._com_min, self._clear = (b["commission_per_share"], b["commission_min"], b["clearing_per_share"])
        self._sec, self._taf, self._taf_max = r["sec_per_million"] / 1e6, r["finra_per_share"], r["finra_max"]
        self.slippage = self.table["slippage_per_share"] * stress

    def normal(self) -> FeeTable:
        """The same prices without stress."""
        return self if self.stress == 1.0 else FeeTable(self.table, self.broker)

    def side_fees(self, price: float, qty: int, selling: bool, first_fill: bool = True) -> dict[str, float]:
        """Dollar fees for one fill. The minimum commission is charged once per order."""
        com = self._com * qty
        if first_fill:
            com = max(com, self._com_min)
        reg = self._sec * price * qty + min(self._taf * qty, self._taf_max) if selling else 0.0
        return {"commission": com * self.stress, "clearing": self._clear * qty * self.stress,
                "regulatory": reg * self.stress}

    def round_trip(self, price: float, qty: int, spread: float) -> dict[str, float]:
        """Expected dollars to buy and sell `qty` shares while paying `spread` dollars per share."""
        a, b = self.side_fees(price, qty, False), self.side_fees(price, qty, True)
        return {"spread": spread * qty * self.stress, "slippage": 2 * self.slippage * qty,
                **{k: a[k] + b[k] for k in a}}

    def round_trip_bps(self, price: float, qty: int, spread: float) -> float:
        return sum(self.round_trip(price, qty, spread).values()) / (price * qty) * 1e4

    def running_monthly(self, broker: str | None = None) -> float:
        h = self.table["hosting"]
        return (h["server_monthly"] + h["database_monthly"] + h["interface_monthly"] + h["storage_monthly"]
                + self.table["brokers"][broker or self.broker]["data_monthly"])


def monthly_estimate(table: dict[str, Any], broker: str, trades_per_day: float, notional: float = 2500.0,
                     price: float = 200.0, spread: float = 0.02, account: float = 10_000.0) -> dict[str, float]:
    """The design document's break-even table, for any broker and trade count."""
    f = FeeTable(table, broker)
    qty = notional / price
    per_trade = sum(f.round_trip(price, qty, spread).values())
    trading = per_trade * trades_per_day * TRADING_DAYS_PER_MONTH
    total = trading + f.running_monthly()
    return {"per_trade": per_trade, "trading": trading, "total": total, "break_even_pct": total / account * 100}


COST_TYPES = ("spread", "slippage", "commission", "clearing", "regulatory")
ESTIMATED = {"spread", "slippage"}


def _reprice(trade: dict, fees: FeeTable) -> dict[str, float]:
    """The known fees of a finished trade at another broker's rates."""
    out = {"commission": 0.0, "clearing": 0.0, "regulatory": 0.0}
    seen: set[str] = set()
    long = trade["side"] == "long"
    for f in trade["fills"]:
        selling = (f["leg"] != "entry") == long
        for k, v in fees.side_fees(f["price"], f["qty"], selling, f["leg"] not in seen).items():
            out[k] += v
        seen.add(f["leg"])
    return out


def expenses(trades: Iterable[dict], days: int, start_money: float, table: dict[str, Any], *, stress: float = 1.0,
             run_hours: float = 0.0, storage_gb: float = 0.0, trade_share: float = 1.0, size_mult: float = 1.0,
             slippage_mult: float = 1.0) -> dict[str, Any]:
    """The expenses page. The last three arguments are the "what if" sliders."""
    trades = list(trades)
    fees = FeeTable(table, stress=stress)
    days = max(days, 1)
    by_type = dict.fromkeys(COST_TYPES, 0.0)
    where: dict[str, dict[str, list[float]]] = {"stock": {}, "setup": {}, "hour": {}}
    gross = 0.0
    from .clock import ny_datetime

    for t in trades:
        gross += t["gross"] * size_mult
        total = 0.0
        # A larger order pays the same percentage costs, except for minimum commissions, which do not grow.
        for k in COST_TYPES:
            v = t["costs"][k] * size_mult * (slippage_mult if k == "slippage" else 1.0)
            by_type[k] += v
            total += v
        hour = ny_datetime(t["entry_ts"]).strftime("%H:00")
        for dim, key in (("stock", t["symbol"]), ("setup", t["setup"]), ("hour", hour)):
            where[dim].setdefault(key, []).append(total)
    by_type = {k: v * trade_share for k, v in by_type.items()}
    gross *= trade_share
    cost = sum(by_type.values())
    count = len(trades) * trade_share
    scale = TRADING_DAYS_PER_MONTH / days
    running = fees.running_monthly()
    hosting = table["hosting"]
    monthly_trading = cost * scale
    net = gross - cost
    net_month = net * scale - running
    tax_pct = table["tax_pct"]

    brokers = []
    for key, b in table["brokers"].items():
        f = FeeTable(table, key, stress)
        known = sum(sum(_reprice(t, f).values()) for t in trades) * size_mult * trade_share
        est = by_type["spread"] + by_type["slippage"]
        per_month = (known + est) * scale + f.running_monthly()
        brokers.append({"key": key, "label": b["label"], "note": b.get("note", ""), "known_fees": known,
                        "per_trade": (known + est) / count if count else 0.0, "data_monthly": b["data_monthly"],
                        "monthly_total": per_month, "break_even_pct": per_month / start_money * 100})

    return {
        "days": days, "trades": round(count, 1), "short_run": days < 20,
        "gross": gross, "cost": cost, "net": net,
        "by_type": [{"type": k, "amount": by_type[k], "share": by_type[k] / cost if cost else 0.0,
                     "label": "estimated" if k in ESTIMATED else "known"} for k in COST_TYPES],
        "where": {dim: sorted(({"key": k, "trades": len(v), "per_trade": sum(v) / len(v)} for k, v in m.items()),
                              key=lambda r: -r["per_trade"]) for dim, m in where.items()},
        "monthly": {"trading": monthly_trading, "server": hosting["server_monthly"],
                    "data": table["brokers"][fees.broker]["data_monthly"],
                    "storage": hosting["storage_monthly"],
                    "database": hosting["database_monthly"] + hosting["interface_monthly"],
                    "total": monthly_trading + running,
                    "break_even_pct": (monthly_trading + running) / start_money * 100,
                    "net_after_running": net_month},
        "tax": {"pct": tax_pct, "amount": max(net_month, 0.0) * tax_pct / 100},
        "brokers": brokers,
        "test_itself": {"server_hours": run_hours, "server_cost": run_hours * hosting["server_hourly"],
                        "storage_gb": storage_gb, "storage_cost": storage_gb * hosting["storage_gb_monthly"]},
        "fees_from": table["applies_from"],
    }
