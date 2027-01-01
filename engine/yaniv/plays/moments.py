"""Two prices of every day that the daily prices do not tell: the one at which the evening's choice is made, and the one
of the opening auction, at which its stocks are sold.

Without them a replay knows the closing price a quarter of an hour too early, and sells at the first trade of the day,
which was a little better than the auction. Kept as shares of the closing and of the opening price, one file a month.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import date
from pathlib import Path

import numpy as np

from ..clock import previous_trading_day, session, trading_days
from ..feed.alpaca import AlpacaHistory
from .features import eligible
from .minutes import iso
from .prices import Prices

FIRST = date(2019, 1, 1)  # the same as for the night strategy
PICK_S = 900  # before the close. What is bought in the closing auction must be ordered ten minutes before it
LOOK_S = 300  # a price that is older than this at that moment is not one
AUCTION_S = 3600  # after the open, in which the auctions are over
FAR = 0.3  # an auction this far from the first trade is an error
PARALLEL = 4


class Moments:
    def __init__(self, folder: Path, alpaca: AlpacaHistory | None = None, tell: Callable[[str, float], None] = lambda step, share: None):
        self.folder, self.alpaca, self.tell = folder, alpaca, tell

    def _file(self, month: str) -> Path:
        return self.folder / f"{month}.npz"

    def _month(self, month: str) -> tuple[list[date], list[str], np.ndarray]:
        try:
            with np.load(self._file(month)) as z:
                return z["days"].astype("datetime64[D]").tolist(), z["names"].tolist(), z["x"]
        except OSError:
            return [], [], np.zeros((2, 0, 0), np.float32)

    def complete(self, until: date) -> bool:
        """Whether nothing is missing up to this day."""
        try:
            return date.fromisoformat((self.folder / "until").read_text()) >= until
        except (OSError, ValueError):
            return False

    def missing(self, until: date) -> int:
        """How many months are not there yet."""
        return sum(not self._file(m).exists() for m in {f"{d:%Y-%m}" for d in trading_days(FIRST, until)})

    def read(self, days: np.ndarray, names: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Both as days × names. Where nothing is known it is the closing and the opening price itself."""
        late, opened = (np.ones((len(days), len(names)), np.float32) for _ in range(2))
        row = {d: i for i, d in enumerate(days.astype("datetime64[D]").tolist())}
        col = {n: i for i, n in enumerate(names.tolist())}
        for path in sorted(self.folder.glob("2*.npz")):
            ds, ns, x = self._month(path.stem)
            i, j = [k for k, d in enumerate(ds) if d in row], [k for k, n in enumerate(ns) if n in col]
            to = np.ix_([row[ds[k]] for k in i], [col[ns[k]] for k in j])
            for out, part in zip((late, opened), x[:, i][:, :, j], strict=True):
                out[to] = np.where(np.isfinite(part), part, 1)
        return late, opened

    async def collect(self, prices: Prices, until: date) -> None:
        """Every day up to `until` that is not there yet. Goes on where it was stopped."""
        if self.complete(until):
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        todo: dict[str, list[date]] = {}
        for month in sorted({f"{d:%Y-%m}" for d in trading_days(FIRST, until)}):
            a = date.fromisoformat(f"{month}-01")
            have = set((await asyncio.to_thread(self._month, month))[0])
            if days := [d for d in trading_days(a, min(until, date(a.year + a.month // 12, a.month % 12 + 1, 1))) if d not in have and f"{d:%Y-%m}" == month]:
                todo[month] = days
        for year in sorted({m[:4] for m in todo}):
            known = await asyncio.to_thread(self._known, prices, int(year))
            for month in (m for m in todo if m[:4] == year):
                self.tell("Loading the prices at which the nights were really traded", list(todo).index(month) / len(todo))
                gate = asyncio.Semaphore(PARALLEL)

                async def one(d: date) -> dict[str, tuple[float, float]]:
                    async with gate:  # noqa: B023 - all of them end before the next month begins
                        return await self._day(d, known.get(previous_trading_day(d), {}), known.get(d, {}))  # noqa: B023

                got = await asyncio.gather(*(one(d) for d in todo[month]))
                await asyncio.to_thread(self._add, month, dict(zip(todo[month], got, strict=True)))
        (self.folder / "until").write_text(until.isoformat())

    @staticmethod
    def _known(prices: Prices, year: int) -> dict[date, dict[str, tuple[float, float]]]:
        """For each day of a year and the last one before: what is ranked that evening, and the open and close of all stocks as traded."""
        p = prices.panel(year - 1, until=year)
        ok = eligible(p)
        with np.errstate(all="ignore"):
            opened = p.o * p.raw_c / p.c
        out = {}
        for i in range(max(0, int(np.searchsorted(p.days, np.datetime64(f"{year}-01-01"))) - 1), len(p.days)):
            ranked = np.flatnonzero(ok[i])
            also = np.flatnonzero(ok[i - 1]) if i else ranked
            use = np.union1d(ranked, also)
            out[p.days[i].astype("datetime64[D]").item()] = {str(p.names[j]): (float(opened[i, j]), float(p.raw_c[i, j]) if ok[i, j] else np.nan) for j in use}
        return out

    async def _day(self, d: date, before: dict[str, tuple[float, float]], now: dict[str, tuple[float, float]]) -> dict[str, tuple[float, float]]:
        """name -> both prices as shares of the closing and the opening price."""
        assert self.alpaca
        s = session(d)
        at = s.close_ts - PICK_S
        ranked = tuple(n for n, (_, c) in now.items() if c == c)
        held = tuple(n for n, (_, c) in before.items() if c == c and n in now)
        bars = await self.alpaca.bars_of_known(ranked, "1Min", iso(at - LOOK_S), iso(at - 1), adjustment="raw") if ranked else {}
        auctions = await self.alpaca.openings(held, s.open_ts, s.open_ts + AUCTION_S) if held else {}
        out = {n: (rows[-1]["c"] / now[n][1], np.nan) for n, rows in bars.items() if rows}
        for n, p in auctions.items():
            share = p / now[n][0]
            if abs(share - 1) < FAR:
                out[n] = (out[n][0] if n in out else np.nan, share)
        return out

    def _add(self, month: str, got: dict[date, dict[str, tuple[float, float]]]) -> None:
        days, names, x = self._month(month)
        rows = {d: dict(zip(names, zip(*x[:, i].tolist(), strict=True), strict=True)) for i, d in enumerate(days)} | got
        every = sorted({n for r in rows.values() for n in r})
        at = {n: j for j, n in enumerate(every)}
        y = np.full((2, len(rows), len(every)), np.nan, np.float32)
        for i, d in enumerate(sorted(rows)):
            for n, both in rows[d].items():
                y[:, i, at[n]] = both
        tmp = self.folder / f"new-{month}.tmp"
        with open(tmp, "wb") as f:
            np.savez_compressed(f, days=np.array(sorted(rows), "datetime64[D]"), names=np.array(every), x=y)
        tmp.replace(self._file(month))
