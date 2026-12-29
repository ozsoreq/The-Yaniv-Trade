"""The build plan's gates. Real money stays locked until gates 1 to 4 have passed on real evidence."""

from __future__ import annotations

import random
from datetime import UTC, date, datetime
from typing import Any

import numpy as np

from .backtest.runner import run_days
from .capabilities import diff_settings, trading_id
from .clock import is_trading_day, next_trading_day, ny_datetime, ny_today, session, trading_days
from .costs import FeeTable
from .market.events import NEWS_KINDS, CalendarEvent
from .store import db
from .store.files import BarStore
from .store.repo import Repo
from .strategy.model import Weights
from .testlab.lab import DRILLS
from .thresholds import (
    GAP_S,
    GATE_TRADES,
    GATE_UNSEEN_DAYS,
    MATCH_PROFIT_PCT,
    MATCH_S,
    MATCH_SHARE,
    MAX_COST_RATIO,
    MAX_DAYS_BETWEEN,
    NEW_DAYS_FOR_REPEAT,
    TRIAL_DAYS,
    TRIAL_TRADES,
    UNSEEN_TRADES,
)
from .thresholds import SMALL_LIVE_USD as SMALL_LIVE_USD
from .universe import ALL_SYMBOLS, SYMBOLS

TITLES = {
    1: "Collect data", 2: "Test on past data", 3: "Build the app", 4: "Mock trade", 5: "Small live trial", 6: "Scale up slowly",
}
NEEDS = {
    1: "At least two years of prices, and 20 sampled trading days with no unexplained gaps.",
    2: f"At least {GATE_TRADES} trades, and a profit after all costs on {GATE_UNSEEN_DAYS} unseen days, with at least {UNSEEN_TRADES} trades there. The profit must be "
       "too steady to be luck, cover the running cost, and not become a loss when the same trades cost double.",
    3: "Every safety limit and every failure is triggered on purpose from the Test tab and works.",
    4: f"At least {TRIAL_DAYS} trading days and {TRIAL_TRADES} trades on live prices, with the setup that passed gate 2. At least {MATCH_SHARE:.0%} of the trades must be the "
       "same as in a replay of those days, with a similar profit.",
    5: "At least 20 trading days at about $750 per position. Real cost is at most 1.25 times the assumed cost, and the strategy is still profitable at full-size costs.",
    6: "Position size doubles at most once a month, and only after a profitable month.",
}


class GateError(ValueError):
    """A sentence for the user explaining why a step is not possible yet."""


def status(repo: Repo) -> list[dict[str, Any]]:
    saved = repo.get("gates", {})
    return [{"gate": n, "title": TITLES[n], "needs": NEEDS[n], **(saved.get(str(n)) or {"passed": False, "checks": [], "at": None})} for n in TITLES]


def _entry(repo: Repo, n: int) -> dict[str, Any]:
    return repo.get("gates", {}).get(str(n)) or {}


def passed(repo: Repo, n: int) -> bool:
    return bool(_entry(repo, n).get("passed"))


def record(repo: Repo, n: int, result: dict[str, Any], who: str = "engine") -> dict[str, Any]:
    """`result["setup"]`, if given, says what exactly was tested."""
    entry = {"passed": bool(result["passed"]), "checks": result["checks"], "at": datetime.now(UTC).isoformat(timespec="seconds"),
             "setup": result.get("setup")}
    saved = repo.get("gates", {})
    saved[str(n)] = entry
    repo.set("gates", saved)
    repo.audit(who, f"gate {n} {'passed' if entry['passed'] else 'not passed'}", {"checks": entry["checks"]})
    return entry


# -- from the tested setup to real money -----------------------------------------------------------------


def _missing(repo: Repo) -> str | None:
    for n in (1, 2, 3, 4):
        if not passed(repo, n):
            return f"Gate {n} ({TITLES[n].lower()}) has not passed yet."
    return None


def lineage(repo: Repo, settings: dict, instructions: dict, train_days: int, model: str) -> str | None:
    """The passed gate 2 that weights fitted this way descend from: same settings, same way of learning, same kind of model."""
    s = _entry(repo, 2).get("setup") if passed(repo, 2) else None
    if not s or s.get("model", "ridge") != model or s["train_days"] != train_days:
        return None
    return s["id"] if s["trading"] == trading_id(settings, instructions) else None


def setup_problem(repo: Repo) -> str | None:
    """Why the setup in use now is not the one that passed gate 2, or None."""
    tested = _entry(repo, 2).get("setup")
    if not tested:
        return "The setup that gate 2 tested was not recorded. Run gate 2 again."
    weights, info = repo.active_weights()
    if weights.kind == "starting":
        return "The signal weights are still the hand-set starting guesses. Approve the weights that gate 2 proposed, under Signal weights."
    if (info["metrics"] or {}).get("gate2") != tested["id"]:
        return "The signal weights in use were not made the way gate 2 tested. Approve the weights that gate 2 proposed, under Signal weights."
    if trading_id(repo.settings()[1], repo.instructions()[1]) != tested["trading"]:
        return "The settings differ from the ones that gate 2 tested: " + "; ".join(differences(repo)[:3]) + "."
    return None


def differences(repo: Repo) -> list[str]:
    """What is set differently now from what gate 2 tested, in words."""
    tested = _entry(repo, 2).get("setup")
    if not tested:
        return ["the tested setup was not recorded"]
    old, new = repo.version(db.capabilities, tested["settings_version"]), repo.settings()[1]
    out = [f"{c['capability']}{' for ' + c['stock'] if c['stock'] else ''}, {c['setting'].lower()}: tested {c['from']}, now {c['to']}"
           for c in diff_settings(old, new) if c["capability"] not in ("Phone alerts", "Automatic coach")]
    was, now = repo.version(db.stock_instructions, tested["instructions_version"]), repo.instructions()[1]
    out += [f"{s} is switched {'on' if now[s]['active'] else 'off'}" for s in now if now[s]["active"] != was[s]["active"]]
    out += [f"the trading rules of {s}" for s in now if now[s].get("rules") != was[s].get("rules")]
    if (repo.active_weights()[1]["metrics"] or {}).get("gate2") != tested["id"]:
        out.append("the signal weights were not made the way gate 2 tested")
    return out


def live_allowed(repo: Repo) -> str | None:
    """Why the switch to real money is locked, or None."""
    if why := _missing(repo) or setup_problem(repo):
        return why
    paper, tested = _entry(repo, 4).get("setup") or {}, _entry(repo, 2)["setup"]
    if (paper.get("gate2"), paper.get("trading")) != (tested["id"], tested["trading"]):
        return "The mock trial that passed used another setup. Run a new mock trial."
    return None


def live_revoked(repo: Repo) -> str | None:
    """Why trading that is already live must stop, or None. Settings may change after the switch; the gates must hold."""
    return _missing(repo)


# -- 2. past data ------------------------------------------------------------------------------------------


def look_refused(repo: Repo, unseen: list[date]) -> str | None:
    """Days that were looked at once are not unseen any more. Why gate 2 may not run on `unseen` now, or None."""
    looks = repo.get("gate2_looks", [])
    if looks:
        last = max(x["to"] for x in looks)
        newer = sum(d.isoformat() > last for d in unseen)
        if newer < NEW_DAYS_FOR_REPEAT:
            return (f"Gate 2 already looked at the unseen days up to {last}. Looking again would only find luck. It can run again when the last "
                    f"{GATE_UNSEEN_DAYS} days hold {NEW_DAYS_FOR_REPEAT} newer trading days; there are {newer} now.")
    tuned = repo.get("tuned_to")
    if tuned and unseen[0].isoformat() <= tuned:
        return f"Some of these last {len(unseen)} days were already used while trying ideas (up to {tuned}). Gate 2 needs days that no backtest has seen."
    return None


def record_past(repo: Repo, out: dict[str, Any], unseen: list[date], setup: dict[str, Any], who: str) -> dict[str, Any]:
    """Record a gate 2 run. Every run stays on the list, whatever comes after it."""
    look = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "from": unseen[0].isoformat(), "to": unseen[-1].isoformat(), "passed": out["passed"],
            "net": out["holdout"]["net"], "trades": out["holdout"]["trades"], "score": out["t_value"]}
    repo.audit(who, "gate 2 looked at the unseen days", look)
    repo.set("gate2_looks", [*repo.get("gate2_looks", []), look])
    return record(repo, 2, {**out, "setup": setup}, who)


def calendar_gap(events: list[CalendarEvent], start: date, end: date) -> str | None:
    """Which reports the calendar lacks between two days, or None."""
    lacks = []
    for kind, longest in MAX_DAYS_BETWEEN.items():
        for sym in SYMBOLS if kind == "earnings" else (None,):
            days = sorted(e.day for e in events if e.kind == kind and e.symbol == sym and start <= e.day <= end)
            edges = [start, *days, end]
            if hole := next(((a, b) for a, b in zip(edges, edges[1:], strict=False) if (b - a).days > longest), None):
                lacks.append(f"{sym + ' earnings' if sym else NEWS_KINDS[kind]} between {hole[0]} and {hole[1]}")
    if not lacks:
        return None
    return f"no {'; no '.join(lacks[:3])}{f'; and {len(lacks) - 3} more' if len(lacks) > 3 else ''}. Run yaniv refresh first."


def _result(checks: list[tuple[str, bool, str]]) -> dict[str, Any]:
    return {"passed": all(ok for _, ok, _ in checks), "checks": [{"name": n, "ok": bool(ok), "detail": d} for n, ok, d in checks]}


# -- 1. data -------------------------------------------------------------------------------------------


def day_gaps(store: BarStore, day: date) -> list[str]:
    """Stretches of more than a minute without any quote."""
    s, out = session(day), []
    for sym in ALL_SYMBOLS:
        c = store.columns(day, sym)
        fresh = c["ts"][c["age"] <= 1]
        edges = np.concatenate([[s.open_ts], fresh, [s.close_ts]])
        longest = int(np.diff(edges).max())
        if longest > GAP_S:
            out.append(f"{day} {sym}: {longest} seconds without a quote")
    return out


def check_data(store: BarStore, seed: int | None = None) -> dict[str, Any]:
    days = store.days()
    if not days:
        return _result([("Prices downloaded", False, "no days stored")])
    expected = trading_days(days[0], days[-1])
    missing = sorted(set(expected) - set(days))
    sample = random.Random(seed).sample(days, min(20, len(days)))
    gaps = [g for d in sorted(sample) for g in day_gaps(store, d)]
    sources = {store.source(d) for d in days}
    return _result([
        ("Real market data", not sources & {"synthetic", "unknown"}, "source: " + ", ".join(sorted(sources))),
        ("At least two years of prices", (days[-1] - days[0]).days >= 725, f"{days[0]} to {days[-1]}, {len(days)} trading days"),
        ("No missing trading days", not missing, "none missing" if not missing else f"{len(missing)} missing, first {missing[0]}"),
        ("20 sampled days have no gaps", len(sample) >= 20 and not gaps, "; ".join(gaps[:3]) or f"{len(sample)} days sampled"),
    ])


# -- 3. drills -----------------------------------------------------------------------------------------


def check_drills(repo: Repo) -> dict[str, Any]:
    done = repo.get("drills", {})
    return _result([(d.label, bool(done.get(k, {}).get("passed")), done.get(k, {}).get("text", "not tried yet")) for k, d in DRILLS.items()])


# -- 4. paper ------------------------------------------------------------------------------------------


def start_trial(repo: Repo, now: float, who: str) -> dict[str, Any]:
    """Freeze the tested setup for the paper trial. A day counts only if the whole session was in the trial."""
    for n in (1, 2, 3):
        if not passed(repo, n):
            raise GateError(f"Gate {n} ({TITLES[n].lower()}) must pass before the mock trial.")
    if (repo.get("trial") or {}).get("active"):
        raise GateError("A mock trial is already running.")
    if why := setup_problem(repo):
        raise GateError(why)
    today = ny_datetime(now).date()
    start = today if is_trading_day(today) and now < session(today).open_ts else next_trading_day(today)
    tested = _entry(repo, 2)["setup"]
    trial = {"start": start.isoformat(), "active": True, "settings_version": repo.settings()[0], "instructions_version": repo.instructions()[0],
             "weights_version": repo.active_weights()[0].version, "fees": repo.fees(), "gate2": tested["id"], "trading": tested["trading"]}
    repo.set("trial", trial)
    repo.audit(who, "mock trial started", {k: v for k, v in trial.items() if k != "fees"})
    return trial


def end_trial(repo: Repo, who: str) -> dict[str, Any]:
    """Give the trial up. Its days no longer count, also not for a gate 4 that already passed."""
    old = repo.get("trial") or {}
    if old.get("active"):
        repo.set("trials_ended", [*repo.get("trials_ended", []), {**old, "active": False}])
        if passed(repo, 4):
            record(repo, 4, _result([("Mock trial", False, "the trial was ended")]), who)
    if not old.get("completed"):
        repo.set("trial", {"active": False})
    repo.audit(who, "mock trial ended early", {"start": old.get("start")})
    return repo.get("trial") or {"active": False}


def finish_trial(repo: Repo) -> None:
    """The switch to live completes the trial: settings unlock, and its days stay on record."""
    trial = repo.get("trial") or {}
    if trial.get("active"):
        repo.set("trial", {**trial, "active": False, "completed": True, "end": ny_today().isoformat()})


def trial_days(repo: Repo) -> list[dict[str, Any]]:
    """The finished days that count for gate 4."""
    trial = repo.get("trial") or {}
    if not trial.get("start") or not (trial.get("active") or trial.get("completed")):
        return []
    return [d for d in repo.daily("paper", date.fromisoformat(trial["start"])) if d["day"].isoformat() <= trial.get("end", "9999")]


def replay_trial(repo: Repo, store: BarStore) -> dict[str, Any] | None:
    """Replay the trial's days with everything the trial recorded: settings, instructions, weights and prices."""
    trial, days = repo.get("trial") or {}, trial_days(repo)
    if not days or not {d["day"] for d in days} <= set(store.days()) or not {"fees", *_VERSIONS} <= trial.keys():
        return None
    r = run_days(store, [d["day"] for d in days], repo.version(db.capabilities, trial["settings_version"]),
                 repo.version(db.stock_instructions, trial["instructions_version"]),
                 Weights(repo.version(db.weights, trial["weights_version"]), trial["weights_version"]), FeeTable(trial["fees"]),
                 repo.events(days[0]["day"], days[-1]["day"]), days[0]["start_equity"])
    return {"trades": r.trades}


_VERSIONS = ("settings_version", "instructions_version", "weights_version")


def match_trades(a: list[dict], b: list[dict]) -> list[tuple[dict, dict]]:
    """Pair up the same decision in two lists: same stock, side and setup, entered within a few seconds."""
    left, out = sorted(b, key=lambda t: t["entry_ts"]), []
    for t in sorted(a, key=lambda t: t["entry_ts"]):
        same = [x for x in left if all(x[k] == t[k] for k in ("symbol", "side", "setup")) and abs(x["entry_ts"] - t["entry_ts"]) <= MATCH_S]
        if same:
            best = min(same, key=lambda x: abs(x["entry_ts"] - t["entry_ts"]))
            left.remove(best)
            out.append((t, best))
    return out


def check_paper(repo: Repo, replay: dict[str, Any] | None) -> dict[str, Any]:
    """`replay` holds the trades of replaying the trial's days, see `replay_trial`."""
    trial, days = repo.get("trial") or {}, trial_days(repo)
    if not (trial.get("active") or trial.get("completed")):
        return _result([("Mock trial started", False, "start it from the gates panel")])
    counted = {d["day"] for d in days}
    trades = [t for t in repo.trades("paper", date.fromisoformat(trial["start"])) if ny_datetime(t["entry_ts"]).date() in counted]
    same = all(d["settings_version"] == trial.get("settings_version") for d in days) and all(t[k] == trial.get(k) for t in trades for k in _VERSIONS)
    checks = [
        (f"At least {TRIAL_DAYS} trading days", len(days) >= TRIAL_DAYS, f"{len(days)} days"),
        (f"At least {TRIAL_TRADES} trades", len(trades) >= TRIAL_TRADES, f"{len(trades)} trades"),
        ("The same setup on every day", same and bool(days), "nothing changed" if same else "settings, instructions or weights changed during the trial"),
    ]
    if replay is None:
        checks.append(("Close to a replay of the same days", False, "the replay needs stored prices for every trial day"))
    else:
        theirs = replay["trades"] or []
        pairs = match_trades(trades, theirs)
        most = max(len(trades), len(theirs))
        share = len(pairs) / most if most else 0.0
        a, b = (sum(p[i]["net"] for p in pairs) for i in (0, 1))
        money = days[0]["start_equity"] if days else 10_000
        checks += [
            (f"At least {MATCH_SHARE:.0%} of the trades are the same as in the replay", share >= MATCH_SHARE,
             f"{len(pairs)} the same, of {len(trades)} in mock and {len(theirs)} in the replay"),
            (f"Similar profit on those trades (within {MATCH_PROFIT_PCT:g}% of the account)", bool(pairs) and abs(a - b) <= MATCH_PROFIT_PCT / 100 * money,
             f"${a:,.2f} against ${b:,.2f}"),
        ]
    return {**_result(checks), "setup": {k: trial.get(k) for k in ("gate2", "trading", *_VERSIONS)}}


# -- 5. small live trial -------------------------------------------------------------------------------


def check_small_live(repo: Repo) -> dict[str, Any]:
    days, trades = repo.daily("live"), repo.trades("live")
    checks = [(f"At least {TRIAL_DAYS} trading days", len(days) >= TRIAL_DAYS, f"{len(days)} days")]
    if not trades:
        return _result([*checks, ("Trades to measure", False, "none yet")])
    fees = FeeTable(repo.fees())
    paid = sum(t["cost"] for t in trades)
    assumed = sum(sum(fees.round_trip(t["entry_price"], t["qty"], 2 * abs(t["fills"][0]["touch"] - t["fills"][0]["mid"])).values()) for t in trades)
    ratio = paid / assumed if assumed else 0.0
    # Percentage results do not depend on size, so scale this trial up to full-size positions
    notional = sum(t["entry_price"] * t["qty"] for t in trades)
    net_bps = sum(t["net"] for t in trades) / notional * 1e4
    checks += [
        (f"Real cost at most {MAX_COST_RATIO}× the assumed cost", ratio <= MAX_COST_RATIO, f"{ratio:.2f}×"),
        ("Still profitable at full-size costs", net_bps > 0, f"{net_bps:+.2f} bps per trade after costs"),
    ]
    return _result(checks)


# -- 6. scaling ----------------------------------------------------------------------------------------


def scale_up_blocked(repo: Repo, today: date) -> str | None:
    """Why the position size cannot be doubled now, or None."""
    if not passed(repo, 5):
        return "Gate 5 (small live trial) has not passed yet."
    cap = repo.get("live_cap") or {}
    since = date.fromisoformat(cap["since"]) if cap.get("since") else None
    if since and (today - since).days < 30:
        return f"The size last changed on {since}. It can double at most once a month."
    month = [d for d in repo.daily("live") if (today - d["day"]).days <= 30]
    if not month or sum(d["net"] for d in month) <= 0:
        return "The last 30 days were not profitable after costs."
    return None
