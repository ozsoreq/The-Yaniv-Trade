"""What low risk and high risk mean, found by the trained model on past days.

    python -m yaniv.modes_search <folder>

An XGBoost model learns on the older days. Then each mode tries settings with that model: first how eager it is to
trade, then the stop loss, profit target and time limit. The days are always traded with a model that was not fitted on
them, and the newest days are replayed once at the end, for the report.

The two modes differ in what they aim for. High risk wants the most profit. Low risk puts half the money into a trade
and counts a dollar lost on a bad day three times. Both must trade often enough to reach the owner's goal. If no
setting does, the one that trades most is taken, and the report says so.

Neither mode ever borrows money, sells short, trades outside regular hours or switches the stop loss off.
"""

from __future__ import annotations

import copy
import json
import os
import sys
from datetime import date
from pathlib import Path
from typing import Any

from .backtest.runner import t_value
from .capabilities import default_settings, validate
from .coach_search import KNOBS, Day, Lab, Setup, cross_fit, tally, turned, values
from .strategy.fit import LOOSE, fit_like, quality
from .thresholds import COACH_SHARED_T, TRADES_A_DAY

MODES = ("low", "high")
LOSS_WEIGHT = {"low": 3.0, "high": 1.0}
TURNS = (0.7, 1.4)
TUNED = KNOBS[:3]  # the stop loss, the profit target and the time limit; the levels below set how strict entries are
# How eager to trade, from picky to eager: (only when the market suits the setup, usual entry rules, expected move × cost)
LEVELS = ((True, True, 3.0), (True, False, 3.0), (False, True, 3.0), (False, False, 3.0), (False, False, 2.0), (False, False, 1.5), (False, False, 1.0), (False, False, 0.5))
RUNS = len(MODES) * (len(LEVELS) + len(TUNED) * len(TURNS))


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
    enough = [i for i, x in enumerate(rate) if x >= TRADES_A_DAY]
    if enough:
        return max(enough, key=lambda i: (sum(worth(mode, runs[i])), -i))
    return max(range(len(runs)), key=lambda i: (rate[i], sum(worth(mode, runs[i])), -i))


def study(job: dict[str, Any], lab: Lab) -> dict[str, Any]:
    learn, check = ([date.fromisoformat(d) for d in job[k]] for k in ("learn", "check"))
    lab.total = len(learn) * (1 + RUNS) + len(check) * (1 + len(MODES))
    lab.step = "Reading the signals of past days"
    plain = default_settings()
    signals = lab.samples(plain, [*learn, *check])
    older = {d: signals[d] for d in learn}
    model = fit_like("trees", (s for d in learn for s in signals[d]))
    out: dict[str, Any] = {
        "learn": {"from": job["learn"][0], "to": job["learn"][-1], "days": len(learn)}, "check": {"from": job["check"][0], "to": job["check"][-1], "days": len(check)},
        "source": job["source"], "goal": TRADES_A_DAY, "examples": sum(len(x) for x in older.values()), "table": model.table, "modes": {}, "why": None,
        "quality": quality((s for d in check for s in signals[d]), model),
    }
    tables = cross_fit(older, "trees")
    if not model.table["trees"] or not any(t["trees"] for t in tables.values()):
        return {**out, "why": f"Only {out['examples']} examples were found on these days, too few to train a model."}

    for mode in MODES:
        lab.step = f"Finding the {mode}-risk settings"
        docs = [at_level(shape(mode), level) for level in LEVELS]
        runs = list(lab.replay({str(i): Setup(d, tables) for i, d in enumerate(docs)}, learn).values())
        at = pick_level(mode, runs)
        best, now = docs[at], runs[at]
        for knob in TUNED:
            options = [o for f in TURNS if values(o := turned(best, knob, f), knob) != values(best, knob)]
            tried = list(lab.replay({str(i): Setup(d, tables) for i, d in enumerate(options)}, learn).values())
            floor = min(TRADES_A_DAY, report(now)["per_day"])
            good = [(sum(gain), i) for i, r in enumerate(tried) if report(r)["per_day"] >= floor
                    and t_value(gain := [a - b for a, b in zip(worth(mode, r), worth(mode, now), strict=True)]) >= COACH_SHARED_T]
            if good:
                best, now = options[max(good)[1]], tried[max(good)[1]]
        out["modes"][mode] = {"settings": best, "learned": report(now)}
    lab.step = "Checking both modes on the newest days"
    seen = lab.replay({m: Setup(out["modes"][m]["settings"], dict.fromkeys(check, model.table)) for m in MODES}, check)
    for m in MODES:
        out["modes"][m]["checked"] = report(seen[m])
    return out


def main() -> None:
    os.nice(10)
    folder = Path(sys.argv[1])

    def say(**m: Any) -> None:
        print(json.dumps(m), flush=True)

    job = json.loads((folder / "job.json").read_text())
    say(result=study(job, Lab(folder, job, say)))


if __name__ == "__main__":
    main()
