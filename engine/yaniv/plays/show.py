"""The numbers of both strategies in one shape, for Mock and for a replay of past days, and as a log to download."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Callable
from typing import Any

from ..clock import ny_datetime

PLAYS = ("night", "day")
NEWEST = 200  # trades that are listed
GROUPS = 12  # best and worst stocks that are listed
YEAR = 252  # trading days
LONG = 200  # days from which a result is also said for a year
ABOUT = """Everything below was made with pretend money. Times are New York time.
The night strategy buys the stocks that its model likes best at the closing price and sells them at the next opening price.
The day strategy follows unusually strong moves of a few funds and stocks and ends every day with nothing."""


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


def stats(days: list[dict[str, Any]], trades: list[dict[str, Any]], money: float) -> dict[str, Any]:
    """How a set of trades did. A win is a trade that made money after its costs."""
    won, lost = [t["net"] for t in trades if t["net"] > 0], [t["net"] for t in trades if t["net"] <= 0]
    streak = longest = 0
    for t in trades:
        streak = 0 if t["net"] > 0 else streak + 1
        longest = max(longest, streak)
    top, drop, share = money, 0.0, 0.0
    for d in days:
        top = max(top, d["end_equity"])
        drop, share = max(drop, top - d["end_equity"]), max(share, 1 - d["end_equity"] / top)
    end = days[-1]["end_equity"] if days else money
    years: dict[str, list[float]] = {}
    for d in days:
        y = years.setdefault(str(d["day"])[:4], [d["start_equity"], 0.0])
        y[1] = d["end_equity"]
    best, worst = (f(trades, key=lambda t: t["net"], default=None) for f in (max, min))
    stock = _by(trades, lambda t: t["symbol"])
    return {
        "start_money": money, "end_money": end, "days": len(days), "good_days": sum(d["net"] > 0 for d in days), "count": len(trades), "won": len(won), "lost": len(lost),
        "year_pct": _a_year(end / money, len(days)), "net": round(sum(won) + sum(lost), 2), "gross": round(sum(t["gross"] for t in trades), 2), "cost": round(sum(t["cost"] for t in trades), 2),
        "win_rate": len(won) / len(trades) if trades else None, "factor": sum(won) / -sum(lost) if lost and sum(lost) else None,
        "avg_win": sum(won) / len(won) if won else None, "avg_loss": sum(lost) / len(lost) if lost else None, "streak": longest,
        "best": best and {"symbol": best["symbol"], "net": best["net"]}, "worst": worst and {"symbol": worst["symbol"], "net": worst["net"]},
        "drop": round(drop, 2), "drop_pct": round(share * 100, 2), "years": {y: round((b / a - 1) * 100, 1) for y, (a, b) in years.items()},
        "by": {"stock": stock if len(stock) <= 2 * GROUPS else stock[:GROUPS] + stock[-GROUPS:], "side": _by(trades, lambda t: t["side"]), "exit": _by(trades, lambda t: t["exit_reason"]),
               "strategy": _by(trades, lambda t: t["setup"])},
    }


def panel(parts: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]], float]], fund: dict[str, float] | None = None) -> dict[str, Any]:
    """`parts` has the days, the finished trades and the starting money of each strategy. `fund` has the closes of an index fund."""
    every = sorted({str(d["day"]) for days, _, _ in parts.values() for d in days})
    worth = {p: {str(d["day"]): d["end_equity"] for d in days} for p, (days, _, _) in parts.items()}
    now = {p: money for p, (_, _, money) in parts.items()}
    total = sum(now.values())
    curve, both = [], []
    first = None
    for day in every:
        start = sum(now.values())
        now = {p: worth[p].get(day, now[p]) for p in now}
        end = sum(now.values())
        both.append({"day": day, "start_equity": start, "end_equity": end, "net": end - start})
        row = {"date": day, **{p: round(v, 2) for p, v in now.items()}}
        if fund and day in fund:
            first = first or fund[day]
            row["fund"] = round(total * fund[day] / first, 2)
        curve.append(row)
    trades = sorted((t for _, ts, _ in parts.values() for t in ts), key=lambda t: (t["exit_ts"], t["entry_ts"]))
    held = [r["fund"] for r in curve if "fund" in r]
    top = fall = 0.0
    for v in held:
        top = max(top, v)
        fall = max(fall, 1 - v / top)
    kept = {"net_pct": round((held[-1] / held[0] - 1) * 100, 2), "year_pct": _a_year(held[-1] / held[0], len(held)), "drop_pct": round(fall * 100, 2)} if held else None
    return {"curve": curve, "fund": kept, **{p: stats(*part) for p, part in parts.items()}, "both": stats(both, trades, total), "trades": trades[-NEWEST:][::-1]}


def _csv(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "None.\n"
    out = io.StringIO()
    w = csv.DictWriter(out, list(rows[0]), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return out.getvalue()


def _time(ts: float) -> str:
    return f"{ny_datetime(ts):%Y-%m-%d %H:%M}"


def log_text(title: str, facts: dict[str, Any], parts: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]], float]], notes: list[dict[str, Any]], learning: dict[str, Any] | None) -> str:
    """Everything in one file that a person or an assistant can read to find out what to improve."""
    out = [f"# {title}", ABOUT, json.dumps(facts, indent=1, default=str)]
    for p, (days, trades, money) in parts.items():
        out += [f"## The {p} strategy\n" + json.dumps({k: v for k, v in stats(days, trades, money).items() if k != "by"}, indent=1),
                "### Days\n" + _csv([{k: d[k] for k in ("day", "start_equity", "end_equity", "net", "cost", "trades", "wins")} for d in days]),
                "### Trades\n" + _csv([{"stock": t["symbol"], "side": t["side"], "shares": t["qty"], "opened": _time(t["entry_ts"]), "closed": _time(t["exit_ts"]), "open_price": t["entry_price"],
                                        "close_price": t["exit_price"], "before_costs": t["gross"], "costs": t["cost"], "after_costs": t["net"], "why": t["reason"], "closed_because": t["exit_reason"]}
                                       for t in trades])]
    if notes:
        out.append("## What the engine said\n" + "\n".join(f"{_time(n['ts'])}  {n['text']}" for n in notes))
    if learning:
        out.append("## What the nightly learning knows\n" + json.dumps(learning, indent=1))
    return "\n\n".join(out) + "\n"

