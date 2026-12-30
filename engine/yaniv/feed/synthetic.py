"""Made-up market data, for trying the app and for automated tests without a data account.

It imitates the shape of a trading day: volume that is heavy at the open and close, volatility that
clusters, stocks that follow the index, and order flow that moves with price. It is NOT market data.
Nothing measured on it says anything about whether the strategy makes money, and the gates refuse it.
"""

from __future__ import annotations

import zlib
from datetime import date

import numpy as np

from ..clock import session
from ..model import Sec
from ..universe import ALL_SYMBOLS

# price, daily volatility %, average shares per second, half-spread in cents, follows
_BASE = {
    "SPY": (690, 0.9, 1500, 0.5, None), "QQQ": (640, 1.2, 1100, 0.5, "SPY"), "KBE": (62, 1.4, 250, 0.25, "SPY"),
    "NVDA": (188, 2.6, 5200, 0.5, "QQQ"), "AMD": (214, 3.2, 1500, 1.0, "NVDA"), "TSLA": (452, 3.4, 2600, 2.0, "QQQ"),
    "PLTR": (186, 3.8, 1900, 1.5, "QQQ"), "AAPL": (274, 1.5, 1500, 0.5, "QQQ"), "MSFT": (487, 1.4, 700, 1.5, "QQQ"),
    "GOOGL": (314, 1.9, 900, 1.0, "QQQ"), "AMZN": (232, 1.9, 1100, 0.75, "QQQ"), "META": (662, 2.2, 500, 4.0, "QQQ"),
    "JPM": (322, 1.5, 330, 1.5, "KBE"),
    "AVGO": (393, 2.9, 1000, 2.0, "QQQ"), "MU": (780, 4.2, 1200, 4.0, "NVDA"), "ORCL": (190, 2.8, 900, 1.5, "QQQ"), "NFLX": (72, 1.9, 1700, 0.5, "QQQ"),
    "COIN": (260, 4.4, 450, 4.0, "QQQ"), "HOOD": (96, 4.2, 1300, 1.0, "QQQ"), "LLY": (980, 2.0, 140, 15.0, "SPY"), "XOM": (163, 1.5, 700, 0.5, "SPY"),
    "WMT": (125, 1.3, 800, 0.5, "SPY"), "C": (112, 1.8, 600, 0.5, "KBE"),
}
_BETA = {"QQQ": 1.1, "KBE": 1.0, "NVDA": 1.3, "AMD": 0.6, "TSLA": 1.2, "PLTR": 1.4, "AAPL": 0.8, "MSFT": 0.8,
         "GOOGL": 0.9, "AMZN": 1.0, "META": 1.1, "JPM": 0.7,
         "AVGO": 1.2, "MU": 0.7, "ORCL": 1.0, "NFLX": 0.7, "COIN": 1.3, "HOOD": 1.4, "LLY": 0.5, "XOM": 0.5, "WMT": 0.5, "C": 0.9}


def _u_shape(n: int) -> np.ndarray:
    x = np.linspace(-1, 1, n)
    y = 0.65 + 0.9 * x**4 + 0.5 * np.exp(-(x + 1) * 18)
    return y / y.mean()


def make_day(day: date, seed: int = 7) -> dict[str, list[tuple[int, Sec]]]:
    s = session(day)
    n = s.seconds
    rng = np.random.default_rng([seed, day.toordinal()])
    shape = _u_shape(n)
    day_mood = rng.normal(0, 0.8)
    returns: dict[str, np.ndarray] = {}
    out: dict[str, list[tuple[int, Sec]]] = {}

    def pulses(rate: float, decay: float) -> np.ndarray:
        """Bursts of one-sided pressure that fade over a few minutes."""
        hits = (rng.random(n) < rate) * rng.normal(0, 1, n)
        kernel = np.exp(-np.arange(int(decay * 6)) / decay)
        return np.convolve(hits, kernel)[:n]

    for sym in ("SPY", "QQQ", "KBE", "NVDA", *(x for x in ALL_SYMBOLS if x not in ("SPY", "QQQ", "KBE", "NVDA"))):
        price, vol_day, vps, half_c, follows = _BASE[sym]
        srng = np.random.default_rng([seed, day.toordinal(), zlib.crc32(sym.encode())])
        sigma = vol_day / 100 / np.sqrt(23400) * np.sqrt(shape)
        push = pulses(1 / 700, 45)
        trend = np.repeat(srng.normal(day_mood * 0.4, 1, n // 1800 + 1), 1800)[:n] if follows is None else 0.0
        own = srng.normal(0, 1, n) + 0.75 * push + 0.03 * trend
        if follows:
            base = returns[follows]
            beta = _BETA[sym]
            r = beta * base + sigma * 0.8 * own
        else:
            r = sigma * own
        returns[sym] = r
        drift = 1 + 0.12 * np.sin(day.toordinal() / 40 + zlib.crc32(sym.encode()) % 7)
        mid = price * drift * np.exp(np.cumsum(r))
        activity = shape * srng.lognormal(0, 0.55, n) * (1 + 0.9 * np.abs(push))
        volume = np.maximum(srng.poisson(np.maximum(vps * activity, 0.01)), 0)
        lean = np.tanh(0.5 * r / sigma + 0.8 * push) * 0.5 + srng.normal(0, 0.18, n)
        buys = (volume * np.clip(0.5 + lean / 2, 0, 1)).astype(int)
        depth = np.maximum(100, (srng.lognormal(0, 0.5, (2, n)) * vps * 0.4).astype(int) // 100 * 100)
        ofi = (vps * 0.6 * shape * (0.9 * r / sigma + 0.7 * push + srng.normal(0, 1.4, n))).round()
        half = np.maximum(0.005, np.round(half_c * srng.choice([1, 1, 1, 1.5, 2], n) * (1 + 1.5 * (np.arange(n) < 300))) / 100)
        bid = np.round(mid - half, 2)
        ask = np.maximum(np.round(mid + half, 2), bid + 0.01)
        close = np.where(lean > 0, ask, bid)
        prev = np.concatenate([[close[0]], close[:-1]])
        hi, lo = np.maximum(prev, close), np.minimum(prev, close)
        trades = np.maximum(1, volume // 90)
        rows = zip(prev.tolist(), hi.tolist(), lo.tolist(), close.tolist(), volume.tolist(), trades.tolist(),
                   buys.tolist(), (volume - buys).tolist(), (volume * (hi + lo) / 2).tolist(), bid.tolist(),
                   np.round(ask, 2).tolist(), depth[0].tolist(), depth[1].tolist(), ofi.tolist(), strict=True)
        out[sym] = [(s.open_ts + i, Sec(*row, 0)) for i, row in enumerate(rows)]
    return out
