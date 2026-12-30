"""At least 30 and at most 50 trades a day, in every mode, without cramming them and without passing a safety limit."""

import copy
from collections import Counter

import pytest
from conftest import DAY
from test_algorithm import Bench

from yaniv import modes_search as ms
from yaniv.backtest.runner import run_day
from yaniv.broker.sim import SimBroker
from yaniv.capabilities import (
    SettingsError,
    default_settings,
    resolve_all,
    settings_hash,
    trading_id,
    validate,
)
from yaniv.clock import session
from yaniv.costs import FeeTable
from yaniv.model import LONG
from yaniv.pace import EASES, Pace, eased, limits, raised
from yaniv.strategy.model import Weights
from yaniv.trader import Trader
from yaniv.universe import SYMBOLS, default_instructions

S = session(DAY)
H = 3600


def replay(settings, bars, profiles, weights=None, instructions=None):
    return run_day(DAY, bars, profiles, settings, instructions or default_instructions(), weights or Weights.starting(SYMBOLS), FeeTable(), [], 10_000.0)


def ny(ts):
    return S.ny_seconds(ts) / H


# -- the clock behind it ------------------------------------------------------------------------------------------------


def test_only_hours_in_which_a_trade_may_open_count():
    p = Pace([(100, 200), (150, 300), (500, 700), (900, 900)], 30, 50)
    assert p.spans == [(100, 300), (500, 700)] and p.total == 400
    assert [p.passed(t) for t in (0, 100, 250, 400, 600, 9999)] == [0, 0, 150, 200, 300, 400]


def test_the_next_trade_is_due_after_its_share_of_the_day():
    p = Pace([(0, 9000)], 30, 50)  # 30 trades in 90% of 9000 seconds: one in 270
    assert p.late(0, 0, 0) == 0 and p.late(135, 0, 0) == pytest.approx(0.5) and p.late(270, 0, 0) == pytest.approx(1)
    assert p.late(4000, 4000, 20) == 0, "a trade resets it"
    assert p.late(9000, 0, 30) == 0, "nothing is forced once the number is reached"
    assert p.late(4100, 4000, 20) > p.late(4100, 4000, 25), "the more are missing, the shorter the wait"


def test_a_day_that_starts_late_is_not_crammed():
    p = Pace([(0, 9000)], 30, 50)
    assert p.late(7000 + 135, 7000, 0) == pytest.approx(1), "at most twice the usual speed"


def test_the_bar_drops_step_by_step():
    bars = [eased(9.0, 3.0, x / 100) for x in range(50, 250, 5)]
    assert bars[0] == 9.0 and eased(9.0, 3.0, 1) == 0 and bars == sorted(bars, reverse=True) and bars[-1] < -6
    assert EASES == 0.5


def test_the_bar_rises_when_trades_come_too_fast():
    p = Pace([(0, 9000)], 30, 50)
    assert p.ahead(900, 10) == 0 and p.ahead(900, 13) == 3 and p.ahead(9000, 50) == 0
    assert raised(3.0, 3.0, 0) == 3 and raised(3.0, 3.0, 2) == 12 and raised(0.0, 3.0, 1) == 3 and raised(0.0, 3.0, 0) == 0


# -- a whole day --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["as it starts", "low, picky", "high, picky", "low, eager", "high, eager"])
def test_every_mode_makes_30_to_50_trades(name, bars, profiles, settings):
    mode, _, level = name.partition(", ")
    doc = settings if not level else ms.at_level(ms.shape(mode), ms.LEVELS[0 if level == "picky" else -1])
    r = replay(doc, bars, profiles)
    assert 30 <= len(r.trades) <= 50, r.skipped
    forced = [t for t in r.trades if t["pace"]]
    assert all("Only taken to reach 30 trades today." in t["reason"] for t in forced)
    assert not any("Only taken" in t["reason"] for t in r.trades if not t["pace"])
    # Spread over the day, never at lunch, and the rest of the rules still hold
    hours = Counter(int(ny(t["entry_ts"])) for t in r.trades)
    assert max(hours.values()) <= 20 and max(hours) >= 14, hours
    assert all(9.58 <= ny(t["entry_ts"]) < 12 or 13.5 <= ny(t["entry_ts"]) < 15.84 for t in r.trades)
    if level != "eager":
        assert len(forced) > 10


def test_without_the_lower_number_a_picky_setup_hardly_trades(bars, profiles, settings):
    settings["all"]["trades_a_day"]["at_least"] = 0
    r = replay(settings, bars, profiles)
    assert len(r.trades) < 15 and not any(t["pace"] for t in r.trades)
    settings["all"]["trades_a_day"].update(enabled=False, at_least=30)
    assert [t["id"] for t in replay(settings, bars, profiles).trades] == [t["id"] for t in r.trades]


def test_even_a_model_that_expects_only_losses_trades(bars, profiles, settings):
    gloom = Weights({"trees": {"breakout": [-0.1], "pullback": [-0.1]}, "symbols": list(SYMBOLS)})
    r = replay(settings, bars, profiles, gloom)
    assert 27 <= len(r.trades) <= 30 and all(t["pace"] for t in r.trades)


def test_the_limit_can_be_lower(bars, profiles, settings):
    settings["all"]["trades_a_day"].update(at_least=5, at_most=8)
    r = replay(settings, bars, profiles)
    assert 5 <= len(r.trades) <= 8


def test_long_holds_make_room_for_the_next_trade(bars, profiles):
    doc = ms.at_level(ms.held(ms.shape("high"), 1800), ms.LEVELS[0])
    doc["all"]["flow_exit"]["enabled"] = False
    r = replay(doc, bars, profiles)
    assert len(r.trades) >= 27
    assert any(t["exit_reason"] == "made room for the next trade" for t in r.trades)


# -- it never passes a safety limit -------------------------------------------------------------------------------------


def test_nothing_is_forced_after_the_daily_loss_limit_or_the_kill_switch():
    for stop in (lambda t: t.stop_trading("daily loss limit reached"), lambda t: t.kill()):
        b = Bench()
        b.trader.last_entry = b.ts - 3 * H
        stop(b.trader)
        b.step(60)
        assert not b.trader.trades and b.trader.entries_today == 0


def test_real_money_never_trades_only_to_reach_a_number(profiles, rules):
    for mode, least in (("paper", 30), ("test", 30), ("live", 0)):
        t = Trader(session=S, broker=SimBroker(FeeTable()), rules=rules, profiles=profiles, weights=Weights.starting(SYMBOLS), fees=FeeTable(), mode=mode)
        assert (t.pace.least, t.trades_limit) == (least, 50)


def test_the_oldest_trade_ends_only_when_every_place_is_taken():
    b = Bench()
    for s in ("NVDA", "GOOGL"):
        assert b.open(s, LONG)
    b.trader.last_entry = S.open_ts
    b.step(3)
    assert len(b.trader.trades) == 2 and not any(t.exit_sent_ts for t in b.trader.trades.values())
    b.trader.last_entry = b.ts
    assert b.open("JPM", LONG)
    b.trader.last_entry = S.open_ts
    b.step(3)
    assert [t["symbol"] for t in b.trader.closed] == ["NVDA"] and b.trader.closed[0]["exit_reason"] == "made room for the next trade"


def test_the_number_of_trades_is_said_when_it_is_reached():
    b = Bench()
    b.trader.entries_today = 50
    b.step(2)
    v = b.trader.view()
    assert (v["trades_goal"], v["trades_limit"]) == (30, 50) and {x["why"] for x in v["stocks"].values()} == {"all 50 trades of today are made"}


def test_a_restart_keeps_the_time_of_the_last_trade():
    b = Bench()
    b.open("NVDA")
    j = b.trader.journal()
    assert j["last_entry"] == b.trader.last_entry > S.open_ts
    again = Bench()
    again.trader.recover({**j, "trades": [], "trade_rules": {}})
    assert again.trader.last_entry == j["last_entry"]
    older = Bench()
    older.trader.recover({k: v for k, v in {**j, "trades": [], "trade_rules": {}}.items() if k != "last_entry"})
    older.step()
    assert older.trader.last_entry == older.ts - 1, "a journal from before this existed starts counting now"


# -- the setting --------------------------------------------------------------------------------------------------------


def test_the_numbers_are_checked(settings):
    assert limits(settings["all"]["trades_a_day"]) == (30, 50)
    for change, words in (({"at_least": 51}, "cannot be above"), ({"at_most": 101}, "between 1 and 100")):
        doc = copy.deepcopy(settings)
        doc["all"]["trades_a_day"].update(change)
        with pytest.raises(SettingsError, match=words):
            validate(doc)
    settings["stocks"]["NVDA"] = {"trades_a_day": {"at_least": 1}}
    with pytest.raises(SettingsError, match="counts all stocks together"):
        validate(settings)


def test_a_setup_from_before_gets_the_numbers_and_keeps_its_id(settings, instructions):
    """Otherwise the risk mode in use would turn into custom with the update."""
    old = default_settings()
    del old["all"]["trades_a_day"]
    assert validate(old) == settings
    before = settings_hash({s: {"active": r.active, "rules": r.extra, **{k: v for k, v in r.caps.items() if k not in ("phone_alerts", "weekly_retune", "trades_a_day")}}
                            for s, r in resolve_all(settings, instructions).items()})
    assert trading_id(settings, instructions) == before
    settings["all"]["trades_a_day"]["at_least"] = 20
    assert trading_id(settings, instructions) != before
