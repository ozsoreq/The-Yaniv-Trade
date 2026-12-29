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
from .fit import MIN_SAMPLES
from .model import Weights, tree_input

if TYPE_CHECKING:
    from .fit import Sample

ROUNDS = 100
SHAPE = {"max_depth": 3, "eta": 0.03, "min_child_weight": 100, "subsample": 0.7, "lambda": 20.0,
         "objective": "reg:squarederror", "base_score": 0.0, "tree_method": "hist", "seed": 7, "nthread": 1}


def fit_trees(samples: Iterable[Sample], version: int = 0) -> Weights:
    import xgboost as xgb  # large, and only the learning processes need it

    samples = list(samples)
    trees: dict[str, list[Any]] = {}
    for setup in SETUPS:
        rows = [s for s in samples if s.setup == setup]
        if len(rows) < MIN_SAMPLES:
            continue
        data = xgb.DMatrix(np.array([tree_input(s.symbol, s.x, SYMBOLS) for s in rows]), label=np.array([s.y for s in rows]))
        trees[setup] = plain(xgb.train(SHAPE, data, ROUNDS))
    return Weights({"trees": trees, "symbols": list(SYMBOLS)}, version)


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
