"""What happens every evening after the close, in a process of its own.

    python -m yaniv.plays.learn <folder>

First what tomorrow needs: the newest nights are added to the record, and the model learns from them once a month or when
its recipe changed. Then the lab uses the time that is left to try changes. All of it is written down at once, so
the work can be stopped at any time.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

from . import own, ranker, replay, trend, weights
from .lab import DayLab, Lab, NightLab, key
from .minutes import Inside, Minutes
from .moments import Moments
from .night import Past, how_many, read
from .prices import GUIDE, Prices
from .version import CODE
from .watch import Watch

NEW_MODEL_DAYS = 21
MOST = 40  # changes a night
DAY_EACH = 4  # after so many changes of the night strategy one of the day strategy is tried
SHOWN = 40


def day_record(folder: Path, lab: DayLab) -> None:
    """All trades of the day strategy in the judged years, and what it trades now."""
    rules, inside = lab.recipe, lab.inside
    years = inside.judged_years()
    rows = [(d, m, x.side, x.enter, x.leave, x.entry, x.exit) for y in years for d, m, x in inside.moves(rules, y)]
    chosen = {str(y): inside.chosen(rules, y) for y in [*years, years[-1] + 1]}
    tmp = folder / "day.tmp"
    with open(tmp, "wb") as f:
        np.savez_compressed(f, days=inside.days, day=np.array([r[0] for r in rows], "datetime64[D]"), market=np.array([r[1] for r in rows], "U8"),
                            **{k: np.array([r[i] for r in rows], np.float64) for i, k in enumerate(("side", "enter", "leave", "entry", "exit"), 2)})
    tmp.replace(folder / "day.npz")
    write(folder / "day.json", {"rules": rules, "chosen": chosen, "leave": trend.LAST, "own": {m: inside.own(rules)[-1, j].round(4).tolist() for j, m in enumerate(inside.markets)}})


def fund_record(folder: Path, prices: Prices, days: np.ndarray) -> None:
    tmp = folder / "fund.tmp"
    with open(tmp, "wb") as f:
        np.savez_compressed(f, days=days, close=prices.one(GUIDE, days))
    tmp.replace(folder / "fund.npz")


def write(path: Path, doc: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc))
    tmp.replace(path)


def new_model(folder: Path, past: Past, recipe: dict[str, Any]) -> dict[str, Any]:
    """The model that makes tonight's choice. It learns from all nights that are over."""
    path = folder / "model" / "model.json"
    if path.exists():
        old = json.loads(path.read_text())
        since = int((past.days > np.datetime64(old["learned_to"])).sum())
        if old["code"] == CODE and key(old["recipe"]) == key(recipe) and since < NEW_MODEL_DAYS:
            return old
    doc = {"recipe": recipe, "name": f"m{past.days[-1]}-{key(recipe)}-{CODE}", "learned_to": str(past.days[-1]), "code": CODE}
    ranker.save(past.fit(recipe, len(past.days), 0), folder / "model", doc["name"])
    write(path, doc)
    for f in (folder / "model").glob("m*.ubj"):
        if not f.name.startswith(doc["name"]):
            f.unlink()
    return doc


def forget_other_code(folder: Path, missing: int = 0) -> None:
    """The records of the past years are made again when the code that makes them has changed, or when months are `missing`
    among their prices, or not any more. What was tried stays known."""
    mark, code = folder / "code", f"{CODE}-{missing}" if missing else CODE
    if folder.exists() and (not mark.exists() or mark.read_text() != code):
        for old in folder.iterdir():
            if old.is_dir():
                shutil.rmtree(old)
    folder.mkdir(parents=True, exist_ok=True)
    mark.write_text(code)


def of_lab(lab: Lab) -> dict[str, Any]:
    d = lab.doc
    return {"since": d["use"]["since"], "changed": lab.words(lab.recipe, lab.start), "tried": d["tried"], "notes": d["notes"][-SHOWN:][::-1], "changes": d["changes"][-SHOWN:][::-1],
            "watched": [{k: w[k] for k in ("words", "since", "role", "days", "gain_bps")} for w in d["watched"]]}


def report(folder: Path, prices: Prices, night: NightLab, day: DayLab, model: dict[str, Any], watch: dict[str, Any]) -> dict[str, Any]:
    r = read(night.folder / key(night.recipe))
    fund = prices.one(GUIDE, r["days"]).astype(float)
    held = np.append(np.nan, fund[1:] / fund[:-1] - 1)
    return {"newest": str(night.past.days[-1]), "stocks_seen": len(night.past.names), "model": {"learned_to": model["learned_to"], "stocks": how_many(model["recipe"]["stocks"], 1)},
            "night": {**replay.facts(r["days"], replay.returns_of(night.recipe, r, replay.shares_of_money(folder, r))), "lab": of_lab(night)},
            "day": {**replay.facts(day.days(), day.series(day.recipe)), "chosen": (now := day.inside.chosen(day.recipe, int(str(night.past.days[-1])[:4]))), "lab": of_lab(day)},
            "own": own.table(prices, day.inside, day.recipe, now), "fund": replay.facts(r["days"], held), "watch": watch}


def main() -> None:
    os.nice(10)
    folder = Path(sys.argv[1])
    job = json.loads((folder / "job.json").read_text())
    t0 = time.monotonic()

    def say(step: str, share: float, left: float = 0.0) -> None:
        print(json.dumps({"step": step, "done": round(share * 100), "total": 100, "left": left}), flush=True)

    prices = Prices(folder / "days")
    if prices.waiting():
        say("Sorting ten years of prices", 0)
        prices.gather()
    moments = Moments(folder / "moments")
    past = Past(lambda: prices.panel(companies=False), lambda days: prices.one(GUIDE, days), lambda share: say("Looking at every stock on every evening", share), moments)
    forget_other_code(folder / "lab" / "night", moments.missing(past.days[-1].astype("datetime64[D]").item()))
    weights.save(folder, past.names, past.own(lambda share: say("Learning what counts for each stock", share))[1], CODE)
    night = NightLab(folder / "lab" / "night", past)
    night.update(lambda share: say("Learning year after year", share))
    day = DayLab(folder / "lab" / "day", Inside(Minutes(folder / "minutes")))
    day.update()
    day_record(folder, day)
    fund_record(folder, prices, night.days())
    say("Learning from all nights", 0)
    model = new_model(folder, past, night.recipe)
    say("Writing down what is only watched", 0)
    watch = Watch(folder, past, night.recipe, night.folder / key(night.recipe), f"{key(night.recipe)}-{CODE}")
    watch.update(lambda: prices.panel(int(watch.doc["began"][:4]) - 1))
    seen = watch.report()
    write(folder / "report.json", report(folder, prices, night, day, model, seen))
    n = 0
    while (spent := time.monotonic() - t0) < job["seconds"] and n < job.get("most", MOST):
        done = max(spent / job["seconds"], n / job.get("most", MOST))
        say("Trying to improve itself", done, spent / done - spent if n else job["seconds"])
        lab = day if n % (DAY_EACH + 1) == DAY_EACH else night
        if lab.experiment() is None and lab is night:
            break
        n += 1
        write(folder / "report.json", report(folder, prices, night, day, model, seen))
    print(json.dumps({"result": {"newest": str(past.days[-1]), "tried": n}}), flush=True)


if __name__ == "__main__":
    main()
