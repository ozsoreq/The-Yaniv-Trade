"""The numbers of both strategies in one shape, for Mock and for a replay of past days, and as a log to download."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Callable
from typing import Any

from ..clock import ny_datetime
from .charts import STYLE
from .live_model import LIVE

NEWEST = 200  # trades that are listed
GROUPS = 12  # best and worst stocks that are listed
YEAR = 252  # trading days
Parts = dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]]  # the days and the finished trades of each strategy
LONG = 200  # days from which a result is also said for a year
SAID = {STYLE: "chart reader", LIVE: "live model"}
CHARTS = """Everything below was made with pretend money. Times are New York time.
The chart reader follows 27 charts minute by minute, and buys SPY, QQQ, SMH and XLK while the market as a whole leans up and the fund itself is well above yesterday's close.
It sells when the market comes back into balance, and everything a quarter of an hour before the market closes. No model is involved in that.
At night its money works in the night strategy, which buys the stocks that a model likes best at the close and sells them at the next open."""
LIVE_ABOUT = """Everything below was made with pretend money. Times are New York time.
The live model looks at 27 markets every ten minutes and says what it expects of each for the next hour. It buys those of which it expects clearly more than a trade costs, and sells them when it expects no further rise, or a quarter of an hour before the market closes.
At night its money works in the night strategy, which buys the stocks that another model likes best at the close and sells them at the next open."""
ABOUT = """Everything below was made with pretend money. Times are New York time.
The night strategy buys the stocks that its model likes best at the closing price and sells them at the next opening price.
The day strategy follows unusually strong rises of a few funds and stocks and sells everything a quarter of an hour before the market closes.
Both share the same money: by day it works in one, at night in the other."""


def _by(trades: list[dict[str, Any]], of: Callable[[dict[str, Any]], str]) -> list[dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for t in trades:
        g = out.setdefault(of(t), {"trades": 0, "wins": 0, "net": 0.0, "cost": 0.0})
        g["trades"] += 1
        g["wins"] += t["net"] > 0
        g["net"] += t["net"]
        g["cost"] += t["cost"]
    return sorted(({"key": k, **g, "net": round(g["net"], 2), "cost": round(g["cost"], 2)} for k, g in out.items()), key=lambda g: -g["net"])


def _a_year(ratio: float, days: int) -> float | None:
    """Percent a year. For a short time it would only blow up luck."""
    return round((ratio ** (YEAR / days) - 1) * 100, 1) if days >= LONG and ratio > 0 else None


def shared(parts: Parts, money: float) -> dict[str, list[dict[str, Any]]]:
    """The money day by day, which both strategies share, and what it would be with the profits of only one of them.
    `pot` is all of the money at the start of the day."""
    net = {p: {str(d["day"]): d["net"] for d in days} for p, (days, _) in parts.items()}
    pot, own = money, dict.fromkeys(parts, money)
    out: dict[str, list[dict[str, Any]]] = {**{p: [] for p in parts}, "both": []}

    def add(part: str, day: str, start: float, made: float) -> None:
        out[part].append({"day": day, "start_equity": round(start, 2), "end_equity": round(start + made, 2), "net": round(made, 2), "pot": pot, "pot_end": pot + total})

    for day in sorted({d for n in net.values() for d in n}):
        total = sum(n.get(day, 0.0) for n in net.values())
        for p, n in net.items():
            if day in n:
                add(p, day, own[p], n[day])
                own[p] += n[day]
        add("both", day, pot, total)
        pot += total
    return out


def stats(days: list[dict[str, Any]], trades: list[dict[str, Any]], money: float, whole: bool = True) -> dict[str, Any]:
    """How a set of trades did. A win is a trade that made money after its costs. A percentage is always one of all the
    money, also for one strategy. What one alone would make in a year cannot be said, because it works with the profits of both."""
    won, lost = [t["net"] for t in trades if t["net"] > 0], [t["net"] for t in trades if t["net"] <= 0]
    streak = longest = 0
    for t in trades:
        streak = 0 if t["net"] > 0 else streak + 1
        longest = max(longest, streak)
    top, drop, share = money, 0.0, 0.0
    for d in days:
        top = max(top, d["end_equity"])
        fall = top - d["end_equity"]
        drop, share = max(drop, fall), max(share, fall / (d["pot_end"] + fall))
    end = days[-1]["end_equity"] if days else money
    years: dict[str, list[float]] = {}
    for d in days:
        y = years.setdefault(str(d["day"])[:4], [d["pot"], 0.0])
        y[1] += d["net"]
    best, worst = (f(trades, key=lambda t: t["net"], default=None) for f in (max, min))
    stock = _by(trades, lambda t: t["symbol"])
    return {
        "start_money": money, "end_money": end, "days": len(days), "good_days": sum(d["net"] > 0 for d in days), "count": len(trades), "won": len(won), "lost": len(lost),
        "year_pct": _a_year(end / money, len(days)) if whole else None, "net": round(sum(won) + sum(lost), 2), "gross": round(sum(t["gross"] for t in trades), 2), "cost": round(sum(t["cost"] for t in trades), 2),
        "win_rate": len(won) / len(trades) if trades else None, "factor": sum(won) / -sum(lost) if lost and sum(lost) else None,
        "avg_win": sum(won) / len(won) if won else None, "avg_loss": sum(lost) / len(lost) if lost else None, "streak": longest,
        "best": best and {"symbol": best["symbol"], "net": best["net"]}, "worst": worst and {"symbol": worst["symbol"], "net": worst["net"]},
        "drop": round(drop, 2), "drop_pct": round(share * 100, 2), "years": {y: round(b / a * 100, 1) for y, (a, b) in years.items()},
        "by": {"stock": stock if len(stock) <= 2 * GROUPS else stock[:GROUPS] + stock[-GROUPS:], "side": _by(trades, lambda t: t["side"]), "exit": _by(trades, lambda t: t["exit_reason"]),
               "strategy": _by(trades, lambda t: t["setup"]), "reason": _by([t for t in trades if t["setup"] == STYLE], lambda t: t["reason"])},
    }


def panel(parts: Parts, money: float, fund: dict[str, float] | None = None) -> dict[str, Any]:
    """`parts` has the days and the finished trades of each strategy. `fund` has the closes of an index fund."""
    views = shared(parts, money)
    now = dict.fromkeys(views, money)
    ends = {p: {d["day"]: d["end_equity"] for d in days} for p, days in views.items()}
    curve = []
    first = None
    for day in ends["both"]:
        now = {p: ends[p].get(day, now[p]) for p in now}
        row = {"date": day, **now}
        if fund and day in fund:
            first = first or fund[day]
            row["fund"] = round(money * fund[day] / first, 2)
        curve.append(row)
    trades = sorted((t for _, ts in parts.values() for t in ts), key=lambda t: (t["exit_ts"], t["entry_ts"]))
    held = [r["fund"] for r in curve if "fund" in r]
    top = fall = 0.0
    for v in held:
        top = max(top, v)
        fall = max(fall, 1 - v / top)
    kept = {"net_pct": round((held[-1] / held[0] - 1) * 100, 2), "year_pct": _a_year(held[-1] / held[0], len(held)), "drop_pct": round(fall * 100, 2)} if held else None
    return {"curve": curve, "fund": kept, **{p: stats(views[p], ts, money, len(parts) == 1) for p, (_, ts) in parts.items()}, "both": stats(views["both"], trades, money), "trades": trades[-NEWEST:][::-1]}


def table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "None.\n"
    out = io.StringIO()
    w = csv.DictWriter(out, list(rows[0]), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return out.getvalue()


def _time(ts: float) -> str:
    return f"{ny_datetime(ts):%Y-%m-%d %H:%M}"


def log_text(title: str, facts: dict[str, Any], parts: Parts, money: float, notes: list[dict[str, Any]], learning: dict[str, Any] | None = None, about: str = ABOUT) -> str:
    """Everything in one file that a person or an assistant can read to find out what to improve."""
    out = [f"# {title}", about, json.dumps(facts, indent=1, default=str)]
    views = shared(parts, money)
    every = sorted((t for _, ts in parts.values() for t in ts), key=lambda t: t["exit_ts"])
    whole = "All of it" if len(parts) == 1 else "Both together"
    out += [f"## {whole}\n" + json.dumps({k: v for k, v in stats(views["both"], every, money).items() if k != "by"}, indent=1),
            "### Days\n" + table([{k: d[k] for k in ("day", "start_equity", "end_equity", "net")} for d in views["both"]])]
    for p, (days, trades) in parts.items():
        out += [f"## The {SAID.get(p, p + ' strategy')}\n" + json.dumps({k: v for k, v in stats(views[p], trades, money, len(parts) == 1).items() if k != "by"}, indent=1),
                "### Days\n" + table([{k: d[k] for k in ("day", "start_equity", "end_equity", "net", "cost", "trades", "wins")} for d in days]),
                "### Trades\n" + table([{"stock": t["symbol"], "side": t["side"], "shares": t["qty"], "opened": _time(t["entry_ts"]), "closed": _time(t["exit_ts"]), "open_price": t["entry_price"],
                                        "close_price": t["exit_price"], "before_costs": t["gross"], "costs": t["cost"], "after_costs": t["net"], "why": t["reason"], "closed_because": t["exit_reason"]}
                                       for t in trades])]
    if notes:
        out.append("## What the engine said\n" + "\n".join(f"{_time(n['ts'])}  {n['text']}" for n in notes))
    if learning:
        out.append("## What the nightly learning knows\n" + json.dumps(learning, indent=1))
    return "\n\n".join(out) + "\n"

