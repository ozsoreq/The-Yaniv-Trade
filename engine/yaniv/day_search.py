"""Would news and the kind of day help? Measured on past days that a model has not seen.

    python -m yaniv.day_search <folder>

A small model of its own guesses, every ten minutes and for each stock, how the price moves in the next half hour. It
does so three times: with what the trading model sees at that moment (prices, volume and the market), then also with
the kind of day (the jump overnight, yesterday's high and low, the time, how active the day is so far), then also with
counted news. Every day is judged with a model that was not fitted on it. If the added facts are worth something, the
guesses get closer, day after day.

Two things are guessed: how far the price moves, which decides whether a trade can earn back its cost, and which way.
"""

from __future__ import annotations

import json
import os
import sys
from bisect import bisect_right
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from .backtest.runner import t_value
from .clock import previous_trading_day, session
from .market.profiles import MIN_DAYS
from .store.files import BarStore
from .strategy.trees import SHAPE, _expect, _grow
from .universe import SYMBOLS

VERSION = 1  # change it when a result of before no longer compares
FEWEST_DAYS = 6  # to measure anything at all
SURE_DAYS = 40  # before this many, a good or bad result is mostly luck
NEEDED_T = 3.0  # four comparisons are made each time, and again after every new day. On pure noise, 2.5 was reached once in a while
USUAL_DAYS = 20  # what is normal for a stock is the average of up to this many days before
AHEAD = 30  # minutes
EVERY = 10  # minutes
FOLDS = 5
ROUNDS = 100
SEEN_S = 60  # an article counts from a minute after it came out
FEW_STOCKS = 3  # an article about more stocks than this is a list or a market report
PICKED = 0.1  # the share of moments that a model likes best
SPLIT = 0.25  # a larger jump overnight is a stock split or an error
MARKET = "QQQ"
MINUTES = 390
DEALS = ("1.01", "2.01")  # signed or finished a major deal
RESULTS = "2.02"

NOW = ["move_1", "move_5", "market_5", "from_average", "recent_moves", "recent_volume", "usual_move"]
DAY = ["minute", "jump", "jump_size", "since_open", "above_yesterday", "below_yesterday", "range_so_far", "volume_so_far", "market_jump"]
NEWS = ["night_unusual", "night", "since_open_news", "last_hour", "hours_ago", "lists", "deal", "results", "other_filing"]
VERSIONS = {"now": NOW, "day": NOW + DAY, "news": NOW + DAY + NEWS}
BEFORE = {"day": "now", "news": "day"}


class Minutes:
    """One stock on one day, minute by minute. `[m]` is what was known when m + 1 minutes had passed."""

    def __init__(self, c: dict[str, np.ndarray], open_ts: int, n: int):
        at = np.searchsorted(c["ts"], open_ts + 60 * np.arange(1, n + 1), side="left") - 1
        ok = at >= 0

        def cut(x: np.ndarray) -> np.ndarray:
            out = np.full(MINUTES, np.nan)
            out[:n][ok] = x[at[ok]]
            return out
        self.n = n
        self.mid = cut((c["bid"] + c["ask"]) / 2)
        self.volume = cut(np.cumsum(c["v"], dtype=float))
        with np.errstate(divide="ignore", invalid="ignore"):
            self.average = cut(np.cumsum(c["pv"], dtype=float)) / self.volume
            self.step = np.diff(np.log(self.mid), prepend=np.nan) * 1e4
        self.high = np.fmax.accumulate(self.mid)
        self.low = np.fmin.accumulate(self.mid)
        self.first = float(self.mid[ok.argmax()]) if ok.any() else np.nan
        self.last = float(self.mid[n - 1])

    @property
    def range(self) -> np.ndarray:
        return (self.high / self.low - 1) * 1e4


def _mean(xs: list[np.ndarray]) -> np.ndarray:
    x = np.array(xs)
    n = np.isfinite(x).sum(0)
    return np.where(n, np.nansum(x, 0) / np.maximum(n, 1), np.nan)


class Usual:
    """What is normal for a stock, from the days before."""

    def __init__(self, days: list[Minutes]):
        square = _mean([d.step**2 for d in days])
        ok = np.isfinite(square)
        window = np.ones(31)
        self.step = np.sqrt(np.convolve(np.where(ok, square, 0), window, "same") / np.maximum(1, np.convolve(ok, window, "same")))  # in bps a minute
        self.volume = _mean([d.volume for d in days])
        self.range = _mean([d.range for d in days])
        self.day = float(np.sqrt((self.step**2).sum()))


class News:
    """Counts what had come out by a moment, and what is usual."""

    def __init__(self, job: dict[str, Any]):
        self.covered = job["covered"]
        self.about: list[list[int]] = [[] for _ in SYMBOLS]
        self.lists: list[list[int]] = [[] for _ in SYMBOLS]
        self.filed: list[list[tuple[int, str]]] = [[] for _ in SYMBOLS]
        for k, ts, kind, tagged, items in sorted(job["news"], key=lambda r: r[1]):
            if kind == "filing":
                self.filed[k].append((ts + SEEN_S, items))
            else:
                (self.about if tagged <= FEW_STOCKS else self.lists)[k].append(ts + SEEN_S)

    def has(self, kind: str, start: int, end: int) -> bool:
        a, b = self.covered.get(kind) or (0, 0)
        return bool(b) and a <= start and end <= b + 3600

    @staticmethod
    def count(times: list[int], a: int, b: int) -> int:
        return bisect_right(times, b) - bisect_right(times, a)

    def night(self, k: int, d: date) -> int:
        return self.count(self.about[k], session(previous_trading_day(d)).close_ts, session(d).open_ts)

    def usual_night(self, k: int, d: date) -> float | None:
        out = []
        for _ in range(USUAL_DAYS):
            d = previous_trading_day(d)
            if not self.has("article", session(previous_trading_day(d)).close_ts, session(d).open_ts):
                break
            out.append(self.night(k, d))
        return sum(out) / len(out) if len(out) >= MIN_DAYS else None

    def kinds(self, k: int, a: int, b: int) -> tuple[bool, bool, bool]:
        """Whether a deal, results or something else was filed."""
        got = [items.split(",") for ts, items in self.filed[k] if a < ts <= b]
        deal, results = any(x in DEALS for i in got for x in i), any(RESULTS in i for i in got)
        return deal, results, bool(got) and not deal and not results

    def facts(self, k: int, d: date, usual: float | None, ts: int) -> list[float]:
        shut, s = session(previous_trading_day(d)).close_ts, session(d)
        out = [np.nan] * len(NEWS)
        if usual is not None and self.has("article", shut, ts):
            night, about = self.night(k, d), self.about[k]
            newest = bisect_right(about, ts)
            out[:6] = [np.log((night + 1) / (usual + 1)), night, self.count(about, s.open_ts, ts), self.count(about, ts - 3600, ts),
                       min(72.0, (ts - about[newest - 1]) / 3600) if newest else 72.0, np.log1p(self.count(self.lists[k], shut, ts))]
        if self.has("filing", shut, ts):
            out[6:] = [float(x) for x in self.kinds(k, shut, ts)]
        return out


def table(job: dict[str, Any], say: Any = lambda **_: None) -> tuple[dict[str, np.ndarray], list[dict[str, Any]]]:
    """Every moment with what was known, and every stock's day as a whole."""
    store = BarStore(job["root"])
    days = [date.fromisoformat(d) for d in job["days"]]
    news = News(job)
    past: dict[str, list[Minutes]] = {s: [] for s in (*SYMBOLS, MARKET)}
    rows: list[list[float]] = []
    whole: list[dict[str, Any]] = []
    for n, d in enumerate(days):
        s = session(d)
        minutes = (s.close_ts - s.open_ts) // 60
        today = {x: Minutes(store.columns(d, x), s.open_ts, minutes) for x in past}
        if n >= MIN_DAYS:
            yesterday = {x: p[-1] for x, p in past.items()} if days[n - 1] == previous_trading_day(d) else {}
            market, usual_market = today[MARKET], Usual(past[MARKET])
            for k, sym in enumerate(SYMBOLS):
                t = today[sym]
                if not t.first > 0 or sum(p.first > 0 for p in past[sym]) < min(n, MIN_DAYS):
                    continue  # it was added later, and has no prices of this day or too few before it
                u = Usual(past[sym])
                usual_news = news.usual_night(k, d)
                rows += _moments(n, k, d, t, u, yesterday.get(sym), market, usual_market, yesterday.get(MARKET), news, usual_news)
                shut = session(previous_trading_day(d)).close_ts
                whole.append({"range": t.range[minutes - 1] / u.range[minutes - 1], "night": news.night(k, d) if usual_news is not None else None, "usual": usual_news,
                              "kinds": news.kinds(k, shut, s.open_ts) if news.has("filing", shut, s.open_ts) else None, "jump": _jump(t, yesterday.get(sym)) / u.day})
        for x, p in past.items():
            p.append(today[x])
            del p[:-USUAL_DAYS]
        say(step="Reading past days", done=n + 1, total=2 * len(days), left=0)
    x = np.array(rows, dtype=np.float32).reshape(-1, 5 + len(VERSIONS["news"]))
    return {"day": x[:, 0].astype(int), "stock": x[:, 1].astype(int), "move": x[:, 2], "scale": x[:, 3], "news": x[:, 4] > 0, "x": x[:, 5:]}, whole


def _jump(t: Minutes, before: Minutes | None) -> float:
    if before is None or not before.last > 0 or abs(j := t.first / before.last - 1) > SPLIT:
        return np.nan
    return j * 1e4


def _moments(n: int, k: int, d: date, t: Minutes, u: Usual, y: Minutes | None, market: Minutes, usual_market: Usual, market_y: Minutes | None,
             news: News, usual_news: float | None) -> list[list[float]]:
    open_ts = session(d).open_ts
    jump = _jump(t, y)
    if np.isnan(jump):
        y = None
    market_jump = _jump(market, market_y) / usual_market.day
    out = []
    for m in range(EVERY - 1, t.n - AHEAD, EVERY):
        p, now = t.mid[m], u.step[m]
        scale = float(np.sqrt((u.step[m + 1:m + 1 + AHEAD] ** 2).sum()))
        if not (p > 0 and t.mid[m + AHEAD] > 0 and now > 0 and scale > 0):
            continue
        recent = np.sqrt(np.nanmean(t.step[max(1, m - 9):m + 1] ** 2)) if np.isfinite(t.step[max(1, m - 9):m + 1]).any() else np.nan
        usual_v = u.volume[m] - (u.volume[m - 10] if m >= 10 else 0)
        facts = [
            t.step[m] / now, np.log(p / t.mid[m - 5]) * 1e4 / (now * 5**0.5), np.log(market.mid[m] / market.mid[m - 5]) * 1e4 / (usual_market.step[m] * 5**0.5),
            (p / t.average[m] - 1) * 1e4 / u.day, recent / now, (t.volume[m] - (t.volume[m - 10] if m >= 10 else 0)) / usual_v if usual_v > 0 else np.nan, np.log(scale),
            m + 1, jump / u.day, abs(jump) / u.day, (p / t.first - 1) * 1e4 / u.day,
            (p / y.high[y.n - 1] - 1) * 1e4 / u.day if y else np.nan, (p / y.low[y.n - 1] - 1) * 1e4 / u.day if y else np.nan,
            t.range[m] / u.range[m] if u.range[m] > 0 else np.nan, t.volume[m] / u.volume[m] if u.volume[m] > 0 else np.nan, market_jump,
            *news.facts(k, d, usual_news, open_ts + 60 * (m + 1)),
        ]
        known = any(np.isfinite(facts[-len(NEWS):]))
        out.append([n, k, np.log(t.mid[m + AHEAD] / p) * 1e4, scale, float(known), *facts])
    return out


def judge(t: dict[str, np.ndarray], say: Any = lambda **_: None) -> dict[str, Any]:
    """Each version's guesses for days it was not fitted on, and whether the added facts brought them closer."""
    out: dict[str, Any] = {}
    who = np.eye(len(SYMBOLS), dtype=np.float32)[t["stock"]]
    size = np.clip(np.abs(t["move"]) / t["scale"], 0, 4)
    way = np.clip(t["move"] / t["scale"], -4, 4)
    for target, y in (("size", size), ("direction", way)):
        guess: dict[str, np.ndarray] = {}
        versions: dict[str, Any] = {}
        for v, names in VERSIONS.items():
            use = t["news"] if v == "news" else np.ones(len(y), bool)
            days = np.unique(t["day"][use])
            if len(days) < FEWEST_DAYS:
                continue
            g = guess[v] = _guess(t, y, who, names, use)
            versions[v] = _facts(target, t, y, g, use)
            if (b := BEFORE.get(v)) and b in guess:
                # News is compared on the days that have news, with a model that was fitted on the same days
                other = guess[b] if v != "news" or use.all() else _guess(t, y, who, VERSIONS[b], use)
                closer = [float(((other[at] - y[at]) ** 2 - (g[at] - y[at]) ** 2).mean()) for d in days if (at := use & (t["day"] == d)).any()]
                was = _facts(target, t, y, other, use)
                score = t_value(closer)
                good = score >= NEEDED_T and versions[v]["picked_bps"] > was["picked_bps"]
                versions[v] |= {"score": score, "without": was, "days": len(days), "verdict": "early" if len(days) < SURE_DAYS else "helps" if good else "no"}
            say(step="Comparing guesses with what happened", done=(1 + len(out) * 3 + len(versions)), total=7, left=0)
        out[target] = {"versions": versions, "all_bps": round(float(np.abs(t["move"]).mean()), 1) if target == "size" else 0.0}
    return out


def _guess(t: dict[str, np.ndarray], y: np.ndarray, who: np.ndarray, names: list[str], use: np.ndarray) -> np.ndarray:
    """What a model says about the days in `use`, each time fitted on the other days."""
    days = np.unique(t["day"][use])
    x, g = np.hstack([t["x"][:, :len(names)], who]), np.full(len(y), np.nan)
    for part in np.array_split(days, min(FOLDS, len(days))):
        test = use & np.isin(t["day"], part)
        rest = use & ~test
        middle = y[rest].mean()
        g[test] = middle + _expect(_grow(x[rest], y[rest] - middle, SHAPE, ROUNDS), x[test])
    return g


def _facts(target: str, t: dict[str, np.ndarray], y: np.ndarray, g: np.ndarray, use: np.ndarray) -> dict[str, float]:
    """How well the guesses match, and how far the price moved after the moments that the model liked best."""
    g, y, move = g[use], y[use], t["move"][use]
    match = float(np.corrcoef(g, y)[0, 1]) if g.std() > 0 and y.std() > 0 else 0.0
    if target == "size":
        best = np.argsort(-g * t["scale"][use])[:max(1, int(len(g) * PICKED))]
        return {"match": round(match, 4), "picked_bps": round(float(np.abs(move[best]).mean()), 2)}
    best = np.argsort(-np.abs(g) * t["scale"][use])[:max(1, int(len(g) * PICKED))]
    return {"match": round(match, 4), "picked_bps": round(float((np.sign(g[best]) * move[best]).mean()), 2)}


def groups(whole: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """How far stocks moved on days of each kind, against their own normal day."""
    news = [w for w in whole if w["night"] is not None]
    filed = [w for w in whole if w["kinds"] is not None]
    kinds = [
        ("much_news", [w for w in news if w["night"] >= 2 * w["usual"] + 2]), ("usual_news", [w for w in news if w["night"] < 2 * w["usual"] + 2]),
        ("results", [w for w in filed if w["kinds"][1]]), ("deal", [w for w in filed if w["kinds"][0]]), ("other_filing", [w for w in filed if w["kinds"][2]]),
        ("jumped", [w for w in whole if abs(w["jump"]) >= 1]), ("no_jump", [w for w in whole if abs(w["jump"]) < 1]),
    ]
    return [{"kind": k, "days": len(r), "range": round(float(np.mean(r)), 2)} for k, w in kinds if (r := [x["range"] for x in w if np.isfinite(x["range"])])]


def study(job: dict[str, Any], say: Any = lambda **_: None) -> dict[str, Any]:
    t, whole = table(job, say)
    used = np.unique(t["day"])
    return {
        "version": VERSION, "stored": len(job["days"]), "newest": job["days"][-1], "source": job["source"], "filings_on": job["filings_on"],
        "days": len(used), "from": job["days"][used[0]], "to": job["days"][used[-1]], "news_days": len(np.unique(t["day"][t["news"]])), "needs_days": SURE_DAYS, "needs_score": NEEDED_T,
        "moments": len(t["day"]), "targets": judge(t, say), "groups": groups(whole),
    }


def main() -> None:
    os.nice(10)

    def say(**m: Any) -> None:
        print(json.dumps(m), flush=True)

    say(result=study(json.loads((Path(sys.argv[1]) / "job.json").read_text()), say))


if __name__ == "__main__":
    main()
