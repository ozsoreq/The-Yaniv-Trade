"""Signals that the engine invents itself, and the mark that anything new must pass.

An idea is a small formula of two or three of the numbers in features.py. The lab gives it to the model as one more
number to look at. Most ideas are worthless, and out of many worthless ones some look good by luck. So the mark rises
with everything that was ever tried.
"""

from __future__ import annotations

import math

import numpy as np

from .features import NAMES, UNKNOWN

KINDS = ("both", "sum", "gap", "if_high", "if_low")
HIGH = 0.25
LUCK = 0.5  # on top of what the best of so many worthless ideas is expected to reach
RECENT = 500  # nights in which it must still have worked

Idea = list[str]  # ["one", a], [kind, a, b] or [kind, a, b, c]


def invent(rng: np.random.Generator) -> Idea:
    a, b, c = (NAMES[i] for i in rng.choice(len(NAMES), 3, replace=False))
    kind = KINDS[rng.integers(len(KINDS))]
    return [kind, a, b, c] if kind.startswith("if") and rng.random() < 0.5 else [kind, *sorted((a, b))] if kind in ("both", "sum") else [kind, a, b]


WORDS = {"night": "nights", "day": "days", "all": "nights and days"}
SAID = {
    "year": "the rise of the past year", "swing10": "how wildly it swung for 10 days", "swing60": "how wildly it swung for 60 days", "night_swing10": "swings at night against the day, 10 days",
    "night_swing60": "swings at night against the day, 60 days", "traded": "how much is traded", "busy1": "how busy it was yesterday", "busy5": "how busy the week was", "high20": "how near its 20-day high it is",
    "low20": "how far above its 20-day low it is", "high250": "how near its high of the year it is", "low250": "how far above its low of the year it is", "best_day": "its best day of the last 20",
    "steady60": "how steadily it rose at night for 60 days", "steady250": "how steadily it rose at night for a year", "weekday": "how it did on this weekday",
    "news_age": "how long ago the last unusually busy day was", "news_move": "how it moved on that day",
}


def feature_in_words(feature: str) -> str:
    if feature in SAID:
        return SAID[feature]
    kind = feature.rstrip("0123456789")
    n = int(feature[len(kind):])
    return f"its last {WORDS[kind].split(' ')[0][:-1] if kind != 'all' else '24 hours'}" if n == 1 else f"its last {n} {WORDS[kind]}"


def in_words(idea: Idea) -> str:
    kind, *names = idea
    a, *more = (feature_in_words(n) for n in names)
    if kind == "one":
        return a
    if kind == "both":
        return f"{a}, times {more[0]}"
    if kind == "sum":
        return f"{a} plus {more[0]}"
    if kind == "gap":
        return f"{a} minus {more[0]}"
    what = a if len(more) == 1 else f"{a} minus {more[1]}"
    return f"{what}, only if {more[0]} is {'high' if kind == 'if_high' else 'low'}"


def value(idea: Idea, x: np.ndarray) -> np.ndarray:
    """The formula for each row, from the ranks. What is unknown counts as average."""
    def v(feature: str) -> np.ndarray:
        r = x[:, NAMES.index(feature)]
        return np.where(r == UNKNOWN, 0, r.astype(np.float32) / 254 - 0.5).astype(np.float32)

    kind, a, *more = idea
    if kind == "one":
        return v(a)
    if kind == "both":
        return v(a) * v(more[0]) * 3.5
    if kind == "sum":
        return (v(a) + v(more[0])) * 0.7
    if kind == "gap":
        return (v(a) - v(more[0])) * 0.7
    what = v(a) if len(more) == 1 else (v(a) - v(more[1])) * 0.7
    return what * (v(more[0]) > HIGH if kind == "if_high" else v(more[0]) < -HIGH)


def t_of(s: np.ndarray) -> float:
    """How many times its own noise an average is."""
    s = s[np.isfinite(s)]
    if len(s) < 2 or not (sd := s.std(ddof=1)):
        return 0.0
    return float(s.mean() / sd * math.sqrt(len(s)))


def bar(tried: int) -> float:
    """What an idea must reach after this many were tried."""
    return math.sqrt(2 * math.log(max(tried, 2))) + LUCK


def passes(gain: np.ndarray, tried: int) -> bool:
    """Whether something new was better than what is in use on these days, by more than luck explains, and lately too."""
    return t_of(gain) >= bar(tried) and float(np.nanmean(gain[-RECENT:])) > 0
