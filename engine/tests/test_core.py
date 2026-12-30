"""Calendar, settings, costs, sizing and event rules, checked against the design document."""

from __future__ import annotations

import copy
from datetime import date, time

import pytest

from yaniv.capabilities import (
    CAPABILITIES,
    SettingsError,
    diff_settings,
    effective,
    resolve_all,
    stop_loss_off,
    validate,
)
from yaniv.clock import early_closes, is_trading_day, ny_ts, session, trading_days
from yaniv.costs import DEFAULT_FEES, FeeTable, expenses, monthly_estimate
from yaniv.market.bars import BarBuilder, order_flow
from yaniv.market.events import CalendarEvent, active_block, session_blocks
from yaniv.risk import RiskGate
from yaniv.universe import SYMBOLS

# -- clock -------------------------------------------------------------------------------------------------


def test_holidays_and_early_closes():
    assert not is_trading_day(date(2026, 12, 25)) and not is_trading_day(date(2027, 1, 1))
    assert not is_trading_day(date(2026, 4, 3)), "Good Friday"
    assert not is_trading_day(date(2027, 6, 18)), "Juneteenth falls on a Saturday"
    assert is_trading_day(date(2021, 6, 18)) and is_trading_day(date(2019, 6, 19)) and not is_trading_day(date(2022, 6, 20)), "the market first closed for it in 2022"
    assert not is_trading_day(date(2018, 12, 5)), "a day of mourning"
    assert {date(2026, 11, 27), date(2026, 12, 24)} <= early_closes(2026)
    assert session(date(2026, 11, 27)).seconds == 3.5 * 3600
    assert len(trading_days(date(2026, 1, 1), date(2026, 12, 31))) == 251


def test_sessions_follow_new_york_daylight_saving():
    assert session(date(2026, 3, 6)).open_ts % 86400 == 14.5 * 3600
    assert session(date(2026, 3, 9)).open_ts % 86400 == 13.5 * 3600


# -- settings ------------------------------------------------------------------------------------------------


def test_there_are_26_capabilities_and_defaults_are_valid(settings):
    assert len(CAPABILITIES) == 26
    assert validate(settings, "paper") == settings
    settings["all"]["trades_a_day"]["at_least"] = 0
    assert validate(settings, "live") == settings
    assert not stop_loss_off(settings)


def test_stock_setting_overrides_only_that_stock(settings):
    doc = copy.deepcopy(settings)
    doc["stocks"].setdefault("TSLA", {})["trailing_stop"] = {"enabled": True}
    doc = validate(doc)
    assert effective(doc, "TSLA", "trailing_stop")["enabled"] and not effective(doc, "NVDA", "trailing_stop")["enabled"]
    changes = diff_settings(settings, doc)
    assert len(changes) == 1


@pytest.mark.parametrize("bad", [
    lambda d: d["all"].update(made_up={"enabled": True}),
    lambda d: d["all"]["volatility_sizing"].update(risk_pct=5),
    lambda d: d["all"]["stop_loss"].update(enabled="yes"),
    lambda d: d["stocks"].update(GME={}),
])
def test_bad_settings_are_refused(settings, bad):
    doc = copy.deepcopy(settings)
    bad(doc)
    with pytest.raises(SettingsError):
        validate(doc)


# -- costs, against the document's own numbers ----------------------------------------------------------------


def test_worked_cost_example():
    f = FeeTable()
    assert sum(f.round_trip(200, 50, 0.02).values()) == pytest.approx(2.30, abs=0.01)
    assert f.round_trip_bps(200, 50, 0.02) == pytest.approx(2.3, abs=0.05)
    assert sum(f.round_trip(200, 12.5, 0.02).values()) == pytest.approx(0.574, abs=0.002)


@pytest.mark.parametrize(("trades", "pct"), [(5, 0.65), (10, 1.26), (20, 2.46)])
def test_break_even_table(trades, pct):
    assert monthly_estimate(DEFAULT_FEES, "tastytrade", trades)["break_even_pct"] == pytest.approx(pct, abs=0.01)


def test_doubled_costs_double_spread_and_slippage_only():
    a, b = FeeTable().round_trip(200, 50, 0.02), FeeTable(stress=2).round_trip(200, 50, 0.02)
    assert b["spread"] == pytest.approx(2 * a["spread"]) and b["slippage"] == pytest.approx(2 * a["slippage"])


# -- risk --------------------------------------------------------------------------------------------------------


def approve(gate=None, **kw):
    base = dict(ts=1000, price=200.0, price_age=0, stop_dist=0.40, cost_per_share=0.0113, equity=10_000.0, day_start_equity=10_000.0,
                day_pnl=0.0, open_positions=0, exposure=0.0, trades_today=0, group_open=0, group_limit=2, risk_pct=0.05,
                size_pct=100, leverage=1.0, stop_on=True)
    return (gate or RiskGate()).approve(**{**base, **kw})


def test_design_document_sizing_example():
    v = approve()
    assert v.qty == 12 and v.qty * (0.40 + 0.0113) == pytest.approx(5, abs=0.1)


@pytest.mark.parametrize(("change", "why"), [
    ({"day_pnl": -100.0}, "daily loss"), ({"open_positions": 3}, "3 positions"), ({"trades_today": 100}, "100 trades"),
    ({"group_open": 2}, "similar"), ({"price_age": 3}, "seconds old"), ({"price": 3000.0, "stop_dist": 9.0}, "one share"),
    ({"stopped": "kill switch"}, "kill switch"),
])
def test_refusals(change, why):
    v = approve(**change)
    assert v.qty == 0 and why in v.why


def test_no_setting_can_go_past_the_25_percent_cap():
    v = approve(risk_pct=100, size_pct=10_000, leverage=4, stop_dist=0.0001)
    assert v.qty * 200 <= 2500
    assert approve(risk_pct=None).qty * 200 <= 2500


def test_live_without_a_stop_halves_the_cap_and_trial_cap_applies():
    assert approve(RiskGate(live=True), risk_pct=None, stop_on=False).qty == 6
    assert approve(RiskGate(live=True, position_cap_usd=750), risk_pct=None).qty == 3


def test_order_rate_limit():
    g = RiskGate()
    for _ in range(20):
        g.count_order(1000)
    assert "orders in a minute" in approve(g).why
    assert approve(g, ts=1061).qty == 12


# -- order flow and bars --------------------------------------------------------------------------------------------


def test_order_flow_formula():
    assert order_flow(10, 5, 11, 7, 10, 8, 11, 7) == 3, "three more shares wait at the bid"
    assert order_flow(10, 5, 11, 7, 10, 5, 11, 9) == -2, "two more shares wait at the ask"
    assert order_flow(10, 5, 11, 7, 10.5, 4, 11, 7) == 4, "the bid moved up"
    assert order_flow(10, 5, 11, 7, 9.5, 4, 11, 7) == -5, "the bid moved down"


def test_bar_builder_ignores_broken_quotes_and_splits_volume():
    b = BarBuilder()
    b.quote(100.1, 10.00, 10.02, 300, 200)
    b.quote(100.2, 10.03, 10.02, 1, 1)
    b.trade(100.3, 10.02, 50)
    b.trade(100.4, 10.00, 20)
    s = b.close_second(100)
    assert (s.bid, s.ask, s.v, s.bv, s.sv) == (10.00, 10.02, 70, 50, 20)
    assert b.close_second(103).age >= 2


# -- events -----------------------------------------------------------------------------------------------------------


def ev(**kw):
    return CalendarEvent.from_dict({"end_day": None, "time": None, "symbol": None, "title": "", "confirmed": True, **kw})


def test_news_window(rules):
    d = date(2026, 12, 10)
    w = session_blocks(rules, [ev(kind="fed", day=d, time="14:00")], d)["AAPL"]
    at = ny_ts(d, time(14, 0))
    assert active_block(w, at) and active_block(w, at - 60) and not active_block(w, at - 7200)


def test_unconfirmed_earnings_window_blocks_the_whole_stock(rules):
    d = date(2026, 12, 10)
    e = ev(kind="earnings", symbol="NVDA", day=date(2026, 12, 9), end_day=date(2026, 12, 15), confirmed=False)
    blocks = session_blocks(rules, [e], d)
    s = session(d)
    assert active_block(blocks["NVDA"], s.open_ts + 3600) and not active_block(blocks["AAPL"], s.open_ts + 3600)


def test_evening_report_blocks_that_afternoon_and_the_next_open(rules):
    d, nxt = date(2026, 12, 10), date(2026, 12, 11)
    e = ev(kind="earnings", symbol="NVDA", day=d, time="16:20")
    assert active_block(session_blocks(rules, [e], d)["NVDA"], session(d).close_ts - 60)
    after = session_blocks(rules, [e], nxt)["NVDA"]
    assert active_block(after, session(nxt).open_ts + 60) and not active_block(after, session(nxt).open_ts + 3600)


def test_expenses_add_up():
    fill = {"ts": 1796135400, "leg": "entry", "qty": 10, "price": 200.0, "mid": 199.99, "touch": 200.0, "fees": {}}
    t = {"symbol": "NVDA", "setup": "breakout", "side": "long", "entry_ts": 1796135400, "gross": 5.0, "fills": [fill, {**fill, "leg": "target"}],
         "costs": {"spread": .2, "slippage": .1, "commission": 0.0, "clearing": .02, "regulatory": .05}}
    x = expenses([t], 1, 10_000, DEFAULT_FEES)
    assert x["short_run"] and x["net"] == pytest.approx(5 - .37)
    assert sum(r["amount"] for r in x["by_type"]) == pytest.approx(x["cost"])
    assert expenses([t], 1, 10_000, DEFAULT_FEES, slippage_mult=2)["cost"] == pytest.approx(.47)
    assert expenses([t], 1, 10_000, DEFAULT_FEES, trade_share=.5)["cost"] == pytest.approx(.185)


def test_resolve_all_covers_every_stock(settings, instructions):
    assert set(resolve_all(settings, instructions)) == set(SYMBOLS) and len(SYMBOLS) == 20
