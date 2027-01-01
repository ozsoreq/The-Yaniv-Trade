"""Ten years of daily prices of the most traded US stocks, one file for each year.

All of them are loaded once. After that each evening adds the newest days. Companies that are gone are in it too,
because without them any past looks too good.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import shutil
import string
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

import numpy as np

from ..feed.alpaca import AlpacaHistory
from .features import Panel

SINCE = 2016  # Alpaca has nothing older
GUIDE = "SPY"  # it trades on every day
WIDE = 1500  # so many of the most traded stocks are looked at for new ones
AT_ONCE = 1500  # names in one request that only looks
IN_ONE = 40  # stocks in one request for all their years
PARALLEL = 4
OVERLAP = 7  # days that are asked for again, to tie new prices to the old ones
FIELDS = ("o", "h", "l", "c", "raw_c", "v")
# Names with five letters or a dot. The shorter ones are all tried
LONGER = tuple("""
GOOGL BRK.A BRK.B BF.B BF.A LGF.A LGF.B HEI.A CWEN.A MOG.A FWONK FWONA LSXMK LSXMA LBTYA LBTYK LBRDK LBRDA LILAK QRTEA NWSA DISCA DISCK VIACA PARAA CMCSK
RUSHA UHAL.B JW.A GEF.B CRD.A STZ.B HUBB.A RDS.A RDS.B PBR.A BIO.B AKO.A LEN.B CMCSA
""".split())
# Funds move together with their market or only seem to rise, so they are not ranked with the companies
FUNDS = frozenset("""
ACWI ACWX AGG AMDL AMLP ARKK ASHR BIL BITO BITX BKLN BLOK BND BOIL BRZU BULZ CONL CPER CURE DFEN DIA DOG DPST DRIP DRN DRV DUST DVY DXD EDC EDZ EEM EFA EMB ERX ERY ETHA
ETHU EWA EWC EWG EWH EWJ EWT EWU EWW EWY EWZ EZU FAS FAZ FBTC FLOT FNGD FNGU FXI GBTC GDX GDXJ GLD GLDM GOVT GUSH HIBL HIBS HYG IAU IBIT ICLN IEF IEMG IJH IJR INDA ITB
IVE IVV IVW IWB IWD IWF IWM IWN IWO IWP IWR IWS IXUS IYR JDST JEPI JEPQ JETS JNK JNUG JPST KBE KOLD KRE KWEB LABD LABU LIT LQD MBB MCHI MDY MINT MJ MSTU MSTX MSTZ MTUM
MUB NAIL NUGT NVDL NVDQ NVDX OEF OIH PHYS PILL PSQ QID QLD QQQ QQQM QUAL RETL RSP RSX RWM SCHB SCHD SCHE SCHF SCHX SCO SDOW SDS SGOV SH SHV SHY SIVR SLV SMH SOXL SOXS
SOXX SPLG SPLV SPXL SPXS SPXU SPY SQQQ SRTY SSO SVIX SVXY TAN TBT TECL TECS TIP TLT TMF TMV TNA TQQQ TSLL TSLQ TSLZ TVIX TZA UCO UDOW UNG UPRO URA URTY USFR USMV USO UTSL
UVIX UVXY VB VCIT VCSH VEA VEU VGK VGT VIG VIXY VLUE VNQ VO VOO VT VTI VTV VUG VWO VXUS VXX WANT WEBL WEBS XBI XHB XIV XLB XLC XLE XLF XLG XLI XLK XLP XLRE XLU XLV XLY
XME XOP XRT YANG YINN
""".split())


KNOWN = Path(__file__).parent / "names.txt"  # that were among the 1500 most traded of any month since 2016, companies that are gone included


def every_name() -> list[str]:
    a = string.ascii_uppercase
    return ["".join(x) for k in (1, 2, 3, 4) for x in itertools.product(a, repeat=k)] + list(LONGER)


class Prices:
    """The files, and how they are filled. `folder/2024.npz` holds all days of 2024 up to now."""

    def __init__(self, folder: Path, alpaca: AlpacaHistory | None = None, tell: Callable[[str, float], None] = lambda step, share: None):
        self.folder, self.alpaca, self.tell = folder, alpaca, tell

    # -- reading -------------------------------------------------------------------------------------------------------

    def _file(self, year: int) -> Path:
        return self.folder / f"{year}.npz"

    def years(self) -> list[int]:
        return sorted(int(p.stem) for p in self.folder.glob("2*.npz")) if self.folder.exists() else []

    def _year(self, year: int) -> tuple[list[date], list[str], np.ndarray]:
        with np.load(self._file(year)) as z:
            return z["days"].astype("datetime64[D]").tolist(), z["names"].tolist(), z["x"]

    def newest(self) -> date | None:
        """The last stored day, or None before everything was loaded once."""
        if not (self.folder / "complete").exists() or not (years := self.years()):
            return None
        with np.load(self._file(years[-1])) as z:
            return z["days"][-1].astype("datetime64[D]").item()

    def panel(self, first_year: int = SINCE, companies: bool = True) -> Panel:
        """All days from the start of a year on. With `companies`, without the funds."""
        parts = [(y, *self._year(y)) for y in self.years() if y >= first_year]
        names = sorted({n for _, _, ns, _ in parts for n in ns if not (companies and n in FUNDS)})
        at = {n: i for i, n in enumerate(names)}
        days = [d for _, ds, _, _ in parts for d in ds]
        out = np.full((len(FIELDS), len(days), len(names)), np.nan, np.float32)
        row = 0
        while parts:
            _, ds, ns, x = parts.pop(0)
            use = [i for i, n in enumerate(ns) if n in at]
            for f in range(len(FIELDS)):
                out[f, row:row + len(ds), [at[ns[i]] for i in use]] = x[f][:, use].T
            row += len(ds)
        keep = ~_twins(out[4], out[5])
        if not keep.all():
            names, out = [n for n, k in zip(names, keep, strict=True) if k], out[:, :, keep]
        return Panel(np.array(days, "datetime64[D]"), np.array(names), *out)

    def one(self, name: str, days: np.ndarray, field: str = "c") -> np.ndarray:
        """One stock or fund on these days."""
        got: dict[date, float] = {}
        for y in self.years():
            ds, ns, x = self._year(y)
            if name in ns:
                got |= zip(ds, x[FIELDS.index(field), :, ns.index(name)].tolist(), strict=True)
        return np.array([got.get(d, np.nan) for d in days.astype("datetime64[D]").tolist()], np.float32)

    def closes(self, name: str, first_year: int) -> dict[str, float]:
        """The closes of one stock or fund from the start of a year on."""
        out: dict[str, float] = {}
        for y in self.years():
            if y >= first_year:
                ds, ns, x = self._year(y)
                if name in ns:
                    out |= {d.isoformat(): c for d, c in zip(ds, x[FIELDS.index("c"), :, ns.index(name)].tolist(), strict=True) if c == c}
        return out

    # -- filling -------------------------------------------------------------------------------------------------------

    def _write(self, year: int, days: list[date], names: list[str], x: np.ndarray) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.folder / f"new-{year}.tmp"
        with open(tmp, "wb") as f:
            np.savez_compressed(f, days=np.array(days, "datetime64[D]"), names=np.array(names), x=x)
        tmp.replace(self._file(year))

    async def _traded_most(self, day: date) -> list[str]:
        """The most traded stocks of one day, out of all names that there can be. Alpaca's free plan has no list."""
        assert self.alpaca
        names = every_name()
        parts = [tuple(names[i:i + AT_ONCE]) for i in range(0, len(names), AT_ONCE)]
        traded: list[tuple[float, str]] = []
        gate, done = asyncio.Semaphore(PARALLEL), 0

        async def look(part: tuple[str, ...]) -> None:
            nonlocal done
            async with gate:
                got = await self.alpaca.bars_of_known(part, "1Day", day.isoformat(), day.isoformat(), adjustment="raw")
            traded.extend((b.get("vw", b["c"]) * b["v"], s) for s, bars in got.items() for b in bars if b["c"] > 4)
            done += 1
            self.tell("Looking for new stocks", done / len(parts))

        async with asyncio.TaskGroup() as tg:
            for part in parts:
                tg.create_task(look(part))
        return [s for _, s in sorted(traded, reverse=True)[:WIDE]]

    async def _bars(self, names: list[str], since: str, until: str, size: int, step: str) -> dict[str, dict[str, list[float]]]:
        """name -> day -> o, h, l, c without splits and dividends, then c and v as traded."""
        assert self.alpaca
        out: dict[str, dict[str, list[float]]] = {}
        parts = [tuple(names[i:i + size]) for i in range(0, len(names), size)]
        gate, done = asyncio.Semaphore(PARALLEL), 0

        async def one(part: tuple[str, ...]) -> None:
            nonlocal done
            async with gate:
                clean = await self.alpaca.bars_of_known(part, "1Day", since, until, adjustment="all")
                raw = await self.alpaca.bars_of_known(part, "1Day", since, until, adjustment="raw")
            for s, bars in clean.items():
                traded = {b["t"][:10]: b for b in raw.get(s, ())}
                out[s] = {t: [b["o"], b["h"], b["l"], b["c"], traded[t]["c"], traded[t]["v"]] for b in bars if (t := b["t"][:10]) in traded}
            done += 1
            if step:
                self.tell(step, done / len(parts))

        async with asyncio.TaskGroup() as tg:
            for part in parts:
                tg.create_task(one(part))
        return out

    async def load_all(self, until: date) -> None:
        """Everything since 2016. Goes on where it was stopped."""
        self.folder.mkdir(parents=True, exist_ok=True)
        plan = self.folder / "names.json"
        if plan.exists():
            names = json.loads(plan.read_text())
        else:
            names = sorted({*KNOWN.read_text().split(), *await self._traded_most(until), GUIDE, "QQQ"})
            plan.write_text(json.dumps(names))
        parts = self.folder / "parts"
        parts.mkdir(exist_ok=True)
        groups = [names[i:i + IN_ONE] for i in range(0, len(names), IN_ONE)]
        for n, group in enumerate(groups):
            if (file := parts / f"{n}.npz").exists():
                continue
            got = await self._bars(group, f"{SINCE}-01-01", until.isoformat(), IN_ONE, "")
            await asyncio.to_thread(_save_rows, file, got)
            self.tell("Loading ten years of daily prices", (n + 1) / len(groups))
        (parts / "all").touch()

    def waiting(self) -> bool:
        """Whether everything was loaded and only has to be sorted. That needs memory, so the nightly learning does it."""
        return (self.folder / "parts" / "all").exists()

    def gather(self) -> None:
        """From one file for each group of stocks to one file for each year."""
        files = sorted((self.folder / "parts").glob("*.npz"))
        rows = []
        for f in files:
            with np.load(f) as z:
                rows.append((z["names"], z["day"], z["stock"], z["x"]))
        guide = next((d[s == int(np.flatnonzero(n == GUIDE)[0])] for n, d, s, _ in rows if GUIDE in n), None)
        if guide is None or len(guide) < 250:
            raise ConnectionError("Alpaca returned too few days.")
        days = np.unique(guide)
        years = days.astype("datetime64[Y]").astype(int) + 1970
        for year in np.unique(years):
            mine = days[years == year]
            names, blocks = [], []
            for ns, d, s, x in rows:
                use = np.isin(d, mine)
                if not use.any():
                    continue
                here, col = np.unique(s[use], return_inverse=True)
                block = np.full((len(FIELDS), len(mine), len(here)), np.nan, np.float32)
                block[:, np.searchsorted(mine, d[use]), col] = x[use].T
                names += ns[here].tolist()
                blocks.append(block)
            self._write(int(year), mine.tolist(), names, np.concatenate(blocks, axis=2))
        (self.folder / "complete").touch()
        shutil.rmtree(self.folder / "parts")

    async def add_days(self, until: date, look_for_new: bool) -> None:
        """The days since the newest stored one, for the stocks that are known and, now and then, for new ones."""
        newest = self.newest()
        assert newest
        year = self.years()[-1]
        days, names, x = await asyncio.to_thread(self._year, year)
        if look_for_new:
            known = set(names)
            fresh = [n for n in await self._traded_most(until) if n not in known]
        else:
            fresh = []
        since = newest - timedelta(days=OVERLAP + 4)
        got = await self._bars(names, since.isoformat(), until.isoformat(), 500, "Adding the newest days")
        if fresh:
            got |= await self._bars(fresh, f"{year}-01-01", until.isoformat(), IN_ONE, "Adding new stocks")
        await asyncio.to_thread(self._add, year, days, names, x, got, fresh)

    def _add(self, year: int, days: list[date], names: list[str], x: np.ndarray, got: dict[str, dict[str, list[float]]], fresh: list[str]) -> None:
        # Trades after the close still change the volume of a day, so the newest stored one is replaced as well
        days, x = days[:-1], x[:, :-1]
        new = sorted(d for t in got.get(GUIDE, {}) if (d := date.fromisoformat(t)) > days[-1] and d.year >= year)
        if not new:
            return
        x = np.concatenate([x, np.full((len(FIELDS), len(days), len(fresh)), np.nan, np.float32)], axis=2)
        names = names + fresh
        for f, s in enumerate(fresh, len(names) - len(fresh)):
            for i, d in enumerate(days):
                if row := got.get(s, {}).get(d.isoformat()):
                    x[:, i, f] = row
        blocks: dict[int, list[date]] = {}
        for d in new:
            blocks.setdefault(d.year, []).append(d)
        for y, ds in blocks.items():
            block = np.full((len(FIELDS), len(ds), len(names)), np.nan, np.float32)
            for j, s in enumerate(names):
                rows = got.get(s)
                if not rows:
                    continue
                scale = 1.0 if s in fresh else tie(rows, days, x[3, :, j])
                if scale is None:
                    continue
                for i, d in enumerate(ds):
                    if row := rows.get(d.isoformat()):
                        block[:, i, j] = row
                        block[:4, i, j] *= scale
            if y == year:
                self._write(y, days + ds, names, np.concatenate([x, block], axis=1))
            else:
                known = np.isfinite(block[3]).any(0)
                self._write(y, ds, [n for n, k in zip(names, known, strict=True) if k], block[:, :, known])


def _twins(close: np.ndarray, volume: np.ndarray) -> np.ndarray:
    """A renamed company comes under both names, with the same prices and volumes. The shorter copy goes."""
    n = np.isfinite(close).sum(0)
    same: dict[tuple[int, int], int] = {}
    for i in range(5, len(close), 40):
        seen: dict[tuple[float, float], int] = {}
        for j in np.flatnonzero(volume[i] > 20_000).tolist():
            if (k := seen.setdefault((float(volume[i, j]), float(close[i, j])), j)) != j:
                same[k, j] = same.get((k, j), 0) + 1
    out = np.zeros(close.shape[1], bool)
    for (a, b), times in same.items():
        if times >= 2:
            out[a if n[a] < n[b] else b] = True
    return out


def tie(rows: dict[str, list[float]], days: list[date], closes: np.ndarray) -> float | None:
    """A split or dividend changes all older prices. Instead of those, the new prices are moved to the old scale."""
    for i in range(len(days) - 1, max(-1, len(days) - 2 * OVERLAP), -1):
        if np.isfinite(closes[i]) and (row := rows.get(days[i].isoformat())) and row[3] > 0:
            return float(closes[i] / row[3])
    return None if np.isfinite(closes).any() else 1.0


def _save_rows(path: Path, got: dict[str, dict[str, list[float]]]) -> None:
    names = [s for s, rows in got.items() if rows]
    day = np.array([t for s in names for t in got[s]], "datetime64[D]")
    stock = np.repeat(np.arange(len(names), dtype=np.int32), [len(got[s]) for s in names])
    x = np.array([row for s in names for row in got[s].values()], np.float32).reshape(-1, len(FIELDS))
    tmp = path.with_suffix(".tmp")
    with open(tmp, "wb") as f:
        np.savez_compressed(f, names=np.array(names), day=day, stock=stock, x=x)
    tmp.replace(path)
