"""A made-up market for the two strategies, answered as Alpaca does, and a folder in which it was learned."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import subprocess
import sys
import time
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from yaniv.clock import iso_utc, session, trading_days
from yaniv.feed.alpaca import AlpacaHistory
from yaniv.plays import live_learn, live_model, ranker
from yaniv.plays.chart_bars import Bars, Record
from yaniv.plays.minutes import KEPT, MARKETS, Minutes, day_values
from yaniv.plays.moments import FIRST, PICK_S, Moments
from yaniv.plays.prices import Prices

SINCE = date(2016, 1, 4)
AUCTION = 0.9995  # × the first price of the day


class Market:
    """Stocks that go on doing at night what they did at night before, and days that sometimes run away."""

    def __init__(self, until: date, stocks: int = 60, seed: int = 3, lasting: float = 0.004, markets: tuple[str, ...] = MARKETS[:4]):
        self.days = trading_days(SINCE, until)
        self.at = {d: i for i, d in enumerate(self.days)}
        self.markets = markets
        self.names = [*(f"Z{chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(stocks)), "SPY", *(m for m in markets if m != "SPY")]
        r = np.random.default_rng(seed)
        n, k = len(self.days), len(self.names)
        drift = np.repeat(r.normal(0, lasting, (n // 40 + 1, k)), 40, 0)[:n]
        drift[:, stocks:] = 0
        night = drift + 0.004 * r.normal(size=(n, k)) + 0.002 * r.normal(size=(n, 1))
        day = 0.0002 - drift * 0.8 + 0.01 * r.normal(size=(n, k)) + 0.005 * r.normal(size=(n, 1))
        level = np.cumsum(np.vstack([night[:1] * 0, night[1:] + day[:-1]]), 0)
        self.o = (50 * np.exp(level) * (1 + np.arange(k) % 5)).round(4)
        self.c = (self.o * np.exp(day)).round(4)
        self.v = r.lognormal(14, 0.4, (n, k)).round()
        self.split: dict[str, tuple[date, float]] = {}  # from this day on there are so many times more shares
        self.gone: dict[str, date] = {}  # the last day of a stock
        self.asked: list[dict[str, str]] = []

    @lru_cache(maxsize=4000)  # noqa: B019 - it lives as long as the test
    def minutes(self, name: str, d: date) -> np.ndarray:
        """The price at the start and the end of each minute, without splits. Nothing moves in the last eleven minutes."""
        i, j = self.at[d], self.names.index(name)
        n = (session(d).close_ts - session(d).open_ts) // 60
        r = np.random.default_rng([i, j])
        o, c = float(self.o[i, j]), float(self.c[i, j])
        run = np.clip(np.linspace(0, 1, n + 1) * n / (n - 11), 0, 1)
        walk = np.cumsum(np.r_[0, r.normal(0, 0.0004, n)])
        walk -= run * walk[-12]
        walk[-12:] = 0
        return (np.exp(np.log(o) + (np.log(c) - np.log(o)) * run + walk)).round(4)

    def factor(self, name: str, d: date, clean_to: date | None) -> float:
        """What turns the price without splits into the traded one, or into that of a later day."""
        if name not in self.split:
            return 1.0
        day, times = self.split[name]
        if clean_to is None:
            return 1.0 if d < day else 1 / times
        return 1.0 if clean_to < day else 1 / times

    def bars(self, name: str, frame: str, start: float, end: float, clean: bool, today: date) -> list[dict]:
        a, b = (datetime.fromtimestamp(t).date() for t in (start, end))
        out = []
        for d in self.days[max(0, np.searchsorted(self.days, a) - 1):]:
            if d > b:
                break
            if d > self.gone.get(name, d):
                continue
            s, p, v = session(d), self.minutes(name, d), float(self.v[self.at[d], self.names.index(name)])
            f = self.factor(name, d, today if clean else None)
            whole = (s.close_ts - s.open_ts) // 60
            seen = min(whole, max(0, int(end + 1 - s.open_ts) // 60))
            if frame == "1Day":
                t = s.open_ts // 86400 * 86400 + 5 * 3600
                if not seen or not (start <= t <= end):
                    continue
                q = p[:seen + 1]
                out.append({"t": iso_utc(t), "o": q[0] * f, "h": max(q) * f, "l": min(q) * f, "c": q[-1] * f, "v": round(v * seen / whole / (1 if clean else f)), "vw": float(np.mean(q)) * f})
                continue
            size = int(frame.removesuffix("Min"))  # every other minute has more volume
            for m in range(0, seen, size):
                t = s.open_ts + m * 60
                if start <= t <= end:
                    q = p[m:min(m + size, seen) + 1]
                    mid, v = (q[:-1] + q[1:]) / 2, [400 if k % 2 else 100 for k in range(m, m + len(q) - 1)]
                    out.append({"t": iso_utc(t), "o": q[0] * f, "h": max(q) * f, "l": min(q) * f, "c": q[-1] * f, "v": float(sum(v)), "vw": float(np.average(mid, weights=v)) * f})
        return out

    def handle(self, req: httpx.Request, now: float) -> httpx.Response:
        p = dict(req.url.params)
        self.asked.append(p)

        def ts(x: str, last: str) -> float:
            return datetime.fromisoformat(x.replace("Z", "+00:00") if "T" in x else f"{x}T{last}+00:00").timestamp()

        start, end = ts(p["start"], "00:00:00"), min(ts(p["end"], "23:59:59"), now)
        today = datetime.fromtimestamp(now).date()
        have = set(p["symbols"].split(",")) & set(self.names)
        if req.url.path.endswith("auctions"):  # a little below the first price of the day
            d = datetime.fromtimestamp(start).date()
            there = [s for s in sorted(have) if d in self.at and d <= self.gone.get(s, d) and session(d).open_ts + 30 <= end]
            return httpx.Response(200, json={"auctions": {s: [{"d": d.isoformat(), "o": [{"p": float(self.o[self.at[d], self.names.index(s)]) * self.factor(s, d, None) * AUCTION, "s": 900, "t": iso_utc(session(d).open_ts + 2), "x": "N"},
                                                                                       {"p": 1.0, "s": 2, "t": iso_utc(session(d).open_ts + 3), "x": "P"}], "c": None}] for s in there}})
        return httpx.Response(200, json={"bars": {s: x for s in sorted(have) if (x := self.bars(s, p["timeframe"], start, end, p.get("adjustment") == "all", today))}})

    def alpaca(self, now) -> AlpacaHistory:
        """`now` is a function: nothing later is ever told."""
        return AlpacaHistory("k", "s", httpx.MockTransport(lambda req: self.handle(req, now())), per_minute=100_000_000)

    def fill(self, folder: Path, until: date) -> None:
        """What the nightly loading would have written, without the hour that the made-up answers take."""
        prices, minutes = Prices(folder / "days"), Minutes(folder / "minutes", markets=self.markets)
        n = np.searchsorted(self.days, until, side="right")
        years = np.array([d.year for d in self.days[:n]])
        for y in np.unique(years):
            i = np.flatnonzero(years == y)
            o, c = self.o[i], self.c[i]
            x = np.stack([o, np.maximum(o, c) * 1.002, np.minimum(o, c) * 0.998, c, c, self.v[i]]).astype(np.float32)
            prices._write(int(y), [self.days[k] for k in i], self.names, x)
        (folder / "days" / "complete").touch()
        minutes.folder.mkdir(parents=True, exist_ok=True)
        for m in self.markets:
            for y in np.unique(years):
                ds = [self.days[k] for k in np.flatnonzero(years == y) if not session(self.days[k]).is_early_close]
                rows = [day_values(self.bars(m, "5Min", session(d).open_ts, session(d).close_ts, True, d), session(d).open_ts, True) for d in ds]
                np.savez(minutes._file(m, int(y)), days=np.array(ds, "datetime64[D]"), open=np.array([r["open"] for r in rows]), close=np.array([r["close"] for r in rows]),
                         **{k: np.array([r[k] for r in rows], np.float32) for k in KEPT})
        (minutes.folder / "until").write_text(until.isoformat())
        moments, since = Moments(folder / "moments"), int(np.searchsorted(self.days, FIRST))
        late = np.array([[(p := self.minutes(n, d))[len(p) - 1 - PICK_S // 60] / p[-1] for n in self.names] for d in self.days[since:n]], np.float32)
        x = np.stack([late, np.full_like(late, AUCTION)])
        moments.folder.mkdir(exist_ok=True)
        months = np.array([f"{d:%Y-%m}" for d in self.days[since:n]])
        for month in np.unique(months):
            i = np.flatnonzero(months == month)
            np.savez(moments._file(month), days=np.array(self.days[since:n], "datetime64[D]")[i], names=np.array(self.names), x=x[:, i])
        (moments.folder / "until").write_text(until.isoformat())


def read_charts(m: Market, folder: Path, first: date, until: date) -> Record:
    """Load the charts of this market and have them read, as the evening does."""
    bars = Bars(folder / "bars", m.alpaca(lambda: session(until).close_ts + 7200), markets=m.markets, first=first)
    asyncio.run(bars.collect(until))
    record = Record(folder / "read")
    record.update(bars)
    return record


def quick(folder: Path) -> dict:
    """Start with a recipe that learns in a moment."""
    recipe = {**ranker.START, "models": 1, "depth": 3, "speed": [0.3, 10], "stocks": 10}
    (folder / "lab" / "night").mkdir(parents=True)
    (folder / "lab" / "night" / "lab.json").write_text(json.dumps({"use": {"recipe": recipe, "since": None}, "tried": 0, "seen": [], "watched": [], "notes": [], "changes": []}))
    return recipe


def learn(folder: Path, seconds: float = 0, most: int = 0) -> list[dict]:
    (folder / "job.json").write_text(json.dumps({"seconds": seconds, "night": "x", "most": most}))
    out = subprocess.run([sys.executable, "-m", "yaniv.plays.learn", str(folder)], capture_output=True, text=True, check=False, cwd=Path(__file__).parent.parent)
    assert out.returncode == 0, out.stderr
    return [json.loads(line) for line in out.stdout.splitlines()]


LEARNED = date(2026, 12, 11)  # a Friday


def small(**more: Any) -> Market:
    """Few stocks and a week more than was learned."""
    return Market(date(2026, 12, 18), stocks=40, markets=MARKETS[:3], **more)


def ready(m: Market, until: date) -> Path:
    """A folder in which this market was learned. Made once, also when several processes test, and again when the code changed."""
    here = Path(__file__).resolve()
    code = b"".join(p.read_bytes() for p in [here, *sorted((here.parent.parent / "yaniv" / "plays").glob("*.py"))])
    home = here.parent.parent / ".pytest_cache" / "plays"
    keep = home / hashlib.sha256(code).hexdigest()[:12]
    home.mkdir(parents=True, exist_ok=True)
    mine = home / f"{keep.name}.lock"
    while not keep.exists():
        try:
            mine.mkdir()
        except FileExistsError:
            if time.time() - mine.stat().st_mtime > 300:  # who was making it has stopped
                mine.rmdir()
            time.sleep(0.5)
            continue
        part = home / f"{keep.name}.part"
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir()
        m.fill(part, until)
        quick(part)
        learn(part, 60, 1)
        for old in home.iterdir():
            if old.is_dir() and not old.name.startswith(keep.name):
                shutil.rmtree(old)
        part.rename(keep)
        mine.rmdir()
    return keep


def teach_live(folder: Path) -> live_learn.LiveRecord:
    """The live model of a market whose charts were read, with fewer and smaller trees."""
    live_model.LEAST, live_model.ROUNDS, live_model.SHAPE["min_child_weight"], live_model.SHAPE["eta"] = 100, 15, 20, 0.2
    bars = Bars(folder / "bars")
    with np.load(bars.folder / f"{bars.months()[-1]}.npz") as z:
        bars.markets = tuple(z["markets"].tolist())
    bars.first = date.fromisoformat(f"{bars.months()[0]}-01")
    live_learn.update(folder, bars)
    return live_learn.LiveRecord(folder / "live")
