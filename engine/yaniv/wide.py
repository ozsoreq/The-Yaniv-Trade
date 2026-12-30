"""Collects five-minute prices of a few hundred large US stocks, and measures better ways to choose trades with them.

It only measures, see `wide_search`. Nothing here reaches the model that trades. The other stocks are never traded.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
import time
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from .clock import ny_datetime, previous_trading_day, session
from .config import Config
from .costs import FeeTable
from .feed.alpaca import AlpacaHistory, _iso
from .store.files import BarStore
from .store.repo import Repo
from .study import Study
from .universe import STOCKS, SYMBOLS
from .wide_search import BARS, FEWEST_DAYS, FIELDS, VERSION

log = logging.getLogger(__name__)
DAYS = 500  # about two years
NEW_DAYS = 5  # it runs again after a week of new days
FREE_BYTES = 600 * 1024 * 1024
GUIDES = ("SPY", "QQQ")
USUAL_SPREAD_BPS = 2.5  # for a stock whose own spread is not known yet
ORDER_USD = 2500
OTHERS = tuple("""
ABBV ABNB ABT ACN ADBE ADI ADM ADP ADSK AEP AFL AIG AJG ALB ALL AMAT AMGN AMP AMT ANET AON APA APD APH APO APP AXON AXP AZO BA BAC BDX BIIB BK BKNG BKR BLK BMY BSX BX
CAH CARR CAT CB CCI CCL CDNS CEG CHTR CI CL CLF CLX CMCSA CME CMG CMI CNC COF COP COR COST CPRT CRM CRWD CSCO CSX CTAS CTSH CTVA CVNA CVS CVX
DAL DASH DD DDOG DE DELL DG DHI DHR DIS DKNG DLR DLTR DOW DUK DVN DXCM EA EBAY ECL ED EIX ELV EMR ENPH EOG EQIX EQT ETN ETSY EW EXC EXPE F FANG FAST FCX FDX FIS FSLR FTNT
GD GE GEHC GEV GILD GIS GLW GM GPN GS HAL HCA HD HIG HLT HON HPE HPQ HSY HUM IBM ICE IDXX ILMN INTC INTU IQV ISRG ITW JCI JNJ KDP KEY KHC KKR KLAC KMB KMI KO KR
LEN LHX LIN LMT LOW LRCX LULU LUV LVS LYFT LYV MA MAR MCD MCHP MCK MCO MDB MDLZ MDT MET MGM MMC MMM MNST MO MOS MPC MRK MRNA MRVL MS MSCI MSI MSTR MTCH
NEE NEM NET NKE NOC NOW NSC NUE NXPI O ODFL OKE OKTA ON ORLY OXY PANW PARA PAYX PCAR PCG PEG PEP PFE PG PGR PH PINS PLD PM PNC PPG PRU PSA PSX PWR PYPL
QCOM RBLX RCL REGN RIVN ROKU ROP ROST RSG RTX SBUX SCHW SHOP SHW SLB SMCI SNAP SNOW SO SOFI SPG SPGI SRE STT STX STZ SWK SWKS SYF SYK SYY
T TDG TEAM TFC TGT TJX TMO TMUS TRV TSCO TSN TTD TTWO TXN U UAL UBER ULTA UNH UNP UPS URI USB V VLO VMC VRSN VRTX VST VZ
WBD WDAY WDC WELL WFC WM WMB WYNN XEL XYZ YUM ZM ZS ZTS
""".split())
MANY = (*SYMBOLS, *(s for s in OTHERS if s not in STOCKS), *GUIDES)


class Wide(Study):
    name, module = "wide", "yaniv.wide_search"

    def __init__(self, repo: Repo, store: BarStore, cfg: Config, tell: Callable[[dict[str, Any], int], Any], command: list[str] | None = None,
                 alpaca: AlpacaHistory | None = None, now: Callable[[], float] = time.time, trained: Callable[[], dict[str, Any] | None] = lambda: None):
        super().__init__(repo, store, tell, command)
        self.cfg, self.now, self.trained = cfg, now, trained
        self.alpaca = alpaca or (AlpacaHistory(cfg.alpaca_key, cfg.alpaca_secret) if cfg.has_alpaca else None)
        self.prices = Path(store.root) / "bars_5min"
        self.why: str | None = None  # why some days could not be collected

    # -- when ------------------------------------------------------------------------------------------

    def stored(self) -> list[str]:
        return sorted(p.stem for p in self.prices.glob("*.npz")) if self.prices.exists() else []

    def wanted(self) -> list[date]:
        """The newest days that are over, newest first."""
        out = [previous_trading_day(ny_datetime(self.now()).date())]
        while len(out) < DAYS:
            out.append(previous_trading_day(out[-1]))
        return out

    def waits_for(self) -> dict[str, Any] | None:
        days = self.store.days()
        if self.alpaca is None or (days and self.store.source(days[-1]) == "synthetic"):
            return {"keys": True}  # real prices of other stocks say nothing about made-up ones
        if not self.repo.settings()[1]["all"]["weekly_retune"]["enabled"]:
            return {"off": True}
        last = self.repo.get("wide")
        if not last or last["version"] != VERSION or last["traded"] != len(SYMBOLS):
            return None
        newest = previous_trading_day(ny_datetime(self.now()).date())
        fresh = 0
        while newest.isoformat() > last["newest"] and fresh < NEW_DAYS:
            fresh, newest = fresh + 1, previous_trading_day(newest)
        return None if fresh >= NEW_DAYS else {"new_days": fresh, "needs_new": NEW_DAYS}

    # -- collecting --------------------------------------------------------------------------------------

    async def _run(self) -> None:
        self.why = None
        self.progress = {"step": "Collecting prices of many stocks"}
        try:
            await self.collect()
        except PermissionError:
            self.why = "Alpaca did not accept the keys."
        except (httpx.HTTPError, ConnectionError, OSError) as e:
            log.warning("five-minute prices: %s: %s", type(e).__name__, e)
            self.why = "Alpaca did not answer as expected."
        if len(await asyncio.to_thread(self.stored)) < FEWEST_DAYS:
            self.error = f"{self.why or 'Too few days of prices could be collected.'} It is tried again in half an hour."
            self._not_before = time.monotonic() + 1800
            return
        await super()._run()

    async def collect(self) -> None:
        assert self.alpaca
        self.prices.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(self._drop_others)
        have = set(await asyncio.to_thread(self.stored))
        todo = [d for d in self.wanted() if d.isoformat() not in have]
        t0 = time.monotonic()
        for n, d in enumerate(todo):
            if shutil.disk_usage(self.prices).free < FREE_BYTES:
                self.why = "The engine's disk is almost full."
                return
            await self._day(d)
            took = (time.monotonic() - t0) / (n + 1)
            self.progress = {"step": "Collecting prices of many stocks", "done": n + 1, "total": len(todo), "minutes_left": max(1, round(took * (len(todo) - n - 1) / 60))}

    def _drop_others(self) -> None:
        """Days that were collected for another list of stocks cannot be mixed in."""
        for d in self.stored():
            with np.load(self.prices / f"{d}.npz") as z:
                same = z["symbols"].tolist() == list(MANY)
            if not same:
                (self.prices / f"{d}.npz").unlink()

    async def _day(self, d: date) -> None:
        s = session(d)
        got = await self._bars(MANY, _iso(s.open_ts), _iso(s.close_ts - 1))
        await asyncio.to_thread(self._save, d, s.open_ts, got)

    async def _bars(self, symbols: tuple[str, ...], start: str, end: str) -> dict[str, list[dict]]:
        assert self.alpaca
        try:
            return await self.alpaca.bars(symbols, "5Min", start, end)
        except httpx.HTTPStatusError as e:
            if e.response.status_code not in (400, 422):
                raise
            if len(symbols) == 1:
                return {}  # a name that Alpaca does not know
            half = len(symbols) // 2
            return {**await self._bars(symbols[:half], start, end), **await self._bars(symbols[half:], start, end)}

    def _save(self, d: date, open_ts: int, got: dict[str, list[dict]]) -> None:
        x = np.full((len(MANY), BARS, len(FIELDS)), np.nan, dtype=np.float32)
        for i, sym in enumerate(MANY):
            for b in got.get(sym) or []:
                k = (int(datetime.fromisoformat(b["t"].replace("Z", "+00:00")).timestamp()) - open_ts) // 300
                if 0 <= k < BARS:
                    x[i, k] = [b[f] for f in FIELDS]
        tmp = self.prices / f"{d}.tmp"
        with open(tmp, "wb") as f:
            np.savez_compressed(f, x=x, symbols=np.array(MANY))
        tmp.replace(self.prices / f"{d}.npz")

    # -- measuring --------------------------------------------------------------------------------------

    def _costs(self, day: str) -> dict[str, float]:
        """What a round trip costs in each stock, in bps, at today's prices."""
        fees = FeeTable(self.repo.fees())
        with np.load(self.prices / f"{day}.npz") as z:
            last = dict(zip(z["symbols"].tolist(), z["x"][:, :, FIELDS.index("c")], strict=True))
        _, profiles = self.repo.profiles()
        out = {}
        for s in SYMBOLS:
            c = last.get(s)
            price = float(c[np.isfinite(c)][-1]) if c is not None and np.isfinite(c).any() else 100.0
            p = profiles.get(s)
            spread = float(np.median(p.spread_bps)) if p and p.usable else USUAL_SPREAD_BPS
            out[s] = round(fees.round_trip_bps(price, max(1, int(ORDER_USD // price)), spread * price / 1e4), 2)
        return out

    def _today(self) -> dict[str, Any] | None:
        """How the best trades of the model behind the risk modes did after costs, on days it was not fitted on."""
        r = self.trained()
        best = next(iter(r["doc"].get("versions") or ()), None) if r else None
        return {"net_bps": best["bps"], "trades": best["trades"], "hold_s": best["hold_s"]} if best else None

    def job(self) -> dict[str, Any]:
        days = self.stored()
        shutil.rmtree(self.folder, ignore_errors=True)
        self.folder.mkdir(parents=True)
        job = {"prices": str(self.prices), "days": days, "symbols": list(MANY), "traded": list(SYMBOLS), "guides": list(GUIDES), "costs": self._costs(days[-1]), "source": "alpaca", "today": self._today()}
        tmp = self.folder / "job.tmp"
        tmp.write_text(json.dumps(job))
        tmp.replace(self.folder / "job.json")
        return job

    def save(self, result: dict[str, Any]) -> int:
        runs = (self.repo.get("wide") or {}).get("runs", 0) + 1
        self.repo.set("wide", {**result, "at": time.time(), "runs": runs})
        shutil.rmtree(self.folder, ignore_errors=True)
        with contextlib.suppress(OSError):
            for d in self.stored()[:-DAYS]:
                (self.prices / f"{d}.npz").unlink()
        return runs

    def view(self) -> dict[str, Any]:
        return {**super().view(), "why": self.why, "stocks": len(MANY) - len(GUIDES), "stored": len(self.stored()), "wanted": DAYS, "result": self.repo.get("wide")}


def in_words(result: dict[str, Any]) -> str | None:
    """What is worth a message: a way of choosing that made money after costs, and not by luck."""
    good = [(x["net_bps"], hold) for hold, h in result["holds"].items() for x in h["ways"].values() if x["verdict"] == "pays"]
    if not good:
        return None
    net, hold = max(good)
    held = "until the close" if hold == "close" else f"for {hold} minutes"
    return f"On past days that it had not seen, a new way of choosing trades made {net / 100:.2f}% a trade after costs, held {held}. The Coach screen has the details. Nothing was changed."
