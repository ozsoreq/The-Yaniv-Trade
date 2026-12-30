"""Keeps the last months of past prices stored, so that a new engine can replay days without any command.

It starts by itself once the Alpaca keys are set. The download runs in a process of its own, which cannot slow
down or bring down trading, and is paused whenever the engine trades or does its evening work. Files are complete
or absent, so a pause loses only the stock-days that were under way.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import logging
import os
import shutil
import sys
import time
from collections.abc import Callable, Coroutine
from datetime import date
from pathlib import Path
from typing import Any

from .clock import previous_trading_day
from .config import Config
from .feed.alpaca import PER_MINUTE, AlpacaHistory
from .market.profiles import MIN_DAYS
from .store.files import R2, BarStore
from .testlab.manager import give_way
from .universe import ALL_SYMBOLS

log = logging.getLogger(__name__)
KEEP_DAYS = 85  # the weekly re-tuning needs 60; five more teach the engine what is normal
OLDER_DAYS = 500  # about two years, which the coach learns more from and gate 1 needs
ENOUGH_DAYS = 25  # a month to replay. With a small disk it stays at this
RETRY_S = 900
MOST_MB = 700  # the download needs about half of this. A small server has 2 GB for everything
FREE_BYTES = 300 * 1024 * 1024  # leave this much of the disk alone
FREE_BYTES_OLDER = 600 * 1024 * 1024  # and this much when it is only about older days
FREE_SHARE = 0.15  # but on a small disk no more than this share of it
FULL_RETRY_S = 1800  # by then the owner may have made the disk larger


def disk_full(path: Path | str, reserve: int = FREE_BYTES_OLDER) -> str | None:
    """How full the disk is, when nothing more should be loaded onto it."""
    d = shutil.disk_usage(path)
    if d.free >= min(reserve, FREE_SHARE * d.total):
        return None
    return f"The engine's disk is almost full: {(d.total - d.free) / 1024**3:.1f} of {d.total / 1024**3:.1f} GB are used. In Fly, open Volumes and choose “Expand volume”."


class History:
    def __init__(self, cfg: Config, store: BarStore, on_done: Callable[[], Any], command: list[str] | None = None):
        self.cfg, self.store, self.on_done = cfg, store, on_done
        self.command = command or [sys.executable, "-m", "yaniv.history"]
        self.error: str | None = None
        self.minutes_left: int | None = None
        self.held_by: str | None = None  # what the speed depends on: "alpaca" or "server"
        self._task: asyncio.Task | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._not_before = 0.0
        self.older = False  # what is being loaded are the days before the last KEEP_DAYS
        self._finished: dict[int, date] = {}  # how many days were asked for everything up to this day; days that Alpaca lacks are not asked for again

    @property
    def active(self) -> bool:
        return self._task is not None and not self._task.done()

    def wanted(self, today: date, n: int = KEEP_DAYS) -> list[date]:
        """The newest trading days, newest first."""
        out = [previous_trading_day(today)]
        while len(out) < n:
            out.append(previous_trading_day(out[-1]))
        return out

    def missing(self, today: date, n: int = KEEP_DAYS) -> list[date]:
        have = set(self.store.days(whole=True))
        return [d for d in self.wanted(today, n) if d not in have]

    def view(self) -> dict[str, Any]:
        """For the Test screen."""
        days = self.store.days()
        return {"on": self.cfg.has_alpaca and not self._made_up(days), "loading": self.active, "older": self.active and self.older, "older_wanted": OLDER_DAYS, "error": self.error, "stored": len(days),
                "wanted": KEEP_DAYS, "first_replay": MIN_DAYS + 1, "minutes_left": self.minutes_left if self.active else None,
                "held_by": self.held_by if self.active else None}

    def _made_up(self, days: list[date]) -> bool:
        return bool(days) and self.store.source(days[-1]) == "synthetic"

    async def keep_up(self, today: date, older: bool = False) -> None:
        """Start the download if days are missing. Called again and again; it returns at once."""
        n = OLDER_DAYS if older else KEEP_DAYS
        if not self.cfg.has_alpaca or self.active or self._finished.get(n) == today or time.monotonic() < self._not_before:
            return
        if self._made_up(await asyncio.to_thread(self.store.days)):
            return
        if todo := await asyncio.to_thread(self.missing, today, n):
            self.older = older
            self._task = asyncio.create_task(self._run(today, todo))
        else:
            self._finished[n] = today

    async def pause(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _run(self, today: date, todo: list[date]) -> None:
        self.minutes_left = self.held_by = None
        said: dict[str, Any] = {}
        try:
            self._proc = p = await asyncio.create_subprocess_exec(
                *self.command, today.isoformat(), *(d.isoformat() for d in todo), stdout=asyncio.subprocess.PIPE)
            give_way(p.pid)
            assert p.stdout is not None
            async for line in p.stdout:
                said = json.loads(line)
                if "left" in said:
                    self.error, self.minutes_left, self.held_by = None, max(1, round(said["left"] / 60)), said.get("held_by")
            await p.wait()
            if said.get("done"):
                self.error = None
                if said.get("full"):
                    self._not_before = time.monotonic() + FULL_RETRY_S
                else:
                    self._finished[OLDER_DAYS if self.older else KEEP_DAYS] = today
                await asyncio.to_thread(self.on_done)
            else:
                self._failed(said.get("error") or "The download stopped unexpectedly.")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("the download of past prices failed")
            self._failed(f"The download stopped ({type(e).__name__}).")
        finally:
            if self._proc and self._proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    self._proc.kill()
                await self._proc.wait()
            self._proc = None

    def _failed(self, why: str) -> None:
        log.warning("past prices: %s", why)
        self.error, self._not_before = why, time.monotonic() + RETRY_S


async def fetch(alpaca: AlpacaHistory, store: BarStore, today: date, days: list[date], say: Callable[..., None]) -> None:
    """Day after day, so that each one can be used as soon as it is in."""
    total = sum(not store.has(d, s) for d in days for s in ALL_SYMBOLS)
    t0, before = time.monotonic(), 0

    def show(_d, _s, done, *_):
        n, took = before + done, time.monotonic() - t0
        # Alpaca allows so many requests a minute. Far fewer than that means that this server cannot keep up.
        full = alpaca.requests >= 0.75 * PER_MINUTE * took / 60
        say(left=took / n * (total - n), held_by="alpaca" if full else "server")

    try:
        for d in days:
            stored = len(store.days())
            if full := disk_full(store.root, FREE_BYTES_OLDER if stored >= KEEP_DAYS else FREE_BYTES):
                if stored >= ENOUGH_DAYS:
                    return say(done=True, full=True)
                return say(error=f"{full} No more days were loaded.")
            before += await alpaca.download(store, [d], today=today, keep_raw=False, on_done=show)
        say(done=True)
    except* PermissionError:
        say(error="Alpaca did not accept the keys. Check ALPACA_KEY_ID and ALPACA_SECRET_KEY in the engine's secrets.")
    except* Exception as e:
        logging.getLogger(__name__).exception("download failed")
        say(error=f"The download stopped ({type(e.exceptions[0]).__name__}). It is tried again in a few minutes.")


def used_mb() -> int:
    try:
        return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") // 1024**2
    except OSError:
        return 0  # only Linux says


async def tidy(most_mb: int = MOST_MB) -> None:
    """Free the pages of prices that were used, and stop before the server runs out of memory.

    Python looks for unused memory by the number of objects, but an answer from Alpaca is a few objects of megabytes.
    Looking once a second costs less than Python's own way, and nothing can pile up in between.
    """
    while True:
        await asyncio.sleep(1)
        gc.collect()
        if (mb := used_mb()) > most_mb:
            raise MemoryError(f"the download uses {mb} MB")


async def tidily(work: Coroutine[Any, Any, None], most_mb: int = MOST_MB) -> None:
    jobs = [asyncio.create_task(work), asyncio.create_task(tidy(most_mb))]
    try:
        done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            t.result()
    finally:
        for t in jobs:
            t.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)


def main() -> None:
    gc.set_threshold(100_000, 20, 100)  # `tidy` does it once a second
    cfg = Config()
    today, *days = map(date.fromisoformat, sys.argv[1:])
    remote = R2(cfg.r2_endpoint, cfg.r2_bucket, cfg.r2_key, cfg.r2_secret) if cfg.r2_endpoint and cfg.r2_bucket else None

    def say(**m: Any) -> None:
        print(json.dumps(m), flush=True)

    try:
        asyncio.run(tidily(fetch(AlpacaHistory(cfg.alpaca_key, cfg.alpaca_secret), BarStore(cfg.data_dir, remote), today, days, say)))
    except MemoryError as e:
        logging.getLogger(__name__).error("%s", e)
        say(error="The download needed too much memory, so it was stopped. It goes on in a few minutes.")


if __name__ == "__main__":
    main()
