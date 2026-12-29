"""Step 2a: signals for one stock, updated once a second in constant time.

Running totals are kept for the whole session, so any window is one subtraction.
"""

from __future__ import annotations

from collections import deque
from math import sqrt

from ..model import Sec
from .profiles import Profile

VOL_WINDOW = 300


class Signals:
    __slots__ = ("price", "spread_bps", "flow_10s", "flow_prev_30s", "buy_share_30s", "momentum_60s_bps",
                 "vs_market_60s_bps", "vwap_bps", "vwap_z", "volume_vs_normal", "vol_2min_bps", "momentum_10s_bps")

    def to_dict(self) -> dict[str, float]:
        """Field names used in saved snapshots."""
        return {
            "flow_10s": round(self.flow_10s, 2), "buy_share_30s": round(self.buy_share_30s, 3),
            "momentum_60s_bps": round(self.momentum_60s_bps, 2),
            "vs_market_60s_bps": round(self.vs_market_60s_bps, 2),
            "distance_from_vwap_bps": round(self.vwap_bps, 2),
            "volume_vs_normal": round(self.volume_vs_normal, 2),
            "volatility_2min_bps": round(self.vol_2min_bps, 2),
        }


class SymbolState:
    """All running totals for one stock during one session. Index i is seconds since the session start."""

    __slots__ = ("symbol", "profile", "i", "mid", "sec", "c_ofi", "c_bv", "c_sv", "c_v", "c_pv", "c_sq",
                 "hi", "lo", "hi_prev", "lo_prev", "scale", "window", "dist_hi", "dist_lo", "sig", "offset", "first")

    def __init__(self, symbol: str, profile: Profile | None, *, window: int = 300, offset: int = 0):
        self.symbol = symbol
        self.profile = profile
        self.window = window  # breakout look-back in seconds
        self.offset = offset  # seconds between session start and 9:30, for extended hours
        self.i = -1
        self.first = 0
        self.mid: list[float] = []
        self.c_ofi: list[float] = []
        self.c_bv: list[float] = []
        self.c_sv: list[float] = []
        self.c_v: list[float] = []
        self.c_pv: list[float] = []
        self.c_sq: list[float] = []
        self.hi: deque[tuple[int, float]] = deque()
        self.lo: deque[tuple[int, float]] = deque()
        self.hi_prev = self.lo_prev = 0.0
        self.dist_hi: deque[tuple[int, float]] = deque()
        self.dist_lo: deque[tuple[int, float]] = deque()
        self.sec: Sec | None = None
        self.sig = Signals()
        self.scale = 0.0  # today's price against the profile's: far from 1 only after a stock split

    @property
    def usable(self) -> bool:
        return self.profile is not None and self.profile.usable

    def set_window(self, window: int) -> None:
        """Change the breakout look-back in the middle of a session."""
        if window == self.window:
            return
        self.window = window
        self.hi.clear()
        self.lo.clear()
        for k in range(max(self.first, self.i - window), self.i + 1):
            self._extreme(k, self.mid[k])

    def warm(self, seconds: int) -> bool:
        return self.i - self.first >= seconds

    def _push(self, m: float, s: Sec | None) -> None:
        self.mid.append(m)
        k = len(self.mid) - 1
        r = m / self.mid[k - 5] - 1 if k >= 5 else 0.0
        if k:
            o, b, sv, v, pv, sq = (self.c_ofi[-1], self.c_bv[-1], self.c_sv[-1], self.c_v[-1], self.c_pv[-1],
                                   self.c_sq[-1])
        else:
            o = b = sv = v = pv = sq = 0.0
        if s is not None:
            o += s.ofi
            b += s.bv
            sv += s.sv
            v += s.v
            pv += s.pv
        self.c_ofi.append(o)
        self.c_bv.append(b)
        self.c_sv.append(sv)
        self.c_v.append(v)
        self.c_pv.append(pv)
        self.c_sq.append(sq + r * r)

    def update(self, i: int, s: Sec) -> None:
        """Add second `i`. Missing seconds are filled with the last price and no volume."""
        if i <= self.i:
            return
        m = (s.bid + s.ask) / 2
        if self.i < 0:
            self.first = i
            for _ in range(i):  # late start: pad so that indexes line up
                self._push(m, None)
        else:
            prev = self.mid[-1]
            for _ in range(i - self.i - 1):
                self._push(prev, None)
        self._push(m, s)
        self.i = i
        self.sec = s

        # Extremes of the previous `window` seconds, not counting this one
        hi, lo, cut = self.hi, self.lo, i - self.window
        while hi and hi[0][0] < cut:
            hi.popleft()
        while lo and lo[0][0] < cut:
            lo.popleft()
        self.hi_prev = hi[0][1] if hi else m
        self.lo_prev = lo[0][1] if lo else m
        self._extreme(i, m)

    def _extreme(self, i: int, m: float) -> None:
        hi, lo = self.hi, self.lo
        while hi and hi[-1][1] <= m:
            hi.pop()
        hi.append((i, m))
        while lo and lo[-1][1] >= m:
            lo.pop()
        lo.append((i, m))

    def compute(self) -> Signals:
        """Refresh `self.sig` for the latest second."""
        g, i, s, p = self.sig, self.i, self.sec, self.profile
        m = self.mid[i]
        minute = max(0, min(389, (i - self.offset) // 60))

        def back(xs: list[float], k: int) -> float:
            j = i - k
            return xs[i] - (xs[j] if j >= 0 else 0.0)

        def ret(k: int) -> float:
            j = i - k
            return (m / self.mid[j if j > self.first else self.first] - 1) * 1e4

        g.price = m
        g.spread_bps = (s.ask - s.bid) / m * 1e4
        # Shares of today's price, compared with shares of the profile's price
        k = self.scale = self.scale or (m / p.price if p.price else 1.0)
        sd, usual = p.ofi_sd[minute] / k, p.ofi_mean[minute] / k
        ofi10 = back(self.c_ofi, 10)
        g.flow_10s = (ofi10 - usual) / sd
        g.flow_prev_30s = (back(self.c_ofi, 40) - ofi10 - 3 * usual) / (sd * 1.7320508)
        buys, sells = back(self.c_bv, 30), back(self.c_sv, 30)
        g.buy_share_30s = buys / (buys + sells) if buys + sells > 0 else 0.5
        g.momentum_60s_bps = ret(60)
        g.momentum_10s_bps = ret(10)
        g.vs_market_60s_bps = g.momentum_60s_bps
        vol = self.c_v[i]
        g.vwap_bps = (m * vol / self.c_pv[i] - 1) * 1e4 if vol > 0 and self.c_pv[i] > 0 else 0.0
        g.vwap_z = g.vwap_bps / p.vwap_dist_bps[minute]
        g.volume_vs_normal = back(self.c_v, 60) * k / p.volume[minute]
        normal = p.vol_2min_bps[minute]
        n = min(VOL_WINDOW, i - self.first)
        if n >= 60:
            recent = sqrt(max(self.c_sq[i] - self.c_sq[i - n], 0.0) / n * 24) * 1e4
            w = 0.7 * n / VOL_WINDOW
            g.vol_2min_bps = sqrt(w * recent * recent + (1 - w) * normal * normal)
        else:
            g.vol_2min_bps = normal

        # How far price has been from VWAP lately, for the pullback setup
        d, hi, lo, cut = g.vwap_bps, self.dist_hi, self.dist_lo, i - 300
        while hi and hi[0][0] < cut:
            hi.popleft()
        while hi and hi[-1][1] <= d:
            hi.pop()
        hi.append((i, d))
        while lo and lo[0][0] < cut:
            lo.popleft()
        while lo and lo[-1][1] >= d:
            lo.pop()
        lo.append((i, d))
        return g

    def flow(self, seconds: int) -> float:
        """Order flow over the last `seconds`, in units of what is normal at this time of day."""
        p, minute, n = self.profile, max(0, min(389, (self.i - self.offset) // 60)), seconds / 10
        j = self.i - seconds
        total = self.c_ofi[self.i] - (self.c_ofi[j] if j >= 0 else 0.0)
        return (total - n * p.ofi_mean[minute] / self.scale) / (p.ofi_sd[minute] / self.scale * sqrt(n))

    def normal_vol_bps(self) -> float:
        return self.profile.vol_2min_bps[max(0, min(389, (self.i - self.offset) // 60))]

    def move_bps(self, seconds: int) -> float:
        """Price change over the last `seconds`, in bps."""
        j = max(self.i - seconds, self.first)
        return (self.mid[self.i] / self.mid[j] - 1) * 1e4
