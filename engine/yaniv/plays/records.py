"""What Mock saved, day by day, so that every number can be traced back to its trades. It shows all of it, also what was made
before the pretend money was set again, which no longer counts in the results."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

from ..clock import next_trading_day, ny_datetime
from .chart_mock import OLDER
from .chart_replay import CHARTS, LIVE_MODEL
from .show import table

if TYPE_CHECKING:
    from ..store.repo import Repo
    from .chart_mock import ChartMock
    from .runner import Plays

POTS: dict[str, dict[str, str]] = {"model": {"night": "night", "day": "day"}, **{w.key: {"night": w.night, "day": w.key} for w in (CHARTS, LIVE_MODEL)}, **{k: {"night": n, "day": k} for k, n in OLDER.items()}, "older": {"day": "paper"}}  # under what the parts of each are saved
NAMES = {"model": "Model", "charts": "Chart reading", "live": "Live model", "rush": "Older chart style, strong breaks", "many": "Older chart style, many trades", "older": "Older five-minute model"}
SAID = "said:"  # and the day, for what the engine said on it
MOST_SAID = 1000  # on one day
NASDAQ = "QQQ"  # the fund that holds the Nasdaq-100


def say(repo: Repo, ts: float, play: str, text: str) -> None:
    """Keep what the engine said, which would be gone after a restart."""
    key = f"{SAID}{ny_datetime(ts).date().isoformat()}"
    repo.set(key, [*(repo.get(key) or []), {"ts": int(ts), "of": play, "text": text}][-MOST_SAID:])


def _pots(plays: Plays, charts: ChartMock) -> dict[str, dict[str, Any]]:
    """What each has now: its money, the day from which it counts, its last whole day, and what it holds."""
    return {"model": {"money": plays.money, "counts": plays.pot["counts"], "state": plays.day, "purse": plays.purse, "open": plays.now_open},
            **{k: {"money": b.money, "counts": b.state["counts"], "state": b.state, "purse": b.purse, "open": b.open()} for k, b in charts.books.items()}}


def _older(charts: ChartMock) -> dict[str, dict[str, Any]]:
    """What the styles of an older version have not sold yet."""
    return {k: {"purse": p, "open": [], "state": {}} for k, p in charts.older.items()}


def _sum(trades: list[dict[str, Any]]) -> dict[str, Any]:
    out = {k: round(sum(t[k] for t in trades), 2) for k in ("gross", "cost", "net")}
    return {"trades": len(trades), "won": sum(t["net"] > 0 for t in trades), **{k: round(sum(t["qty"] * t[p] for t in trades), 2) for k, p in (("bought", "entry_price"), ("sold", "exit_price"))}, **out}


class Nasdaq:
    """How much the Nasdaq moved on each day, in percent, from one close to the next."""

    def __init__(self, plays: Plays, charts: ChartMock):
        self.prices, self.charts = plays.prices, charts
        self._known: tuple[Any, dict[str, float]] = (None, {})

    def moves(self, first: str) -> dict[str, float]:
        """From this day on. The files are read again only when a day was added to them."""
        year = int(first[:4]) - 1  # the first day of a year needs the last close of the year before
        if (key := (self.prices.newest(), year)) != self._known[0]:
            close = sorted(self.prices.closes(NASDAQ, year).items())
            self._known = key, {b: round((y / x - 1) * 100, 2) for (_, x), (b, y) in itertools.pairwise(close)}
        return self._today() | self._known[1]

    def _today(self) -> dict[str, float]:
        """So far, from the charts, until the evening loads the close."""
        c = self.charts.reader.charts.get(NASDAQ) if self.charts.today and self.charts.rows.get(NASDAQ) else None
        return {self.charts.today.isoformat(): round((c.price / c.close - 1) * 100, 2)} if c and c.close and not c.split and self.charts.today else {}


def days(repo: Repo, plays: Plays, charts: ChartMock, nasdaq: Nasdaq) -> dict[str, Any]:
    """A line for every day and way of deciding, the newest first. A night belongs to the day on which it is sold."""
    now = _pots(plays, charts)
    modes = {mode: (pot, part) for pot, parts in POTS.items() for part, mode in parts.items()}
    trades: dict[tuple[str, str], dict[str, list[dict[str, Any]]]] = {}
    for t in repo.trade_lines(tuple(modes)):
        pot, part = modes[t["mode"]]
        trades.setdefault((ny_datetime(t["exit_ts"]).date().isoformat(), pot), {}).setdefault(part, []).append(t)
    ends: dict[tuple[str, str], dict[str, float]] = {}
    for mode, (pot, part) in modes.items():
        for d in repo.daily(mode):
            ends.setdefault((d["day"].isoformat(), pot), {})[part] = d["end_equity"]
    held: dict[tuple[str, str], tuple[int, float]] = {}
    for pot, x in {**now, **_older(charts)}.items():
        for day, rows in _held(x).items():
            if rows:
                held[day, pot] = len(rows), sum(r["qty"] * r["entry_price"] for r in rows)
    out, keys = [], sorted({*trades, *ends, *held}, key=lambda k: (k[0], -list(POTS).index(k[1])), reverse=True)
    moves = nasdaq.moves(keys[-1][0]) if keys else {}
    for day, pot in keys:
        parts, end, x = trades.get((day, pot), {}), ends.get((day, pot), {}), now.get(pot)
        (still, paid), every = held.get((day, pot), (0, 0.0)), _sum([t for ts in parts.values() for t in ts])
        over = ("day" in end or not x) and not still
        out.append({"date": day, "pot": pot, **{p: _sum(parts[p]) if p in parts else None for p in ("night", "day")}, "all": every,
                    "invested": round(every["bought"] + paid, 2), "traded": round(every["bought"] + paid + every["sold"], 2), "nasdaq": moves.get(day),
                    "balance": x["money"] if x and not over and day >= _last(x) else end.get("day", end.get("night")), "over": over, "held": still,
                    "counts": not (x and x["counts"] and day < x["counts"])})
    found = {r["pot"] for r in out}
    return {"pots": [{"key": k, "name": n} for k, n in NAMES.items() if k in found], "days": out}


def _last(x: dict[str, Any]) -> str:
    return max(d for d in (x["state"]["day"], x["state"]["last"], "") if d is not None)


def _held(x: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """What is not sold yet, under the day on which it will be."""
    out: dict[str, list[dict[str, Any]]] = {}
    if h := x["purse"].state["holding"]:
        out[next_trading_day(date.fromisoformat(h["day"])).isoformat()] = [
            {"part": "night", "symbol": s["symbol"], "side": "long", "qty": s["qty"], "entry_ts": h["ts"], "entry_price": s["price"], "reason": f"number {s['rank']} of the evening"} for s in h["stocks"]]
    if x["open"] and x["state"]["day"]:
        out.setdefault(x["state"]["day"], []).extend({"part": "day", **{k: o[k] for k in ("symbol", "side", "qty", "entry_ts", "entry_price")}, "reason": o.get("reason", "")} for o in x["open"])
    return out


def _of(repo: Repo, day: date, pot: str) -> list[dict[str, Any]]:
    found = [{**t, "part": part} for part, mode in POTS[pot].items() for t in repo.trades(mode, day - timedelta(days=7), day) if ny_datetime(t["exit_ts"]).date() == day]
    return sorted(found, key=lambda t: (t["exit_ts"], t["entry_ts"], t["symbol"]))


RAW = ("id", "part", "symbol", "side", "qty", "entry_ts", "entry_price", "exit_ts", "exit_price", "gross", "costs", "cost", "net", "reason", "exit_text")


def of_day(repo: Repo, plays: Plays, charts: ChartMock, day: date, pot: str) -> dict[str, Any]:
    """Everything that was saved of one day: each trade, what is still held, and what the engine said."""
    x = {**_older(charts), **_pots(plays, charts)}.get(pot)
    kinds = {"picks", *POTS[pot].values()} if x else set()
    return {"trades": [{k: t.get(k) for k in RAW} for t in _of(repo, day, pot)], "held": _held(x).get(day.isoformat(), []) if x else [],
            "said": [{"ts": s["ts"], "text": s["text"]} for s in repo.get(f"{SAID}{day.isoformat()}") or [] if s["of"] in kinds]}


def as_table(repo: Repo, nasdaq: Nasdaq) -> str:
    """Every trade of all days, for a spreadsheet."""
    stamp: Callable[[float], str] = lambda ts: f"{ny_datetime(ts):%Y-%m-%d %H:%M}"  # noqa: E731
    found = [(pot, part, ny_datetime(t["exit_ts"]).date().isoformat(), t) for pot, parts in POTS.items() for part, mode in parts.items() for t in repo.trades(mode)]
    moves = nasdaq.moves(min(day for _, _, day, _ in found)) if found else {}
    rows = [{"day": day, "decided_by": NAMES[pot], "strategy": part, "stock": t["symbol"], "side": t["side"], "shares": t["qty"], "opened_new_york": stamp(t["entry_ts"]), "open_price": t["entry_price"], "invested": round(t["qty"] * t["entry_price"], 2),
             "closed_new_york": stamp(t["exit_ts"]), "close_price": t["exit_price"], "money_traded": round(t["qty"] * (t["entry_price"] + t["exit_price"]), 2), "before_costs": t["gross"], **{f"cost_{k}": v for k, v in t["costs"].items()}, "costs": t["cost"], "after_costs": t["net"], "why": t["reason"], "closed_because": t["exit_text"], "nasdaq_percent_that_day": moves.get(day, ""), "id": t["id"]}
            for pot, part, day, t in found]
    names = dict.fromkeys(k for r in rows for k in r)  # an older trade may have other costs
    rows = [{k: r.get(k, "") for k in names} for r in rows]
    return table(sorted(rows, key=lambda r: (r["closed_new_york"], r["opened_new_york"], r["decided_by"], r["stock"])))
