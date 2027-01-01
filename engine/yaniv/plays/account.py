"""The pretend money of one strategy, and its trades in the form in which all trades are saved."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

from ..costs import FeeTable

# What an order of the night strategy loses against the price it is measured by, as a share of it. The auctions at the
# open and the close have one price for everybody, so only a little is lost when an order arrives
NIGHT_LOSS = 2.5e-4


# What is kept back of each purchase for its own costs, as a share of it. More than any order here costs, also when costs
# are doubled, so that the money never goes below zero
RESERVE = 1.5e-3


def buys(price: float, money: float) -> int:
    """The whole shares that this money pays for, with the costs of buying them. Nothing is ever borrowed."""
    return max(0, int(money // (price * (1 + RESERVE))))


def free(money: float, trades: Sequence[dict[str, Any]], ts: float) -> float:
    """What is there at this moment of a day that began with this money: the profits of what was sold by then, and nothing of
    what is still in a trade."""
    return money + sum(t["net"] if t["exit_ts"] <= ts else -t["qty"] * t["entry_price"] * (1 + RESERVE) for t in trades)


def shares(prices: Sequence[float], money: float) -> list[int]:
    """Whole shares for the same money in each stock. What is left buys one more of those that got the least. All of it
    together never costs more than the money."""
    if not prices or money <= 0:
        return [0] * len(prices)
    money /= 1 + RESERVE
    each = money / len(prices)
    out = [int(each // p) for p in prices]
    left = money - sum(n * p for n, p in zip(out, prices, strict=True))
    for i in sorted(range(len(prices)), key=lambda i: out[i] * prices[i]):
        if prices[i] <= min(left, each):
            out[i] += 1
            left -= prices[i]
    return out


def finished(play: str, symbol: str, side: int, qty: int, entry: tuple[int, float], exit: tuple[int, float], fees: FeeTable, *,
             loss: float, reason: str, exit_reason: str, exit_text: str, signals: dict[str, float] | None = None, version: int = 0, mode: str = "") -> dict[str, Any]:
    """A trade that is over, with what it cost. `loss` is what each of its two orders loses against its price, as a share of it.
    `mode` is under what it is saved, when that is not the strategy."""
    (t0, p0), (t1, p1) = entry, exit
    buy, sell = fees.side_fees(p0, qty, side < 0), fees.side_fees(p1, qty, side > 0)
    known = {k: buy[k] + sell[k] for k in buy}
    costs = {"spread": 0.0, "slippage": loss * (p0 + p1) * qty * fees.stress, **known}
    cost = sum(costs.values())
    gross = side * (p1 - p0) * qty
    return {
        "id": f"{mode or play}-{t0}-{symbol}", "symbol": symbol, "side": "long" if side > 0 else "short", "setup": play, "qty": qty, "entry_ts": t0, "exit_ts": t1,
        "entry_price": round(p0, 4), "exit_price": round(p1, 4), "exit_reason": exit_reason, "reason": reason, "exit_text": exit_text, "gross": round(gross, 4),
        "costs": {k: round(v, 5) for k, v in costs.items()}, "cost": round(cost, 4), "net": round(gross - cost, 4), "expected_bps": 0.0, "cost_bps": round(cost / (p0 * qty) * 1e4, 2),
        "signals": signals or {}, "settings_version": version, "instructions_version": 0, "weights_version": 0, "stop": None, "target": None,
        "fills": [{"leg": "entry", "ts": t0, "qty": qty, "price": p0}, {"leg": "exit", "ts": t1, "qty": qty, "price": p1}],
    }


def summary(day: date, start: float, trades: list[dict[str, Any]]) -> dict[str, Any]:
    """One line of daily results."""
    nets = [t["net"] for t in trades]
    money = high = drop = 0.0
    for t in sorted(trades, key=lambda t: t["exit_ts"]):
        money += t["net"]
        high = max(high, money)
        drop = max(drop, high - money)
    return {"day": day, "start_equity": round(start, 2), "end_equity": round(start + sum(nets), 2), "net": round(sum(nets), 2), "cost": round(sum(t["cost"] for t in trades), 2),
            "largest_drop": round(drop, 2), "trades": len(trades), "wins": sum(n > 0 for n in nets), "settings_version": 0}
