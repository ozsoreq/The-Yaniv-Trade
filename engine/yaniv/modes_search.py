"""What low risk and high risk mean, found by the trained model on past days.

    python -m yaniv.modes_search <folder>

Several versions of an XGBoost model learn on the older days. They look 3 to 30 minutes ahead, and know either little or
a lot about each moment. The one whose best trades did best on days it was not fitted on is used. It has to manage the
owner's number of trades a day with three places for open trades, so a version that holds for too long is out. Then each
mode tries settings with that model: first how eager it is to trade, then the stop loss, profit target, time limit and
flow exit. The newest days are replayed once at the end, for the report.

Both modes make the owner's number of trades a day (pace.py). Low risk puts half the money into a trade, counts a dollar
lost on a bad day three times, and beyond that number only takes trades that are expected to earn what they cost.

Neither mode ever borrows money, sells short, trades outside regular hours or switches the stop loss off.
"""

from __future__ import annotations

import copy
import json
import os
import sys
from datetime import date
from functools import partial
from pathlib import Path
from typing import Any

import numpy as np

from .backtest.runner import t_value
from .capabilities import default_settings, effective, validate
from .coach_search import FOLDS, KNOBS, Day, Knob, Lab, Setup, tally, turned, values
from .risk import ALWAYS_ON
from .strategy.fit import HOLDS_S, KEYS, LOOSE, agreement, collect_rows
from .strategy.model import Weights
from .strategy.trees import fit_rows
from .thresholds import COACH_SHARED_T, NEARLY, TRADES_A_DAY
from .universe import SETUPS, SYMBOLS

MODES = ("low", "high")
LOSS_WEIGHT = {"low": 3.0, "high": 1.0}
GOAL = TRADES_A_DAY
LEAST = {"low": 1.0, "high": 0.0}  # the least that a move must be worth, × its cost, unless a trade is needed to reach the goal
TURNS = (0.7, 1.4)
TUNED = KNOBS[:3]  # the stop loss, the profit target and the time limit; the levels below set how strict entries are
# How eager to trade, from picky to eager: (only when the market suits the setup, usual entry rules, expected move × cost)
LEVELS = ((True, True, 3.0), (True, False, 3.0), (False, True, 3.0), (False, False, 3.0), (False, False, 2.0), (False, False, 1.5), (False, False, 1.0), (False, False, 0.5))
RUNS = 2 * len(MODES) * len(LEVELS) + len(MODES) * (len(TUNED) * len(TURNS) + 1)  # the most setups that are tried on the learning days


def shape(mode: str) -> dict:
    """What makes a mode low or high risk before anything is learned."""
    doc = default_settings()
    low = mode == "low"
    if low:
        for caps in (doc["all"], *doc["stocks"].values()):
            if "size_pct" in caps.get("volatility_sizing", {}):
                caps["volatility_sizing"]["size_pct"] = max(10, round(caps["volatility_sizing"]["size_pct"] / 2 / 5) * 5)
    doc["all"]["similar_limit"]["per_group"] = 1 if low else 3
    doc["all"]["losing_streak"].update(losses=3 if low else 6, minutes=60 if low else 15)
    return validate(doc)


def at_level(doc: dict, level: tuple[bool, bool, float]) -> dict:
    suits, usual, multiple = level
    out = copy.deepcopy(doc)
    out["all"]["market_filter"]["enabled"] = suits
    out["all"]["cost_filter"].update(enabled=True, multiple=multiple)
    if not usual:
        for caps in (out["all"], *out["stocks"].values()):
            for (cap, param), value in LOOSE.items():
                if param in caps.get(cap, {}):
                    caps[cap][param] = value
    return validate(out)


def worth(mode: str, days: dict[date, Day]) -> list[float]:
    """What each day is worth to this mode."""
    nets = [sum(r[1] for r in d.values()) for d in days.values()]
    return [n if n >= 0 else n * LOSS_WEIGHT[mode] for n in nets]


def report(days: dict[date, Day]) -> dict[str, Any]:
    nets = [sum(r[1] for r in d.values()) for d in days.values()]
    t = tally(days)
    return {**t, "days": len(days), "per_day": round(t["trades"] / len(days), 1), "worst_day": round(min(nets), 2), "winning_days": sum(n > 0 for n in nets)}


def pick_level(mode: str, runs: list[dict[date, Day]]) -> int:
    rate = [report(r)["per_day"] for r in runs]
    enough = [i for i, x in enumerate(rate) if x >= NEARLY * GOAL]
    if enough:
        return max(enough, key=lambda i: (sum(worth(mode, runs[i])), -i))
    return max(range(len(runs)), key=lambda i: (rate[i], sum(worth(mode, runs[i])), -i))


def held(doc: dict, hold: int) -> dict:
    """The settings for a model that looks `hold` seconds ahead. A longer hold needs a wider stop. 0 changes nothing."""
    out = copy.deepcopy(doc)
    if hold:
        for sym in SYMBOLS:
            wider = (hold / effective(doc, sym, "time_limit")["seconds"]) ** 0.5
            own = out["stocks"].setdefault(sym, {})
            own.setdefault("stop_loss", {})["vol_mult"] = round(min(4.0, effective(doc, sym, "stop_loss")["vol_mult"] * wider), 1)
            own.setdefault("time_limit", {})["seconds"] = hold
        out["all"]["time_limit"]["seconds"] = hold
    return validate(out)


def rows_of(lab: Lab, settings: dict, days: list[date]) -> dict[date, np.ndarray]:
    out = {}
    for d in days:
        path = lab.file.parent / f"moments-{d}.npy"
        if fresh := not path.exists():
            got = collect_rows(d, lab.store.load(d), lab.store.profiles_before(d, lab.days), settings, lab.job["instructions"], lab.events, lab.fees)
            tmp = path.with_suffix(".tmp")
            with open(tmp, "wb") as f:
                np.save(f, got)
            tmp.replace(path)
        out[d] = np.load(path)
        lab.count([f"{d}:moments"], int(fresh))
    return out


def guesses(rows: np.ndarray, model: Weights) -> tuple[np.ndarray, np.ndarray]:
    """The rows of setups that the model can trade, and the move it expects for each, in units of volatility."""
    rows = rows[[r[0] >= 0 and model.has(SYMBOLS[int(r[1])], SETUPS[int(r[0])]) for r in rows]]
    first = len(KEYS) + len(HOLDS_S)
    return rows, np.array([model.expected_bps(SYMBOLS[int(r[1])], SETUPS[int(r[0])], tuple(r[first:].tolist()), 1.0) for r in rows])


def paper(rows: np.ndarray, model: Weights, hold: int, seconds: list[int]) -> tuple[float, int]:
    """What the day's most promising trades made after costs, in bps, and how many there were.

    There is one at a time per stock, and never more at once than the account may hold."""
    rows, expected = guesses(rows, model)
    vol, cost, move = rows[:, 3], rows[:, 4], rows[:, len(KEYS) + hold]
    taken: list[tuple[int, float]] = []
    total = 0.0
    for k in np.argsort(-(expected * vol - cost), kind="stable"):
        sym, at = int(rows[k, 1]), rows[k, 2]
        if len(taken) == GOAL:
            break
        if not np.isfinite(move[k]):
            continue
        during = [(s, t) for s, t in taken if at - seconds[s] < t < at + seconds[sym]]
        if all(s != sym for s, _ in during) and most_at_once(at, seconds[sym], during, seconds) < ALWAYS_ON.max_open_positions:
            taken.append((sym, at))
            total += float(move[k] * vol[k] - cost[k])
    return total, len(taken)


def most_at_once(at: float, hold: int, others: list[tuple[int, float]], seconds: list[int]) -> int:
    """How many of the other trades are open together at some moment of a trade that starts at `at`."""
    return max((sum(t <= x < t + seconds[s] for s, t in others) for x in (at, *(t for _, t in others if at <= t < at + hold))), default=0)


def compare(older: dict[date, np.ndarray], plain: dict) -> list[dict[str, Any]]:
    """Every version of the model, the best one first. Each day is judged with trees that were not fitted on it.

    With fewer trades a version could win by losing on fewer of them, so those that reach the goal come first."""
    days = sorted(older)
    size = -(-len(days) // FOLDS)
    out = []
    for hold, ahead in enumerate(HOLDS_S):
        seconds = [ahead or effective(plain, s, "time_limit")["seconds"] for s in SYMBOLS]
        for wide in (False, True):
            tables: dict[date, Any] = {}
            by_day = []
            for a in range(0, len(days), size):
                part = days[a:a + size]
                if not (rest := [older[d] for d in days if d not in part]):
                    continue
                w = fit_rows(np.concatenate(rest), hold, wide)
                tables |= dict.fromkeys(part, w.table)
                by_day += [paper(older[d], w, hold, seconds) for d in part]
            n = sum(k for _, k in by_day)
            if n:
                out.append({"hold": hold, "wide": wide, "tables": tables, "score": t_value([x for x, _ in by_day]), "trades": n, "bps": round(sum(x for x, _ in by_day) / n, 2)})
    return sorted(out, key=lambda v: (v["trades"] < NEARLY * GOAL * len(days), -v["score"]))


def study(job: dict[str, Any], lab: Lab) -> dict[str, Any]:
    learn, check = ([date.fromisoformat(d) for d in job[k]] for k in ("learn", "check"))
    lab.total = len(learn) * (1 + RUNS) + len(check) * (1 + len(MODES))
    lab.step = "Reading every minute of past days"
    plain = default_settings()
    rows = rows_of(lab, plain, [*learn, *check])
    older = {d: rows[d] for d in learn}
    all_older = np.concatenate(list(older.values()))
    out: dict[str, Any] = {
        "learn": {"from": job["learn"][0], "to": job["learn"][-1], "days": len(learn)}, "check": {"from": job["check"][0], "to": job["check"][-1], "days": len(check)},
        "source": job["source"], "goal": GOAL, "examples": len(all_older), "table": None, "modes": {}, "why": None, "quality": None, "versions": [],
    }
    lab.step = "Comparing versions of the model"
    versions = compare(older, plain)
    if not versions:
        return {**out, "why": f"Only {int((all_older[:, 0] >= 0).sum())} possible trades were found on these days, too few to train a model."}
    out["versions"] = [{"hold_s": HOLDS_S[v["hold"]], "wide": v["wide"], **{k: v[k] for k in ("score", "trades", "bps")}} for v in versions]
    finals: dict[int, Weights] = {}

    def final(v: dict[str, Any]) -> Weights:
        if id(v) not in finals:
            finals[id(v)] = fit_rows(all_older, v["hold"], v["wide"])
        return finals[id(v)]

    out["table"] = final(versions[0]).table
    pairs = []
    for d in check:
        got, expected = guesses(rows[d], final(versions[0]))
        y = got[:, len(KEYS) + versions[0]["hold"]]
        pairs += [(float(p), float(q)) for p, q in zip(expected, y, strict=True) if np.isfinite(q)]
    out["quality"] = agreement(pairs)

    tables = {}
    for mode in MODES:
        lab.step = f"Finding the {mode}-risk settings"
        levels = [x for x in LEVELS if x[2] >= LEAST[mode]]
        quick = next((v for v in versions if v["hold"] == 0), None)
        tried = []
        for v in [versions[0], *([quick] if quick and quick is not versions[0] else [])]:
            docs = [at_level(held(shape(mode), HOLDS_S[v["hold"]]), level) for level in levels]
            runs = list(lab.replay({str(i): Setup(d, v["tables"]) for i, d in enumerate(docs)}, learn).values())
            at = pick_level(mode, runs)
            tried.append((v, docs[at], runs[at]))
            if report(runs[at])["per_day"] >= NEARLY * GOAL:
                break
        lab.total -= len(learn) * (2 * len(LEVELS) - len(levels) * len(tried))
        version, best, now = max(tried, key=lambda x: min(NEARLY * GOAL, report(x[2])["per_day"]))
        for turn in (*(partial(turns, knob=k) for k in TUNED), other_flow_exit):
            options = turn(best)
            runs = list(lab.replay({str(i): Setup(d, version["tables"]) for i, d in enumerate(options)}, learn).values())
            floor = min(NEARLY * GOAL, report(now)["per_day"])
            good = [(sum(gain), i) for i, r in enumerate(runs) if report(r)["per_day"] >= floor
                    and t_value(gain := [a - b for a, b in zip(worth(mode, r), worth(mode, now), strict=True)]) >= COACH_SHARED_T]
            if good:
                best, now = options[max(good)[1]], runs[max(good)[1]]
        tables[mode] = final(version).table
        out["modes"][mode] = {"settings": best, "learned": report(now), "goal": GOAL, **({} if version is versions[0] else {"table": tables[mode]})}
    lab.step = "Checking both modes on the newest days"
    seen = lab.replay({m: Setup(out["modes"][m]["settings"], dict.fromkeys(check, tables[m])) for m in MODES}, check)
    for m in MODES:
        out["modes"][m]["checked"] = report(seen[m])
    return out


def turns(doc: dict, knob: Knob) -> list[dict]:
    return [o for f in TURNS if values(o := turned(doc, knob, f), knob) != values(doc, knob)]


def other_flow_exit(doc: dict) -> list[dict]:
    out = copy.deepcopy(doc)
    out["all"]["flow_exit"]["enabled"] = not doc["all"]["flow_exit"]["enabled"]
    return [validate(out)]


def main() -> None:
    os.nice(10)
    folder = Path(sys.argv[1])

    def say(**m: Any) -> None:
        print(json.dumps(m), flush=True)

    job = json.loads((folder / "job.json").read_text())
    say(result=study(job, Lab(folder, job, say)))


if __name__ == "__main__":
    main()
