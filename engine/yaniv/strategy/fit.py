"""Fit signal weights on past data.

For every moment a setup's entry conditions were met, we record its features and what the price then
did over the stock's holding time. Moments are collected with looser entry rules than trading uses: with the usual ones
there are only a few a day, too few to learn from, and the model would never see what the rules keep out. A ridge regression turns those samples into weights. Each stock
gets its own weights, pulled toward the all-stock fit when it has few samples; the all-stock fit is
pulled toward zero. With no real signal the expected move therefore ends up near zero and nothing trades.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

import numpy as np

from ..capabilities import quiet, resolve_all
from ..clock import session
from ..market.events import CalendarEvent, active_block, session_blocks
from ..market.profiles import Profile
from ..market.regime import UNKNOWN, WILD
from ..market.signals import SymbolState
from ..model import Sec
from ..risk import ALWAYS_ON
from ..trader import market_key, markets
from ..universe import GUIDES, SETUPS, SYMBOLS
from .model import FEATURES, Weights, features
from .setups import find, instruction_veto

MIN_SAMPLES = 150  # across all stocks, for a setup to be tradable at all
POOL_RIDGE = 50.0
STOCK_RIDGE = 300.0
SPACING_S = 20  # signals closer than this are the same opportunity


@dataclass(slots=True)
class Sample:
    day: date
    symbol: str
    setup: str
    x: tuple[float, ...]
    y: float  # signed move over the holding time, in units of 2-minute volatility


LOOSE = {("breakout", "min_flow"): 0.5, ("breakout", "min_volume"): 0.5, ("pullback", "min_flow"): 0.1, ("pullback", "vwap_bps"): 10}


def loosened(settings: dict) -> dict:
    """The settings with entry conditions that let many more moments through, in any market."""
    out = copy.deepcopy(settings)
    for caps in (out["all"], *out["stocks"].values()):
        for (cap, param), value in LOOSE.items():
            if param in caps.get(cap, {}):
                caps[cap][param] = (max if param == "vwap_bps" else min)(caps[cap][param], value)
        if "market_filter" in caps:
            caps["market_filter"]["enabled"] = False
    return out


def collect_day(day: date, bars: dict[str, dict[int, Sec]], profiles: dict[str, Profile], settings: dict,
                instructions: dict, events: Iterable[CalendarEvent] = ()) -> list[Sample]:
    """All setup signals of one day under the loosened entry rules, for every setup and both directions."""
    s = session(day)
    rules = resolve_all(loosened(settings), instructions)
    blocks = session_blocks(rules, events, day)
    states = {x: SymbolState(x, profiles.get(x), window=int(rules[x].get("breakout", "window_minutes") * 60) if x in rules else 300)
              for x in (*SYMBOLS, *GUIDES)}
    modes = markets(rules)
    found: list[tuple[int, str, str, int, tuple[float, ...], float]] = []
    last: dict[tuple[str, str], int] = {}
    cols = list(bars.items())
    for ts in range(s.open_ts, s.close_ts):
        i = ts - s.open_ts
        for sym, b in cols:
            if ts in b:
                st = states[sym]
                st.update(i, b[ts])
                if st.usable:
                    st.compute()
        for m in modes.values():
            m.update(states, i)
        for sym in SYMBOLS:
            st, r = states[sym], rules[sym]
            guide = states[r.guide]
            if not (st.usable and guide.usable and st.i == i and guide.i >= 0):
                continue
            st.sig.vs_market_60s_bps = st.sig.momentum_60s_bps - guide.sig.momentum_60s_bps
            mode = modes[market_key(r)].mode
            if r.on("market_filter") and mode in (WILD, UNKNOWN) or st.sec.age > ALWAYS_ON.max_price_age_s:
                continue
            if r.on("spread_filter") and st.sig.spread_bps > r.get("spread_filter", "max_bps"):
                continue
            if r.on("quiet_hours") and quiet(r, s.ny_seconds(ts)):
                continue
            hold = int(r.get("time_limit", "seconds"))
            if ts + hold >= s.close_ts - 600:
                continue
            for c in find(st, r, mode, every=True):
                key = (sym, c.setup)
                if i - last.get(key, -SPACING_S) < SPACING_S or active_block(blocks[sym], ts):
                    continue
                if instruction_veto(c, states, r, i / 60):
                    continue
                last[key] = i
                found.append((i + 1, sym, c.setup, c.side, features(st.sig, c.side, c.stretch_bps), st.sig.vol_2min_bps))
    out = []
    for i, sym, setup, side, x, vol in found:
        mids = states[sym].mid
        hold = int(rules[sym].get("time_limit", "seconds"))
        if i + hold < len(mids):
            move = side * (mids[i + hold] / mids[i] - 1) * 1e4 / vol
            out.append(Sample(day, sym, setup, x, max(-4.0, min(4.0, move))))
    return out


def _ridge(x: np.ndarray, y: np.ndarray, lam: float, prior: np.ndarray) -> np.ndarray:
    a = x.T @ x + lam * np.eye(x.shape[1])
    return prior + np.linalg.solve(a, x.T @ (y - x @ prior))


def fit(samples: Iterable[Sample], version: int = 0) -> Weights:
    samples = list(samples)
    table: dict[str, dict[str, dict[str, float]]] = {s: {} for s in SYMBOLS}
    k = len(FEATURES) + 1
    for setup in SETUPS:
        rows = [s for s in samples if s.setup == setup]
        if len(rows) < MIN_SAMPLES:
            continue
        x = np.array([(1.0, *s.x) for s in rows])
        y = np.array([s.y for s in rows])
        pooled = _ridge(x, y, POOL_RIDGE, np.zeros(k))
        who = np.array([s.symbol for s in rows])
        for sym in SYMBOLS:
            m = who == sym
            w = _ridge(x[m], y[m], STOCK_RIDGE, pooled) if m.any() else pooled
            table[sym][setup] = {"bias": float(w[0]), **{f: float(v) for f, v in zip(FEATURES, w[1:], strict=True)}}
    return Weights(table, version)


def fit_like(name: str, samples: Iterable[Sample]) -> Weights:
    """Fit the kind of model that `model.family` names."""
    if name == "trees":
        from .trees import fit_trees

        return fit_trees(samples)
    return fit(samples)


def predictions(samples: Iterable[Sample], weights: Weights) -> list[tuple[float, float]]:
    """What the model expected and what happened."""
    return [(weights.expected_bps(s.symbol, s.setup, s.x, 1.0), s.y) for s in samples if weights.has(s.symbol, s.setup)]


def quality(samples: Iterable[Sample], weights: Weights) -> dict[str, float | int]:
    """How well weights predict samples they were not fitted on."""
    return agreement(predictions(samples, weights))


def agreement(pairs: list[tuple[float, float]]) -> dict[str, float | int]:
    if len(pairs) < 10:
        return {"samples": len(pairs), "correlation": 0.0}
    p, y = np.array(pairs).T
    corr = float(np.corrcoef(p, y)[0, 1]) if p.std() > 0 and y.std() > 0 else 0.0
    return {"samples": len(pairs), "correlation": round(corr, 4)}
