"""Runs both strategies in Mock, on the engine's clock, which is as late as the prices.

Night: a quarter of an hour before the close it ranks the stocks, buys the best in the closing auction, and sells them in
the next opening auction. Both trades happen while the market is open. Day: it follows strong rises of a few funds, and
sells everything before the stocks of the night are chosen.

Both share one pot of pretend money. The chart reader has pots of its own, which work at night in the same way: the night
strategy buys the same stocks for each of them. In the morning the night strategy sells before the day strategy starts,
and that is done before the night strategy buys, so all of the money can work twice a day and no dollar is ever used
twice at once. Nothing is ever borrowed, and nothing is sold that is not owned. Profits are used again.

Nothing is lost when the engine stops: what has to be done follows from the saved state and from past prices, so it is
caught up on later with the prices of the right moment. Never used for real money.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from ..clock import Session, is_trading_day, next_trading_day, ny_datetime, previous_trading_day, session
from ..costs import FeeTable
from ..feed.alpaca import AlpacaHistory
from ..store.repo import Repo
from ..testlab.manager import SAFE_ENV, give_way
from . import tonight, trend
from .account import NIGHT_LOSS, finished, shares, summary
from .minutes import BAR_MIN, KEPT, as_minutes, day_values, iso, split
from .moments import AUCTION_S, FAR, PICK_S
from .night import FELL
from .prices import Prices, tie
from .replay import PARTS, day_rules, of_day
from .version import CODE

log = logging.getLogger(__name__)
MONEY = 10_000.0  # with which every pot of Mock starts, and a test, unless somebody asks for another amount
SETTLED_S = 60  # after the close, for its official price
OPENED_S = 180  # after the open, when the opening auctions are over
LOOK_S = 5
RETRY_S = 30
FRESH_S = 60  # how often the prices of the day strategy are read
RANK_S = 600  # the ranking takes seconds; after this long something is wrong
NIGHT, DAY, POT = "play:night", "play:day", "play:pot"


def fresh_night() -> dict[str, Any]:
    return {"made": 0.0, "since": None, "holding": None, "picked": None, "last": None}


def fresh_day() -> dict[str, Any]:
    return {"made": 0.0, "since": None, "day": None, "done": [], "stop": None, "last": None}


def one_pot(night: dict[str, Any], day: dict[str, Any]) -> dict[str, Any]:
    """Both had money of their own before. The profits stay, and what the night strategy began with becomes the shared money."""
    pot = {"began": night["began"], "counts": max((s["counts"] for s in (night, day) if s.get("counts")), default=None)}
    if "start" in day:
        day["before"] = round(day["start"] - day["began"], 2)
    for s in (night, day):
        s["made"] = round(s.pop("money") - s.pop("began"), 2)
        s.pop("counts", None)
    return pot


class StartedAgain(Exception):
    """The money was set while a step waited for prices, so what it worked out no longer counts."""


def first_day(now: float) -> tuple[bool, date]:
    """Whether today's trading has begun, and the first whole day from now on."""
    today = ny_datetime(now).date()
    begun = is_trading_day(today) and now >= session(today).open_ts
    return begun, next_trading_day(today) if begun or not is_trading_day(today) else today


class Loop:
    """Something in Mock that takes its next step every few seconds, and tries again when that fails."""

    alpaca: AlpacaHistory | None
    on: Callable[[], bool]  # only in Mock
    error: str | None = None

    async def step(self) -> None:
        raise NotImplementedError

    async def run(self) -> None:
        while True:
            wait = LOOK_S
            try:
                if self.alpaca and self.on():
                    await self.step()
                self.error = None
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.exception("%s could not go on", type(self).__name__)
                self.error = "Alpaca did not answer as expected. It is tried again in half a minute." if isinstance(e, httpx.HTTPError | ConnectionError) else \
                    "Alpaca did not accept the keys." if isinstance(e, PermissionError) else f"Something went wrong ({type(e).__name__}). It is tried again in half a minute."
                wait = RETRY_S
            await asyncio.sleep(wait)


class Purse:
    """The night side of one pot of money. The night strategy buys the same stocks for every pot, as many as it can pay for."""

    def __init__(self, repo: Repo, mode: str, money: Callable[[], float], name: str = "The night strategy", over: Callable[[date, float], bool] = lambda evening, now: True):
        """`over` says whether the trades of that day are finished, so that the money is free."""
        self.repo, self.mode, self.key, self.money, self.name, self.over = repo, mode, f"play:{mode}", money, name, over
        self.state: dict[str, Any] = repo.get(self.key) or fresh_night()
        self.ends = False  # it only sells what it still holds
        self.late = 0.0  # what is in stocks that did not open yet
        self.turn = 0  # rises when the money is set

    @property
    def held(self) -> float:
        """What was paid for the stocks it holds."""
        return round(sum(x["qty"] * x["price"] for x in self.state["holding"]["stocks"]), 2) if self.state["holding"] else 0.0

    def unsold(self, today: date) -> bool:
        """Whether it still has to sell this morning. What cannot be sold because it did not open does not count."""
        return bool(self.state["holding"]) and self.state["holding"]["day"] < today.isoformat() and not self.late

    def made_on(self, day: str) -> float:
        sold = self.state.get("sold")
        return sold["net"] if sold and sold["day"] == day else 0.0

    async def keep(self, turn: int, state: dict[str, Any], trades: list[dict[str, Any]], day: dict[str, Any] | None) -> None:
        """Save a step and go on from it, unless somebody set the money in the meantime."""
        if turn != self.turn:
            raise StartedAgain
        batch: list[tuple[str, dict[str, Any]]] = [*(("trade", t) for t in trades), *([("day", day)] if day else []), ("state", {"key": self.key, "value": state})]
        await asyncio.to_thread(self.repo.save_batch, self.mode, batch)
        if turn != self.turn:
            self.repo.set(self.key, self.state)
            raise StartedAgain
        self.state = state

    def reset(self) -> None:
        self.state, self.late = fresh_night(), 0.0
        self.turn += 1
        self.repo.set(self.key, self.state)

    def view(self) -> dict[str, Any]:
        n = self.state
        picked = n["picked"]
        return {"made": n["made"], "since": n["since"], "holding": n["holding"],
                "picked": picked and {"day": picked["day"], "ranked": picked["ranked"], **{k: picked[k] for k in ("share", "weak", "wild") if k in picked}, "best": picked["best"][:picked["stocks"]]}}


class Plays(Loop):
    def __init__(self, repo: Repo, folder: Path, alpaca: AlpacaHistory | None, now: Callable[[], float], tell: Callable[[str, str, bool], None], killed: Callable[[], bool] = lambda: False,
                 command: list[str] | None = None):
        self.repo, self.folder, self.alpaca, self.now, self.tell, self.killed = repo, folder, alpaca, now, tell, killed
        self.command = command or [sys.executable, "-m", "yaniv.plays.tonight"]
        self.prices = Prices(folder / "days", alpaca)
        self.on = lambda: True
        old = {"money": MONEY, "began": MONEY}
        self.purse = Purse(repo, "night", lambda: self.money)
        self.purses = [self.purse]  # those of the chart reader are added to it
        self._ranked: dict[str, Any] | None = None  # the last choice, which is the same for all of them
        self.day: dict[str, Any] = repo.get(DAY) or fresh_day()
        self.pot: dict[str, Any] | None = repo.get(POT)  # what both share: the money it began with, and the day from which the numbers count
        if not self.pot:
            self.night, self.day = ({**old, **s} for s in (self.night, self.day))
            self.pot = one_pot(self.night, self.day)
            self._save_all()
        self._turn = self._step_of = 0  # rises when the money is set
        self.now_open: list[dict[str, Any]] = []  # what the day strategy holds at the moment
        self.seen: dict[str, Any] = {}  # the last prices of the day strategy and its bands, for the screen
        self._past: tuple[tuple[date, tuple[str, ...]], dict[str, list[dict[str, Any]]]] | None = None
        self._read_at = 0.0
        self._lock = threading.Lock()
        self._proc: asyncio.subprocess.Process | None = None

    # -- the steps ---------------------------------------------------------------------------------------------------------

    async def step(self) -> None:
        """In the order in which the money moves on."""
        now = self.now()
        self._step_of = self._turn
        with contextlib.suppress(StartedAgain):
            await self._morning(now)
            await self._day(now)
            await self._evening(now)

    @property
    def night(self) -> dict[str, Any]:
        return self.purse.state

    @night.setter
    def night(self, state: dict[str, Any]) -> None:
        self.purse.state = state

    @property
    def money(self) -> float:
        """All of it, with the profits of both. What is not sold yet counts with what it cost."""
        return round(self.pot["began"] + self.night["made"] + self.day["made"], 2)

    def _save_all(self) -> None:
        self.repo.save_batch("night", [("state", {"key": k, "value": v}) for k, v in ((POT, self.pot), (NIGHT, self.night), (DAY, self.day))])

    async def _keep(self, state: dict[str, Any], trades: list[dict[str, Any]], day: dict[str, Any] | None) -> None:
        """Save a step of the day strategy and go on from it, unless somebody set the money in the meantime."""
        if self._step_of != self._turn:
            raise StartedAgain
        await asyncio.to_thread(self._save, state, trades, day)
        if self._step_of != self._turn:
            self._save_all()
            raise StartedAgain
        self.day = state

    def _save(self, state: dict[str, Any], trades: list[dict[str, Any]], day: dict[str, Any] | None) -> None:
        """All of it at once, or none of it."""
        batch: list[tuple[str, dict[str, Any]]] = [("trade", t) for t in trades]
        if day:
            batch.append(("day", day))
        self.repo.save_batch("day", [*batch, ("state", {"key": DAY, "value": state})])

    # -- night ---------------------------------------------------------------------------------------------------------

    @property
    def ready(self) -> bool:
        """Whether a model is there that was made by this version of the code."""
        with contextlib.suppress(OSError, ValueError, KeyError):
            return json.loads((self.folder / "model" / "model.json").read_text())["code"] == CODE and self.prices.newest() is not None
        return False

    async def _morning(self, now: float) -> None:
        for p in self.purses:
            if held := p.state["holding"]:
                morning = next_trading_day(date.fromisoformat(held["day"]))
                if now >= session(morning).open_ts + OPENED_S:
                    await self._sell(p, held, morning, now)
            else:
                p.late = 0.0

    async def _evening(self, now: float) -> None:
        today = ny_datetime(now).date()
        evening = today if is_trading_day(today) and now >= session(today).close_ts - PICK_S else previous_trading_day(today)
        if now < session(next_trading_day(evening)).open_ts:
            for p in self.purses:
                if not p.ends and not p.state["holding"] and p.state["last"] != evening.isoformat():
                    await self._night(p, evening, session(evening), now)

    async def _night(self, p: Purse, evening: date, s: Session, now: float) -> None:
        turn, picked = p.turn, p.state["picked"]
        if self.killed():
            if now >= s.close_ts + SETTLED_S:
                await p.keep(turn, {**p.state, "picked": None, "last": evening.isoformat()}, [], None)
                self.tell(p.mode, f"{p.name} bought nothing, because the kill switch is on.", False)
            return
        if not picked or picked["day"] != evening.isoformat():
            picked = next((x for x in (self._ranked, *(q.state["picked"] for q in self.purses)) if x and x["day"] == evening.isoformat()), None)
            if not picked:
                if not self.ready:
                    return
                self._ranked = picked = await self._pick(evening, s)
                self.tell("picks", f"The night strategy ranked {picked['ranked']} stocks and will buy the {picked['stocks']} best at the close.", False)
            await p.keep(turn, {**p.state, "picked": picked}, [], None)
        if now >= s.close_ts + SETTLED_S and p.over(evening, now):
            await self._buy(p, turn, picked, evening, s)

    async def _daily(self, symbols: tuple[str, ...], start: date, end: float, adjustment: str) -> dict[str, dict[str, dict[str, float]]]:
        assert self.alpaca
        out: dict[str, dict[str, dict[str, float]]] = {}
        for i in range(0, len(symbols), 500):
            got = await self.alpaca.bars_of_known(symbols[i:i + 500], "1Day", start.isoformat(), iso(end), adjustment=adjustment)
            out |= {s: {b["t"][:10]: b for b in rows} for s, rows in got.items()}
        return out

    async def _pick(self, evening: date, s: Session) -> dict[str, Any]:
        """Rank the stocks with what was known a quarter of an hour before the close."""
        assert self.alpaca
        names = tuple(await asyncio.to_thread(tonight.ask, self.prices, evening))
        until, end = s.close_ts - PICK_S, min(self.now(), s.close_ts + 3600)
        clean = await self._daily(names, evening - timedelta(days=12), end, "all")
        last: dict[str, float] = {}
        for i in range(0, len(names), 500):
            for sym, rows in (await self.alpaca.bars_of_known(names[i:i + 500], "1Min", iso(until - 900), iso(until - 1))).items():
                if rows:
                    last[sym] = rows[-1]["c"]
        raw = await self._daily(names, evening, end, "raw")
        days, closes = await asyncio.to_thread(self._recent, names, evening)
        key, rows = evening.isoformat(), {}
        for j, sym in enumerate(names):
            mine = clean.get(sym, {})
            if key not in mine or key not in raw.get(sym, {}) or sym not in last:
                continue
            scale = tie({t: [b["o"], b["h"], b["l"], b["c"]] for t, b in mine.items()}, days, closes[:, j])
            if scale is None:
                continue
            split = mine[key]["c"] / raw[sym][key]["c"]  # 1, except on old days that a split or dividend changed since
            rows[sym] = [mine[key]["o"] * scale, last[sym] * split * scale, last[sym]]
        if len(rows) < len(names) / 2:
            raise ConnectionError("too few prices for tonight")
        job = {"day": key, "rows": rows}
        await asyncio.to_thread((self.folder / "tonight.json").write_text, json.dumps(job))
        return {**await self._rank(), "at": until}

    def _recent(self, names: tuple[str, ...], before: date) -> tuple[list[date], np.ndarray]:
        """The stored closes of the last weeks, which tie today's prices to their scale."""
        years = self.prices.years()
        p = self.prices.panel(years[-2] if len(years) > 1 else years[0])
        use = np.flatnonzero(p.days < np.datetime64(before))[-20:]
        at = {n: i for i, n in enumerate(p.names.tolist())}
        return p.days[use].astype("datetime64[D]").tolist(), p.c[use][:, [at[n] for n in names]]

    async def _rank(self) -> dict[str, Any]:
        self._proc = p = await asyncio.create_subprocess_exec(*self.command, str(self.folder), stdout=asyncio.subprocess.PIPE, limit=1024 * 1024, env={k: os.environ[k] for k in SAFE_ENV if k in os.environ})
        give_way(p.pid)
        try:
            out, _ = await asyncio.wait_for(p.communicate(), RANK_S)
        finally:
            if p.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    p.kill()
                await p.wait()
            self._proc = None
        if p.returncode:
            raise RuntimeError(f"the ranking ended with code {p.returncode}")
        return json.loads(out)

    async def _buy(self, p: Purse, turn: int, picked: dict[str, Any], evening: date, s: Session) -> None:
        """At the official closing price, which is the price of the closing auction."""
        best = picked["best"][:picked["stocks"]]
        got = await self._daily(tuple(b["symbol"] for b in best), evening, min(self.now(), s.close_ts + 3600), "raw")
        rows = [(b, got[b["symbol"]][evening.isoformat()]["c"]) for b in best if evening.isoformat() in got.get(b["symbol"], {})]
        if len(rows) < len(best) / 2:
            raise ConnectionError("the closing prices are not here yet")
        money = p.money()
        counts = shares([price for _, price in rows], money * picked["share"])
        stocks = [{"symbol": b["symbol"], "qty": n, "price": price, "rank": i + 1} for i, ((b, price), n) in enumerate(zip(rows, counts, strict=True)) if n]
        state = {**p.state, "since": p.state["since"] or evening.isoformat(), "last": evening.isoformat(), "picked": None,
                 "holding": {"day": evening.isoformat(), "ts": s.close_ts, **{k: picked[k] for k in ("share", "weak", "wild") if k in picked}, "stocks": stocks}}
        await p.keep(turn, state, [], None)
        why = " and ".join(text for k, text in (("weak", "the market is below its average of 200 days"), ("wild", "the market swings more than usual")) if picked.get(k))
        paid = sum(x["qty"] * x["price"] for x in stocks)
        less = f" That is {paid / money:.0%} of the money, because {why}." if why else ""
        self.tell(p.mode, f"{p.name} bought {len(stocks)} stocks at the close for {paid:,.0f} dollars.{less}", False)

    async def _sell(self, p: Purse, held: dict[str, Any], morning: date, now: float) -> None:
        """At the price of the opening auction, or at the first price of the day when there was none."""
        evening, turn = date.fromisoformat(held["day"]), p.turn
        s = session(morning)
        names = tuple(x["symbol"] for x in held["stocks"])
        got = await self._daily(names, evening - timedelta(days=7), min(now, s.close_ts), "all")
        a, b = held["day"], morning.isoformat()
        late = [n for n in names if b not in got.get(n, {})]
        if late and now < s.close_ts:
            if now < s.open_ts + 1800 or len(late) > len(names) / 2:
                raise ConnectionError(f"no opening price yet for {len(late)} stocks")
            if now < s.close_ts - 60:  # a stock that is halted opens later in the day. Wait for it, and sell all together
                p.late = sum(x["qty"] * x["price"] for x in held["stocks"] if x["symbol"] in late)
                return
        assert self.alpaca
        raw = await self._daily(names, morning, min(now, s.close_ts), "raw")
        auctions = await self.alpaca.openings(names, s.open_ts, int(min(now, s.open_ts + AUCTION_S)))
        fees, trades = FeeTable(self.repo.fees()), []
        for x in held["stocks"]:
            bars = got.get(x["symbol"], {})
            # Without splits and dividends, because a split changes the number of shares and a dividend is paid to us
            made = bars[b]["o"] / bars[a]["c"] if a in bars and b in bars else 0.0 if failed(bars, a) else 1.0
            first = raw.get(x["symbol"], {}).get(b, {}).get("o")
            if first and abs(auctions.get(x["symbol"], first) / first - 1) < FAR:
                made *= auctions.get(x["symbol"], first) / first
            trades.append(finished("night", x["symbol"], 1, x["qty"], (held["ts"], x["price"]), (s.open_ts, x["price"] * made), fees, loss=NIGHT_LOSS, reason=f"number {x['rank']} of the evening",
                                   exit_reason="next open" if b in bars else "no opening price", exit_text="Sold at the open" if b in bars else "Not traded any more" if made else "The company failed, and all of it is lost", signals={"rank": x["rank"]}, mode=p.mode))
        line = summary(morning, p.money(), trades)
        state = {**p.state, "holding": None, "made": round(p.state["made"] + line["net"], 2), "sold": {"day": b, "net": line["net"]}}
        await p.keep(turn, state, trades, line)
        p.late = 0.0
        self.tell(p.mode, f"{p.name} sold {len(trades)} stocks at the open: {line['net']:+,.2f} dollars after costs, {line['wins']} of them won.", p is self.purse)

    # -- day -----------------------------------------------------------------------------------------------------------

    async def _day(self, now: float) -> None:
        today = ny_datetime(now).date()
        if self.day["day"] and self.day["last"] != self.day["day"] and self.day["day"] != today.isoformat():
            today = date.fromisoformat(self.day["day"])  # the engine was off when that day ended, so it is ended first
        s = session(today) if is_trading_day(today) else None
        if not s or s.is_early_close or now < s.open_ts + 300 or self.day["last"] == today.isoformat():
            if not s or now < s.open_ts:
                self.now_open, self.seen = [], {}
            return
        over = now >= s.close_ts + SETTLED_S
        state = dict(self.day)
        if state["day"] != today.isoformat():
            # The rules of a day stay the same, also when the learning finds better ones in the meantime
            known = await asyncio.to_thread(day_rules, self.folder)
            if not known or not (chosen := known["chosen"].get(str(today.year))):
                return  # nothing was learned yet
            state |= {"day": today.isoformat(), "done": [], "stop": None, "start": round(self.money - self.purse.late, 2), "before": state["made"], "since": state["since"] or today.isoformat(), "rules": known["rules"], "own": known.get("own", {}), "markets": chosen, "parts": PARTS}
        stopping = self.killed() and state["stop"] is None and now < s.close_ts
        if not over and time.monotonic() - self._read_at < FRESH_S and not stopping:
            return
        self._read_at = time.monotonic()
        if stopping:  # pressed before the day was looked at the first time, it keeps the strategy out of all of it
            state["stop"] = 0 if self.day["day"] != today.isoformat() else int(now - s.open_ts) // (trend.MARK_MIN * 60)  # what is held is sold at the next of the five-minute marks
        fees = FeeTable(self.repo.fees())
        trades, still, seen = await self._look(today, s, now, over, state, fees)
        new = [t for t in trades if t["id"] not in state["done"]]
        state["done"] = [t["id"] for t in trades]
        state["made"] = round(state["before"] + sum(t["net"] for t in trades), 2)
        line = None
        if over:
            state["last"] = today.isoformat()
            line = summary(today, state["start"], trades)
        await self._keep(state, new, line)
        self.now_open, self.seen = still, seen
        for t in new:
            self.tell("day", f"The day strategy sold {t['qty']} {t['symbol']}: {t['net']:+,.2f} dollars after costs. {t['exit_text']}.", False)
        if over:
            self.tell("day", f"The day strategy is done for today: {line['net']:+,.2f} dollars after costs in {len(trades)} trades." if trades else "The day strategy made no trade today. No rise was strong enough.", True)

    async def _look(self, today: date, s: Session, now: float, over: bool, state: dict[str, Any], fees: FeeTable) -> tuple[list[dict], list[dict], dict[str, Any]]:
        assert self.alpaca
        rules, markets = state["rules"], tuple(state["markets"])
        past = await self._before(today, markets, rules["days"] + 6)
        # A minute counts once it is over
        got = await self.alpaca.bars(markets, "1Min", iso(s.open_ts), iso(min(now, s.close_ts) // 60 * 60 - 1))
        moves, seen = [], {}
        for m in markets:
            days = [*past[m], day_values(got[m], s.open_ts, over, 1)]
            x = as_minutes(np.array([d["open"] for d in days]), np.array([d["close"] for d in days]), *(np.stack([d[k] for d in days]) for k in KEPT))
            band, back = state.get("own", {}).get(m) or (rules["band"], rules["back"])
            mine = {**rules, "band": band, "back": back}
            up, _ = trend.bands(x, band, rules["days"])
            here = np.flatnonzero(np.isfinite(x.price[-1]))
            if len(here):
                k = int(here[-1])
                seen[m] = {"price": float(x.price[-1, k]), "up": _known(up[-1, k]), "open": _known(x.open[-1])}
            for move in trend.moves(x, mine, state["stop"] if state["stop"] is not None else trend.MARKS):
                if move.day == len(days) - 1:
                    moves.append((m, move))
        trades, still = [], []
        # A day that an older version began goes on with its smaller parts
        for move, t in of_day(moves, list(markets), today, state["start"], fees, state.get("parts", len(markets))):
            if move.open:
                still.append({k: t[k] for k in ("symbol", "side", "qty", "entry_ts", "entry_price")} | {"price": move.exit, "pnl": t["net"]})
            else:
                trades.append(t)
        return sorted(trades, key=lambda t: t["exit_ts"]), still, seen

    async def _before(self, today: date, markets: tuple[str, ...], n: int) -> dict[str, list[dict[str, Any]]]:
        """The last full days, which say what is usual."""
        if self._past and self._past[0] == (today, markets):
            return self._past[1]
        assert self.alpaca
        days: list[date] = []
        d = today
        while len(days) < n:
            d = previous_trading_day(d)
            if not session(d).is_early_close:
                days.append(d)
        days.reverse()
        bars = await self.alpaca.bars(markets, f"{BAR_MIN}Min", iso(session(days[0]).open_ts), iso(session(days[-1]).close_ts - 1))
        out = {}
        for m in markets:
            by_day = split(bars[m])
            out[m] = [day_values(by_day[d.isoformat()], session(d).open_ts, True) for d in days if d.isoformat() in by_day]
        if any(len(d) < n - 3 for d in out.values()):
            raise ConnectionError("too few past days")
        self._past = ((today, markets), out)
        return out

    # -- for the screen ------------------------------------------------------------------------------------------------

    def today(self) -> float:
        """What both made today after costs, open trades included."""
        d = ny_datetime(self.now()).date().isoformat()
        out = self.purse.made_on(d)
        if self.day["day"] == d and "before" in self.day:
            out += self.day["made"] - self.day["before"] + sum(x["pnl"] for x in self.now_open)
        return round(out, 2)

    def view(self) -> dict[str, Any]:
        n, d = self.night, self.day
        return {"on": self.alpaca is not None and self.on(), "ready": self.ready, "error": self.error,
                "pot": {"money": self.money, "began": self.pot["began"], "since": min((s["since"] for s in (n, d) if s["since"]), default=None),
                        "night": self.purse.held, "day": round(sum(x["qty"] * x["entry_price"] for x in self.now_open), 2)},
                "night": self.purse.view(),
                "day": {"made": d["made"], "since": d["since"], "open": self.now_open, "seen": self.seen, "markets": d.get("markets") or [], "over": d["last"] == d["day"], "today": d["day"]}}

    def set_money(self, money: float) -> None:
        """Start again with other pretend money. What is held is let go. Finished trades stay in the log, but the numbers count from here."""
        now = self.now()
        today = ny_datetime(now).date()
        begun, first = first_day(now)
        self.pot = {"began": money, "counts": first.isoformat()}
        self.day = {**fresh_day(), "last": today.isoformat() if begun else self.day["last"]}  # the day strategy starts with a whole day
        self.now_open = []
        self.purse.reset()
        self._turn += 1
        self._save_all()


def failed(bars: dict[str, dict[str, float]], evening: str) -> bool:
    """Whether a stock that does not open any more is lost: it crashed on its last day. Others were taken over or got another name."""
    last = [bars[d]["c"] for d in sorted(bars) if d <= evening][-2:]
    return len(last) == 2 and last[1] / last[0] - 1 <= -FELL


def _known(x: float) -> float | None:
    return round(float(x), 4) if np.isfinite(x) else None
