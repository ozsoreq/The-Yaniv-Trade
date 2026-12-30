"""Stocks that join an engine which is already running: nothing that is there gets lost, and they wait for their turn."""

from __future__ import annotations

import shutil

import httpx
import numpy as np
import pytest
from conftest import DAY
from sqlalchemy import delete
from test_coach import stand_in

from yaniv import day_search, modes
from yaniv.backtest.runner import run_day
from yaniv.capabilities import default_settings, trading_id
from yaniv.config import Config
from yaniv.costs import DEFAULT_FEES, FeeTable
from yaniv.history import History
from yaniv.jobs import refresh_profiles
from yaniv.modes import Modes
from yaniv.sources.sec import Sec
from yaniv.store import db
from yaniv.store.files import BarStore
from yaniv.store.repo import Repo
from yaniv.strategy.model import PEERS, Weights, inputs
from yaniv.universe import ALL_SYMBOLS, FIRST_SYMBOLS, GUIDES, NEEDED, STOCKS, SYMBOLS, default_instructions

NEW = SYMBOLS[10:]


def old_repo(tmp_path) -> Repo:
    """An engine as it was with ten stocks, with a changed setting and high risk in use."""
    repo = Repo(db.connect(f"sqlite:///{tmp_path}/old.db"))
    repo.seed()
    with repo.engine.begin() as c:
        for t in (db.stocks, db.stock_fundamentals, db.earnings_events):
            c.execute(delete(t).where(t.c.symbol.in_(NEW)))
    settings, ins = repo.settings()[1], repo.instructions()[1]
    settings["stocks"] = {s: v for s, v in settings["stocks"].items() if s not in NEW}
    settings["stocks"].setdefault("NVDA", {})["position_size"] = {"pct": 40}
    ins = {s: v for s, v in ins.items() if s not in NEW}
    repo.add_version(db.capabilities, settings, "mine")
    repo.add_version(db.stock_instructions, ins, "mine")
    repo.set("risk_mode", {"mode": "high", "set": 1, "weights": 1, "trading": trading_id(settings, ins, FIRST_SYMBOLS)})
    return repo


def test_new_stocks_join_and_nothing_else_changes(tmp_path):
    repo = old_repo(tmp_path)
    assert set(repo.instructions()[1]) == set(SYMBOLS), "readable even before they joined"
    kept = repo.settings()[1]["stocks"]
    repo.seed()
    (v, settings), ins = repo.settings(), repo.instructions()[1]
    assert set(ins) == set(SYMBOLS) and {s: x for s, x in settings["stocks"].items() if s not in NEW} == kept
    assert all(settings["stocks"].get(s) == default_settings()["stocks"].get(s) for s in NEW)
    assert repo.get("risk_mode")["trading"] == trading_id(settings, ins), "high risk stays in use"
    assert {e["symbol"] for e in repo.earnings()} == set(SYMBOLS) and all(repo.fundamentals(s) for s in SYMBOLS)
    repo.seed()
    assert repo.settings()[0] == v, "once"


def test_settings_that_were_changed_by_hand_stay_custom(tmp_path):
    repo = old_repo(tmp_path)
    repo.set("risk_mode", {**repo.get("risk_mode"), "trading": "another"})
    repo.seed()
    assert repo.get("risk_mode")["trading"] == "another"


@pytest.fixture
def without(store, tmp_path) -> BarStore:
    """The stored days as they were before the new stocks."""
    root = tmp_path / "bars"
    shutil.copytree(store.root / "bars_1s", root / "bars_1s", ignore=shutil.ignore_patterns(*(f"{s}.parquet" for s in NEW)))
    return BarStore(root)


def test_stored_days_stay_usable_and_are_filled_in(store, without, tmp_path, settings, instructions):
    days = store.days()
    assert without.days() == days and without.days(whole=True) == [] and store.days(whole=True) == days
    p, bars = without.profiles_before(DAY), without.load(DAY)
    assert bars["AVGO"] == {} and not p["AVGO"].usable and p["NVDA"].usable
    old = Weights.starting(SYMBOLS)
    args = (settings, instructions, old, FeeTable(DEFAULT_FEES), [], 10_000)
    assert {t["symbol"] for t in run_day(DAY, bars, p, *args).trades} <= set(FIRST_SYMBOLS)
    repo = Repo(db.connect(f"sqlite:///{tmp_path}/x.db"))
    repo.seed()
    assert refresh_profiles(repo, without)
    for d in days:
        shutil.copy2(store.path(d, "AVGO"), without.path(d, "AVGO"))
    now = without.profiles_before(DAY)
    assert now["AVGO"].usable and not now["MU"].usable, "the summary of a day is made anew when a stock comes in"
    np.testing.assert_allclose(now["AVGO"].vol_2min_bps, store.profiles_before(DAY)["AVGO"].vol_2min_bps)


def test_days_without_the_new_stocks_are_loaded_again(store, without):
    days = store.days()
    def missing(st):
        return History(Config(), st, lambda: None).missing(days[-1], len(days) - 1)
    assert missing(store) == [] and set(missing(without)) == set(days[:-1])


def test_training_waits_for_most_of_the_new_prices(tmp_path):
    c = stand_in(tmp_path, 60)
    m = Modes(c.repo, c.store, lambda *_: None)
    c.store.behind = 30
    assert m.waits_for() == {"joining": 30}
    c.store.behind = 6
    assert modes.WHOLE == 0.9 and m.waits_for() is None


def test_a_model_of_before_sees_no_stock_it_does_not_know(bars, profiles):
    from yaniv.market.signals import SymbolState
    states = {s: SymbolState(s, profiles[s]) for s in ALL_SYMBOLS}
    for i in range(1200):
        for s, st in states.items():
            if (b := bars[s].get(min(bars["SPY"]) + i)) is not None:
                st.update(i, b)
                st.compute()
    assert {"AVGO", "MU"} <= set(PEERS["NVDA"])
    few = {s: st for s, st in states.items() if s not in NEW}
    now = inputs(states, "NVDA", "QQQ", 1, 0.0)
    assert inputs(states, "NVDA", "QQQ", 1, 0.0, FIRST_SYMBOLS) == inputs(few, "NVDA", "QQQ", 1, 0.0) != now
    old = Weights({"trees": {"breakout": [0.01]}, "symbols": list(FIRST_SYMBOLS)})
    assert old.symbols == list(FIRST_SYMBOLS) and not old.has("AVGO", "breakout")


async def test_exxon_has_reports_of_two_companies():
    def answer(q: httpx.Request) -> httpx.Response:
        new = q.url.path.endswith("CIK0002115436.json")
        days = ["2026-10-30", "2026-07-31"] if new else ["2026-05-01", "2026-01-30", "2025-10-31"]
        recent = {"form": ["8-K"] * len(days), "accessionNumber": [f"{d}x" for d in days], "items": ["2.02,9.01"] * len(days), "filingDate": days,
                  "acceptanceDateTime": [f"{d}T10:31:00.000Z" for d in days], "reportDate": days}
        return httpx.Response(200, json={"filings": {"recent": recent, "files": []}})
    x = STOCKS["XOM"]
    got = await Sec("x", httpx.MockTransport(answer)).all_reports((x.cik, *x.old_ciks))
    assert [str(r["day"]) for r in got] == ["2026-10-30", "2026-07-31", "2026-05-01", "2026-01-30", "2025-10-31"]


def test_what_is_written_about_each_stock():
    assert len(FIRST_SYMBOLS) == 10 == len(NEW) and set(FIRST_SYMBOLS) | set(GUIDES) == NEEDED
    ins = default_instructions()
    for s in NEW:
        x = STOCKS[s]
        assert x.moves_it and x.how and x.stay_out and len(x.revenue_bn) == 5 and x.next_report[0] <= x.next_report[1] and ins[s]
        assert x.rules["guide"] in GUIDES and set(x.rules.get("avoid_reports_of", [])) <= set(SYMBOLS) - {s}


def test_the_news_measurement_leaves_out_what_is_not_there_yet(store, without):
    """It ended with an error on days that did not have the new stocks."""
    days = store.days()
    job = {"root": str(without.root), "days": [str(d) for d in days], "covered": {}, "news": []}
    k = SYMBOLS.index("AVGO")
    t, whole = day_search.table(job)
    assert set(t["stock"]) == set(range(10)) and len(whole) == 10 * (len(days) - day_search.MIN_DAYS)
    for d in days[1:]:
        shutil.copy2(store.path(d, "AVGO"), without.path(d, "AVGO"))
    t, _ = day_search.table(job)
    joined = min(t["day"][t["stock"] == k], default=None)
    assert joined == day_search.MIN_DAYS + 1, "after enough days of its own"
