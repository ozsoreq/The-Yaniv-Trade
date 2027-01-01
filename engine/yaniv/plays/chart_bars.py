"""Every minute of all charts of the last years, one file for each month, and what the chart reader did on them."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from ..clock import iso_utc, previous_trading_day, session, trading_days
from ..feed.alpaca import AlpacaHistory
from .charts import FIELDS, MINUTES, Desk, Reader, day
from .minutes import MARKETS, split

SINCE = date(2019, 1, 1)  # the first day that is shown, the same as for the model
FIRST = date(2016, 1, 4)  # the live model learns from the days before
SCALE = 1e4  # prices are kept as whole numbers of this part of a dollar
FULL = 330  # minutes with a trade that a day must have
AT_ONCE = 7  # charts in one request, so that a month of them fits in the memory
WARM = 20  # days that are read before the first one that counts
CODE = hashlib.sha256((Path(__file__).parent / "charts.py").read_bytes()).hexdigest()[:12]
Rows = list[tuple[float, ...]]


def full_days(first: date, last: date) -> list[date]:
    """The days with a whole session. On the short ones the charts are not read."""
    return [d for d in trading_days(first, last) if not session(d).is_early_close]


def days_before(d: date, n: int) -> list[date]:
    out: list[date] = []
    while len(out) < n:
        d = previous_trading_day(d)
        if not session(d).is_early_close:
            out.append(d)
    return out[::-1]


def grid(bars: list[dict[str, Any]], open_ts: int, first: int, until: int, last: float | None) -> Rows:
    """The minutes from `first` up to, not including, `until`. A minute without a trade repeats the price before it."""
    got = {int(datetime.fromisoformat(b["t"].replace("Z", "+00:00")).timestamp() - open_ts) // 60: b for b in bars}
    if last is None:
        early = min((m for m in got if first <= m < until), default=None)
        if early is None:
            return []
        last = round(got[early]["o"], 4)
    out: Rows = []
    for m in range(first, until):
        if b := got.get(m):
            out.append((*(round(b[k], 4) for k in FIELDS[:4]), float(b["v"]), round(b["vw"], 4)))
            last = out[-1][3]
        else:
            out.append((last, last, last, last, 0.0, last))
    return out


class Bars:
    def __init__(self, folder: Path, alpaca: AlpacaHistory | None = None, tell: Callable[[str, float], None] = lambda step, share: None, markets: tuple[str, ...] = MARKETS, first: date = FIRST):
        """Every chart starts on `first`."""
        self.folder, self.alpaca, self.tell, self.markets, self.first = folder, alpaca, tell, markets, first

    def _file(self, month: str) -> Path:
        return self.folder / f"{month}.npz"

    def months(self) -> list[str]:
        return sorted(p.stem for p in self.folder.glob("2*.npz"))

    def days_of(self, month: str) -> list[date]:
        try:
            with np.load(self._file(month)) as z:
                return z["days"].tolist()
        except OSError:
            return []

    def newest(self) -> date | None:
        return self.days_of(self.months()[-1])[-1] if self.months() else None

    def arrays(self, month: str, only: set[date] | None = None) -> Iterator[tuple[date, np.ndarray]]:
        """Day by day as markets × minutes × fields. Unknown for a chart that is not there."""
        if not self._file(month).exists():
            return
        with np.load(self._file(month)) as z:
            days, names, x = z["days"].tolist(), z["markets"].tolist(), z["x"]
        scale = np.array([SCALE if k != "v" else 1.0 for k in FIELDS])
        at = [(self.markets.index(n), j) for j, n in enumerate(names) if n in self.markets]
        for i, d in enumerate(days):
            if only is None or d in only:
                out = np.full((len(self.markets), MINUTES, len(FIELDS)), np.nan)
                for to, j in at:
                    if x[i, j, 0, 0] > 0:
                        out[to] = x[i, j] / scale
                yield d, out

    def read(self, month: str, only: set[date] | None = None) -> Iterator[tuple[date, dict[str, Rows]]]:
        """Day by day, all charts of it."""
        if not self._file(month).exists():
            return
        with np.load(self._file(month)) as z:
            days, names, x = z["days"].tolist(), z["markets"].tolist(), z["x"]
        scale = np.array([SCALE if k != "v" else 1.0 for k in FIELDS])
        for i, d in enumerate(days):
            if only is None or d in only:
                there = np.flatnonzero(x[i, :, 0, 0] > 0)
                y = (x[i, there] / scale).tolist()
                yield d, {names[j]: [tuple(r) for r in rows] for j, rows in zip(there.tolist(), y, strict=True)}

    async def of_days(self, days: list[date]) -> dict[date, dict[str, Rows]]:
        """These past days: from the files, and from Alpaca what they do not have."""
        out: dict[date, dict[str, Rows]] = {}
        for month in sorted({d.strftime("%Y-%m") for d in days}):
            out |= await asyncio.to_thread(lambda m=month: dict(self.read(m, set(days))))
        if todo := [d for d in days if d not in out]:
            out |= await self.fetch(todo)
        return dict(sorted(out.items()))

    async def fetch(self, days: list[date]) -> dict[date, dict[str, Rows]]:
        """These days from Alpaca. They must be over."""
        assert self.alpaca
        out: dict[date, dict[str, Rows]] = {d: {} for d in days}
        for i in range(0, len(self.markets), AT_ONCE):
            some = self.markets[i:i + AT_ONCE]
            got = await self.alpaca.bars(some, "1Min", iso_utc(session(days[0]).open_ts), iso_utc(session(days[-1]).close_ts - 1))
            await asyncio.to_thread(self._sort, some, got, out)
        order = {m: i for i, m in enumerate(self.markets)}
        return {d: dict(sorted(x.items(), key=lambda kv: order[kv[0]])) for d, x in out.items()}

    @staticmethod
    def _sort(some: tuple[str, ...], got: dict[str, list[dict[str, Any]]], out: dict[date, dict[str, Rows]]) -> None:
        for m in some:
            by_day = split(got[m])
            for d, x in out.items():
                s = session(d)
                rows = grid(by_day.get(d.isoformat(), []), s.open_ts, 0, MINUTES, None)
                if sum(r[4] > 0 for r in rows) > FULL:
                    x[m] = rows

    async def collect(self, until: date) -> None:
        """Every full day up to `until` that is not there yet, the newest month first. Goes on where it was stopped."""
        self.folder.mkdir(parents=True, exist_ok=True)
        months = sorted({d.strftime("%Y-%m") for d in full_days(self.first, until)}, reverse=True)
        for n, month in enumerate(months):
            a = date.fromisoformat(f"{month}-01")
            b = (a + timedelta(days=31)).replace(day=1) - timedelta(days=1)
            have = await asyncio.to_thread(self.days_of, month)
            if todo := [d for d in full_days(max(a, self.first), min(b, until)) if d not in have]:
                self.tell("Loading the charts of eleven years" if n > 1 else "Loading the newest charts", n / len(months))
                got = await self.fetch(todo)
                await asyncio.to_thread(self._add, month, got)

    def _add(self, month: str, got: dict[date, dict[str, Rows]]) -> None:
        every = dict(sorted({**dict(self.read(month)), **got}.items()))
        x = np.zeros((len(every), len(self.markets), MINUTES, len(FIELDS)), np.int32)
        scale = np.array([SCALE if k != "v" else 1.0 for k in FIELDS])
        for i, charts in enumerate(every.values()):
            for j, m in enumerate(self.markets):
                if m in charts:
                    x[i, j] = np.minimum(np.round(np.array(charts[m]) * scale), 2**31 - 1)
        tmp = self.folder / f"new-{month}.tmp"
        with open(tmp, "wb") as f:
            np.savez_compressed(f, days=np.array(list(every), "datetime64[D]"), markets=np.array(self.markets), x=x)
        tmp.replace(self._file(month))


class Record:
    """What the chart reader did on every past day, one file for each month."""

    def __init__(self, folder: Path):
        self.folder = folder

    def code(self) -> str:
        """Of the rules that made it."""
        return CODE

    def _file(self, month: str) -> Path:
        return self.folder / f"{month}.json"

    def _read(self, month: str) -> dict[str, Any] | None:
        try:
            doc = json.loads(self._file(month).read_text())
        except (OSError, ValueError):
            return None
        return doc if doc["code"] == self.code() else None

    def update(self, bars: Bars, tell: Callable[[float], None] = lambda share: None) -> int:
        """Read every month that is new, has grown, or was read by other rules. The newest comes first."""
        self.folder.mkdir(parents=True, exist_ok=True)
        months, done = [m for m in bars.months() if m >= f"{SINCE:%Y-%m}"], 0
        for n, month in enumerate(reversed(months)):
            days = bars.days_of(month)
            old = self._read(month)
            if old and len(old["days"]) == len(days):
                continue
            reader = Reader(bars.markets)
            desk = Desk(reader)
            warm = set(days_before(days[0], WARM))
            for m in sorted({d.strftime("%Y-%m") for d in warm} - {month}):
                for _, charts in bars.read(m, warm):
                    day(reader, charts)
            out: list[list[Any]] = []
            for d, charts in bars.read(month):
                out += [[d.isoformat(), *t.row()] for t in sorted(day(reader, charts, desk), key=lambda t: t.enter)]  # those of one minute stay in the order of the funds
            tmp = self.folder / f"new-{month}.tmp"
            tmp.write_text(json.dumps({"code": CODE, "days": [d.isoformat() for d in days], "trades": out}))
            tmp.replace(self._file(month))
            done += 1
            tell((n + 1) / len(months))
        return done

    def span(self) -> tuple[date, date] | None:
        """The days without a gap up to the newest one."""
        months = sorted((p.stem for p in self.folder.glob("2*.json")), reverse=True)
        first = last = None
        for i, m in enumerate(months):
            doc = self._read(m)
            if not doc or not doc["days"] or (i and _next(m) != months[i - 1]):
                break
            first, last = date.fromisoformat(doc["days"][0]), last or date.fromisoformat(doc["days"][-1])
        return (first, last) if first and last else None

    def days(self, start: date, end: date) -> dict[date, list[list[Any]]]:
        """The trades of each day in the order in which they were bought: market, enter, leave, entry, exit, why, lean."""
        out: dict[date, list[list[Any]]] = {}
        for p in sorted(self.folder.glob("2*.json")):
            if start.strftime("%Y-%m") <= p.stem <= end.strftime("%Y-%m") and (doc := self._read(p.stem)):
                out |= {date.fromisoformat(d): [] for d in doc["days"] if start.isoformat() <= d <= end.isoformat()}
                for t in doc["trades"]:
                    if start.isoformat() <= t[0] <= end.isoformat():
                        out[date.fromisoformat(t[0])].append(t[1:])
        return out


def _next(month: str) -> str:
    y, m = int(month[:4]), int(month[5:])
    return f"{y + m // 12}-{m % 12 + 1:02d}"
