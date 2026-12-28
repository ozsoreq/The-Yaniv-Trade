"""Serve the app with a fake live feed, to try the Live screen in a browser without a broker.

    cd engine
    LOCAL_NO_LOGIN=1 UI_ORIGIN=http://localhost:3201 DATA_DIR=<copy of a demo folder> \
        python tests/fake_live.py --port 8201 --day 2026-12-15 --at 10:20 --speed 1

It replays one stored day as if it were today. Prices from before --at are laid down first, so the
engine starts as it does after a restart in the middle of the day. While it runs:

    kill -USR1 <pid>    stop the prices; again to bring them back
    kill -USR2 <pid>    break the database; again to repair it

--gates marks gates 1 to 4 as passed. --live also runs Live mode, on the pretend broker.
Use a throw-away DATA_DIR: this writes made-up paper and live results into it.
"""

from __future__ import annotations

import argparse
import asyncio
import signal
import time
from datetime import date

import uvicorn

from yaniv import live
from yaniv.api import app as api
from yaniv.broker.sim import SimBroker
from yaniv.capabilities import parse_hhmm
from yaniv.clock import session
from yaniv.config import Config
from yaniv.costs import FeeTable
from yaniv.store.files import BarStore
from yaniv.universe import ALL_SYMBOLS


class Clock:
    """Starts at `start` and runs `speed` times as fast as real time."""

    def __init__(self, start: float, speed: float):
        self.start, self.speed, self.t0 = start, speed, time.monotonic()

    def __call__(self) -> float:
        return self.start + (time.monotonic() - self.t0) * self.speed


class FakeFeed:
    lag_s, connected, error, delayed = 0.0, True, None, False
    silent = False

    def __init__(self, bars):
        self.bars = bars

    def quote(self, symbol):
        return 0.0, 0.0

    def take(self, second):
        return {} if FakeFeed.silent else {s: b[second] for s, b in self.bars.items() if second in b}

    async def run(self):
        await asyncio.Event().wait()


class FastAsyncio:
    """asyncio for the live module, with sleeps shortened to match the fast clock."""

    def __init__(self, speed: float):
        self.speed = speed

    def __getattr__(self, name):
        return getattr(asyncio, name)

    async def sleep(self, s: float):
        await asyncio.sleep(s / self.speed)


def build(day: date, at: str, speed: float, *, gates: bool = False, pretend_live: bool = False):
    cfg = Config()
    s = session(day)
    start = s.open_ts + parse_hhmm(at) - 34200
    bars = BarStore(cfg.data_dir).load(day)
    kept = BarStore(cfg.data_dir / "live")
    if not kept.has(day, "SPY"):
        for sym in ALL_SYMBOLS:
            kept.write(day, sym, [(ts, x) for ts, x in sorted(bars[sym].items()) if ts < start], "fake live feed")
    clock = Clock(start, speed)
    live.asyncio = FastAsyncio(speed)
    today = lambda: live.ny_datetime(clock()).date()  # noqa: E731
    api.ny_today = live.ny_today = today
    app = api.create_app(cfg, feed_factory=lambda: FakeFeed(bars), now=clock)
    engine, repo = app.state.engine, app.state.repo
    repo.set("jobs_after_close", today().isoformat())  # no evening jobs
    if gates or pretend_live:
        repo.set("gates", {str(n): {"passed": True, "checks": [], "at": None} for n in (1, 2, 3, 4)})
    if pretend_live:
        engine.mode = "live"
        repo.set("mode", "live")
        repo.set("live_cap", {"usd": 750.0, "since": day.isoformat()})

        async def open_broker(tasks):
            engine.broker = SimBroker(FeeTable(repo.fees()), 10_000.0)
            return engine.broker

        engine._open_broker = open_broker

    good, ping = repo.save_batch, repo.ping

    def broken(*_):
        raise ConnectionError("no database")

    def toggle_db(*_):
        down = repo.save_batch is broken
        repo.save_batch, repo.ping = (good, ping) if down else (broken, broken)

    def toggle_feed(*_):
        FakeFeed.silent = not FakeFeed.silent

    signal.signal(signal.SIGUSR1, toggle_feed)
    signal.signal(signal.SIGUSR2, toggle_db)
    return app


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, default=8201)
    p.add_argument("--day", type=date.fromisoformat, default=date(2026, 12, 15))
    p.add_argument("--at", default="10:20", help="New York time to start at")
    p.add_argument("--speed", type=float, default=1.0)
    p.add_argument("--gates", action="store_true")
    p.add_argument("--live", action="store_true")
    a = p.parse_args()
    uvicorn.run(build(a.day, a.at, a.speed, gates=a.gates, pretend_live=a.live), host="127.0.0.1", port=a.port, log_level="warning")
