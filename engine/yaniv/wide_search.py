"""Would holding longer, learning from many stocks, and guessing size and direction apart make better trades?

    python -m yaniv.wide_search <folder>

It uses five-minute prices of a few hundred large US stocks. Every half hour from 10:00 to 15:00 in New York, each way
of choosing buys two of the stocks that the engine trades, holds them for a set time, and pays the usual costs. The
ways differ in one thing at a time:

- first:  one model, that learned only from the stocks that are traded
- many:   the same model, learned from all stocks
- two:    learned from all stocks, and one model guesses how far the price moves, another which way

Models only ever learn from days before the ones they are judged on. The stocks were picked today, so all of them did
well enough to still be large. That flatters every way of buying, so buying at any moment is measured next to it.

At the end, `micro_search` tries small trades with fixed rules in all of the stocks. Next to those stands the model that
learned from all stocks, when it may also pick from all of them.
"""

from __future__ import annotations

import json
import os
import sys
import warnings
from collections import deque
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from .backtest.runner import t_value
from .clock import previous_trading_day, session

VERSION = 2  # change it when a result of before no longer compares
FEWEST_DAYS = 80  # with fewer there is too little to learn from and to judge
SURE_DAYS = 40  # judged days before a verdict
NEEDED_T = 3.0  # twelve ways are compared, so one of them always looks good by luck
FIELDS = ("o", "h", "l", "c", "v", "vw")
BARS = 78  # of five minutes, in a day
FIRST, EVERY, LAST = 5, 6, 65  # decisions are made when these bars end: every half hour from 10:00 to 15:00
SLOTS = tuple(range(FIRST, LAST + 1, EVERY))
OUT = BARS - 2  # everything is sold by 15:55
HOLDS = {"30": 6, "60": 12, "120": 24, "close": None}  # minutes: bars
USUAL_DAYS = 20
WARM_DAYS = 10
BLOCKS = 5
JUDGED = 0.5  # the newer half of the days
PICKS = 2  # trades at each decision
MOST_ROWS = 500_000  # to learn from at once. A small server has 2 GB for everything
SPLIT = 0.25  # a larger jump overnight is a stock split or an error
FAR = 4.0
ROUNDS = 120
SHAPE = {"max_depth": 4, "eta": 0.05, "min_child_weight": 200, "subsample": 0.7, "lambda": 20.0, "objective": "reg:squarederror",
         "base_score": 0.0, "tree_method": "hist", "max_bin": 64, "seed": 7, "nthread": 2}
WAYS = ("first", "many", "two")
FROM_ALL = ("60", "close")
FACTS = ("move_5", "move_30", "move_60", "since_open", "against_market", "from_average", "market_30", "market_since_open", "market_wild", "share_rising",
         "jump", "jump_size", "market_jump", "range_so_far", "volume_so_far", "volume_30", "wild_30", "above_yesterday", "below_yesterday",
         "yesterday", "week", "month", "time", "usual_move")


def read_day(folder: Path, day: str) -> np.ndarray:
    with np.load(folder / f"{day}.npz") as z:
        return z["x"]


class Usual:
    """What is normal for each stock, from the days before."""

    def __init__(self, past: list[dict[str, np.ndarray]]):
        def mean(k: str) -> np.ndarray:
            return np.nanmean([d[k] for d in past], axis=0)
        square = mean("square")
        near = np.nanmean([np.roll(square, k, 1) for k in (-1, 0, 1)], axis=0)
        near[:, :2] = square[:, :2]  # the wild first minutes stay by themselves
        near[:, -1] = square[:, -1]
        self.square, self.volume, self.range = near, mean("volume"), mean("range")
        self.day = np.sqrt(np.nansum(near, axis=1))
        self.sure = np.isfinite([d["last"] for d in past]).sum(0) >= WARM_DAYS


def of_day(x: np.ndarray) -> dict[str, np.ndarray]:
    o, h, low, c, v, vw = (x[:, :, k] for k in range(len(FIELDS)))
    volume = np.nancumsum(v, axis=1)
    step = np.log(c / np.concatenate([o[:, :1], c[:, :-1]], axis=1)) * 1e4
    high, lowest = np.fmax.accumulate(h, 1), np.fmin.accumulate(low, 1)
    return {"open": o, "close": c, "square": step**2, "volume": volume, "range": (high / lowest - 1) * 1e4, "average": np.nancumsum(vw * v, axis=1) / np.where(volume > 0, volume, np.nan),
            "first": o[:, 0], "last": c[:, -1], "high": high[:, -1], "low": lowest[:, -1]}


def facts(t: dict[str, np.ndarray], u: Usual, past: list[dict[str, np.ndarray]], near: bool, market: int, k: int) -> np.ndarray:
    """What is known about every stock when bar `k` ends."""
    p, day = t["close"][:, k], u.day

    def move(n: int) -> np.ndarray:
        before = t["close"][:, k - n] if k >= n else t["first"]
        return np.log(p / before) * 1e4 / np.sqrt(np.nansum(u.square[:, max(0, k - n + 1):k + 1], axis=1))
    y = past[-1]
    jump = np.log(t["first"] / y["last"]) * 1e4
    whole = near & (np.abs(jump) < SPLIT * 1e4)
    jump = np.where(whole, jump, np.nan) / day
    since = np.log(p / t["first"]) * 1e4 / day
    wild = np.sqrt(np.nansum(t["square"][:, k - 5:k + 1], axis=1) / np.nansum(u.square[:, k - 5:k + 1], axis=1))
    last_v, usual_v = t["volume"][:, k] - t["volume"][:, k - 5], u.volume[:, k] - u.volume[:, k - 5]
    m30 = move(6)
    n = len(p)

    def back(days: int) -> np.ndarray:
        if len(past) < days:
            return np.full(n, np.nan)
        r = np.log(y["last"] / past[-days]["first"]) * 1e4
        return np.where(np.abs(r) < 6e3, r, np.nan) / (day * days**0.5)
    return np.stack([
        move(1), m30, move(12), since, since - since[market], np.log(p / t["average"][:, k]) * 1e4 / day,
        np.full(n, m30[market]), np.full(n, since[market]), np.full(n, wild[market]), np.full(n, np.nanmean(np.where(np.isfinite(since), since > 0, np.nan))),
        jump, np.abs(jump), np.full(n, jump[market]), t["range"][:, k] / u.range[:, k], t["volume"][:, k] / u.volume[:, k], last_v / usual_v, wild,
        np.where(whole, np.log(p / y["high"]), np.nan) * 1e4 / day, np.where(whole, np.log(p / y["low"]), np.nan) * 1e4 / day,
        np.log(y["last"] / y["first"]) * 1e4 / day, back(5), back(20), np.full(n, k), np.log(day),
    ], axis=1).astype(np.float32)


def table(job: dict[str, Any], say: Any = lambda **_: None) -> dict[str, np.ndarray]:
    """One row for each decision, stock and day: what was known, and how the price moved over each holding time."""
    folder, days = Path(job["prices"]), job["days"]
    market = job["symbols"].index("SPY")
    past: deque[dict[str, np.ndarray]] = deque(maxlen=USUAL_DAYS)
    out: dict[str, list[np.ndarray]] = {k: [] for k in ("x", "day", "slot", "stock", "move", "scale")}
    before: date | None = None
    for n, name in enumerate(days):
        d = date.fromisoformat(name)
        t = of_day(read_day(folder, name))
        s = session(d)
        if s.is_early_close:
            continue  # a half day has too little time to hold anything
        if len(past) >= WARM_DAYS:
            u = Usual(list(past))
            for at, k in enumerate(SLOTS):
                x = facts(t, u, list(past), before == previous_trading_day(d), market, k)
                into = t["open"][:, k + 1]
                ends = [k + 1 + h if h else None for h in HOLDS.values()]
                move = np.stack([np.log((t["close"][:, OUT] if e is None or e > OUT else t["open"][:, e]) / into) * 1e4 if e is None or e <= OUT else np.full(len(into), np.nan) for e in ends], axis=1)
                scale = np.stack([np.sqrt(np.nansum(u.square[:, k + 1:min(OUT + 1, e or OUT + 1)], axis=1)) for e in ends], axis=1)
                good = u.sure & (u.day > 0) & np.isfinite(move[:, -1]) & np.isfinite(x[:, 3])
                good[[i for i, sym in enumerate(job["symbols"]) if sym in job["guides"]]] = False
                i = np.flatnonzero(good)
                for key, v in (("x", x[i]), ("day", np.full(len(i), n)), ("slot", np.full(len(i), at)), ("stock", i), ("move", move[i]), ("scale", scale[i])):
                    out[key].append(v.astype(np.float32 if key in ("x", "move", "scale") else np.int32))
        past.append(t)
        before = d
        if n % 10 == 9:
            say(step="Reading prices of many stocks", done=n + 1, total=3 * len(days), left=0)
    return {k: np.concatenate(v) if v else np.zeros((0, len(FACTS) if k == "x" else len(HOLDS)) if k in ("x", "move", "scale") else 0) for k, v in out.items()}


def guess(t: dict[str, np.ndarray], ours: np.ndarray, rest: np.ndarray, test: np.ndarray) -> dict[str, np.ndarray]:
    """What each way expects, in bps, for the rows in `test`, after learning from the rows in `rest`."""
    import xgboost as xgb

    found: dict[str, np.ndarray] = {w: np.full((len(test), len(HOLDS)), np.nan) for w in (*WAYS, "size", "way")}
    ask = xgb.DMatrix(t["x"][test])
    for pool in ("first", "many"):
        rows = rest[ours[rest]] if pool == "first" else rest[:: -(-len(rest) // MOST_ROWS)]
        x = xgb.QuantileDMatrix(t["x"][rows], max_bin=SHAPE["max_bin"], nthread=SHAPE["nthread"])

        def learn(y: np.ndarray, x: Any = x) -> np.ndarray:
            ok = np.isfinite(y)
            middle = float(y[ok].mean())
            x.set_label(np.where(ok, y - middle, 0))
            x.set_weight(ok.astype(np.float32))
            shape = {**SHAPE, "min_child_weight": max(20, min(SHAPE["min_child_weight"], len(y) // 200))}
            return middle + xgb.train(shape, x, ROUNDS).predict(ask)
        for h in range(len(HOLDS)):
            move, scale, ahead = t["move"][rows, h], t["scale"][rows, h], t["scale"][test, h]
            with np.errstate(divide="ignore", invalid="ignore"):
                y = np.clip(move / scale, -FAR, FAR)
            found[pool][:, h] = learn(y) * ahead
            if pool == "many":
                size, way = learn(np.abs(y)), learn(np.where(np.isfinite(y), np.sign(y), np.nan))
                found["size"][:, h], found["way"][:, h] = size * ahead, way
                found["two"][:, h] = np.maximum(size, 0) * way * ahead
    return found


def match(a: np.ndarray, b: np.ndarray) -> float:
    ok = np.isfinite(a) & np.isfinite(b)
    return round(float(np.corrcoef(a[ok], b[ok])[0, 1]), 4) if ok.sum() > 2 and a[ok].std() > 0 and b[ok].std() > 0 else 0.0


def judge(t: dict[str, np.ndarray], job: dict[str, Any], say: Any = lambda **_: None) -> dict[str, Any]:
    days = np.unique(t["day"])
    judged = days[int(len(days) * (1 - JUDGED)):]
    traded = np.array([s in job["traded"] for s in job["symbols"]])
    ours = traded[t["stock"]]
    rows, got, liked = [], [], []
    for n, part in enumerate(np.array_split(judged, BLOCKS)):
        test = np.flatnonzero((t["day"] >= part[0]) & (t["day"] <= part[-1]))
        rows.append(test)
        g = guess(t, ours, np.flatnonzero(t["day"] < part[0]), test)
        liked.append(g["many"].astype(np.float32))
        got.append({k: x[ours[test]] for k, x in g.items()})
        say(step="Learning from older days and checking on newer ones", done=BLOCKS + (n + 1) * 2, total=3 * BLOCKS, left=0)
    at = np.concatenate(rows)
    costs = np.array([job["costs"][s] for s in job["symbols"]])
    out: dict[str, Any] = {"judged": [int(judged[0]), int(judged[-1]), len(judged)], "from_all": from_all(t, at, np.concatenate(liked), costs, judged.tolist()), "holds": {}}
    at, g = at[ours[at]], {k: np.concatenate([x[k] for x in got]) for k in got[0]}
    day, when = t["day"][at], t["day"][at] * len(SLOTS) + t["slot"][at]
    cost = costs[t["stock"][at]]
    base: dict[int, float] | None = None
    for h, hold in enumerate(HOLDS):
        move = t["move"][at, h]
        ok = np.isfinite(move)
        net = move - cost
        usual = _by_day(day[ok], net[ok])
        ways: dict[str, Any] = {}
        for w in WAYS:
            worth = np.where(ok, g[w][:, h] - cost, -np.inf)
            best = best_of(worth, when, ok)
            mine = _by_day(day[best], net[best])
            base = base or mine
            pays = best[worth[best] > 0]
            shared = [d for d in mine if d in base]
            score, over = t_value(list(mine.values())), t_value([mine[d] - usual[d] for d in mine])
            better = t_value([mine[d] - base[d] for d in shared]) if mine is not base else 0.0
            made = float(net[best].mean())
            ways[w] = {
                "net_bps": round(made, 2), "gross_bps": round(float(move[best].mean()), 2), "right": round(float((net[best] > 0).mean()), 4), "trades": len(best), "score": score, "over_any": over, "better": better,
                "sure": {"trades": len(pays), "net_bps": round(float(net[pays].mean()), 2) if len(pays) else None},  # only those that it expected to pay for themselves
                "verdict": "early" if len(judged) < SURE_DAYS else "pays" if made > 0 and score >= NEEDED_T and over >= NEEDED_T else "better" if better >= NEEDED_T else "no",
            }
        out["holds"][hold] = {"ways": ways, "any_bps": round(float(net[ok].mean()), 2), "moves_bps": round(float(np.abs(move[ok]).mean()), 1),
                              "size_match": match(g["size"][:, h], np.abs(move)), "way_match": match(g["way"][:, h], np.sign(move))}
    out["cost_bps"] = round(float(cost.mean()), 2)
    return out


def best_of(worth: np.ndarray, when: np.ndarray, ok: np.ndarray) -> np.ndarray:
    """The rows of the trades that are worth most at each moment."""
    order = np.lexsort((-worth, when))
    first = np.r_[True, np.diff(when[order]) != 0]
    place = np.arange(len(order)) - np.maximum.accumulate(np.where(first, np.arange(len(order)), 0))
    return order[(place < PICKS) & ok[order]]


def from_all(t: dict[str, np.ndarray], at: np.ndarray, guessed: np.ndarray, costs: np.ndarray, judged: list[int]) -> dict[str, Any]:
    """The same model, but it picks from all stocks. More to choose from means more extreme cases."""
    from .micro_search import told

    day, when, cost = t["day"][at], t["day"][at] * len(SLOTS) + t["slot"][at], costs[t["stock"][at]]
    out = {}
    for hold in FROM_ALL:
        h = list(HOLDS).index(hold)
        move = t["move"][at, h]
        ok = np.isfinite(move)
        best = best_of(np.where(ok, guessed[:, h] - cost, -np.inf), when, ok)
        moments, where = np.unique(when[ok], return_inverse=True)
        usual = np.bincount(where, move[ok]) / np.bincount(where)
        bars = np.array([HOLDS[hold] or OUT - SLOTS[s] for s in t["slot"][at][best]])
        out[f"learned_{hold}"] = told(np.stack([day[best], move[best], move[best] - cost[best], usual[np.searchsorted(moments, when[best])], bars], axis=1).astype(float), judged)
    return out


def _by_day(day: np.ndarray, x: np.ndarray) -> dict[int, float]:
    days, where = np.unique(day, return_inverse=True)
    return dict(zip(days.tolist(), (np.bincount(where, x) / np.bincount(where)).tolist(), strict=True))


def study(job: dict[str, Any], say: Any = lambda **_: None) -> dict[str, Any]:
    with warnings.catch_warnings(), np.errstate(all="ignore"):
        warnings.simplefilter("ignore", RuntimeWarning)  # a stock without prices on a day gives empty averages
        t = table(job, say)
        out = judge(t, job, say)
        from .micro_search import measure

        micro = measure(job, say)
    micro["ways"].update(out.pop("from_all"))
    a, b, n = out.pop("judged")
    return {"version": VERSION, "stored": len(job["days"]), "newest": job["days"][-1], "source": job["source"], "stocks": len(job["symbols"]) - len(job["guides"]), "traded": len(job["traded"]),
            "learn_from": job["days"][0], "from": job["days"][a], "to": job["days"][b], "days": n, "needs_days": SURE_DAYS, "needs_score": NEEDED_T, "picks": PICKS, "moments": len(t["day"]), "today": job.get("today"), "micro": micro, **out}


def main() -> None:
    os.nice(10)

    def say(**m: Any) -> None:
        print(json.dumps(m), flush=True)

    say(result=study(json.loads((Path(sys.argv[1]) / "job.json").read_text()), say))


if __name__ == "__main__":
    main()
