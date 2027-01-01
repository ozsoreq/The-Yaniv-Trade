"""Which names are funds, or only move as another one does. Alpaca's free plan does not say it.

Funds move together with their market or only seem to rise, so they are not ranked with the companies. New ones appear
all the time, many of them with twice the moves of a single stock. They give themselves away: no two companies move as
alike as a fund and what it holds.
"""

from __future__ import annotations

import numpy as np

FUNDS = frozenset("""
AAAU AAOX ACWI ACWX AGG AGQ AIQ AMDL AMJ AMLP AMZU ANTO ARKF ARKG ARKK ARKW ASHR ASTX AVLV AVUV AXTX BAI BAR BEX BIL BITB BITI BITO BITU BITX BKLN BLOK BLV BMNU BND BNO BOIL
BOTZ BRZU BTC BTCO BULZ CALF CEF CGDV CGGR COMT CONL CONY COPX CORO COWZ CPER CRWG CURE CWEB CWVX DBC DBO DFEN DGAZ DGRO DIA DOG DPST DRAM DRIP DRN DRV DUST DVY DWT DXD DXJ
DYNF EDC EDV EDZ EEM EFA EFV EMB EMXC EPI ERX ERY ESGU ETH ETHA ETHE ETHT ETHU EWA EWC EWG EWH EWJ EWT EWU EWW EWY EWZ EZU FAS FAZ FBCG FBL FBTC FDN FENY FETH FLOT FNGD FNGU
FTEC FTXN FXI FXN GBTC GDX GDXJ GDXU GGLL GLD GLDM GOVT GRID GSG GUNR GUSH HIBL HIBS HIMZ HODL HYG IAU IAUM IBB IBIT ICLN IEF IEMG IGIB IGM IGV IHI IJH IJR IJS ILF INDA INTW
IONL IONX IONZ IRE ITA ITB IVE IVV IVW IWB IWD IWF IWM IWN IWO IWP IWR IWS IWY IXC IXUS IYE IYR IYT IYW JDST JEPI JEPQ JETS JNK JNUG JPST KBE KBWB KOLD KORU KRE KWEB LABD LABU
LIT LITX LQD MAGS MBB MCHI MDY MDYG METU MINT MJ MSOS MSTU MSTX MSTY MSTZ MTUM MUB MUD MULL MUU MUZ NAIL NASA NBIL NBIZ NLR NOBL NRGD NRGU NUGT NVDL NVDQ NVDU NVDX OEF OIH OIL
OKLL ORCX OUNZ PAVE PBW PCY PDBC PHYS PILL PLTD PLTU PLTZ PSLV PSQ PTIR PVAL QBTX QCLN QID QLD QQQ QQQM QTEC QTUM QUAL RAM RETL RGTX RGTZ RKLX ROBN ROBO RSP RSX RWM SARK SBIT
SCHB SCHD SCHE SCHF SCHG SCHX SCO SDOW SDS SDVY SGOL SGOV SH SHV SHY SIL SILJ SIVR SJNK SKDD SKUU SKYY SLV SMCX SMH SMST SMU SNDQ SNDU SNXX SOXL SOXQ SOXS SOXX SPAB SPCH SPDN
SPHY SPIB SPLG SPLV SPMO SPTL SPXL SPXS SPXU SPY SPYG SPYU SQQQ SRTY SSO SSPC SVIX SVXY TAN TBIT TBT TECL TECS TIP TLT TMF TMV TNA TQQQ TSDD TSLG TSLL TSLQ TSLR TSLS TSLT TSLY
TSLZ TVIX TWM TZA UCO UDOW UFO UGAZ UGL UNG UNHG UPRO URA URTY USCA USD USFR USHY USLV USMV USO UTSL UUP UVIX UVXY UWM UWT VB VCIT VCLT VCSH VDE VEA VEU VGK VGT VIG VIXY VLUE
VNQ VO VONG VONV VOO VOOG VSXY VT VTEB VTI VTV VUG VWO VXUS VXX WANT WEBL WEBS XBI XHB XIV XLB XLC XLE XLF XLG XLI XLK XLP XLRE XLU XLV XLY XME XMHQ XMMO XOP XOVR XRT YANG YINN
ZSL
""".split())

ALIKE = 0.98  # the least correlation of the daily moves of a copy and its original
DAYS = 60  # that are compared
LEAST = 15  # and of a name that is new


def copies(close: np.ndarray, usd: np.ndarray, asked: np.ndarray, first: int = 0) -> np.ndarray:
    """Days × names: those of `asked` that move as another name does that is traded more, up or down. `usd` is how much
    of each was usually traded, as known on that day. Only the days before each day are looked at."""
    out = np.zeros(asked.shape, bool)
    with np.errstate(all="ignore"):
        r = np.full(close.shape, np.nan, np.float32)
        r[1:] = np.log(close[1:] / close[:-1])
    for t in range(max(first, LEAST + 1), len(close)):
        mine = np.flatnonzero(asked[t])
        if not len(mine):
            continue
        other = np.flatnonzero(usd[t] >= np.nanmin(usd[t, mine]))
        x = r[max(0, t - DAYS):t]
        known = np.isfinite(x[:, other])
        since = np.where(known.all(0), 0, len(x) - np.argmin(known[::-1], axis=0))  # from when on it has every day
        for n in np.unique(since[np.isin(other, mine)]).tolist():
            if len(x) - n < LEAST:
                continue
            there = other[since <= n]
            z = x[n:][:, there]
            z = z - z.mean(0)
            z /= np.maximum(np.sqrt((z * z).sum(0)), 1e-9)
            who = np.flatnonzero((since[since <= n] == n) & asked[t, there])
            like = np.abs(z[:, who].T @ z) >= ALIKE
            out[t, there[who]] = (like & (usd[t, there] > usd[t, there[who]][:, None])).any(1)
    return out
