"""The weights of each stock's own, which are learned again every day.

One model ranks all stocks, because a single stock has far too few nights to learn from. But the same signal does not mean
the same for every stock. So next to the model, each stock has weights of its own for all that is known about it. A stock
with few nights behind it stays close to the weights that fit all, and one with many goes its own way.

On eight years the two together foresaw the order of the next morning clearly better than the model alone. With the weights of
another stock it was clearly worse, so they do say something about the stock itself.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import numpy as np

from .features import UNKNOWN, Rows

PULL = 600  # nights of its own that weigh as much as what fits all stocks
ALL_PULL = 300
KNOWN = 2  # a night counts from the second evening after its own, as for the model


def values(x: np.ndarray) -> np.ndarray:
    """The ranks from -0.5 to 0.5. What is unknown counts as average."""
    return np.where(x == UNKNOWN, 0, x.astype(np.float32) / 254 - 0.5).astype(np.float32)


class Weights:
    """Grows night by night."""

    def __init__(self, stocks: int, features: int):
        self.xx = np.zeros((stocks, features, features), np.float32)
        self.xy = np.zeros((stocks, features), np.float32)
        self._all_xx, self._all_xy = np.zeros((features, features)), np.zeros(features)

    def add(self, x: np.ndarray, y: np.ndarray, stock: np.ndarray) -> None:
        """One night: what was known, how it went, and of which stock, each only once."""
        ok = np.isfinite(y)
        x, y, stock = x[ok], y[ok], stock[ok]
        self.xx[stock] += x[:, :, None] * x[:, None, :]
        self.xy[stock] += x * y[:, None]
        self._all_xx += x.T @ x
        self._all_xy += x.T @ y

    def of(self, stock: np.ndarray) -> np.ndarray:
        """Stocks × features: by how much the weights of each differ from those that fit all."""
        eye = np.eye(len(self._all_xy))
        shared = np.linalg.solve(self._all_xx + ALL_PULL * eye, self._all_xy)
        mine = np.linalg.solve(self.xx[stock] + (PULL * eye).astype(np.float32), (self.xy[stock] + (PULL * shared).astype(np.float32))[:, :, None])[:, :, 0]
        return (mine - shared).astype(np.float32)


def learn(rows: Rows, goal: np.ndarray, first: int, seen: np.ndarray, stocks: int, tell: Callable[[float], None] = lambda share: None) -> tuple[np.ndarray, np.ndarray]:
    """For each row from day `first` on, what the own weights of its stock say, with the weights as they were known on that
    evening. `seen` has what was known about these rows then. And the newest weights of all stocks, for the next evening."""
    w = Weights(stocks, rows.x.shape[1])
    base = int(rows.start[first]) if first < len(rows.start) else len(rows.day)
    out = np.zeros(len(rows.day) - base, np.float32)
    days = len(rows.start) - 1

    def night(d: int) -> None:
        a, b = rows.start[d], rows.start[d + 1]
        w.add(values(rows.x[a:b]), goal[a:b], rows.stock[a:b])

    for d in range(days):
        if d >= KNOWN:
            night(d - KNOWN)
        if d >= first:
            a, b = int(rows.start[d]), int(rows.start[d + 1])
            out[a - base:b - base] = (values(seen[a - base:b - base]) * w.of(rows.stock[a:b])).sum(1)
            tell((d - first + 1) / (days - first))
    if days >= KNOWN:
        night(days - KNOWN)
    return out, w.of(np.arange(stocks))


def joined(model: np.ndarray, own: np.ndarray, start: np.ndarray, share: float) -> np.ndarray:
    """What the model says and what the own weights say, each measured by how much it differs between the stocks of an evening."""
    if not share:
        return model
    out = np.empty(len(model), np.float32)
    for a, b in zip(start[:-1].tolist(), start[1:].tolist(), strict=True):
        out[a:b] = _even(model[a:b]) + share * _even(own[a:b])
    return out


def _even(x: np.ndarray) -> np.ndarray:
    return (x - x.mean()) / max(float(x.std()), 1e-9) if len(x) else x


def save(folder: Path, names: np.ndarray, w: np.ndarray, code: str) -> None:
    some = np.flatnonzero(np.abs(w).any(1))
    tmp = folder / "weights.tmp"
    with open(tmp, "wb") as f:
        np.savez_compressed(f, names=names[some], w=w[some], code=code)
    tmp.replace(folder / "weights.npz")


def load(folder: Path, names: np.ndarray, features: int, code: str) -> np.ndarray:
    """Names × features. Nothing of its own for a stock that is new."""
    out = np.zeros((len(names), features), np.float32)
    with np.load(folder / "weights.npz") as z:
        if str(z["code"]) != code:
            raise ValueError("the weights were learned by another version")
        at = {n: i for i, n in enumerate(z["names"].tolist())}
        known = [(i, at[n]) for i, n in enumerate(names.tolist()) if n in at]
        if known:
            i, j = zip(*known, strict=True)
            out[list(i)] = z["w"][list(j)]
    return out
