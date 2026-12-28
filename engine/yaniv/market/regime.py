"""Step 2b: is the whole market trending, moving sideways, or too wild to trade?"""

from __future__ import annotations

from math import sqrt

from .signals import SymbolState

UP, DOWN, SIDEWAYS, WILD, UNKNOWN = "trend_up", "trend_down", "sideways", "too_wild", "unknown"
LOOKBACK = 600
WILD_RATIO = 2.5
WARMUP = 300
MAX_SILENT_S = 10  # older index prices say nothing about the market now


class MarketMode:
    """Reads two index funds. Both must agree before the market counts as trending."""

    def __init__(self, guides: tuple[str, str], strength: float = 0.8):
        self.guides = guides
        self.strength = strength
        self.mode = UNKNOWN

    def update(self, states: dict[str, SymbolState], i: int) -> str:
        """`i` is the current second of the session."""
        a, b = (states.get(g) for g in self.guides)
        if a is None or b is None or not all(s.usable and s.warm(WARMUP) and i - s.i + s.sec.age <= MAX_SILENT_S for s in (a, b)):
            self.mode = UNKNOWN
            return self.mode
        scores = []
        for s in (a, b):
            minute = max(0, min(389, (s.i - s.offset) // 60))
            normal = s.profile.vol_2min_bps[minute]
            if s.sig.vol_2min_bps > WILD_RATIO * normal or abs(s.move_bps(60)) > 4 * normal:
                self.mode = WILD
                return self.mode
            window = min(LOOKBACK, s.i - s.first)
            scores.append((s.move_bps(window) / (normal * sqrt(window / 120)), s.sig.vwap_bps))
        # Once a trend is on, it takes a clearly weaker move to end it, which stops flickering.
        up = self.strength * (0.6 if self.mode == UP else 1.0)
        down = self.strength * (0.6 if self.mode == DOWN else 1.0)
        if all(z > up and d > 0 for z, d in scores):
            self.mode = UP
        elif all(z < -down and d < 0 for z, d in scores):
            self.mode = DOWN
        else:
            self.mode = SIDEWAYS
        return self.mode
