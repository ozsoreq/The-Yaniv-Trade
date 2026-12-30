"""Collects news about the stocks, and measures whether news and the kind of day would help the model.

It only measures. Nothing here reaches the model that trades, so it can neither cause nor stop a trade.

News is only counted, never read: how many articles came out, how unusual that is for the stock, and which kinds of
company filings. So the past can be tested honestly. A language model may know already how an old story ended.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import httpx

from .clock import NY, session
from .config import Config
from .day_search import FEWEST_DAYS, VERSION
from .feed.alpaca import AlpacaHistory
from .market.profiles import MIN_DAYS
from .sources.sec import Sec
from .store.files import BarStore
from .store.repo import Repo
from .study import Study
from .universe import STOCKS, SYMBOLS

log = logging.getLogger(__name__)
BEFORE = timedelta(days=45)  # what is usual for a stock is learned from the weeks before the first stored day
CHUNK_S = 7 * 86400  # saved after each week, so that a stop loses little
AGAIN_S = 86400  # the last day is asked for again, in case something was added late
DELAY_S = 1000  # the free plan gives nothing younger than 15 minutes
GROWTH = 1.25  # it runs again when this many times as many days are stored, and after each new day


class DayNews(Study):
    name, module = "day_news", "yaniv.day_search"

    def __init__(self, repo: Repo, store: BarStore, cfg: Config, tell: Callable[[dict[str, Any], int], Any], command: list[str] | None = None,
                 alpaca: AlpacaHistory | None = None, sec: Sec | None = None):
        super().__init__(repo, store, tell, command)
        self.cfg = cfg
        self.alpaca = alpaca or (AlpacaHistory(cfg.alpaca_key, cfg.alpaca_secret) if cfg.has_alpaca else None)
        self.sec = sec or (Sec(cfg.sec_user_agent) if cfg.sec_user_agent else None)

    # -- when ------------------------------------------------------------------------------------------

    def waits_for(self) -> dict[str, Any] | None:
        days = self.store.days()
        if len(days) < MIN_DAYS + FEWEST_DAYS:
            return {"stored": len(days), "needs": MIN_DAYS + FEWEST_DAYS}
        if not self.repo.settings()[1]["all"]["weekly_retune"]["enabled"]:
            return {"off": True}
        last = self.repo.get("day_news")
        same = last and last["version"] == VERSION and last["stored"] * GROWTH > len(days) and last["newest"] == days[-1].isoformat()
        return {"next_day": True} if same and last["filings_on"] == bool(self.sec) else None

    # -- collecting --------------------------------------------------------------------------------------

    async def _run(self) -> None:
        self.progress = {"step": "Collecting news"}
        try:
            await self.collect(int(time.time()))
        except Exception:
            log.exception("the news could not be collected")  # what is there already is still worth a look
        await super()._run()

    async def collect(self, now: int) -> None:
        days = await asyncio.to_thread(self.store.days)
        if not days or self.store.source(days[-1]) == "synthetic":
            return  # real news says nothing about made-up prices
        first = int(session(days[0]).open_ts - BEFORE.total_seconds())
        state: dict[str, Any] = await asyncio.to_thread(self.repo.get, "news_state") or {}
        if state.get("stocks") != list(SYMBOLS):
            state = {"stocks": list(SYMBOLS)}  # stocks were added, whose news of before is not here
        for kind, there, load in (("article", self.alpaca, self._articles), ("filing", self.sec, self._filings)):
            if not there:
                continue
            s = state.setdefault(kind, {"from": None, "to": None, "why": None})
            try:
                await load(s, first, now - DELAY_S, lambda: self.repo.set("news_state", state))
                s["why"] = None
            except PermissionError:
                s["why"] = "Alpaca did not give news to these keys."
            except (httpx.HTTPError, ConnectionError) as e:
                log.warning("news of kind %s: %s", kind, e)
                s["why"] = f"{'Alpaca' if kind == 'article' else 'The SEC'} did not answer as expected. It is tried again after the next day."
            await asyncio.to_thread(self.repo.set, "news_state", state)

    async def _articles(self, s: dict[str, Any], first: int, now: int, keep: Callable[[], None]) -> None:
        assert self.alpaca
        a = s["to"] - AGAIN_S if s["to"] else now
        while s["to"] and a < now:  # forward to now
            b = min(now, a + CHUNK_S)
            await self._save(await self.alpaca.news(SYMBOLS, a, b))
            s["to"] = b
            await asyncio.to_thread(keep)
            a = b
        s["to"] = now
        while (b := s["from"] or now) > first:  # then back to the first day that is needed
            a = max(first, b - CHUNK_S)
            await self._save(await self.alpaca.news(SYMBOLS, a, b))
            s["from"] = a
            await asyncio.to_thread(keep)

    async def _filings(self, s: dict[str, Any], first: int, now: int, keep: Callable[[], None]) -> None:
        assert self.sec
        since = s["to"] - AGAIN_S if s["to"] and s["from"] <= first else first
        for stock in STOCKS.values():
            got = [x for cik in (stock.cik, *stock.old_ciks) for x in await self.sec.filings(cik, datetime.fromtimestamp(since, NY).date())]
            await self._save([{**x, "symbol": stock.symbol, "kind": "filing", "title": "", "items": x["items"][:80], "tagged": 1} for x in got])
            await asyncio.sleep(0.2)
        s["from"], s["to"] = min(first, s["from"] or first), now

    async def _save(self, rows: list[dict[str, Any]]) -> None:
        await asyncio.to_thread(self.repo.add_news, rows)

    # -- measuring --------------------------------------------------------------------------------------

    def job(self) -> dict[str, Any]:
        days = self.store.days()
        state = self.repo.get("news_state") or {}
        first = session(days[0]).open_ts - int(BEFORE.total_seconds())
        shutil.rmtree(self.folder, ignore_errors=True)
        self.folder.mkdir(parents=True)
        job = {
            "root": str(self.store.root), "days": [d.isoformat() for d in days], "source": self.store.source(days[-1]), "filings_on": bool(self.sec),
            "covered": {k: [s["from"], s["to"]] for k in ("article", "filing") if (s := state.get(k)) and s.get("from") and s.get("to")},
            "news": [[SYMBOLS.index(r["symbol"]), r["ts"], r["kind"], r["tagged"] or 1, r["items"] or ""] for r in self.repo.news(first) if r["symbol"] in SYMBOLS],
        }
        tmp = self.folder / "job.tmp"
        tmp.write_text(json.dumps(job))
        tmp.replace(self.folder / "job.json")
        return job

    def save(self, result: dict[str, Any]) -> int:
        before = self.repo.get("day_news") or {}
        self.repo.set("day_news", {**result, "at": time.time(), "runs": before.get("runs", 0) + 1})
        shutil.rmtree(self.folder, ignore_errors=True)
        return before.get("runs", 0) + 1

    def view(self) -> dict[str, Any]:
        state = self.repo.get("news_state") or {}
        n = self.repo.news_counts()

        def of(kind: str, on: bool) -> dict[str, Any]:
            s = state.get(kind) or {}
            return {"on": on, "count": n.get(kind, 0), "why": s.get("why") if on else None, **{k: s.get(k) for k in ("from", "to")}}
        return {**super().view(), "sources": {"article": of("article", bool(self.alpaca)), "filing": of("filing", bool(self.sec))}, "result": self.repo.get("day_news")}


def in_words(result: dict[str, Any]) -> str | None:
    """What is worth a message: something that clearly helped."""
    good = [f"{ADDED[k]} helped to predict {TARGETS[target]}" for target, x in result["targets"].items() for k, v in x["versions"].items() if v.get("verdict") == "helps"]
    return f"On past days that it had not seen, {' and '.join(good)}. The Coach screen has the details. Nothing was changed." if good else None


ADDED = {"day": "the kind of day", "news": "counting news"}
TARGETS = {"size": "how far a stock moves", "direction": "which way it moves"}


