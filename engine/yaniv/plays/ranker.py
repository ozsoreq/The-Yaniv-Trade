"""The model that ranks the most traded stocks every evening by how they may do until the next open.

A recipe says how the model learns. The lab (lab.py) changes recipes and keeps what is better.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import numpy as np

from . import ideas
from .features import LEARN_FROM, UNKNOWN, WRONG, Rows

# Averaging three models that saw different nights was worth more than any other change that was tried before the start
START: dict[str, Any] = {"models": 3, "depth": 6, "speed": [0.05, 200], "leaf": 250, "share": 0.5, "calm": 10, "goal": "next", "memory": None, "stocks": 30, "own": 0.5, "ideas": []}
KNOBS: dict[str, tuple] = {
    "models": (3, 5), "depth": (3, 4, 5, 6, 7, 8), "speed": ([0.1, 100], [0.05, 200], [0.03, 330], [0.05, 120], [0.05, 320]), "leaf": (100, 250, 500, 1000, 2000),
    "share": (0.3, 0.5, 0.7), "calm": (3, 10, 30), "goal": ("next", "week", "both", "ends"), "memory": (None, 6, 4, 3), "stocks": (20, 25, 30, 40),
    "own": (0.0, 0.25, 0.5, 0.75, 1.0),  # how much the own weights of each stock count next to the model (weights.py)
}
ROWS = 400_000  # that each model sees
THREADS = min(4, os.cpu_count() or 1)
BINS = 128
WEEK = 5


def ranked(y: np.ndarray, start: np.ndarray) -> np.ndarray:
    """The place of each stock among those of its night, from -0.5 to 0.5. The best stock matters, not the size of a wild jump."""
    out = np.full(len(y), np.nan, np.float32)
    for a, b in zip(start[:-1], start[1:], strict=True):
        known = np.flatnonzero(np.isfinite(y[a:b]))
        if len(known) > 1:
            place = np.empty(len(known), np.float32)
            place[np.argsort(y[a:b][known], kind="stable")] = np.arange(len(known))
            out[a + known] = place / (len(known) - 1) - 0.5
    return out


def nights(o: np.ndarray, c: np.ndarray) -> np.ndarray:
    """Days × stocks: from this close to the next open. Unknown for the last day, and for prices that must be wrong."""
    y = np.full(c.shape, np.nan, np.float32)
    with np.errstate(all="ignore"):
        y[:-1] = o[1:] / c[:-1] - 1
        y[np.abs(y) > WRONG] = np.nan
    return y


def goal(kind: str, y: np.ndarray, rows: Rows) -> np.ndarray:
    """What the model has to foresee for each row, from the nights as days × stocks."""
    if kind == "both":
        return (goal("next", y, rows) + goal("week", y, rows)) / 2
    if kind == "week":  # the average of the next five nights has less luck in it
        total, count = np.zeros(y.shape, np.float32), np.zeros(y.shape, np.int8)
        for k in range(WEEK):
            part = y[k:]
            ok = np.isfinite(part)
            total[:len(part)] += np.where(ok, part, 0)
            count[:len(part)] += ok
        with np.errstate(all="ignore"):
            y = np.where((count >= 3) & np.isfinite(y), total / count, np.nan)
        return ranked(y[rows.day, rows.stock], rows.start)
    g = ranked(y[rows.day, rows.stock], rows.start)
    return np.sign(g) * (2 * np.abs(g)) ** 3 / 2 if kind == "ends" else g


def ahead(kind: str) -> int:
    """How many nights after its evening a goal needs."""
    return WEEK if kind in ("week", "both") else 1


def matrix(x: np.ndarray, recipe: dict[str, Any]) -> np.ndarray:
    """The ranks, and one more column for each invented idea of the recipe."""
    if not recipe["ideas"]:
        return x
    more = [np.clip((ideas.value(i, x) + 0.5) * 254, 0, 254).astype(np.uint8) for i in recipe["ideas"]]
    return np.column_stack([x, *more])


def fit(rows: Rows, g: np.ndarray, before: int, recipe: dict[str, Any], seed: int = 0) -> list:
    """Learn from the evenings whose nights were over before the close of day `before`."""
    import xgboost as xgb

    a, b = int(rows.start[LEARN_FROM]), int(rows.start[max(LEARN_FROM, before - ahead(recipe["goal"]))])
    known = a + np.flatnonzero(np.isfinite(g[a:b]))
    if len(known) < 1000:
        raise ValueError("too few nights to learn from")
    eta, rounds = recipe["speed"]
    shape = {"eta": eta, "max_depth": recipe["depth"], "min_child_weight": recipe["leaf"], "subsample": 0.5, "colsample_bytree": recipe["share"], "lambda": float(recipe["calm"]),
             "objective": "reg:squarederror", "base_score": 0.0, "tree_method": "hist", "max_bin": BINS, "nthread": THREADS}
    out = []
    for k in range(1, recipe["models"] + 1):
        use = known if len(known) <= ROWS else np.sort(np.random.default_rng(1000 * seed + k).choice(known, ROWS, replace=False))
        old = None if recipe["memory"] is None else 0.5 ** ((before - rows.day[use]) / 252 / recipe["memory"])
        data = xgb.QuantileDMatrix(matrix(rows.x[use], recipe), g[use], weight=old, missing=UNKNOWN, max_bin=BINS, nthread=THREADS)
        out.append(xgb.train({**shape, "seed": k}, data, rounds))
    return out


def score(models: list, x: np.ndarray, recipe: dict[str, Any]) -> np.ndarray:
    m = matrix(x, recipe)
    return np.mean([b.inplace_predict(m, missing=UNKNOWN) for b in models], axis=0).astype(np.float32)


def save(models: list, folder: Path, name: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for k, m in enumerate(models):
        tmp = folder / f"new-{name}-{k}.ubj"
        m.save_model(tmp)
        tmp.replace(folder / f"{name}-{k}.ubj")


def load(folder: Path, name: str, recipe: dict[str, Any]) -> list | None:
    import xgboost as xgb

    out = []
    for k in range(recipe["models"]):
        path = folder / f"{name}-{k}.ubj"
        if not path.exists():
            return None
        m = xgb.Booster({"nthread": THREADS})
        m.load_model(path)
        out.append(m)
    return out


def best(scores: np.ndarray, start: np.ndarray, most: int, allowed: np.ndarray) -> np.ndarray:
    """Days × `most`: the rows with the best scores of each day, best first. -1 where there are too few."""
    out = np.full((len(start) - 1, most), -1, np.int64)
    s = np.where(np.isfinite(scores) & allowed, scores, -np.inf)
    for d, (a, b) in enumerate(zip(start[:-1], start[1:], strict=True)):
        top = np.argsort(-s[a:b], kind="stable")[:most]
        top = top[np.isfinite(s[a + top])]
        out[d, :len(top)] = a + top
    return out


def in_words(recipe: dict[str, Any], before: dict[str, Any]) -> str:
    """What a recipe does differently from another one."""
    said = {"models": "averages {} models", "depth": "asks up to {} questions in a row", "leaf": "needs {} examples for a conclusion", "share": "looks at {:.0%} of the numbers at a time",
            "calm": "holds back with strength {}", "stocks": "buys the {} best stocks"}
    goals = {"next": "learns from the next night", "week": "learns from the next five nights", "both": "learns from the next night and the next five", "ends": "learns most from the best and worst stocks"}
    out = [said[k].format(recipe[k]) for k in said if recipe[k] != before[k]]
    if recipe["speed"] != before["speed"]:
        out.append(f"learns in {recipe['speed'][1]} steps of {recipe['speed'][0]}")
    if recipe["goal"] != before["goal"]:
        out.append(goals[recipe["goal"]])
    if recipe["memory"] != before["memory"]:
        out.append("counts all years the same" if recipe["memory"] is None else f"counts what is {recipe['memory']} years old half")
    if recipe["own"] != before["own"]:
        out.append(f"lets the own weights of each stock count {recipe['own']:.0%} as much as the model" if recipe["own"] else "leaves the own weights of each stock out")
    out += [f"adds the idea “{ideas.in_words(i)}”" for i in recipe["ideas"] if i not in before["ideas"]]
    out += [f"drops the idea “{ideas.in_words(i)}”" for i in before["ideas"] if i not in recipe["ideas"]]
    return ", ".join(out) or "the same"
