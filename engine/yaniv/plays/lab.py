"""The loop that improves the strategies by itself, night after night.

It changes one thing in the recipe that is in use, or gives the model an idea of its own, and replays all the years.
The change must beat the recipe in use by more than the best of all changes ever tried would by luck. Then it is
watched on new days, without money, and only takes over when it is ahead there too. The recipe that it replaces goes on
being watched, and comes back if the change does not hold.
"""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from . import ideas, ranker, trend
from .minutes import Inside
from .night import Past, Record

WATCH = 21  # new days before a change may take over
GIVE_UP = 63  # and when it is dropped if it is still behind
BACK_T = 1.5  # how clearly the old recipe must be ahead again to come back
MOST_WATCHED = 4
MOST_IDEAS = 6
HALF_T = 0.5  # after half of the years, a change below this is not worth the other half
NOTES = 300  # experiments that are remembered in full
Tell = Callable[[float], None]


def key(recipe: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(recipe, sort_keys=True).encode()).hexdigest()[:10]


def quiet(share: float) -> None:
    pass


class Lab:
    """What both strategies share: the experiments, the watching and the changes. Written down after every step."""

    start: dict[str, Any]

    def __init__(self, folder: Path):
        self.folder = folder
        self.file = folder / "lab.json"
        folder.mkdir(parents=True, exist_ok=True)
        self.doc: dict[str, Any] = json.loads(self.file.read_text()) if self.file.exists() else {
            "use": {"recipe": self.start, "since": None}, "tried": 0, "seen": [key(self.start)], "watched": [], "notes": [], "changes": []}
        for x in (self.doc["use"], *self.doc["watched"]):  # a recipe from before a knob was there
            x["recipe"] = {**self.start, **x["recipe"]}

    # -- what each strategy knows --------------------------------------------------------------------------------------

    def change(self, recipe: dict[str, Any], rng: np.random.Generator) -> dict[str, Any]:
        """The same recipe with one thing different."""
        raise NotImplementedError

    def words(self, recipe: dict[str, Any], before: dict[str, Any]) -> str:
        raise NotImplementedError

    def days(self) -> np.ndarray:
        raise NotImplementedError

    def refresh(self, recipe: dict[str, Any], tell: Tell = quiet) -> None:
        """Add the newest days to what is known about a recipe."""

    def series(self, recipe: dict[str, Any]) -> np.ndarray:
        """What a refreshed recipe made on each of the days."""
        raise NotImplementedError

    def attempt(self, recipe: dict[str, Any], mine: np.ndarray) -> tuple[np.ndarray, bool]:
        """The same for a new recipe, and whether all years were worth trying. `mine` is what the one in use made."""
        raise NotImplementedError

    # ------------------------------------------------------------------------------------------------------------------

    @property
    def recipe(self) -> dict[str, Any]:
        return self.doc["use"]["recipe"]

    @property
    def today(self) -> str:
        return str(self.days()[-1])

    def save(self) -> None:
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.doc))
        tmp.replace(self.file)
        keep = {key(self.recipe), *(key(w["recipe"]) for w in self.doc["watched"])}
        for old in self.folder.iterdir():
            if old.is_dir() and old.name not in keep:
                shutil.rmtree(old)

    def update(self, tell: Tell = quiet) -> None:
        """Add the newest days to everything that is in use or watched, and decide about what is watched."""
        self.refresh(self.recipe, tell)
        for w in list(self.doc["watched"]):
            self.refresh(w["recipe"])
            if w in self.doc["watched"]:
                self._decide(w)
        self.save()

    def _decide(self, w: dict[str, Any]) -> None:
        gain = (self.series(w["recipe"]) - self.series(self.recipe))[self.days() > np.datetime64(w["since"])]
        gain = gain[np.isfinite(gain)]
        w.update(days=len(gain), gain_bps=round(float(gain.mean() * 1e4), 2) if len(gain) else None)
        new = w["role"] == "new"
        if new and len(gain) >= WATCH and gain.mean() > 0:
            self._use(w, "new")
        elif not new and len(gain) >= GIVE_UP and ideas.t_of(gain) >= BACK_T:
            self._use(w, "back")
        elif len(gain) >= (GIVE_UP if new else 4 * GIVE_UP):
            self.doc["watched"].remove(w)
            if new:
                self.doc["changes"].append({"day": self.today, "what": "dropped", "words": w["words"], "days": len(gain), "gain_bps": w["gain_bps"]})

    def _use(self, w: dict[str, Any], what: str) -> None:
        old = self.recipe
        self.doc["changes"].append({"day": self.today, "what": what, "words": self.words(w["recipe"], old), "days": w["days"], "gain_bps": w["gain_bps"]})
        self.doc["use"] = {"recipe": w["recipe"], "since": self.today}
        # The others were measured against the recipe that is now replaced, so they are tried again some other night
        self.doc["watched"] = [{"recipe": old, "words": self.words(old, w["recipe"]), "since": self.today, "role": "before", "days": 0, "gain_bps": None}] if what == "new" else []

    def experiment(self) -> dict[str, Any] | None:
        """Try one change on all years. Returns what came out, or None when nothing new came to mind."""
        rng = np.random.default_rng([7, self.doc["tried"]])
        seen = set(self.doc["seen"])
        for _ in range(200):
            recipe = self.change(self.recipe, rng)
            if key(recipe) not in seen:
                break
        else:
            return None
        self.doc["seen"].append(key(recipe))
        self.doc["tried"] += 1
        its, whole = self.attempt(recipe, self.series(self.recipe))
        gain = its - self.series(self.recipe)
        gain = gain[np.isfinite(gain)]
        good = whole and ideas.passes(gain, self.doc["tried"])
        note = {"day": self.today, "words": self.words(recipe, self.recipe), "gain_bps": round(float(gain.mean() * 1e4), 2) if len(gain) else 0.0, "t": round(ideas.t_of(gain), 2),
                "needed": round(ideas.bar(self.doc["tried"]), 2), "whole": whole, "good": good}
        self.doc["notes"] = [*self.doc["notes"], note][-NOTES:]
        if good:
            self.doc["watched"].append({"recipe": recipe, "words": note["words"], "since": self.today, "role": "new", "days": 0, "gain_bps": None})
            if len(new := [w for w in self.doc["watched"] if w["role"] == "new"]) > MOST_WATCHED:
                self.doc["watched"].remove(new[0])
        self.save()
        return note


class NightLab(Lab):
    start = ranker.START

    def __init__(self, folder: Path, past: Past):
        self.past = past
        self._days = np.concatenate([past.days[a:b] for a, b in past.folds.values()])
        super().__init__(folder)

    def days(self) -> np.ndarray:
        return self._days

    def words(self, recipe: dict[str, Any], before: dict[str, Any]) -> str:
        return ranker.in_words(recipe, before)

    def record(self, recipe: dict[str, Any]) -> Record:
        return Record(self.folder / key(recipe), self.past, recipe)

    def refresh(self, recipe: dict[str, Any], tell: Tell = quiet) -> None:
        self.record(recipe).update(tell)

    def series(self, recipe: dict[str, Any]) -> np.ndarray:
        return self.record(recipe).series()

    def change(self, recipe: dict[str, Any], rng: np.random.Generator) -> dict[str, Any]:
        new = copy.deepcopy(recipe)
        if rng.random() < 0.5:
            if len(new["ideas"]) >= MOST_IDEAS or new["ideas"] and rng.random() < 0.2:
                new["ideas"].pop(int(rng.integers(len(new["ideas"]))))
            else:
                new["ideas"].append(ideas.invent(rng))
            return new
        return _turn(new, ranker.KNOBS, rng)

    def attempt(self, recipe: dict[str, Any], mine: np.ndarray) -> tuple[np.ndarray, bool]:
        folds = list(self.past.folds)
        at = np.cumsum([0, *(b - a for a, b in self.past.folds.values())])
        its = np.full(len(mine), np.nan)
        record = self.record(recipe)
        half = folds[::2]
        for n, year in enumerate([*half, *folds[1::2]]):
            if n == len(half) and ideas.t_of(its - mine) < HALF_T:
                return its, False
            models = self.past.fit(recipe, self.past.folds[year][0], year)
            picks = self.past.judge(recipe, year, models)
            i = folds.index(year)
            its[at[i]:at[i + 1]] = self.past.returns(recipe, picks)
            ranker.save(models, record.folder, str(year))
            record.add(year, picks)
        return its, True


class DayLab(Lab):
    start = trend.START

    def __init__(self, folder: Path, inside: Inside):
        self.inside = inside
        if (folder / "lab.json").exists() and self.start.keys() != json.loads((folder / "lab.json").read_text())["use"]["recipe"].keys():
            shutil.rmtree(folder)  # what was tried with other kinds of rules, such as short sales, says nothing about these
        super().__init__(folder)

    def days(self) -> np.ndarray:
        return self.inside.days

    def words(self, recipe: dict[str, Any], before: dict[str, Any]) -> str:
        return trend.in_words(recipe, before)

    def series(self, recipe: dict[str, Any]) -> np.ndarray:
        return self.inside.returns(recipe)

    def change(self, recipe: dict[str, Any], rng: np.random.Generator) -> dict[str, Any]:
        knobs = rng.choice(list(trend.KNOBS), 1 + int(rng.random() < 0.3), replace=False)
        for k in knobs.tolist():
            recipe = _turn(recipe, {k: trend.KNOBS[k]}, rng)
        return recipe

    def attempt(self, recipe: dict[str, Any], mine: np.ndarray) -> tuple[np.ndarray, bool]:
        return self.series(recipe), True


def _turn(recipe: dict[str, Any], knobs: dict[str, tuple], rng: np.random.Generator) -> dict[str, Any]:
    knob = list(knobs)[rng.integers(len(knobs))]
    others = [v for v in knobs[knob] if v != recipe[knob]]
    return {**recipe, knob: others[rng.integers(len(others))]}
