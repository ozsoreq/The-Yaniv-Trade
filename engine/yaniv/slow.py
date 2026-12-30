"""Collects ten years of daily prices, and measures whether holding strong stocks for weeks would have paid.

It only measures, see `slow_search`. Nothing here reaches the engine that trades.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import time
from pathlib import Path
from typing import Any

import numpy as np

from .clock import ny_datetime, previous_trading_day
from .history import disk_full
from .slow_search import FUND, VERSION, YEAR
from .study import PriceStudy
from .wide import GUIDES, MANY

SINCE = "2016-01-01"  # Alpaca has nothing older
NEW_DAYS = 21  # it runs again after a month
AT_ONCE = 25  # stocks in one request. All of them together would fill the memory
FEWEST_DAYS = 5 * YEAR
# Large or heavily traded companies that were bought or went under, by the last year in which they still had this
# symbol in the middle of January. From memory, so some may be missing or a year off. How many Alpaca finds is counted.
GONE = {
    2017: "BCR CST DD HAR KITE LLTC LVLT MJN RAI SE SPLS WFM YHOO",
    2018: "AET ANDV CA COL CSRA ESRX GGP JUNO MON SHLD SNI TWX WYN XL",
    2019: "APC CELG FDC FOX FOXA LLL P RHT STI TSS ULTI VIAB WP",
    2020: "AGN AMTD CHK CXO CY CZR DNKN ETFC FIT FTR HTZ JCP LVGO MLNX MNK NBL RTN TIF WCG WPX",
    2021: "ALXN FLIR KSU MXIM VAR WORK",
    2022: "ABMD CERN CLR CTXS ENDP NLSN PBCT TWTR XLNX ZNGA",
    2023: "ATVI BBBY FRC HZNP SBNY SGEN SIVB VMW",
    2024: "CTLT MRO PXD SAVE SPLK SWN",
    2025: "ANSS DFS HES JNPR JWN K NKLA SPR WBA X",
}
FAILED = ("SHLD 2018", "CHK 2020", "FTR 2020", "JCP 2020", "MNK 2020", "ENDP 2022", "BBBY 2023", "FRC 2023", "SBNY 2023", "SIVB 2023", "SAVE 2024", "NKLA 2025")
# Still there and once among the most traded, but no longer in the list of large stocks
_SMALLER = tuple("""
AA AAL AAP AFRM AGNC ALLY AMC BBWI BEN BHC BIO BYND CAG CCL CE CFG CHWY CMA CPB CPRI CTRA CZR DOCU DVA DXC EPAM FISV FITB FL FMC FSLY GAP GME GNRC GNW GPRO GRPN GT
HAL HAS HBAN HBI HOG HRB IPG IVZ KEY KMX KSS LC LCID LEG LNC LUMN LW M MAT MHK MOS MUR NCLH NLY NOV NVAX NWL OXY PENN PLUG PRGO PTON RF RH RIG RL RUN
SEDG SIG SIRI SM SPCE SWK TAP TDOC TPR TRIP TWLO UA UAA UPST VFC VTRS W WHR WOLF WU XRAY YELP ZION
""".split())
SHRUNK = tuple(s for s in _SMALLER if s not in MANY)
LIVING = (FUND, *(s for s in MANY if s not in GUIDES), *SHRUNK)  # the fund first: it trades on every day


class Slow(PriceStudy):
    name, module = "slow", "yaniv.slow_search"
    collecting = "Collecting ten years of daily prices"

    @property
    def prices(self) -> Path:
        return Path(self.store.root) / "bars_daily.npz"

    def waits_for(self) -> dict[str, Any] | None:
        if no := self.cannot():
            return no
        last = self.repo.get(self.name)
        if not last or last["version"] != VERSION:
            return None
        day = previous_trading_day(ny_datetime(self.now()).date())
        fresh = 0
        while day.isoformat() > last["newest"] and fresh < NEW_DAYS:
            fresh, day = fresh + 1, previous_trading_day(day)
        return None if fresh >= NEW_DAYS else {"new_days": fresh, "needs_new": NEW_DAYS}

    def enough(self) -> bool:
        return self.prices.exists()

    async def collect(self) -> None:
        """All of it again each time, because a split or a dividend changes every older price."""
        assert self.alpaca
        self.prices.unlink(missing_ok=True)
        if full := disk_full(self.prices.parent):
            self.why = full
            return
        end = previous_trading_day(ny_datetime(self.now()).date()).isoformat()
        parts: list[tuple[tuple[str, ...], str, str | None]] = [(LIVING[i:i + AT_ONCE], end, None) for i in range(0, len(LIVING), AT_ONCE)]
        parts += [(tuple(names.split()), min(f"{year}-12-31", end), f"{year}-01-15") for year, names in GONE.items()]
        days: dict[str, int] = {}
        found: dict[str, np.ndarray] = {}
        t0 = time.monotonic()
        for n, (symbols, until, asof) in enumerate(parts):
            got = await self.alpaca.bars_of_known(symbols, "1Day", SINCE, until, adjustment="all", asof=asof)
            days = days or {b["t"][:10]: i for i, b in enumerate(got.get(FUND) or ())}
            if len(days) < FEWEST_DAYS:
                return
            for s, bars in got.items():
                x = np.full((3, len(days)), np.nan, dtype=np.float32)
                for b in bars:
                    if (i := days.get(b["t"][:10])) is not None:
                        x[:, i] = b["o"], b["c"], b["v"]
                if np.isfinite(x[1]).any() and not _twin(x, found):
                    found[f"{s} {asof[:4]}" if asof else s] = x
            left = (time.monotonic() - t0) / (n + 1) * (len(parts) - n - 1)
            self.progress = {"step": self.collecting, "done": n + 1, "total": len(parts), "minutes_left": max(1, round(left / 60))}
        await asyncio.to_thread(self._save, list(days), found)

    def _save(self, days: list[str], found: dict[str, np.ndarray]) -> None:
        tmp = self.prices.with_suffix(".tmp")
        with open(tmp, "wb") as f:
            np.savez_compressed(f, x=np.stack(list(found.values()), axis=2), days=np.array(days), symbols=np.array(list(found)))
        tmp.replace(self.prices)

    def job(self) -> dict[str, Any]:
        shutil.rmtree(self.folder, ignore_errors=True)
        self.folder.mkdir(parents=True)
        job = {"prices": str(self.prices), "gone": [f"{s} {y}" for y, names in GONE.items() for s in names.split()], "failed": list(FAILED), "shrunk": list(SHRUNK), "source": "alpaca"}
        tmp = self.folder / "job.tmp"
        tmp.write_text(json.dumps(job))
        tmp.replace(self.folder / "job.json")
        return job

    def save(self, result: dict[str, Any]) -> int:
        runs = (self.repo.get(self.name) or {}).get("runs", 0) + 1
        self.repo.set(self.name, {**result, "at": time.time(), "runs": runs})
        shutil.rmtree(self.folder, ignore_errors=True)
        self.prices.unlink(missing_ok=True)  # the next run needs all of it anew
        return runs

    def view(self) -> dict[str, Any]:
        return {**super().view(), "stocks": len(LIVING) - 1 + sum(len(n.split()) for n in GONE.values())}


def _twin(x: np.ndarray, found: dict[str, np.ndarray]) -> bool:
    """Whether this is a company that is already there under its new name."""
    end = np.flatnonzero(np.isfinite(x[1]))[-1]
    return any(np.allclose(y[:, end], x[:, end], rtol=1e-5) for y in found.values())


def in_words(result: dict[str, Any]) -> str:
    """It takes a minute and runs once a month, so it always says how it ended."""
    best, mine = result["rules"]["best10"], result["rules"]["fund"]["plain"]["year_pct"]
    how = {"pays": "It passed the check", "maybe": "It was ahead in both halves, but that may still be luck", "no": "It did not pass the check"}[best["plain"]["verdict"]]
    return (f"Holding the ten strongest stocks for weeks made {best['plain']['year_pct']:.1f}% a year since {result['from'][:4]}, against {mine:.1f}% for an S&P 500 fund. {how}. "
            "The Coach screen has the details. Nothing was changed.")
