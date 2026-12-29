"""The challenger to the weighted sum: a small XGBoost model per setup.

Trees can learn that a signal only counts together with another one, which a weighted sum cannot. They also learn
noise more easily, so they are kept small and slow to learn. One model serves all stocks. It may treat a stock
differently, but only on 100 or more of that stock's own signals.

XGBoost is only used to learn. The finished trees are stored as plain lists, which `model.Weights` reads itself, so
trading does not depend on the library: a tree is a number, or [input, limit, tree if below, tree if not].
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

import numpy as np

from ..universe import SETUPS, SYMBOLS
from .fit import HOLDS_S, KEYS, MIN_SAMPLES, MOMENT
from .model import FEATURES, INPUTS, Weights, tree_input

if TYPE_CHECKING:
    from .fit import Sample

ROUNDS = 100
SHAPE = {"max_depth": 3, "eta": 0.03, "min_child_weight": 100, "subsample": 0.7, "lambda": 20.0,
         "objective": "reg:squarederror", "base_score": 0.0, "tree_method": "hist", "seed": 7, "nthread": 1}
# With what follows any moment learned first, a setup only needs a short addition. Tried on invented signals as weak as real ones.
BASE_SHAPE = {**SHAPE, "min_child_weight": 1000}
BASE_ROUNDS = 200
EXTRA_ROUNDS = 40


def fit_trees(samples: Iterable[Sample], version: int = 0) -> Weights:
    samples = list(samples)
    trees: dict[str, list[Any]] = {}
    n = len(samples[0].x) if samples else len(INPUTS)
    for setup in SETUPS:
        rows = [s for s in samples if s.setup == setup]
        if len(rows) >= MIN_SAMPLES:
            trees[setup] = plain(_grow(np.array([tree_input(s.symbol, s.x, SYMBOLS) for s in rows]), np.array([s.y for s in rows]), SHAPE, ROUNDS))
    return Weights({"trees": trees, "symbols": list(SYMBOLS), "inputs": n}, version)


def fit_rows(rows: np.ndarray, hold: int, wide: bool) -> Weights:
    """Trees from `fit.collect_rows` that look HOLDS_S[hold] ahead.

    The wide kind first learns from every stock at every minute what usually follows, with all inputs. On top of that it
    learns what is different when a setup is there. The other kind only knows the features and the setups.
    """
    rows = rows[np.isfinite(rows[:, len(KEYS) + hold])]
    n = len(INPUTS) if wide else len(FEATURES)
    who = rows[:, 1].astype(int)
    x = np.hstack([rows[:, len(KEYS) + len(HOLDS_S):][:, :n], np.eye(len(SYMBOLS), dtype=np.float32)[who]])
    y, setups = rows[:, len(KEYS) + hold], rows[:, 0]
    base: list[Any] = []
    usual = np.zeros(0)
    if wide and (at := setups == MOMENT).sum() >= 10 * MIN_SAMPLES:
        booster = _grow(x[at], y[at], BASE_SHAPE, BASE_ROUNDS)
        base, usual = plain(booster), _expect(booster, x)
    trees = {}
    for k, setup in enumerate(SETUPS):
        at = setups == k
        if at.sum() >= MIN_SAMPLES:
            trees[setup] = base + plain(_grow(x[at], y[at], SHAPE, EXTRA_ROUNDS if base else ROUNDS, usual[at] if base else None))
    return Weights({"trees": trees, "symbols": list(SYMBOLS), "inputs": n})


def _grow(x: np.ndarray, y: np.ndarray, shape: dict[str, Any], rounds: int, before: np.ndarray | None = None) -> Any:
    import xgboost as xgb  # large, and only the learning processes need it

    return xgb.train(shape, xgb.DMatrix(x, label=y, base_margin=before), rounds)


def _expect(booster: Any, x: np.ndarray) -> np.ndarray:
    import xgboost as xgb

    return booster.predict(xgb.DMatrix(x))


def plain(booster: Any) -> list[Any]:
    model = json.loads(booster.save_raw("json"))["learner"]["gradient_booster"]["model"]

    def node(t: dict[str, Any], i: int) -> Any:
        left, value = t["left_children"][i], np.float32(t["split_conditions"][i])
        if left < 0:
            return float(value)
        # XGBoost compares in single precision. Halfway to the number below gives the same answer in double precision
        limit = (float(value) + float(np.nextafter(value, np.float32(-np.inf)))) / 2
        return [t["split_indices"][i], limit, node(t, left), node(t, t["right_children"][i])]
    return [node(t, 0) for t in model["trees"]]
