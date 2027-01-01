"""Prices inside the day of everything that the day strategy may trade, since 2016. One file for each market and year."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import numpy as np

from ..clock import session, trading_days
from ..feed.alpaca import AlpacaHistory
from ..universe import SYMBOLS
from . import trend

FUNDS = ("QQQ", "SPY", "SMH", "XLK", "IWM", "ARKK", "XBI")
MARKETS = (*FUNDS, *SYMBOLS)
# What an order loses against the middle of the prices to buy and to sell, in hundredths of a percent. Measured on 52 random
# moments of each market in 2023 to 2026, plus a quarter, because the gap was that much wider when a trade began or ended
LOSS = {"SPY": 0.2, "QQQ": 0.25, "IWM": 0.3, "XLK": 0.45, "AAPL": 0.55, "GOOGL": 0.65, "AMZN": 0.75, "MSFT": 0.9, "WMT": 0.9, "XOM": 1.0, "SMH": 1.0, "NVDA": 1.05, "XBI": 1.05, "C": 1.25,
        "ARKK": 1.25, "AMD": 1.25, "TSLA": 1.3, "JPM": 1.55, "MU": 1.85, "META": 2.1, "ORCL": 2.25, "PLTR": 2.4, "AVGO": 3.05, "HOOD": 3.45, "NFLX": 3.75, "LLY": 5.4, "COIN": 6.2}
FIRST = date(2016, 1, 4)
JUDGED = 2019  # the first year that is judged. What it trades is chosen from the years before
SPLIT = 0.3  # a night that moves a price this much is a split
KEPT = ("price", "fill", "vwap")
BAR_MIN = 5  # past prices come as bars of this many minutes. They give the same values as those of one minute
PARALLEL = 4
FEW = 15  # so many days or less are asked for with all markets in one request
KNOWN_DAYS = 250  # that a market needs before it can be chosen
SURE = 1.0  # and how clearly it must have made money


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def day_values(bars: list[dict[str, Any]], open_ts: int, over: bool, size: int = BAR_MIN) -> dict[str, Any]:
    """The bars of one session at each mark. What was traded before the open or after the close is left out."""
    at = [int(datetime.fromisoformat(b["t"].replace("Z", "+00:00")).timestamp() - open_ts) // 60 for b in bars]
    use = [(m + size - 1, b) for m, b in zip(at, bars, strict=True) if 0 <= m < 390]
    o, c, vw, v = (np.array([b[k] for _, b in use], np.float64) for k in ("o", "c", "vw", "v"))
    first, price, fill, vwap = trend.from_bars(np.array([m for m, _ in use], np.int64), o, c, vw, v)
    return {"open": first, "close": float(c[-1]) if over and len(c) else np.nan, "price": price, "fill": fill, "vwap": vwap}


def as_minutes(o: np.ndarray, c: np.ndarray, price: np.ndarray, fill: np.ndarray, vwap: np.ndarray) -> trend.Minutes:
    """Days in order, as the day strategy reads them."""
    before = np.concatenate([[np.nan], c[:-1]])
    with np.errstate(all="ignore"):
        before[np.abs(o / before - 1) > SPLIT] = np.nan
    return trend.Minutes(o, c, before, price, fill, vwap)


class Minutes:
    """The files, and how they are filled."""

    def __init__(self, folder: Path, alpaca: AlpacaHistory | None = None, tell: Callable[[str, float], None] = lambda step, share: None, markets: tuple[str, ...] = MARKETS):
        self.folder, self.alpaca, self.tell, self.markets = folder, alpaca, tell, markets

    def _file(self, market: str, year: int) -> Path:
        return self.folder / f"{market}-{year}.npz"

    def years(self, market: str) -> list[int]:
        return sorted(int(p.stem.rpartition("-")[2]) for p in self.folder.glob(f"{market}-2*.npz"))

    def read(self, market: str, year: int) -> dict[str, np.ndarray]:
        path = self._file(market, year)
        if not path.exists():
            return {}
        with np.load(path) as z:
            return dict(z)

    def newest(self) -> date | None:
        """The last day that was looked for in all markets."""
        try:
            return date.fromisoformat((self.folder / "until").read_text())
        except (OSError, ValueError):
            return None

    async def collect(self, until: date) -> None:
        """Every full trading day up to `until` that is not there yet. Goes on where it was stopped."""
        assert self.alpaca
        self.folder.mkdir(parents=True, exist_ok=True)
        last = self.newest()
        if last and last >= until:
            return
        jobs: list[tuple[str, int, list[date]]] = []
        for year in range(FIRST.year, until.year + 1):
            days = [d for d in trading_days(max(FIRST, date(year, 1, 1)), min(until, date(year, 12, 31))) if not session(d).is_early_close]
            for market in self.markets:
                have = await asyncio.to_thread(self.read, market, year)
                newest = have["days"][-1].astype("datetime64[D]").item() if have else None
                if todo := [d for d in days if (newest is None and (last is None or d > last or not self.years(market))) or (newest is not None and d > newest)]:
                    jobs.append((market, year, todo))
        few: dict[tuple[date, ...], list[tuple[str, int]]] = {}
        many = []
        for market, year, todo in jobs:
            if len(todo) <= FEW:
                few.setdefault(tuple(todo), []).append((market, year))
            else:
                many.append((market, year, todo))
        for days_, who in few.items():
            got = await self._bars(tuple(m for m, _ in who), days_[0], days_[-1])
            for m, y in who:
                await asyncio.to_thread(self._add, m, y, list(days_), got[m])
        gate, done = asyncio.Semaphore(PARALLEL), 0

        async def one(market: str, year: int, todo: list[date]) -> None:
            nonlocal done
            async with gate:
                got = await self._bars((market,), todo[0], todo[-1])
                await asyncio.to_thread(self._add, market, year, todo, got[market])
            done += 1
            self.tell("Loading ten years of prices inside the day", done / len(many))

        async with asyncio.TaskGroup() as tg:
            for job in many:
                tg.create_task(one(*job))
        (self.folder / "until").write_text(until.isoformat())

    async def _bars(self, markets: tuple[str, ...], first: date, last: date) -> dict[str, list[dict[str, Any]]]:
        assert self.alpaca
        return await self.alpaca.bars(markets, f"{BAR_MIN}Min", iso(session(first).open_ts), iso(session(last).close_ts - 1))

    def _add(self, market: str, year: int, todo: list[date], bars: list[dict[str, Any]]) -> None:
        have, by_day = self.read(market, year), split(bars)
        stored = set(have["days"].astype("datetime64[D]").tolist()) if have else set()  # a day must never count twice
        rows = [(d, day_values(by_day[d.isoformat()], session(d).open_ts, True)) for d in todo if d.isoformat() in by_day and d not in stored]
        rows = [(d, r) for d, r in rows if np.isfinite(r["price"]).sum() > 0.9 * trend.MARKS]
        if not rows:
            return
        new = {"days": np.array([d for d, _ in rows], "datetime64[D]"), "open": np.array([r["open"] for _, r in rows]), "close": np.array([r["close"] for _, r in rows]),
               **{k: np.array([r[k] for _, r in rows], np.float32) for k in KEPT}}
        out = {k: np.concatenate([have[k], v]) if have else v for k, v in new.items()}
        tmp = self.folder / f"new-{market}-{year}.tmp"
        with open(tmp, "wb") as f:
            np.savez_compressed(f, **out)
        tmp.replace(self._file(market, year))


def split(bars: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for b in bars:
        out.setdefault(b["t"][:10], []).append(b)  # the regular session never crosses midnight in UTC
    return out


class Inside:
    """All past days of all markets, and what any rules would have made on them.

    Rules also say how many markets are traded. Which ones is chosen at the start of each year, with the years before.
    """

    def __init__(self, minutes: Minutes):
        self.markets: dict[str, trend.Minutes] = {}
        self.dates: dict[str, np.ndarray] = {}
        for m in minutes.markets:
            years = [minutes.read(m, y) for y in minutes.years(m)]
            if not years:
                continue
            self.dates[m] = np.concatenate([y["days"] for y in years]).astype("datetime64[D]")
            self.markets[m] = as_minutes(*(np.concatenate([y[k] for y in years]) for k in ("open", "close", *KEPT)))
        self.all_days = np.unique(np.concatenate(list(self.dates.values())))
        self.days = self.all_days[self.all_days >= np.datetime64(f"{JUDGED}-01-01")]
        self._each: tuple[str, np.ndarray, np.ndarray] = ("", np.zeros(0), np.zeros(0))

    def each(self, rules: dict[str, Any]) -> np.ndarray:
        """Days × markets: what each market made with all the money in it. Unknown before it was traded at all."""
        return self._made(rules)[0]

    def own(self, rules: dict[str, Any]) -> np.ndarray:
        """Days × markets × 2: the band of each market and how far the price may fall back in it, as known before each day. The
        last row is for the next day."""
        return self._made(rules)[1]

    def _made(self, rules: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
        k = repr(sorted((a, b) for a, b in rules.items() if a != "markets"))
        if self._each[0] != k:
            ways = [(rules["band"] * a, rules["back"] * b) for a in trend.OWN_BAND for b in trend.OWN_BACK] if rules["own"] else [(rules["band"], rules["back"])]
            made = np.stack([self._same({**rules, "band": a, "back": b}) for a, b in ways])
            known, worth = np.isfinite(made), np.cumsum(np.nan_to_num(made), 1)
            best = np.zeros((len(self.all_days) + 1, len(self.markets)), np.int64)
            if rules["own"]:
                seen = np.cumsum(known, 1)
                total, count = (np.concatenate([np.zeros_like(x[:, :1]), x], 1).astype(float) for x in (worth, seen))  # up to the day before
                n = rules["own"]
                total[:, n:], count[:, n:] = total[:, n:] - total[:, :-n], count[:, n:] - count[:, :-n]
                all_ = total.sum(2, keepdims=True) / np.maximum(count.sum(2, keepdims=True), 1)
                best = ((total + trend.LEAN * all_) / (count + trend.LEAN)).argmax(0)
            self._each = (k, np.take_along_axis(made, best[None, :-1], 0)[0], np.array(ways)[best])
        return self._each[1], self._each[2]

    def _same(self, rules: dict[str, Any]) -> np.ndarray:
        """With the same multiples in all markets and on all days."""
        out = np.full((len(self.all_days), len(self.markets)), np.nan)
        for j, (m, x) in enumerate(self.markets.items()):
            r = trend.returns(x, rules, loss(m))[0]
            r[:rules["days"]] = np.nan
            out[np.searchsorted(self.all_days, self.dates[m]), j] = r
        return out

    def chosen(self, rules: dict[str, Any], year: int) -> list[str]:
        """What is traded in a year: the markets in which the rules worked most clearly in the years before."""
        past = self.each(rules)[self.all_days < np.datetime64(f"{year}-01-01")]
        n = np.isfinite(past).sum(0)
        with np.errstate(all="ignore"):
            mean = np.nansum(past, axis=0) / n
            sure = mean / np.sqrt(np.nansum((past - mean) ** 2, axis=0) / (n - 1)) * np.sqrt(n)
        sure = np.where((n >= KNOWN_DAYS) & np.isfinite(sure), sure, -np.inf)
        names = list(self.markets)
        return [names[j] for j in np.argsort(-sure, kind="stable")[:rules["markets"]] if sure[j] > SURE]

    def judged_years(self) -> list[int]:
        return (np.unique(self.days.astype("datetime64[Y]").astype(int)) + 1970).tolist()

    def returns(self, rules: dict[str, Any]) -> np.ndarray:
        """Each judged day, with the same money in each market that is traded that year."""
        each, names = np.nan_to_num(self.each(rules)), list(self.markets)
        out = np.zeros(len(self.all_days))
        years = self.all_days.astype("datetime64[Y]").astype(int) + 1970
        for y in self.judged_years():
            if use := [names.index(m) for m in self.chosen(rules, y)]:
                out[years == y] = each[years == y][:, use].mean(1)
        return out[-len(self.days):]

    def moves(self, rules: dict[str, Any], year: int) -> list[tuple[np.datetime64, str, trend.Move]]:
        """All trades of one judged year."""
        out = []
        for m in self.chosen(rules, year):
            d = self.dates[m]
            a = max(0, int(np.searchsorted(d, np.datetime64(f"{year}-01-01"))) - max(trend.KNOBS["days"]) - 1)
            b = int(np.searchsorted(d, np.datetime64(f"{year + 1}-01-01")))
            x = self.markets[m]
            part = trend.Minutes(*(getattr(x, k)[a:b] for k in ("open", "close", "before", "price", "fill", "vwap")))
            own = self.own(rules)[np.searchsorted(self.all_days, d[a:b]), list(self.markets).index(m)]
            out += [(d[a + t.day], m, t) for t in trend.moves(part, {**rules, "band": own[:, :1], "back": own[:, 1:]}) if d[a + t.day] >= np.datetime64(f"{year}-01-01")]
        return sorted(out, key=lambda t: (t[0], t[2].enter, t[1]))


def loss(market: str) -> float:
    """What an order inside the day loses against the price it is measured by, as a share of it."""
    return LOSS.get(market, 1.5) * 1e-4
