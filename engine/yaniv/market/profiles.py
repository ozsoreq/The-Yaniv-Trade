"""What is normal for each stock at each minute of the day.

A day summary holds 390 rows of per-minute statistics. A profile is the average of the summaries
of earlier days, so a replayed day never sees its own future.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

MINUTES = 390
FIELDS = ("volume", "spread_bps", "var_2min", "ofi_mean", "ofi_var", "vwap_dist", "price")
MIN_DAYS = 5
MAX_DAYS = 20


@dataclass
class Profile:
    """390 values per field, as plain lists for fast lookup in the per-second loop."""

    days: int
    volume: list[float]  # shares per minute
    spread_bps: list[float]
    vol_2min_bps: list[float]
    ofi_mean: list[float]  # 10-second order flow
    ofi_sd: list[float]
    vwap_dist_bps: list[float]  # typical distance from VWAP
    price: float = 0.0  # what `volume` and the flow values were measured at; a stock split changes it

    @property
    def usable(self) -> bool:
        return self.days >= MIN_DAYS

    def rows(self) -> list[dict]:
        return [
            {"minute": m, "volume": self.volume[m], "spread_bps": self.spread_bps[m],
             "vol_2min_bps": self.vol_2min_bps[m], "ofi_mean": self.ofi_mean[m], "ofi_sd": self.ofi_sd[m],
             "vwap_dist_bps": self.vwap_dist_bps[m], "price": self.price}
            for m in range(MINUTES)
        ]

    def to_dict(self) -> dict:
        def r(xs: list[float]) -> list[float]:
            return [round(x, 4) for x in xs]

        return {"days": self.days, "volume": r(self.volume), "spread_bps": r(self.spread_bps),
                "vol_2min_bps": r(self.vol_2min_bps), "ofi_mean": r(self.ofi_mean), "ofi_sd": r(self.ofi_sd),
                "vwap_dist_bps": r(self.vwap_dist_bps), "price": round(self.price, 4)}

    @classmethod
    def from_dict(cls, d: dict) -> Profile:
        return cls(**d)

    @classmethod
    def from_rows(cls, days: int, rows: Sequence[dict]) -> Profile:
        rows = sorted(rows, key=lambda r: r["minute"])
        return cls(days, *([r[k] for r in rows] for k in
                           ("volume", "spread_bps", "vol_2min_bps", "ofi_mean", "ofi_sd", "vwap_dist_bps")),
                   price=rows[0].get("price") or 0.0)


def summarize_day(cols: dict[str, np.ndarray]) -> np.ndarray:
    """Per-minute statistics of one stock-day. `cols` are bars_1s columns with `t` = seconds since the open.

    Returns an array of shape (390, len(FIELDS)), NaN where the day has no data.
    """
    out = np.full((MINUTES, len(FIELDS)), np.nan)
    t = cols["t"].astype(np.int64)
    keep = (t >= 0) & (t < MINUTES * 60)
    if keep.sum() < 600:
        return out
    c = {k: v[keep] for k, v in cols.items()}
    t = t[keep]
    n = int(t[-1]) + 1

    # Dense per-second arrays with quotes carried forward across missing seconds
    idx = np.searchsorted(t, np.arange(n), side="right") - 1
    first = np.argmax(idx >= 0)
    idx = np.maximum(idx, 0)
    present = np.zeros(n, bool)
    present[t] = True
    mid = ((c["bid"] + c["ask"]) / 2)[idx]
    spread = ((c["ask"] - c["bid"]) / ((c["bid"] + c["ask"]) / 2) * 1e4)[idx]
    vol, pv, ofi = (np.where(present, c[k][idx], 0.0) for k in ("v", "pv", "ofi"))

    r5 = np.zeros(n)
    r5[5:] = mid[5:] / mid[:-5] - 1
    cum = np.concatenate([[0.0], np.cumsum(ofi)])
    ofi10 = cum[1:] - cum[np.maximum(np.arange(n) - 9, 0)]
    cv = np.cumsum(vol)
    vwap = np.where(cv > 0, np.cumsum(pv) / np.maximum(cv, 1), mid)
    dist = np.abs(mid / vwap - 1) * 1e4

    minute = np.arange(n) // 60
    for m in range(minute[first], minute[-1] + 1):
        a, b = max(m * 60, first), min((m + 1) * 60, n)
        if b - a < 30:
            continue
        out[m] = (vol[a:b].sum(), np.median(spread[a:b]), np.mean(r5[a:b] ** 2) * 24,
                  ofi10[a:b].mean(), ofi10[a:b].var(), np.median(dist[a:b]), np.median(mid[a:b]))
    return out


def _smooth(x: np.ndarray, w: int = 5) -> np.ndarray:
    """Centered moving average that ignores gaps."""
    ok = ~np.isnan(x)
    k = np.ones(2 * w + 1)
    num = np.convolve(np.where(ok, x, 0.0), k, "same")
    den = np.convolve(ok.astype(float), k, "same")
    with np.errstate(invalid="ignore", divide="ignore"):
        y = num / den
    if np.isnan(y).any():
        good = np.flatnonzero(~np.isnan(y))
        y = np.interp(np.arange(len(y)), good, y[good]) if len(good) else np.zeros(len(y))
    return y


def build_profile(summaries: Sequence[np.ndarray]) -> Profile:
    """Combine day summaries, oldest first. Only the last MAX_DAYS usable days count.

    Shares are first turned into shares of the latest day's price, so days before a stock split still compare.
    """
    good = [s for s in summaries if not np.isnan(s).all()][-MAX_DAYS:]
    if not good:
        z = [0.0] * MINUTES
        return Profile(0, z, z, z, z, z, z)
    a = np.stack(good)
    price = float(np.nanmedian(a[-1, :, 6]))
    scale = np.nanmedian(a[:, :, 6], axis=1)[:, None] / price
    a[:, :, 0] *= scale
    a[:, :, 3] *= scale
    a[:, :, 4] *= scale**2
    with np.errstate(all="ignore"):
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            med = np.nanmedian(a, axis=0)
            mean = np.nanmean(a, axis=0)
            ofi_var = np.nanmean(a[:, :, 4] + (a[:, :, 3] - mean[:, 3]) ** 2, axis=0)
    return Profile(
        len(good),
        volume=np.maximum(_smooth(med[:, 0]), 1.0).tolist(),
        spread_bps=np.maximum(_smooth(med[:, 1]), 0.01).tolist(),
        vol_2min_bps=np.maximum(np.sqrt(_smooth(med[:, 2])) * 1e4, 0.5).tolist(),
        ofi_mean=_smooth(mean[:, 3]).tolist(),
        ofi_sd=np.maximum(np.sqrt(_smooth(ofi_var)), 1.0).tolist(),
        vwap_dist_bps=np.maximum(_smooth(med[:, 5]), 1.0).tolist(),
        price=price,
    )
