"""Collects five-minute prices of a few hundred large US stocks, and measures better ways to choose trades with them.

It only measures, see `wide_search`. Nothing here reaches the model that trades. The other stocks are never traded.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import time
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np

from .clock import ny_datetime, previous_trading_day, session
from .costs import FeeTable
from .feed.alpaca import _iso
from .history import disk_full
from .study import PriceStudy
from .universe import STOCKS, SYMBOLS
from .wide_search import BARS, FEWEST_DAYS, FIELDS, VERSION

DAYS = 500  # about two years
NEW_DAYS = 5  # it runs again after a week of new days
GUIDES = ("SPY", "QQQ")
USUAL_SPREAD_BPS = 2.5  # for a stock whose own spread is not known yet
CENT = 0.01  # no spread is smaller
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


class Wide(PriceStudy):
    name, module = "wide", "yaniv.wide_search"

    def __init__(self, *args: Any, trained: Callable[[], dict[str, Any] | None] = lambda: None, **more: Any):
        super().__init__(*args, **more)
        self.trained = trained
        self.prices = Path(self.store.root) / "bars_5min"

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
        if no := self.cannot():
            return no
        last = self.repo.get("wide")
        if not last or last["version"] != VERSION or last["traded"] != len(SYMBOLS):
            return None
        newest = previous_trading_day(ny_datetime(self.now()).date())
        fresh = 0
        while newest.isoformat() > last["newest"] and fresh < NEW_DAYS:
            fresh, newest = fresh + 1, previous_trading_day(newest)
        return None if fresh >= NEW_DAYS else {"new_days": fresh, "needs_new": NEW_DAYS}

    # -- collecting --------------------------------------------------------------------------------------

    def enough(self) -> bool:
        return len(self.stored()) >= FEWEST_DAYS

    async def collect(self) -> None:
        assert self.alpaca
        self.prices.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(self._drop_others)
        have = set(await asyncio.to_thread(self.stored))
        todo = [d for d in self.wanted() if d.isoformat() not in have]
        t0 = time.monotonic()
        for n, d in enumerate(todo):
            if full := disk_full(self.prices):
                self.why = full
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
        assert self.alpaca
        s = session(d)
        got = await self.alpaca.bars_of_known(MANY, "5Min", _iso(s.open_ts), _iso(s.close_ts - 1))
        await asyncio.to_thread(self._save, d, s.open_ts, got)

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

    def _costs(self, day: str) -> tuple[dict[str, float], dict[str, float]]:
        """What a round trip costs in each stock, in bps, at today's prices: with orders that fill at once, and only the fees."""
        table = FeeTable(self.repo.fees())
        with np.load(self.prices / f"{day}.npz") as z:
            last = dict(zip(z["symbols"].tolist(), z["x"][:, :, FIELDS.index("c")], strict=True))
        _, profiles = self.repo.profiles()
        costs, fees = {}, {}
        for s in MANY:
            c = last.get(s)
            price = float(c[np.isfinite(c)][-1]) if c is not None and np.isfinite(c).any() else 100.0
            p = profiles.get(s)
            spread = max(CENT, float(np.median(p.spread_bps)) * price / 1e4 if p and p.usable else 0 if s in GUIDES else USUAL_SPREAD_BPS * price / 1e4)
            shares = max(1, int(ORDER_USD // price))
            paid = table.round_trip(price, shares, spread)
            usd = price * shares / 1e4
            costs[s] = round(sum(paid.values()) / usd, 2)
            fees[s] = round((sum(paid.values()) - paid["spread"] - paid["slippage"]) / usd, 2)
        return costs, fees

    def _today(self) -> dict[str, Any] | None:
        """How the best trades of the model behind the risk modes did after costs, on days it was not fitted on."""
        r = self.trained()
        best = next(iter(r["doc"].get("versions") or ()), None) if r else None
        return {"net_bps": best["bps"], "trades": best["trades"], "hold_s": best["hold_s"]} if best else None

    def job(self) -> dict[str, Any]:
        days = self.stored()
        shutil.rmtree(self.folder, ignore_errors=True)
        self.folder.mkdir(parents=True)
        costs, fees = self._costs(days[-1])
        job = {"prices": str(self.prices), "days": days, "symbols": list(MANY), "traded": list(SYMBOLS), "guides": list(GUIDES), "costs": costs, "fees": fees, "source": "alpaca", "today": self._today()}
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
        return {**super().view(), "stocks": len(MANY) - len(GUIDES), "stored": len(self.stored()), "wanted": DAYS}


def in_words(result: dict[str, Any]) -> str | None:
    """What is worth a message: a way of choosing that made money after costs, and not by luck."""
    good = [(x["net_bps"], "until the close" if hold == "close" else f"for {hold} minutes") for hold, h in result["holds"].items() for x in h["ways"].values() if x["verdict"] == "pays"]
    good += [(x["net_bps"], f"for about {x['minutes']} minutes") for x in result["micro"]["ways"].values() if x["verdict"] == "pays"]
    if not good:
        return None
    net, held = max(good)
    return f"On past days that it had not seen, a new way of choosing small trades made {net / 100:.2f}% a trade after costs, held {held}. The Coach screen has the details. Nothing was changed."
