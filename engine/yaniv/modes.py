"""Low risk, high risk or custom.

The settings of the first two come from the trained model (modes_search.py). Choosing one uses its settings and the
model together, because they were found together. It is always the owner's choice: a newer training is offered, never
switched on by itself. A mode can also be chosen before the first training is done, and then it starts right after it.
Custom means that the owner sets every value, so any saved change leaves the mode.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from datetime import date
from typing import Any

from sqlalchemy import desc, select

from .capabilities import BY_KEY, complete, effective, trading_id
from .market.profiles import MIN_DAYS
from .modes_search import MODES
from .pace import limits
from .risk import ALWAYS_ON
from .store import db
from .store.files import BarStore
from .store.repo import Repo
from .study import CODE, Study
from .universe import SYMBOLS

FIRST_DAYS = 6  # enough for a first model; it is trained again as more days come in
MOST_DAYS = 60
NEW_DAYS = 5
NEEDS = MIN_DAYS + FIRST_DAYS
NAMES = {"low": "Low risk", "high": "High risk"}
WHOLE = 0.9  # the share of the stored days that must have every stock before it trains
KEPT = ("phone_alerts", "weekly_retune")  # no trading settings


class Modes(Study):
    name, module = "modes", "yaniv.modes_search"

    def __init__(self, repo: Repo, store: BarStore, tell: Callable[[dict[str, Any], int], Any], command: list[str] | None = None):
        super().__init__(repo, store, tell, command)
        self.next: str | None = repo.get("risk_next")  # chosen before there was a trained model

    def waits_for(self) -> dict[str, Any] | None:
        days = self.store.days()
        if len(days) < NEEDS:
            return {"stored": len(days), "needs": NEEDS}
        last = self.repo.get("modes_run")
        if (joined := len(self.store.days(whole=True))) < WHOLE * len(days):
            return {"joining": len(days) - joined}  # otherwise it would learn the new stocks from a few days only
        if not last:
            return None
        if not self.repo.settings()[1]["all"]["weekly_retune"]["enabled"]:
            return {"off": True}
        if last.get("code") != CODE:
            return None  # the rules for making a trade changed, so what it found does not hold any more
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
        self.repo.set("modes_run", {"code": CODE, "version": v, "days": result["learn"]["days"] + result["check"]["days"], "to": result["check"]["to"]})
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
            last = self.repo.get("modes_run") or {}
            found = {"outdated": last.get("code") != CODE, "version": r["version"], "created_at": r["created_at"], **{k: doc[k] for k in ("learn", "check", "source", "goal", "examples", "quality")},
                     "versions": len(doc.get("versions") or ()), "modes": {m: {"facts": facts(complete(x["settings"]), tuple(table_of(doc, m)["symbols"])), "learned": x["learned"], "checked": x["checked"], "goal": x.get("goal", doc["goal"])} for m, x in doc["modes"].items()}}
        return {**super().view(), "current": mode, "used_set": used, "next": self.next, "set": found}

    def choose(self, mode: str | None, who: str) -> None:
        """Remember a mode until the model is trained, or forget it with None."""
        if mode != self.next:
            self.repo.set("risk_next", mode)
            self.repo.audit(who, "risk mode chosen for after the training" if mode else "risk mode no longer waits for the training", {"mode": mode or self.next})
            self.next = mode

    def settings(self, mode: str, r: dict[str, Any]) -> dict:
        """The settings of a mode, with the owner's own choices about messages and the coach."""
        wanted, now = r["doc"]["modes"][mode]["settings"], self.repo.settings()[1]
        return {**wanted, "all": {**wanted["all"], **{k: now["all"][k] for k in KEPT}}}

    def use(self, mode: str, version: int | None, who: str, check: Callable[[dict], dict]) -> bool:
        """Switch to a mode, or remember it until the model is trained. Raises ValueError with a sentence."""
        r = self.latest()
        if r is None:
            self.choose(mode, who)
            return False
        if r["version"] != version:
            raise ValueError("The model was trained again since you opened this page. Reload it and look at the new values.")
        doc = r["doc"]
        now = self.repo.settings()[1]
        new = check(self.settings(mode, r))
        model, _ = self.repo.active_weights()
        weights = model.version
        table = table_of(doc, mode)
        if model.table != table:
            weights = self.repo.add_version(
                db.weights, table, f"XGBoost trees behind the risk modes, training {version}", status="proposed", trained_from=date.fromisoformat(doc["learn"]["from"]),
                trained_to=date.fromisoformat(doc["learn"]["to"]), metrics={"kind": "fitted", "source": doc["source"], "modes": version, "fit_quality": doc["quality"], "gate2": None})
            self.repo.decide_weights(weights, True)
        if new != now:
            self.repo.add_version(db.capabilities, new, f"{NAMES[mode]}, training {version}")
        self.repo.set("risk_mode", {"mode": mode, "set": version, "weights": weights, "trading": trading_id(new, self.repo.instructions()[1])})
        # These settings were chosen on those days, so gate 2 can no longer count them as unseen
        self.repo.set("tuned_to", max(self.repo.get("tuned_to") or "", doc["learn"]["to"], doc["check"]["to"]))
        self.repo.audit(who, "risk mode changed", {"to": mode, "training": version})
        self.choose(None, who)
        return True


def table_of(doc: dict[str, Any], mode: str) -> dict[str, Any]:
    """The model of a mode. Both share one, unless a mode needed a version that trades more often."""
    return doc["modes"][mode].get("table") or doc["table"]


def facts(doc: dict, symbols: tuple[str, ...] = SYMBOLS) -> list[dict[str, str]]:
    """The values that matter most, in the words of the interface, for the stocks that the model knows."""
    def span(cap: str, param: str, factor: float = 1) -> str:
        xs = sorted({effective(doc, s, cap)[param] * factor for s in symbols})
        return f"{xs[0]:g}" if xs[0] == xs[-1] else f"{xs[0]:g}–{xs[-1]:g}"
    a = doc["all"]
    entry = "Strict" if a["breakout"]["min_flow"] >= BY_KEY["breakout"].params[2].default else "Loose, the model decides"
    return [
        {"label": "Most money in one trade", "value": f"{span('volatility_sizing', 'size_pct', ALWAYS_ON.max_position_pct / 100)}% of the account"},
        {"label": "Stop loss", "value": f"{span('stop_loss', 'vol_mult')}× the stock's normal 2-minute move"},
        {"label": "Profit target", "value": f"{span('profit_target', 'stop_mult')}× the stop distance"},
        {"label": "Longest hold", "value": f"{span('time_limit', 'seconds', 1 / 60)} minutes"},
        {"label": "Expected move at least", "value": f"{a['cost_filter']['multiple']:g}× the cost"},
        {"label": "Entry rules", "value": entry},
        {"label": "Trades a day", "value": "{} to {}".format(*limits(a["trades_a_day"]))},
        {"label": "Market must suit the setup", "value": "Yes" if a["market_filter"]["enabled"] else "No"},
        {"label": "Similar stocks at once", "value": f"{a['similar_limit']['per_group']:g}"},
        {"label": "Pause a stock after", "value": f"{a['losing_streak']['losses']:g} losses in a row, for {a['losing_streak']['minutes']:g} minutes"},
    ]


def in_words(result: dict[str, Any], chosen: bool = False) -> str:
    if result["why"]:
        return f"The first model could not be trained yet. {result['why']} It tries again with more days."
    return f"The XGBoost model was trained on {result['learn']['days']} days and chose what low risk and high risk mean.{'' if chosen else ' Pick a mode on the Capabilities screen.'}"
