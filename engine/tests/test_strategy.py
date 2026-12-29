"""Signals, fitting, the simulator, and the rule that nothing may look ahead."""

from __future__ import annotations

import random

import numpy as np
import pytest
from conftest import DAY, made_up

from yaniv.backtest.runner import run_day, summarize
from yaniv.backtest.walkforward import evaluate_gate, walk_forward
from yaniv.broker.sim import SimBroker
from yaniv.capabilities import default_settings
from yaniv.clock import session, trading_days
from yaniv.costs import DEFAULT_FEES, FeeTable
from yaniv.model import EntryOrder, Sec
from yaniv.store.files import BarStore
from yaniv.strategy.fit import Sample, fit, quality
from yaniv.strategy.model import FEATURES, Weights
from yaniv.universe import SYMBOLS, default_instructions


def sec(bid, ask, **kw):
    mid = (bid + ask) / 2
    base = dict(o=mid, h=mid, l=mid, c=mid, v=100, n=1, bv=50, sv=50, pv=mid * 100, bid=bid, ask=ask, bsz=1000, asz=1000, ofi=0.0, age=0)
    return Sec(**{**base, **kw})


def order(**kw):
    return EntryOrder(**{**dict(trade_id="t", symbol="AAPL", side=1, qty=10, limit=100.05, stop=99.0, target=102.0, ts=0), **kw})


def test_future_prices_never_change_earlier_trades(bars, profiles):
    """Rewrite the afternoon. Every trade that closed before it must stay exactly the same."""
    args = (profiles, default_settings(), default_instructions(), Weights.starting(SYMBOLS), FeeTable())
    a = run_day(DAY, bars, *args)
    assert a.trades
    cut = max(t["exit_ts"] for t in a.trades[: max(1, len(a.trades) // 2)]) + 60
    rng = random.Random(1)
    changed = {}
    for sym, b in bars.items():
        k = rng.uniform(0.97, 1.03)
        changed[sym] = {ts: x if ts < cut else sec(round(x.bid * k, 2), round(x.bid * k + 0.02, 2)) for ts, x in b.items()}
    b = run_day(DAY, changed, *args)
    before = lambda r: [(t["symbol"], t["entry_ts"], t["exit_ts"], t["net"]) for t in r.trades if t["exit_ts"] < cut]  # noqa: E731
    assert before(a) == before(b) and before(a)


def test_profiles_use_only_earlier_days(store, tmp_path):

    days = store.days()
    short = BarStore(tmp_path)
    for d in days[:days.index(DAY)]:
        for f in store.path(d, "NVDA").parent.iterdir():
            dst = short.path(d, f.stem)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(f.read_bytes())
    assert store.profiles_before(DAY)["NVDA"].to_dict() == short.profiles_before(DAY)["NVDA"].to_dict()


def test_sim_waits_a_second_and_fills_at_the_worse_price():
    b = SimBroker(FeeTable())
    b.submit_entry(order())
    b.on_second(0, {"AAPL": sec(99.98, 100.00)})
    assert not b.positions()
    b.on_second(1, {"AAPL": sec(99.98, 100.00)})
    fills = [e for e in b.drain() if e.kind == "fill"]
    assert fills[0].price > 100.00 and b.positions()[0].qty == 10


def test_sim_respects_limit_and_displayed_size():
    b = SimBroker(FeeTable())
    b.submit_entry(order(limit=99.99))
    b.on_second(1, {"AAPL": sec(99.98, 100.00)})
    assert not b.positions()
    b = SimBroker(FeeTable())
    b.submit_entry(order())
    b.on_second(1, {"AAPL": sec(99.98, 100.00, asz=4)})
    assert b.positions()[0].qty == 4


def test_sim_stop_fills_at_the_gap_not_at_the_stop():
    b = SimBroker(FeeTable())
    b.submit_entry(order())
    b.on_second(1, {"AAPL": sec(99.98, 100.00)})
    b.on_second(2, {"AAPL": sec(97.00, 97.02)})
    e = [e for e in b.drain() if e.kind == "fill"][-1]
    assert e.leg == "stop" and e.price < 97.00 and not b.positions()


def test_sim_when_stop_and_target_are_both_touched_the_stop_wins():
    b = SimBroker(FeeTable())
    b.submit_entry(order(stop=99.96))
    b.on_second(1, {"AAPL": sec(99.98, 100.00)})
    b.on_second(2, {"AAPL": sec(102.10, 102.12, l=99.95)})
    assert [e for e in b.drain() if e.kind == "fill"][-1].leg == "stop"


def test_cash_adds_up(bars, profiles):
    r = run_day(DAY, bars, profiles, default_settings(), default_instructions(), Weights.starting(SYMBOLS), FeeTable())
    assert r.end_equity - r.start_equity == pytest.approx(sum(t["net"] for t in r.trades), abs=0.02)
    for t in r.trades:
        assert t["net"] == pytest.approx(t["gross"] - t["cost"], abs=0.011)


def _samples(n, slope, seed=0):
    rng = np.random.default_rng(seed)
    out = []
    for i in range(n):
        x = tuple(rng.normal(size=len(FEATURES)))
        out.append(Sample(DAY, SYMBOLS[i % 10], "breakout", x, slope * x[0] + rng.normal()))
    return out


def test_fit_finds_a_real_signal_and_ignores_noise():
    real, noise = _samples(4000, 0.6), _samples(4000, 0.0, 1)
    assert quality(_samples(2000, 0.6, 2), fit(real))["correlation"] > 0.3
    x = noise[0].x
    assert abs(fit(noise).expected_bps("NVDA", "breakout", x, 10.0)) < 2.5


@pytest.mark.parametrize("model", ["ridge", "trees"])
def test_walk_forward_never_trains_on_the_holdout(tmp_path, monkeypatch, model):
    """Runs the whole pipeline on made-up days, which the gate must refuse as evidence."""
    from datetime import date

    from yaniv.backtest import walkforward as wf

    days = trading_days(date(2026, 11, 2), date(2026, 11, 20))
    st = made_up(tmp_path, days)
    seen = []
    real_fit = wf.fit_like

    def spy(name, s):
        assert name == model
        seen.append(max(x.day for x in s))
        return real_fit(name, s)
    monkeypatch.setattr(wf, "fit_like", spy)
    res = walk_forward(st, days[5:], default_settings(), default_instructions(), DEFAULT_FEES, [], train=4, step=2, holdout=3, model=model)
    assert len(res[1.0]) == len(days) - 9 == len(res[2.0])
    # 10 days: train 4, blocks start at 4, 6, 8. Only starts up to day 7 may refit, so two fits.
    assert len(seen) == 2 and max(seen) <= days[-4]
    g = evaluate_gate(res, DEFAULT_FEES, start_money=10_000, source="synthetic", combinations=1)
    assert not g["passed"] and not g["checks"][0]["ok"]
    assert summarize(res[2.0], 10_000)["days"] == len(res[2.0])
    assert session(days[0]).seconds == 23400
