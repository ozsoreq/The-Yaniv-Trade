"""Low risk, high risk or custom.

The settings of the first two come from the trained model (modes_search.py). Choosing one uses its settings and the
model together, because they were found together. It is always the owner's choice: a newer training is offered, never
switched on by itself. Custom means that the owner sets every value, so any saved change leaves the mode.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from datetime import date
from typing import Any

from sqlalchemy import desc, select

from .capabilities import BY_KEY, effective, trading_id
from .market.profiles import MIN_DAYS
from .modes_search import MODES
from .risk import ALWAYS_ON
from .store import db
from .study import Study
from .universe import SYMBOLS

FIRST_DAYS = 6  # enough for a first model; it is trained again as more days come in
MOST_DAYS = 60
NEW_DAYS = 5
NEEDS = MIN_DAYS + FIRST_DAYS
NAMES = {"low": "Low risk", "high": "High risk"}
KEPT = ("phone_alerts", "weekly_retune")  # no trading settings


class Modes(Study):
    name, module = "modes", "yaniv.modes_search"

    def waits_for(self) -> dict[str, Any] | None:
        days = self.store.days()
        if len(days) < NEEDS:
            return {"stored": len(days), "needs": NEEDS}
        last = self.repo.get("modes_run")
        if not last:
            return None
        if not self.repo.settings()[1]["all"]["weekly_retune"]["enabled"]:
            return {"off": True}
        usable, goal = min(len(days) - MIN_DAYS, MOST_DAYS), min(2 * last["days"], MOST_DAYS)
        fresh = sum(d.isoformat() > last["to"] for d in days)
        if fresh >= NEW_DAYS or last["days"] < goal <= usable:
            return None
        return {"stored": len(days), "needs": goal + MIN_DAYS} if last["days"] < goal else {"new_days": fresh, "needs_new": NEW_DAYS}

    def job(self) -> dict[str, Any]:
        days = self.store.days()
        old = self._unfinished()
        if old and sum(d.isoformat() > old["check"][-1] for d in days) < NEW_DAYS:
            return old
        usable = days[MIN_DAYS:][-MOST_DAYS:]
        n = min(15, max(2, len(usable) // 4))
        return self._new_job(days, usable[:-n], usable[-n:])

    def save(self, result: dict[str, Any]) -> int:
        v = self.repo.add_version(db.mode_sets, result, result["why"] or "")
        self.repo.set("modes_run", {"days": result["learn"]["days"] + result["check"]["days"], "to": result["check"]["to"]})
        self.repo.audit("engine", "low-risk and high-risk modes trained" if not result["why"] else "the modes could not be trained", {"version": v})
        shutil.rmtree(self.folder, ignore_errors=True)
        return v

    def latest(self) -> dict[str, Any] | None:
        t = db.mode_sets.c
        rows = self.repo._rows(select(t.version, t.doc, t.created_at).order_by(desc(t.version)).limit(10))
        return next((r for r in rows if r["doc"]["modes"]), None)

    def current(self) -> tuple[str, int | None]:
        """The mode in use, and the training it comes from. Any other setting or model makes it custom."""
        now = self.repo.get("risk_mode") or {}
        if now.get("mode") not in MODES:
            return "custom", None
        same = now["trading"] == trading_id(self.repo.settings()[1], self.repo.instructions()[1]) and now["weights"] == self.repo.active_weights()[0].version
        return (now["mode"], now["set"]) if same else ("custom", None)

    def view(self) -> dict[str, Any]:
        mode, used = self.current()
        r = self.latest()
        found = None
        if r:
            doc = r["doc"]
            found = {"version": r["version"], "created_at": r["created_at"], **{k: doc[k] for k in ("learn", "check", "source", "goal", "examples", "quality")},
                     "modes": {m: {"facts": facts(x["settings"]), "learned": x["learned"], "checked": x["checked"]} for m, x in doc["modes"].items()}}
        return {**super().view(), "current": mode, "used_set": used, "set": found}

    def use(self, mode: str, version: int | None, who: str, check: Callable[[dict], dict]) -> None:
        """Switch to a mode. Raises ValueError with a sentence."""
        r = self.latest()
        if r is None:
            raise ValueError("The model has not been trained yet, so it has not chosen what this mode means.")
        if r["version"] != version:
            raise ValueError("The model was trained again since you opened this page. Reload it and look at the new values.")
        doc = r["doc"]
        _, now = self.repo.settings()
        wanted = doc["modes"][mode]["settings"]
        new = check({**wanted, "all": {**wanted["all"], **{k: now["all"][k] for k in KEPT}}})
        model, _ = self.repo.active_weights()
        weights = model.version
        if model.table != doc["table"]:
            weights = self.repo.add_version(
                db.weights, doc["table"], f"XGBoost trees behind the risk modes, training {version}", status="proposed", trained_from=date.fromisoformat(doc["learn"]["from"]),
                trained_to=date.fromisoformat(doc["learn"]["to"]), metrics={"kind": "fitted", "source": doc["source"], "modes": version, "fit_quality": doc["quality"], "gate2": None})
            self.repo.decide_weights(weights, True)
        if new != now:
            self.repo.add_version(db.capabilities, new, f"{NAMES[mode]}, training {version}")
        self.repo.set("risk_mode", {"mode": mode, "set": version, "weights": weights, "trading": trading_id(new, self.repo.instructions()[1])})
        # These settings were chosen on those days, so gate 2 can no longer count them as unseen
        self.repo.set("tuned_to", max(self.repo.get("tuned_to") or "", doc["learn"]["to"], doc["check"]["to"]))
        self.repo.audit(who, "risk mode changed", {"to": mode, "training": version})


def facts(doc: dict) -> list[dict[str, str]]:
    """The values that matter most, in the words of the interface."""
    def span(cap: str, param: str, factor: float = 1) -> str:
        xs = sorted({effective(doc, s, cap)[param] * factor for s in SYMBOLS})
        return f"{xs[0]:g}" if xs[0] == xs[-1] else f"{xs[0]:g}–{xs[-1]:g}"
    a = doc["all"]
    entry = "Strict" if a["breakout"]["min_flow"] >= BY_KEY["breakout"].params[2].default else "Loose, the model decides"
    return [
        {"label": "Most money in one trade", "value": f"{span('volatility_sizing', 'size_pct', ALWAYS_ON.max_position_pct / 100)}% of the account"},
        {"label": "Stop loss", "value": f"{span('stop_loss', 'vol_mult')}× the stock's normal 2-minute move"},
        {"label": "Profit target", "value": f"{span('profit_target', 'stop_mult')}× the stop distance"},
        {"label": "Longest hold", "value": f"{span('time_limit', 'seconds')} seconds"},
        {"label": "Expected move at least", "value": f"{a['cost_filter']['multiple']:g}× the cost"},
        {"label": "Entry rules", "value": entry},
        {"label": "Market must suit the setup", "value": "Yes" if a["market_filter"]["enabled"] else "No"},
        {"label": "Similar stocks at once", "value": f"{a['similar_limit']['per_group']:g}"},
        {"label": "Pause a stock after", "value": f"{a['losing_streak']['losses']:g} losses in a row, for {a['losing_streak']['minutes']:g} minutes"},
    ]


def in_words(result: dict[str, Any]) -> str:
    if result["why"]:
        return f"The first model could not be trained yet. {result['why']} It tries again with more days."
    return f"The XGBoost model was trained on {result['learn']['days']} days and chose what low risk and high risk mean. Pick a mode on the Capabilities screen."
