"""The build plan's gates. Real money stays locked until gates 1 to 4 have passed on real evidence."""

from __future__ import annotations

import random
from datetime import UTC, date, datetime
from typing import Any

import numpy as np

from .clock import session, trading_days
from .costs import FeeTable
from .store.files import BarStore
from .store.repo import Repo
from .testlab.lab import DRILLS
from .universe import ALL_SYMBOLS

TITLES = {
    1: "Collect data", 2: "Test on past data", 3: "Build the app", 4: "Paper trade", 5: "Small live trial", 6: "Scale up slowly",
}
NEEDS = {
    1: "At least two years of prices, and 20 sampled trading days with no unexplained gaps.",
    2: "At least 500 trades, and a profit after all costs on 60 or more unseen days. It must cover the running cost, and must not become a loss when costs are doubled.",
    3: "Every safety limit and every failure is triggered on purpose from the Test tab and works.",
    4: "At least 20 trading days on live prices, with results close to a replay of the same days.",
    5: "At least 20 trading days at about $750 per position. Real cost is at most 1.25 times the assumed cost, and the strategy is still profitable at full-size costs.",
    6: "Position size doubles at most once a month, and only after a profitable month.",
}
TRIAL_DAYS = 20
SMALL_LIVE_USD = 750.0
MAX_COST_RATIO = 1.25
GAP_S = 60


def status(repo: Repo) -> list[dict[str, Any]]:
    saved = repo.get("gates", {})
    return [{"gate": n, "title": TITLES[n], "needs": NEEDS[n], **(saved.get(str(n)) or {"passed": False, "checks": [], "at": None})} for n in TITLES]


def passed(repo: Repo, n: int) -> bool:
    return bool((repo.get("gates", {}).get(str(n)) or {}).get("passed"))


def record(repo: Repo, n: int, result: dict[str, Any], who: str = "engine") -> dict[str, Any]:
    entry = {"passed": bool(result["passed"]), "checks": result["checks"], "at": datetime.now(UTC).isoformat(timespec="seconds")}
    saved = repo.get("gates", {})
    saved[str(n)] = entry
    repo.set("gates", saved)
    repo.audit(who, f"gate {n} {'passed' if entry['passed'] else 'not passed'}", {"checks": entry["checks"]})
    return entry


def live_allowed(repo: Repo) -> str | None:
    """Why real money is still locked, or None."""
    for n in (1, 2, 3, 4):
        if not passed(repo, n):
            return f"Gate {n} ({TITLES[n].lower()}) has not passed yet."
    return None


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
    sources = {store.source(d) for d in sample}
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


def check_paper(repo: Repo, replay: dict[str, float] | None) -> dict[str, Any]:
    """`replay` holds the net result and trade count of replaying the trial's days with the trial's settings."""
    trial = repo.get("trial") or {}
    if not trial.get("start"):
        return _result([("Paper trial started", False, "start it from the gates panel")])
    start = date.fromisoformat(trial["start"])
    days = [d for d in repo.daily("paper", start)]
    trades = repo.trades("paper", start)
    checks = [(f"At least {TRIAL_DAYS} trading days", len(days) >= TRIAL_DAYS, f"{len(days)} days")]
    if replay is None:
        checks.append(("Close to a replay of the same days", False, "the replay needs stored prices for every trial day"))
    else:
        net = sum(t["net"] for t in trades)
        money = days[0]["start_equity"] if days else 10_000
        per_trade = lambda n, k: n / k if k else 0.0  # noqa: E731
        a, b = per_trade(net, len(trades)), per_trade(replay["net"], replay["trades"])
        count_ok = abs(len(trades) - replay["trades"]) <= max(3, 0.25 * replay["trades"])
        checks += [
            ("Similar number of trades (within 25%)", count_ok, f"{len(trades)} against {replay['trades']:.0f} in the replay"),
            ("Similar profit (within 0.25% of the account)", abs(net - replay["net"]) <= 0.0025 * money, f"${net:,.2f} against ${replay['net']:,.2f}, or ${a:,.2f} against ${b:,.2f} per trade"),
        ]
    return _result(checks)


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
