"""The coach's search: which settings would have worked better for these stocks?

    python -m yaniv.coach_search <folder>      (reads job.json there, and goes on from what is already in done.jsonl)

It learns on the older days and looks at the newest ones once, with a single candidate. Trying many settings on few
trades always finds something that looks good by luck, so:

- all stocks move together first, and a stock gets a value of its own only on strong evidence of its own;
- a second kind of model replaces the one in use only when it is clearly better;
- signal weights are judged on days they were not fitted on, also while learning;
- the candidate must beat the current setup on days that nothing here was chosen on.

The process has no keys and no database. It cannot trade, and it cannot change a setting.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from .backtest.runner import run_day, t_value
from .capabilities import BY_KEY, diff_settings, effective, settings_hash, validate
from .costs import FeeTable
from .market.events import CalendarEvent
from .store.files import BarStore
from .strategy.fit import Sample, agreement, collect_day, fit_like, predictions, quality
from .strategy.model import Weights, family
from .thresholds import COACH_MODEL_T, COACH_OWN_T, COACH_OWN_TRADES, COACH_SHARED_T, COACH_T, RETUNE_TRADES
from .universe import SYMBOLS

MONEY = 10_000.0
FOLDS = 3
ROUNDS = ((0.7, 1.4), (0.85, 1.2))  # wide steps first, then finer ones around what was found


@dataclass(frozen=True)
class Knob:
    label: str
    params: tuple[tuple[str, str], ...]  # (capability, setting); all are scaled together


KNOBS = (
    Knob("stop loss", (("stop_loss", "vol_mult"),)),
    Knob("profit target", (("profit_target", "stop_mult"),)),
    Knob("time limit", (("time_limit", "seconds"),)),
    Knob("entry strictness", (("breakout", "min_flow"), ("breakout", "min_volume"), ("pullback", "min_flow"))),
)
MODELS = ("ridge", "trees")
RUNS = 1 + len(MODELS) + sum(len(r) for r in ROUNDS) * len(KNOBS)  # the most setups that are tried on the learning days

Table = dict[str, Any]
Day = dict[str, list[float]]  # {stock: [trades, net, gross, cost, wins]}


def _scale(cap: str, param: str, value: float, factor: float) -> float:
    p = next(p for p in BY_KEY[cap].params if p.key == param)
    assert p.step and p.min is not None and p.max is not None
    v = min(p.max, max(p.min, round(value * factor / p.step) * p.step))
    return int(round(v)) if isinstance(p.default, int) and p.step >= 1 else round(v, 4)


def turned(doc: dict, knob: Knob, factor: float) -> dict:
    """The settings with one knob turned for every stock. Differences between the stocks stay."""
    out = copy.deepcopy(doc)
    for cap, param in knob.params:
        for caps in (out["all"], *out["stocks"].values()):
            if param in caps.get(cap, {}):
                caps[cap][param] = _scale(cap, param, caps[cap][param], factor)
    return validate(out)


def with_own(doc: dict, knob: Knob, symbol: str, other: dict) -> dict:
    """The settings with this knob of one stock taken from `other`."""
    out = copy.deepcopy(doc)
    for cap, param in knob.params:
        out["stocks"].setdefault(symbol, {}).setdefault(cap, {})[param] = effective(other, symbol, cap)[param]
    return validate(out)


def values(doc: dict, knob: Knob) -> list[tuple]:
    """What the knob means for each stock. A capability that is off has no value, so turning it changes nothing."""
    return [tuple(e[p] if (e := effective(doc, s, c))["enabled"] else None for c, p in knob.params) for s in SYMBOLS]


@dataclass
class Setup:
    settings: dict
    tables: dict[date, Table]  # the weights for each day


class Lab:
    """Replays days and remembers every result on disk, so that a stop loses one day at most."""

    def __init__(self, folder: Path, job: dict[str, Any], say: Callable[..., None]):
        self.store = BarStore(job["root"])
        self.job, self.say = job, say
        self.days = [date.fromisoformat(d) for d in job["all_days"]]
        self.fees = FeeTable(job["fees"])
        self.events = [CalendarEvent.from_dict(e) for e in job["events"]]
        self.file = folder / "done.jsonl"
        self.known: dict[str, Any] = {}
        if self.file.exists():
            for line in self.file.read_text().splitlines():
                try:
                    r = json.loads(line)
                    self.known[r["k"]] = r["v"]
                except (ValueError, KeyError):
                    continue  # the line that was being written when it stopped
        self.step = ""
        self.counted: set[str] = set()  # what this run has asked for, whether replayed now or known already
        self.fresh = 0
        self.total = len(job["learn"]) * (RUNS + 3) + len(job["check"]) * 3
        self.started = time.monotonic()

    def _keep(self, key: str, value: Any) -> None:
        self.known[key] = value
        with open(self.file, "a") as f:
            f.write("\n" * (f.tell() > 0) + json.dumps({"k": key, "v": value}, separators=(",", ":")))

    def _count(self, keys: list[str], fresh: int) -> None:
        self.counted.update(keys)
        self.fresh += fresh
        if fresh:
            done = min(len(self.counted), self.total)
            self.say(step=self.step, done=done, total=self.total, left=(time.monotonic() - self.started) / self.fresh * (self.total - done))

    def replay(self, setups: dict[str, Setup], days: list[date]) -> dict[str, dict[date, Day]]:
        out: dict[str, dict[date, Day]] = {name: {} for name in setups}
        ids = {name: settings_hash(x.settings) for name, x in setups.items()}
        for d in days:
            keys = {name: f"{d}:{ids[name]}:{settings_hash(x.tables[d])}" for name, x in setups.items()}
            todo = [name for name in setups if keys[name] not in self.known]
            if todo:
                bars, profiles = self.store.load(d), self.store.profiles_before(d, self.days)
                for name in todo:
                    x = setups[name]
                    r = run_day(d, bars, profiles, x.settings, self.job["instructions"], Weights(x.tables[d]), self.fees, self.events, MONEY)
                    by: Day = {}
                    for t in r.trades:
                        row = by.setdefault(t["symbol"], [0, 0.0, 0.0, 0.0, 0])
                        for i, v in enumerate((1, t["net"], t["gross"], t["cost"], t["net"] > 0)):
                            row[i] = round(row[i] + v, 4)
                    self._keep(keys[name], by)
            for name in setups:
                out[name][d] = self.known[keys[name]]
            self._count(list(keys.values()), len(todo))
        return out

    def samples(self, settings: dict, days: list[date]) -> dict[date, list[Sample]]:
        out, sid = {}, settings_hash(settings)
        for d in days:
            key = f"{d}:signals:{sid}"
            if fresh := key not in self.known:
                got = collect_day(d, self.store.load(d), self.store.profiles_before(d, self.days), settings, self.job["instructions"], self.events)
                self._keep(key, [[s.symbol, s.setup, [round(v, 5) for v in s.x], round(s.y, 5)] for s in got])
            out[d] = [Sample(d, sym, setup, tuple(x), y) for sym, setup, x, y in self.known[key]]
            self._count([key], int(fresh))
        return out


def tally(days: dict[date, Day], symbol: str | None = None) -> dict[str, Any]:
    rows = [r for d in days.values() for s, r in d.items() if symbol in (None, s)]
    n, net, gross, cost, wins = (sum(r[i] for r in rows) for i in range(5))
    return {"trades": int(n), "net": round(net, 2), "gross": round(gross, 2), "cost": round(cost, 2), "win_rate": round(wins / n, 4) if n else None}


def edge(a: dict[date, Day], b: dict[date, Day], symbol: str | None = None) -> list[float]:
    """How much more `a` made than `b`, day by day."""
    def net(d: Day) -> float:
        return sum(r[1] for s, r in d.items() if symbol in (None, s))
    return [net(a[d]) - net(b[d]) for d in a]


def cross_fit(samples: dict[date, list[Sample]], model: str = "ridge") -> dict[date, Table]:
    """Weights for each day that were fitted without that day or its neighbours."""
    days = sorted(samples)
    size = -(-len(days) // FOLDS)
    out: dict[date, Table] = {}
    for a in range(0, len(days), size):
        part = days[a:a + size]
        table = fit_like(model, (s for d in days if d not in part for s in samples[d])).table
        out |= dict.fromkeys(part, table)
    return out


def best_turn(knob: Knob, base: dict, options: list[dict], runs: list[dict[date, Day]]) -> tuple[dict, list[str]]:
    """Pick a value for all stocks, and other values only for stocks that clearly need them. runs[0] belongs to `base`."""
    docs = [base, *options]
    scores = [(sum(e), i) for i in range(1, len(docs)) if t_value(e := edge(runs[i], runs[0])) >= COACH_SHARED_T]
    shared = max(scores)[1] if scores else 0
    out, own = docs[shared], []
    for sym in SYMBOLS:
        better = [(sum(e), i) for i in range(len(docs)) if i != shared and tally(runs[i], sym)["trades"] >= COACH_OWN_TRADES
                  and t_value(e := edge(runs[i], runs[shared], sym)) >= COACH_OWN_T]
        if better:
            out = with_own(out, knob, sym, docs[max(better)[1]])
            own.append(sym)
    return out, own


def study(job: dict[str, Any], lab: Lab) -> dict[str, Any]:
    learn, check = ([date.fromisoformat(d) for d in job[k]] for k in ("learn", "check"))
    base, now = job["settings"], job["weights"]
    lab.step = "Learning how the signals predict each stock"
    signals = lab.samples(base, learn)
    made = {m: cross_fit(signals, m) for m in MODELS}
    current = dict.fromkeys([*learn, *check], now["table"])
    lab.step = "Comparing two kinds of models"
    first = lab.replay({"current": Setup(base, current), **{m: Setup(base, made[m]) for m in MODELS}}, learn)
    model = used = family(now["table"])
    other = next(m for m in MODELS if m != used)
    ahead = t_value(edge(first[other], first[used]))
    if ahead >= COACH_MODEL_T:
        model = other
    fitted = made[model]
    contest = {"used": used, "chosen": model, "score": ahead, "needed": COACH_MODEL_T,
               "results": {m: {**tally(first[m]), **agreement([p for d in learn for p in predictions(signals[d], Weights(made[m][d]))])} for m in MODELS}}
    # Hand-set weights were chosen without these days, so they may win here. Fitted ones have seen some of them.
    use_fit = now["kind"] != "starting" or tally(first[model])["net"] > tally(first["current"])["net"]
    tables = fitted if use_fit else current

    best, tried = base, 1 + len(MODELS)
    own: dict[str, list[str]] = {}
    for factors in ROUNDS:
        for knob in KNOBS:
            options = [o for f in factors if values(o := turned(best, knob, f), knob) != values(best, knob)]
            lab.total -= (len(factors) - len(options)) * len(learn)
            if not options:
                continue
            lab.step = f"Trying other values for the {knob.label}"
            runs = lab.replay({str(i): Setup(doc, tables) for i, doc in enumerate([best, *options])}, learn)
            tried += len(options)
            best, who = best_turn(knob, best, options, list(runs.values()))
            for sym in who:
                if knob.label not in own.setdefault(sym, []):
                    own[sym].append(knob.label)

    changed = [k for k in KNOBS if values(best, k) != values(base, k)]
    learned = lab.replay({"new": Setup(best, tables)}, learn)["new"]
    out: dict[str, Any] = {
        "learn": {"from": job["learn"][0], "to": job["learn"][-1], "days": len(learn)}, "check": {"from": job["check"][0], "to": job["check"][-1], "days": len(check)},
        "tried": tried, "source": job["source"], "base": job["base"], "own": own, "new_weights": use_fit, "models": contest, "changes": diff_settings(base, best), "settings": best,
        "learned": {"current": tally(first["current"]), "new": tally(learned)}, "table": None, "checked": None, "score": None, "better": False, "stocks": {},
    }
    if not changed and not use_fit:
        out["why"] = "Nothing it tried was better than what you use now, so it did not look at the newest days."
        return out
    if not tally(learned)["trades"]:
        out["why"] = "The signals did not predict moves large enough to pay for the costs, so what it learned makes no trades."
        return out

    table = now["table"]
    if use_fit:
        lab.step = "Learning the final signal weights"
        table = fit_like(model, (s for rows in lab.samples(best, learn).values() for s in rows)).table
    lab.step = "Checking the result on days it has not seen"
    seen = lab.replay({"current": Setup(base, current), "new": Setup(best, dict.fromkeys(check, table))}, check)
    score = t_value(edge(seen["new"], seen["current"]))
    a, b = tally(seen["current"]), tally(seen["new"])
    why = (f"Only {b['trades']} trades on the days it had not seen, and {RETUNE_TRADES} are needed to judge." if b["trades"] < RETUNE_TRADES
           else "It lost money on the days it had not seen." if b["net"] <= 0
           else f"Its advantage on the days it had not seen could be luck: the score is {score:.1f}, and {COACH_T:g} is needed." if score < COACH_T else None)
    fresh = [s for rows in lab.samples(best, check).values() for s in rows]
    return {**out, "table": table if use_fit else None, "checked": {"current": a, "new": b}, "score": score, "better": why is None, "why": why,
            "fit_quality": quality(fresh, Weights(table)),
            "stocks": {s: {"learned": {"current": tally(first["current"], s), "new": tally(learned, s)},
                           "checked": {k: tally(seen[k], s) for k in ("current", "new")}} for s in SYMBOLS}}


def main() -> None:
    os.nice(10)  # trading, tests and the screens come first
    folder = Path(sys.argv[1])

    def say(**m: Any) -> None:
        print(json.dumps(m), flush=True)

    job = json.loads((folder / "job.json").read_text())
    say(result=study(job, Lab(folder, job, say)))


if __name__ == "__main__":
    main()
