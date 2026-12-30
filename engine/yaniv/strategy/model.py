"""The expected-move model: a weighted sum of signals, with separate weights per stock and setup.

    expected move (bps) = 2-minute volatility × (bias + Σ weight × feature)

The coach may replace that sum by small decision trees (trees.py), if they clearly do better.

Features are signed so that positive always means "supports this trade".
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any

from ..market.signals import Signals, SymbolState
from ..universe import STOCKS

FEATURES = ("flow", "buy_share", "momentum", "vs_market", "volume", "stretch")
# What only the trees look at. A weighted sum of this many would mostly fit noise.
MORE = ("flow_60s", "flow_300s", "book", "momentum_10s", "momentum_300s", "market_60s", "market_flow", "peers_60s", "peers_flow", "from_vwap", "volatility", "spread")
INPUTS = FEATURES + MORE
PEERS = {s: tuple(x for x in STOCKS if x != s and STOCKS[x].group == STOCKS[s].group) for s in STOCKS}

# Hand-set starting points. They are guesses until `strategy.fit` replaces them.
STARTING_WEIGHTS: dict[str, dict[str, float]] = {
    "breakout": {"bias": 0.0, "flow": 0.17, "buy_share": 0.30, "momentum": 0.25, "vs_market": 0.15, "volume": 0.10, "stretch": 0.0},
    "pullback": {"bias": 0.0, "flow": 0.17, "buy_share": 0.30, "momentum": 0.05, "vs_market": 0.15, "volume": 0.05, "stretch": 0.25},
    "snapback": {"bias": 0.0, "flow": 0.12, "buy_share": 0.20, "momentum": 0.05, "vs_market": 0.05, "volume": -0.05, "stretch": 0.20},
}


def _clip(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x


def features(g: Signals, side: int, stretch_bps: float) -> tuple[float, ...]:
    vol = g.vol_2min_bps
    return (
        _clip(side * g.flow_10s, -4, 4),
        side * (g.buy_share_30s - 0.5) * 2,
        _clip(side * g.momentum_60s_bps / vol, -3, 3),
        _clip(side * g.vs_market_60s_bps / vol, -3, 3),
        _clip(g.volume_vs_normal - 1, -1, 3),
        _clip(stretch_bps / vol, 0, 4),
    )


def inputs(states: Mapping[str, SymbolState], symbol: str, guide: str, side: int, stretch_bps: float,
           known: Collection[str] | None = None) -> tuple[float, ...]:
    """Everything the trees look at: the features, longer spans, the waiting orders, the market and similar stocks.

    `known` are the stocks that the model was trained with. Others are not taken as similar ones, as in its training."""
    st, market = states[symbol], states[guide]
    g, s, vol = st.sig, st.sec, st.sig.vol_2min_bps
    others = [p for x in PEERS[symbol] if (known is None or x in known) and (p := states.get(x)) and p.usable and p.i >= 0] or ([market] if market.usable and market.i >= 0 else [])
    market_move = market.sig.momentum_60s_bps / market.sig.vol_2min_bps if market.usable and market.i >= 0 else 0.0
    market_flow = market.flow(60) if market.usable and market.i >= 0 else 0.0
    n = len(others) or 1
    waiting = s.bsz + s.asz
    return (
        *features(g, side, stretch_bps),
        _clip(side * st.flow(60), -4, 4),
        _clip(side * st.flow(300), -4, 4),
        side * (s.bsz - s.asz) / waiting if waiting > 0 else 0.0,
        _clip(side * g.momentum_10s_bps / vol, -2, 2),
        _clip(side * st.move_bps(300) / vol, -5, 5),
        _clip(side * market_move, -3, 3),
        _clip(side * market_flow, -4, 4),
        _clip(side * sum(p.sig.momentum_60s_bps / p.sig.vol_2min_bps for p in others) / n, -3, 3),
        _clip(side * sum(p.flow(60) for p in others) / n, -4, 4),
        _clip(side * g.vwap_bps / vol, -10, 10),
        _clip(vol / st.normal_vol_bps() - 1, -1, 3),
        _clip(g.spread_bps / vol, 0, 2),
    )


def tree_input(symbol: str, x: tuple[float, ...], symbols: Sequence[str]) -> tuple[float, ...]:
    """One row for the trees: the inputs, and which stock it is."""
    return (*x, *(1.0 if s == symbol else 0.0 for s in symbols))


def family(table: dict[str, Any]) -> str:
    return "trees" if "trees" in table else "ridge"


class Weights:
    """A versioned model: weights, or trees. Missing stock/setup pairs cannot trade that setup."""

    def __init__(self, table: dict[str, Any], version: int = 0, kind: str = "fitted"):
        self.table = table
        self.version = version
        self.kind = kind
        self._trees: dict[str, list[Any]] | None = table.get("trees")
        self._n = table.get("inputs", len(FEATURES)) if self._trees is not None else len(FEATURES)  # older trees knew only the features
        self._flat = {} if self._trees is not None else {
            (sym, setup): (w["bias"], *(w[f] for f in FEATURES))
            for sym, setups in table.items() for setup, w in setups.items()
        }

    @classmethod
    def starting(cls, symbols: tuple[str, ...]) -> Weights:
        return cls({s: {k: dict(v) for k, v in STARTING_WEIGHTS.items()} for s in symbols}, 0, "starting")

    @property
    def symbols(self) -> Collection[str]:
        """The stocks that this model was made for."""
        return self.table["symbols"] if self._trees is not None else self.table

    def has(self, symbol: str, setup: str) -> bool:
        if self._trees is not None:
            return setup in self._trees and symbol in self.table["symbols"]
        return (symbol, setup) in self._flat

    def expected_bps(self, symbol: str, setup: str, x: tuple[float, ...], vol_bps: float) -> float:
        if self._trees is not None:
            row, total = tree_input(symbol, x[:self._n], self.table["symbols"]), 0.0
            for n in self._trees[setup]:
                while type(n) is list:
                    n = n[2] if row[n[0]] < n[1] else n[3]
                total += n
            return total * vol_bps
        w = self._flat[(symbol, setup)]
        s = w[0]
        for a, b in zip(w[1:], x[:self._n], strict=True):
            s += a * b
        return s * vol_bps
