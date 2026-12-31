"""How much of the money the night strategy may use while the market is wild.

When an index fund swung clearly more in the last 20 days than is usual, a part of the money stays out, so that a crash
costs less. It is not part of what the lab compares, because it is the same for all recipes.
"""

import numpy as np

DAYS = 20  # whose swings say how wild the market is
USUAL_DAYS = 250  # that say what is usual
WILD = 1.25  # × the usual swing. Above it, the share falls as the swing grows


def calm(close: np.ndarray) -> np.ndarray:
    """The share for each evening, from the closes of an index fund up to the day before."""
    c = np.asarray(close, np.float64)
    out, swing = np.ones(len(c)), np.full(len(c), np.nan)
    with np.errstate(all="ignore"):
        moved = np.append(np.nan, c[1:] / c[:-1] - 1)
    for t in range(DAYS + 1, len(c)):
        last = moved[t - DAYS:t]
        swing[t] = np.std(last[np.isfinite(last)]) if np.isfinite(last).sum() > DAYS // 2 else np.nan
        known = swing[max(0, t - USUAL_DAYS + 1):t + 1]
        known = known[np.isfinite(known)]
        if len(known) > DAYS and swing[t] > 0:
            out[t] = min(1.0, WILD * float(np.median(known)) / swing[t])
    return out
