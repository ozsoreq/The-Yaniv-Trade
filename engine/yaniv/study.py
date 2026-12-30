"""Learning that runs in a process of its own, next to the engine.

A search reads job.json from its folder, writes every result down as it goes, and says its progress on stdout as JSON
lines, the last one with the result. So it can be stopped before trading starts and goes on afterwards.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import json
import logging
import os
import shutil
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from typing import Any

import httpx

from .config import Config
from .feed.alpaca import AlpacaHistory
from .store.files import BarStore
from .store.repo import Repo
from .testlab.manager import SAFE_ENV, give_way

log = logging.getLogger(__name__)
RETRY_S = 1800
LOOK_S = 60  # how often it checks whether there is something to do
STOP = getattr(signal, "SIGSTOP", None)  # Windows has none
HERE = Path(__file__).parent
# What a search never uses. Everything else can change its results, and those of different code are not mixed.
UNUSED = ("api", "broker/tastytrade.py", "feed", "sources", "testlab", "backtest/walkforward.py", "store/db.py", "store/repo.py", "store/seed.py", "cli.py", "coach.py", "config.py",
          "day_news.py", "day_search.py", "gates.py", "history.py", "jobs.py", "live.py", "modes.py", "recorder.py", "results.py", "retune.py", "study.py", "wide.py", "wide_search.py",
          "micro_search.py", "slow.py", "slow_search.py", "plays")


def _code() -> str:
    used = [p for p in sorted(HERE.rglob("*.py")) if not any(p.is_relative_to(HERE / u) for u in UNUSED)]
    return hashlib.sha256(b"".join(p.read_bytes() for p in used)).hexdigest()[:16]


CODE = _code()


class Study:
    name = ""  # the folder it works in
    module = ""

    def __init__(self, repo: Repo, store: BarStore, tell: Callable[[dict[str, Any], int], Any], command: list[str] | None = None):
        self.repo, self.store, self.tell = repo, store, tell
        self.folder = Path(store.root) / self.name
        self.command = command or [sys.executable, "-m", self.module]
        self.progress: dict[str, Any] = {}
        self.error: str | None = None
        self._started_from: dict[str, Any] | None = None
        self._task: asyncio.Task | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._held: asyncio.subprocess.Process | None = None  # the process that is stopped for a moment
        self._holds, self._holding = 0, threading.Lock()
        self._not_before = 0.0

    def waits_for(self) -> dict[str, Any] | None:
        """Why there is nothing to learn from now, or None when it is time."""
        raise NotImplementedError

    def job(self) -> dict[str, Any]:
        """Write down what to study. An unfinished job goes on if it still applies."""
        raise NotImplementedError

    def save(self, result: dict[str, Any]) -> int:
        raise NotImplementedError

    @property
    def active(self) -> bool:
        return self._task is not None and not self._task.done()

    def view(self) -> dict[str, Any]:
        return {"running": self.active, "error": self.error, "waits_for": None if self.active else self.waits_for(), **(self.progress if self.active else {})}

    def _unfinished(self) -> dict[str, Any] | None:
        with contextlib.suppress(OSError, ValueError, KeyError):
            old = json.loads((self.folder / "job.json").read_text())
            if old["code"] == CODE:
                return old
        return None

    def _new_job(self, days: list[date], learn: list[date], check: list[date], **more: Any) -> dict[str, Any]:
        shutil.rmtree(self.folder, ignore_errors=True)
        self.folder.mkdir(parents=True)
        job = {
            "code": CODE, "root": str(self.store.root), "all_days": [d.isoformat() for d in days], "learn": [d.isoformat() for d in learn], "check": [d.isoformat() for d in check],
            "instructions": self.repo.instructions()[1], "fees": self.repo.fees(), "events": [e.to_dict() for e in self.repo.events(learn[0], check[-1])],
            "source": "synthetic" if any(self.store.source(d) == "synthetic" for d in (learn[0], check[-1])) else self.store.source(check[-1]), **more,
        }
        tmp = self.folder / "job.tmp"
        tmp.write_text(json.dumps(job, default=str))
        tmp.replace(self.folder / "job.json")
        return job

    async def due(self) -> bool:
        if self.active or time.monotonic() < self._not_before:
            return False
        self._not_before = time.monotonic() + LOOK_S
        return await asyncio.to_thread(self.waits_for) is None

    def start(self) -> None:
        if not self.active:
            self._task = asyncio.create_task(self._run())

    @contextlib.contextmanager
    def quiet(self) -> Iterator[None]:
        """Hold the process still for a moment. A small server has little processor time for everything, and this uses up all of it."""
        with self._holding:
            self._holds += 1
            if self._holds == 1 and self._proc and STOP:
                self._held = self._proc
                self._signal(STOP)
        try:
            yield
        finally:
            with self._holding:
                self._holds -= 1
                if self._holds == 0 and self._held:
                    self._signal(signal.SIGCONT)
                    self._held = None

    def _signal(self, which: int) -> None:
        if self._held.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self._held.send_signal(which)

    async def pause(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
            self._not_before = 0.0

    async def _run(self) -> None:
        self.progress, self._started_from = {}, None
        result = None
        try:
            self._started_from = (await asyncio.to_thread(self.job)).get("base")
            with open(self.folder / "errors.txt", "wb") as errors:
                self._proc = p = await asyncio.create_subprocess_exec(
                    *self.command, str(self.folder), stdout=asyncio.subprocess.PIPE, stderr=errors, limit=16 * 1024 * 1024,
                    env={k: os.environ[k] for k in SAFE_ENV if k in os.environ})
            give_way(p.pid)
            assert p.stdout is not None
            async for line in p.stdout:
                m = json.loads(line)
                if "result" in m:
                    result = m["result"]
                else:
                    self.error = None
                    self.progress = {"step": m["step"], "done": m["done"], "total": m["total"], "minutes_left": max(1, round(m["left"] / 60))}
            await p.wait()
            if result is None:
                said = await asyncio.to_thread((self.folder / "errors.txt").read_text, "utf-8", "replace")
                raise RuntimeError(f"the search ended with code {p.returncode}. {said[-3000:]}")
            version = await asyncio.to_thread(self.save, result)
            self.error = None
            self.tell(result, version)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("%s failed", self.name)
            self.error = "The last run stopped before it was done. It goes on in half an hour."
            self._not_before = time.monotonic() + RETRY_S
        finally:
            if self._proc and self._proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    self._proc.kill()
                await self._proc.wait()
            self._proc = None


class PriceStudy(Study):
    """A study that first collects prices of its own from Alpaca, of stocks that are never traded."""

    collecting = "Collecting prices of many stocks"

    def __init__(self, repo: Repo, store: BarStore, cfg: Config, tell: Callable[[dict[str, Any], int], Any], command: list[str] | None = None,
                 alpaca: AlpacaHistory | None = None, now: Callable[[], float] = time.time):
        super().__init__(repo, store, tell, command)
        self.cfg, self.now = cfg, now
        self.alpaca = alpaca or (AlpacaHistory(cfg.alpaca_key, cfg.alpaca_secret) if cfg.has_alpaca else None)
        self.why: str | None = None  # why some prices could not be collected

    def cannot(self) -> dict[str, Any] | None:
        days = self.store.days()
        if self.alpaca is None or (days and self.store.source(days[-1]) == "synthetic"):
            return {"keys": True}  # real prices of other stocks say nothing about made-up ones
        if not self.repo.settings()[1]["all"]["weekly_retune"]["enabled"]:
            return {"off": True}
        return None

    async def collect(self) -> None:
        raise NotImplementedError

    def enough(self) -> bool:
        raise NotImplementedError

    async def _run(self) -> None:
        self.why = None
        self.progress = {"step": self.collecting}
        try:
            await self.collect()
        except PermissionError:
            self.why = "Alpaca did not accept the keys."
        except (httpx.HTTPError, OSError) as e:
            log.warning("%s: collecting prices: %s: %s", self.name, type(e).__name__, e)
            self.why = "The engine's disk is full. In Fly, open Volumes and choose “Expand volume”." if getattr(e, "errno", None) == errno.ENOSPC else "Alpaca did not answer as expected."
        if not await asyncio.to_thread(self.enough):
            self.error = f"{self.why or 'Too few days of prices could be collected.'} It is tried again in half an hour."
            self._not_before = time.monotonic() + RETRY_S
            return
        await super()._run()

    def view(self) -> dict[str, Any]:
        return {**super().view(), "why": self.why, "result": self.repo.get(self.name)}
