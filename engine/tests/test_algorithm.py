"""The trading algorithm against the design document: formulas, limits, fills, and statistical honesty.

Every test asserts the behaviour the document asks for, so a test that fails marks a defect.
"""

from __future__ import annotations

import copy
import random
import time as clock_time
from datetime import date
from math import isfinite, sqrt
from types import SimpleNamespace

import numpy as np
import pytest
from conftest import DAY

from yaniv import gates
from yaniv.backtest.runner import DayResult, run_day, summarize
from yaniv.backtest.walkforward import evaluate_gate
from yaniv.broker.sim import SimBroker
from yaniv.capabilities import default_settings, resolve_all, validate
from yaniv.clock import session, trading_days
from yaniv.costs import DEFAULT_FEES, FeeTable
from yaniv.market.bars import order_flow
from yaniv.market.profiles import Profile, build_profile, summarize_day
from yaniv.market.signals import SymbolState
from yaniv.model import LONG, SHORT, BrokerPosition, EntryOrder, Sec
from yaniv.risk import ALWAYS_ON
from yaniv.strategy.fit import collect_day
from yaniv.strategy.model import Weights, features
from yaniv.strategy.setups import Candidate, find
from yaniv.trader import Trader
from yaniv.universe import ALL_SYMBOLS, SYMBOLS, default_instructions

S = session(DAY)
MID_MORNING = S.open_ts + 3600  # 10:30, outside quiet hours
PRICE = 200.0


# -- a small bench: thirteen symbols at a constant price that tests can move ----------------------------------


def quote(mid=PRICE, half=0.01, **kw) -> Sec:
    base = dict(o=mid, h=mid, l=mid, c=mid, v=100, n=1, bv=50, sv=50, pv=mid * 100, bid=round(mid - half, 4), ask=round(mid + half, 4),
                bsz=10_000, asz=10_000, ofi=0.0, age=0)
    return Sec(**{**base, **kw})


def flat_profile(vol=12.0, volume=6000.0) -> Profile:
    n = 390
    return Profile(20, [volume] * n, [1.0] * n, [vol] * n, [0.0] * n, [1000.0] * n, [10.0] * n)


def settings_with(stock: str | None = None, **caps) -> dict:
    """The defaults with some capabilities changed: trailing_stop=True, or trailing_stop={"distance_bps": 5}."""
    doc = default_settings()
    for key, v in caps.items():
        change = {"enabled": v} if isinstance(v, bool) else {"enabled": True, **v}
        if stock:
            doc["stocks"].setdefault(stock, {}).setdefault(key, {}).update(change)
        else:
            doc["all"][key].update(change)
            for o in doc["stocks"].values():
                for p in change:
                    o.get(key, {}).pop(p, None)
    return validate(doc)


class Bench:
    def __init__(self, doc=None, *, start=MID_MORNING, vol=12.0, warm=320, stress=1.0, cash=10_000.0, weights=None):
        self.fees = FeeTable(stress=stress)
        self.broker = SimBroker(self.fees, cash)
        self.notes: list[str] = []
        self.trader = Trader(session=S, broker=self.broker, rules=resolve_all(doc or default_settings(), default_instructions()),
                             profiles={s: flat_profile(vol) for s in ALL_SYMBOLS}, weights=weights or Weights.starting(SYMBOLS), fees=self.fees,
                             emit=lambda k, r: self.notes.append(r["kind"]) if k == "note" else None)
        self.mid = dict.fromkeys(ALL_SYMBOLS, PRICE)
        self.extra: dict[str, dict] = {}
        self.missing: set[str] = set()
        self.ts = start - warm
        for _ in range(warm):
            self.trader.warm(self.ts, self.secs())
            self.ts += 1

    def secs(self) -> dict[str, Sec]:
        return {s: quote(m, **self.extra.get(s, {})) for s, m in self.mid.items() if s not in self.missing}

    def step(self, n=1):
        for _ in range(n):
            secs = self.secs()
            self.broker.on_second(self.ts, secs)
            self.trader.on_second(self.ts, secs)
            self.ts += 1

    def open(self, sym="NVDA", side=LONG, wait=2):
        """Open a position on purpose, through the normal risk gate."""
        self.step()
        before = set(self.trader.trades)
        self.trader._enter(Candidate(sym, "breakout", side, 0.0, "test"), 20.0, 2.3)
        new = set(self.trader.trades) - before
        if not new:
            return None
        t = self.trader.trades[new.pop()]
        self.step(wait)
        return t


def total_net(b: Bench) -> float:
    return sum(r["net"] for r in b.trader.closed)


# ==============================================================================================================
# Formulas
# ==============================================================================================================


def test_order_flow_matches_the_documents_formula_on_random_quotes():
    rng = random.Random(3)
    for _ in range(3000):
        pb0, pb = (round(100 + rng.choice([-1, 0, 0, 1]) / 100, 2) for _ in range(2))
        pa0, pa = pb0 + rng.choice([1, 2]) / 100, pb + rng.choice([1, 2]) / 100
        qb0, qa0, qb, qa = (rng.randint(1, 50) * 100 for _ in range(4))
        want = qb * (pb >= pb0) - qb0 * (pb <= pb0) - qa * (pa <= pa0) + qa0 * (pa >= pa0)
        assert order_flow(pb0, qb0, pa0, qa0, pb, qb, pa, qa) == want
        # Swapping the two sides of the book must exactly flip the sign
        assert order_flow(-pa0, qa0, -pb0, qb0, -pa, qa, -pb, qb) == -want


def _random_path(n, seed, gaps=0.0):
    rng = random.Random(seed)
    mid, rows = 200.0, []
    for i in range(n):
        mid = round(mid * (1 + rng.gauss(0, 1.5e-4)), 2)
        if i and rng.random() < gaps:
            continue
        v = rng.choice([0, 100, 400, 900])
        bv = v * rng.random()
        rows.append((i, quote(mid, 0.01, v=v, bv=bv, sv=v - bv, pv=v * mid, ofi=rng.gauss(0, 900))))
    return rows


def test_signals_match_a_slow_and_simple_recalculation():
    p = Profile(20, *([x] * 390 for x in (5000.0, 1.0, 9.0, 40.0, 700.0, 8.0)))
    st = SymbolState("NVDA", p)
    rows = _random_path(1500, 5, gaps=0.05)
    mids: list[float] = []
    dense: list[Sec | None] = []
    for i, s in rows:
        while len(mids) < i:
            mids.append(mids[-1])
            dense.append(None)
        mids.append((s.bid + s.ask) / 2)
        dense.append(s)
        st.update(i, s)
        g = st.compute()
        if i < 700 or i % 97:
            continue
        last = lambda k, f: sum(getattr(x, f) for x in dense[i - k + 1:i + 1] if x)  # noqa: E731, B023
        assert g.flow_10s == pytest.approx((last(10, "ofi") - 40) / 700)
        assert g.flow_prev_30s == pytest.approx((last(40, "ofi") - last(10, "ofi") - 120) / (700 * sqrt(3)))
        assert g.buy_share_30s == pytest.approx(last(30, "bv") / (last(30, "bv") + last(30, "sv")))
        assert g.volume_vs_normal == pytest.approx(last(60, "v") / 5000)
        vwap = last(i + 1, "pv") / last(i + 1, "v")
        assert g.vwap_bps == pytest.approx((mids[i] / vwap - 1) * 1e4)
        assert g.momentum_60s_bps == pytest.approx((mids[i] / mids[i - 60] - 1) * 1e4)
        sq = [(mids[k] / mids[k - 5] - 1) ** 2 for k in range(i - 299, i + 1)]
        recent = sum(sq) / 300 * 24 * 1e8
        assert g.vol_2min_bps == pytest.approx(sqrt(0.7 * recent + 0.3 * 81))
        assert st.hi_prev == pytest.approx(max(mids[i - 300:i])) and st.lo_prev == pytest.approx(min(mids[i - 300:i]))


def test_volatility_signal_has_the_right_size_on_a_random_walk():
    """A walk with 1 bp per second must read about sqrt(120) bps over two minutes."""
    rng = np.random.default_rng(1)
    st = SymbolState("NVDA", flat_profile(sqrt(120)))
    mid = 1000 * np.exp(np.cumsum(rng.normal(0, 1e-4, 6000)))
    seen = []
    for i, m in enumerate(mid):
        st.update(i, quote(m))
        if i > 600 and i % 60 == 0:
            seen.append(st.compute().vol_2min_bps)
    assert np.mean(seen) == pytest.approx(sqrt(120), rel=0.08)


def test_long_and_short_are_mirror_images(rules):
    """Reflect the prices and swap buyers with sellers: long signals must turn into the same short signals."""
    r = copy.deepcopy(rules["GOOGL"])
    r.extra = {}
    for k in ("breakout", "pullback", "snapback", "short_selling"):
        r.caps[k]["enabled"] = True
    r.caps["market_filter"]["enabled"] = False
    r.caps["snapback"]["stretch"] = 1.5
    r.caps["breakout"]["min_volume"] = 0.5
    p = Profile(20, *([x] * 390 for x in (18_000.0, 1.0, 14.0, 0.0, 1800.0, 6.0)))
    a, b = SymbolState("GOOGL", p), SymbolState("GOOGL", p)
    count = {LONG: 0, SHORT: 0}
    for i, s in _random_path(9000, 11):
        m = Sec(400 - s.o, 400 - s.l, 400 - s.h, 400 - s.c, s.v, s.n, s.sv, s.bv, 400 * s.v - s.pv, 400 - s.ask, 400 - s.bid, s.asz, s.bsz, -s.ofi, 0)
        a.update(i, s)
        b.update(i, m)
        ga, gb = a.compute(), b.compute()
        assert ga.flow_10s == pytest.approx(-gb.flow_10s, abs=1e-9)
        for x in find(a, r, "sideways"):
            count[x.side] += 1
            fa = features(ga, x.side, x.stretch_bps)
            for y in find(b, r, "sideways"):
                if (y.setup, y.side) == (x.setup, -x.side):
                    assert features(gb, y.side, y.stretch_bps) == pytest.approx(fa, abs=0.08)
                    count["both"] = count.get("both", 0) + 1
    total = count[LONG] + count[SHORT]
    assert min(count[LONG], count[SHORT]) > 5 and count["both"] > 0.93 * total


def test_no_volume_and_no_movement_is_harmless():
    b = Bench()
    b.extra = {s: dict(v=0, n=0, bv=0, sv=0, pv=0) for s in ALL_SYMBOLS}
    b.step(900)
    for sym in ALL_SYMBOLS:
        g = b.trader.states[sym].sig
        assert all(isfinite(v) for v in g.to_dict().values())
        assert all(isfinite(v) for v in features(g, LONG, 0.0))
    assert not b.trader.closed and not b.trader.trades and isfinite(b.trader.day_pnl())
    assert isfinite(sum(build_profile([summarize_day({k: np.zeros(3) for k in ("t", "bid", "ask", "v", "pv", "ofi")})]).volume))


def test_one_second_of_work_takes_a_few_milliseconds(bars, profiles):
    b = SimBroker(FeeTable())
    t = Trader(session=S, broker=b, rules=resolve_all(default_settings(), default_instructions()), profiles=profiles,
               weights=Weights.starting(SYMBOLS), fees=FeeTable())
    took = []
    for ts in range(S.open_ts, S.open_ts + 6000):
        secs = {k: v[ts] for k, v in bars.items() if ts in v}
        a = clock_time.perf_counter()
        b.on_second(ts, secs)
        t.on_second(ts, secs)
        took.append(clock_time.perf_counter() - a)
    assert sorted(took)[int(len(took) * 0.99)] < 0.02


# ==============================================================================================================
# Limits and exits
# ==============================================================================================================


@pytest.mark.parametrize("seed", range(4))
def test_limits_hold_under_random_orders_partial_fills_and_moves(seed):
    """Signals on every stock at once, tiny displayed sizes and jumpy prices never break an always-on limit."""
    rng = random.Random(seed)
    b = Bench(settings_with(short_selling=True, similar_limit=False, time_limit={"seconds": 30}), cash=10_000)
    t = b.trader
    most = 0
    for _ in range(1500):
        for s in SYMBOLS:
            b.mid[s] = round(b.mid[s] * (1 + rng.gauss(0, 3e-4)), 2)
            b.extra[s] = dict(asz=rng.choice([1, 3, 50]), bsz=rng.choice([1, 3, 50]))
        b.step()
        for s in rng.sample(SYMBOLS, 10):
            if not any(x.symbol == s for x in t.trades.values()):
                t._enter(Candidate(s, "breakout", rng.choice([LONG, SHORT]), 0.0, "x"), 20.0, 2.3)
        most = max(most, len(t.trades))
        assert len(t.trades) <= 3
        assert all(x.notional() <= 0.2505 * t.equity() for x in t.trades.values())
        assert t.entries_today + sum(not x.filled for x in t.trades.values()) <= ALWAYS_ON.max_trades_per_day
        held = {p.trade_id: p.qty for p in b.broker.positions()}
        assert held == {x.id: x.open_qty for x in t.trades.values() if x.open_qty}
        assert t.equity() == pytest.approx(b.broker.equity(), abs=0.02)
    assert most == 3 and t.entries_today == ALWAYS_ON.max_trades_per_day


def test_loss_past_the_daily_limit_is_bounded_by_the_gap():
    """Three positions of 25% and a 3% gap lose about 2.3%: more than the 1% limit, as the document warns."""
    b = Bench(settings_with(volatility_sizing=False, similar_limit=False))
    for s in ("NVDA", "GOOGL", "AMZN"):
        assert b.open(s)
    b.mid = {s: PRICE * 0.97 for s in b.mid}
    b.step(3)
    assert not b.trader.trades and b.trader.halted == "daily loss limit reached"
    assert -0.0240 < total_net(b) / 10_000 < -0.0215


def test_trailing_stop_only_moves_up_and_break_even_covers_costs():
    b = Bench(settings_with(trailing_stop={"distance_bps": 10}, flow_exit=False, profit_target=False))
    t = b.open()
    stops = []
    for k in range(30):
        b.mid["NVDA"] = PRICE + 0.05 * (k if k < 20 else 38 - k)
        b.step()
        if t.id in b.trader.trades:
            stops.append(t.stop)
    assert stops == sorted(stops) and stops[-1] > stops[0]
    b = Bench(settings_with(flow_exit=False, profit_target=False))
    t = b.open()
    b.mid["NVDA"] = PRICE + t.stop_dist + 0.05
    b.step(2)
    assert t.stop_kind == "break-even stop"
    b.mid["NVDA"] = round(t.stop, 2)
    b.step(3)
    assert b.trader.closed[-1]["exit_reason"] == "break-even stop" and b.trader.closed[-1]["net"] >= 0


@pytest.mark.parametrize("side", [LONG, SHORT])
def test_each_exit_capability_works_and_unticking_removes_it(side):
    base = dict(short_selling=True, break_even_stop=False)

    def run(move=0.0, seconds=60, ofi=0.0, **caps):
        b = Bench(settings_with(**{**base, **caps}))
        assert b.open(side=side)
        b.mid["NVDA"] = round(PRICE + side * move, 2)
        b.extra["NVDA"] = dict(ofi=side * ofi)
        b.step(seconds)
        return b.trader.closed[-1]["exit_reason"] if b.trader.closed else None

    assert run(-0.40) == "stop loss" and run(-0.40, stop_loss=False) is None
    assert run(0.60) == "profit target" and run(0.60, profit_target=False) is None
    assert run(seconds=305) == "time limit" and run(seconds=305, time_limit=False) is None
    assert run(ofi=-300) == "flow reversal" and run(ofi=-300, flow_exit=False) is None
    assert run(ofi=300) is None


def test_partial_profit_sells_half_and_protects_the_rest():
    b = Bench(settings_with(partial_profit=True, flow_exit=False))
    t = b.open()
    full = t.filled
    b.mid["NVDA"] = PRICE + 0.60
    b.step(3)
    assert t.open_qty == full - full // 2 and b.broker.positions()[0].stop >= PRICE


def test_end_of_day_closes_everything_by_1550():
    b = Bench(start=S.close_ts - 700)
    assert b.open()
    b.step(110)
    assert b.ts > S.close_ts - 600 and not b.broker.positions()
    assert b.trader.closed[-1]["exit_reason"] == "end of day"


# ==============================================================================================================
# A market with nothing to find
# ==============================================================================================================


def _random_walk_day(day: date, seed: int) -> dict[str, dict[int, Sec]]:
    """Every price step is independent of everything before it. Order flow moves with price but predicts nothing."""
    from yaniv.feed.synthetic import _BASE, _BETA

    s = session(day)
    n, out, rets = s.seconds, {}, {}
    order = sorted(ALL_SYMBOLS, key=lambda x: ("SPY", "QQQ", "KBE", "NVDA").index(x) if x in ("SPY", "QQQ", "KBE", "NVDA") else 9)
    for k, sym in enumerate(order):
        price, vol_day, shares, half_c, follows = _BASE[sym]
        g = np.random.default_rng([seed, day.toordinal(), k])
        sigma = vol_day / 100 / sqrt(23400)
        r = sigma * g.normal(size=n)
        if follows:
            r = _BETA[sym] * rets[follows] + 0.8 * r
        rets[sym] = r
        mid, half = price * np.exp(np.cumsum(r)), max(0.005, half_c / 100)
        bid = np.round(mid - half, 2)
        ask = np.maximum(np.round(mid + half, 2), bid + 0.01)
        v = g.poisson(shares * g.lognormal(0, 0.5, n))
        bv = (v * np.clip(0.5 + 0.25 * np.tanh(0.5 * r / sigma) + g.normal(0, 0.09, n), 0, 1)).astype(int)
        ofi = 0.6 * shares * (0.9 * r / sigma + g.normal(0, 1.4, n))
        c = (bid + ask) / 2
        rows = zip(c.tolist(), v.tolist(), bv.tolist(), (v - bv).tolist(), (v * c).tolist(), bid.tolist(), np.round(ask, 2).tolist(), ofi.tolist(), strict=True)
        out[sym] = {s.open_ts + i: Sec(m, m, m, m, vol, 1, b, sv, pv, lo, hi, 2000, 2000, f, 0) for i, (m, vol, b, sv, pv, lo, hi, f) in enumerate(rows)}
    return out


def _own_profiles(bars, open_ts):
    out = {}
    for sym, b in bars.items():
        cols = {f: np.array([getattr(x, f) for x in b.values()], float) for f in ("bid", "ask", "v", "pv", "ofi")}
        out[sym] = build_profile([summarize_day({**cols, "t": np.array(list(b)) - open_ts})] * 5)
    return out


def test_random_walk_prices_never_look_profitable():
    """With independent price steps, any profit before costs, or any predictive power, would be a look-ahead leak."""
    doc = settings_with(snapback=True, short_selling=True)
    days = trading_days(date(2026, 6, 1), date(2026, 6, 3))
    profiles = _own_profiles(_random_walk_day(days[0], 99), session(days[0]).open_ts)
    gross, net, y = [], [], []
    for d in days:
        bars = _random_walk_day(d, 1)
        r = run_day(d, bars, profiles, doc, default_instructions(), Weights.starting(SYMBOLS), FeeTable())
        assert r.net == pytest.approx(sum(t["net"] for t in r.trades), abs=0.05)
        gross += [t["gross"] for t in r.trades]
        net += [t["net"] for t in r.trades]
        y += [x.y for x in collect_day(d, bars, profiles, doc, default_instructions())]
    assert len(gross) >= 15 and len(y) >= 100
    assert np.mean(gross) < 3 * np.std(gross) / sqrt(len(gross))
    assert np.mean(net) < np.mean(gross) - 0.1
    assert abs(np.mean(y)) < 4 * np.std(y) / sqrt(len(y) / 5)  # labels overlap, so fewer are independent


# ==============================================================================================================
# accounting, restart and limits
# ==============================================================================================================


def test_releasing_the_kill_switch_does_not_lift_the_daily_loss_limit():
    """At a 1% loss trading stops until the next day, whatever happens to the kill switch afterwards."""
    b = Bench(settings_with(volatility_sizing=False))
    assert b.open()
    b.trader.realized = -98.7
    b.mid["NVDA"] -= 0.10
    b.step()
    assert b.trader.halted == "daily loss limit reached"
    b.mid["NVDA"] += 0.60  # the closing trade fills better than the price that tripped the limit
    b.step(3)
    b.trader.kill()
    b.step(2)
    b.trader.rearm()
    b.step(2)
    assert b.trader.halted, "trading resumed on a day that had already hit its loss limit"


async def test_a_trade_that_closed_while_the_engine_was_down_is_booked():
    """The stop fills at tastytrade during a crash. After the restart the loss must count and the slot must be free."""
    from test_tastytrade import FakeTasty, broker_for

    fake = FakeTasty()
    broker = broker_for(fake)
    b = Bench()
    t = b.open()
    broker.submit_entry(EntryOrder(t.id, "NVDA", 1, t.qty, t.limit, t.stop, t.target, t.submitted_ts))
    await broker.settle()
    fake.fill("-e", t.qty, t.avg_entry)
    journal = b.trader.journal()
    fake.fill("-s", t.qty, t.stop - 0.01)  # nobody is listening

    fresh = broker_for(fake)
    await fresh.load()
    again = Trader(session=S, broker=fresh, rules=b.trader.rules, profiles=b.trader.profiles, weights=b.trader.weights, fees=FeeTable())
    again.recover(journal)
    for _ in range(12):
        await fresh.settle()
        again.on_second(b.ts, b.secs())
        b.ts += 1
    assert not again.trades, "the engine still believes it holds shares that were sold"
    assert again.realized < -1, "the loss is missing from the day's profit and from the daily loss limit"


def test_shares_left_from_yesterday_are_recognised_as_the_engines_own():
    """If an exit never filled yesterday, the journal says so. Those shares must be closed, not ignored."""
    b = Bench()
    t = b.open()
    journal = b.trader.journal()
    journal["day"] = "2026-11-30"

    class Held(SimBroker):
        def positions(self):  # tastytrade lists only today's orders, so yesterday's position has no trade ID
            return [BrokerPosition(None, "NVDA", LONG, t.filled, t.avg_entry)]

    again = Trader(session=S, broker=Held(FeeTable()), rules=b.trader.rules, profiles=b.trader.profiles, weights=b.trader.weights, fees=FeeTable())
    again.ts = b.ts
    again.recover(journal)
    assert "NVDA" not in again.foreign


def test_a_position_that_could_not_be_closed_still_counts_in_the_results():
    """A stock falls 5% and then stops trading. The loss must not vanish from the test's summary."""
    bars = {s: {} for s in ALL_SYMBOLS}
    halt = MID_MORNING + 500
    opened: list = []
    real = Trader._consider_entries

    def force(self):
        if self.ts == MID_MORNING:
            self._enter(Candidate("NVDA", "breakout", LONG, 0.0, "test"), 20.0, 2.3)
            opened.extend(self.trades)
        return None if opened else real(self)

    for ts in range(MID_MORNING - 320, S.close_ts):
        for s in ALL_SYMBOLS:
            if s != "NVDA":
                bars[s][ts] = quote()
            elif ts < halt:
                bars[s][ts] = quote(PRICE if ts < halt - 1 else PRICE * 0.95)
    doc = settings_with(stop_loss=False, break_even_stop=False, time_limit=False, flow_exit=False)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(Trader, "_consider_entries", force)
        r = run_day(DAY, bars, {s: flat_profile() for s in ALL_SYMBOLS}, doc, default_instructions(), Weights.starting(SYMBOLS), FeeTable())
    assert opened and r.net < -50
    assert summarize([r], 10_000)["net"] == pytest.approx(r.net, abs=0.5)


def test_a_losing_day_is_not_mistaken_for_a_withdrawal():
    """The 5% stop is measured from the highest point. A day that ended in a mode switch must still count."""
    from yaniv.live import LiveEngine

    state = {"live_peak": {"peak": 10_000.0, "last": 10_000.0}}
    e = SimpleNamespace(mode="live", repo=SimpleNamespace(get=lambda k: state.get(k)))
    # Live trading lost $300 and was switched to paper before the close, so the day was never closed in Live.
    LiveEngine._start_peak(e, SimpleNamespace(day_start_equity=9_700.0))
    assert e._peak == pytest.approx(10_000.0)


# ==============================================================================================================
# fills and data
# ==============================================================================================================


def test_nothing_fills_on_a_quote_that_stopped_updating():
    """During a halt the last quote is not a price anyone trades at. Entries respect that; exits must too."""
    b = SimBroker(FeeTable())
    b.submit_entry(EntryOrder("t", "NVDA", 1, 10, 200.10, 199.0, 203.0, 0))
    b.on_second(1, {"NVDA": quote()})
    assert b.positions()
    b.on_second(2, {"NVDA": quote(age=300)})
    b.exit_market("t", 10)
    for ts in range(3, 9):
        b.on_second(ts, {"NVDA": quote(age=300 + ts)})
    assert b.positions(), "sold at a five-minute-old quote in the middle of a halt"


def test_signals_after_a_stock_split_are_normal():
    """Ten days at $1,000, then a 10-for-1 split. The same trading must still look normal, not ten times normal."""
    rng = np.random.default_rng(0)

    def day(price, shares, n=3000):
        mid = price * np.exp(np.cumsum(rng.normal(0, 1e-4, n)))
        v = np.full(n, 100.0 * shares)
        return {"t": np.arange(n), "bid": mid - 0.005, "ask": mid + 0.005, "v": v, "pv": v * mid, "ofi": rng.normal(0, 90, n) * shares}

    p = build_profile([summarize_day(day(1000, 1)) for _ in range(10)])
    st = SymbolState("NVDA", p)
    after = day(100, 10)
    flows, volumes = [], []
    for i in range(3000):
        st.update(i, quote(100.0, v=after["v"][i], pv=after["pv"][i], ofi=after["ofi"][i]))
        g = st.compute()
        if i > 300:
            flows.append(g.flow_10s)
            volumes.append(g.volume_vs_normal)
    assert np.median(volumes) == pytest.approx(1, rel=0.3)
    assert np.std(flows) == pytest.approx(1, rel=0.4)


def test_the_market_mode_is_unknown_when_the_index_funds_go_silent():
    """QQQ and SPY classify the market. Two minutes without them, there is nothing to classify."""
    b = Bench()
    b.step(5)
    assert b.trader.market.mode == "sideways"
    b.missing = {"QQQ", "SPY"}
    b.step(120)
    assert b.trader.market.mode == "unknown"


# ==============================================================================================================
# capabilities
# ==============================================================================================================


def test_market_filter_strength_can_be_set_for_one_stock():
    """Every checkbox and its main setting can be overridden for a single stock."""
    doc = settings_with("GOOGL", market_filter={"trend_strength": 0.2})
    b = Bench(doc, start=MID_MORNING, warm=700)
    b.mid["QQQ"] = b.mid["SPY"] = PRICE * 1.0010  # about 0.4 to 0.6 of a normal move
    b.step(30)
    assert b.trader.market_mode("NVDA") == "sideways"
    assert b.trader.market_mode("GOOGL") == "trend_up"


def test_a_new_breakout_window_applies_to_new_trades_at_once():
    b = Bench()
    doc = settings_with(breakout={"window_minutes": 2})
    b.trader.use_rules(resolve_all(doc, default_instructions()), {}, (2, 1))
    b.mid["NVDA"] = PRICE + 1  # a spike that is older than two minutes but younger than five
    b.step(5)
    b.mid["NVDA"] = PRICE
    b.step(150)
    assert b.trader.states["NVDA"].hi_prev == pytest.approx(PRICE)


def test_a_30_minute_breakout_waits_for_30_minutes_of_prices():
    r = resolve_all(settings_with(breakout={"window_minutes": 30}, market_filter=False), default_instructions())["NVDA"]
    st = SymbolState("NVDA", flat_profile(), window=1800)
    for i in range(400):
        st.update(i, quote(PRICE + (0.5 if i == 399 else 0), v=500, ofi=500))
        st.compute()
    assert not find(st, r, "trend_up"), "called a 30-minute high after under 7 minutes of prices"


def test_ticking_snap_back_works_with_fitted_weights(bars, profiles):
    """Samples must be gathered for every setup, or a setup that was off during the fit can never trade."""
    calls = {s.setup for s in collect_day(DAY, bars, profiles, default_settings(), default_instructions())}
    assert "snapback" in calls


def test_tesla_is_never_faded_even_if_snap_back_is_ticked():
    """The stock's instruction: 'Never bet against a strong move.'"""
    from yaniv.strategy.setups import instruction_veto

    b = Bench(settings_with("TSLA", snapback=True))
    c = Candidate("TSLA", "snapback", SHORT, 30.0, "x")
    assert instruction_veto(c, b.trader.states, b.trader.rules["TSLA"], 60) is not None


def test_extended_hours_for_one_stock_leaves_the_others_alone():
    """The others must still be flat by 3:50 p.m."""
    b = Bench(settings_with("NVDA", extended_hours=True), start=S.close_ts - 700)
    assert b.open("GOOGL")
    b.step(120)
    assert not [p for p in b.broker.positions() if p.symbol == "GOOGL"]


def test_break_even_is_retried_until_it_can_be_placed():
    """With a small trigger the first try is refused because price is not past costs yet. It must try again."""
    b = Bench(settings_with(break_even_stop={"trigger_mult": 0.3}, flow_exit=False, profit_target=False), vol=5.0)
    t = b.open()
    b.mid["NVDA"] = 200.07  # past the trigger of 3.6 cents, not past costs of 4.6 cents
    b.step(2)
    b.mid["NVDA"] = PRICE + 0.40
    b.step(3)
    assert t.stop > t.avg_entry


# ==============================================================================================================
# false confidence in the gates
# ==============================================================================================================


def _days(n, trades_a_day, net):
    days = trading_days(date(2026, 1, 5), date(2026, 12, 31))[:n]
    out = []
    for d in days:
        ts = session(d).open_ts
        tr = [{"net": net, "gross": net + 0.5, "cost": 0.5, "exit_ts": ts + i} for i in range(trades_a_day)]
        out.append(DayResult(d, 10_000, 10_000 + net * trades_a_day, tr, None))
    return out


def test_one_lucky_trade_is_not_proof_against_doubled_costs():
    """The document doubles the cost of the strategy's trades. It does not let the strategy skip nearly all of them."""
    normal, doubled = _days(90, 6, 0.4), _days(90, 0, 0.0)
    doubled[-1] = _days(90, 1, 0.01)[-1]
    g = evaluate_gate({1.0: normal, 2.0: doubled}, DEFAULT_FEES, start_money=10_000, source="alpaca", combinations=1)
    assert g["holdout_doubled"]["trades"] == 1 and not g["passed"]


def test_doubled_costs_are_tested_on_the_same_trades(bars, profiles):
    args = (DAY, bars, profiles, default_settings(), default_instructions(), Weights.starting(SYMBOLS))
    a, b = run_day(*args, FeeTable()), run_day(*args, FeeTable(stress=2))
    first = lambda r: [(t["symbol"], t["entry_ts"]) for t in r.trades][:3]  # noqa: E731
    assert first(a) == first(b)


@pytest.fixture
def repo(tmp_path):
    from yaniv.store import db
    from yaniv.store.repo import Repo

    r = Repo(db.connect(f"sqlite:///{tmp_path}/x.db"))
    r.seed()
    return r


def test_live_stays_locked_while_the_weights_are_hand_set_guesses(repo):
    """Gate 2 tests fitted weights. Trading real money on the untested starting weights must be refused."""
    for n in (1, 2, 3, 4):
        gates.record(repo, n, {"passed": True, "checks": []})
    assert repo.active_weights()[0].kind == "starting"
    assert gates.live_allowed(repo) is not None


def test_live_stays_locked_when_the_settings_are_not_the_tested_ones(repo):
    from yaniv.store.db import capabilities, weights

    repo.add_version(weights, Weights.starting(SYMBOLS).table, status="active", metrics={"kind": "fitted"})
    for n in (1, 2, 3, 4):
        gates.record(repo, n, {"passed": True, "checks": []})
    repo.set("gate2_report", {"settings_version": 1})
    repo.add_version(capabilities, settings_with(snapback=True, short_selling=True, stop_loss=False, break_even_stop=False))
    assert gates.live_allowed(repo) is not None


def _paper(repo, nets, days=20):
    from test_repo import trade

    ds = trading_days(date(2026, 11, 2), date(2026, 12, 1))[:days]
    repo.set("trial", {"start": ds[0].isoformat(), "active": True})
    for d in ds:
        repo.save_day("paper", d, start_equity=10_000, end_equity=10_000, net=0.0, cost=0.0, largest_drop=0, trades=0, wins=0, settings_version=1)
    repo.save_batch("paper", [("trade", trade(i, x)) for i, x in enumerate(nets)])


def test_paper_gate_needs_trades(repo):
    """Twenty days without a single trade show nothing about fills."""
    _paper(repo, [])
    assert not gates.check_paper(repo, {"net": 0.0, "trades": 0})["passed"]


def test_past_news_days_are_known_when_testing_two_years(repo):
    """The news block cannot be tested if the calendar holds no Fed or inflation dates for the tested period."""
    past = [e.kind for e in repo.events(date(2025, 1, 2), date(2026, 12, 1))]
    assert past.count("fed") >= 14 and past.count("cpi") >= 20


def test_every_try_of_the_final_days_is_counted(tmp_path, monkeypatch, capsys):
    """Changing the learning length or the end date is another combination, and another look at unseen days."""
    from yaniv import cli
    from yaniv.backtest import walkforward as wf
    from yaniv.store import db
    from yaniv.store.repo import Repo

    r = Repo(db.connect(f"sqlite:///{tmp_path}/y.db"))
    r.seed()
    days = trading_days(date(2025, 1, 2), date(2026, 12, 1))
    monkeypatch.setattr(cli, "_open", lambda cfg: (r, SimpleNamespace(days=lambda: days, source=lambda d: "alpaca")))
    monkeypatch.setattr(wf, "walk_forward", lambda *a, **k: {1.0: _days(90, 6, -0.4), 2.0: _days(90, 6, -0.9)})
    def look(train, end):
        cli.gate(SimpleNamespace(number=2, start=None, end=end, train=train, step=20, money=10_000, json=None), SimpleNamespace())

    # Each look needs 20 newer days
    for train, end in ((120, days[-81]), (60, days[-61]), (200, days[-41]), (120, days[-21]), (120, None)):
        look(train, end)
    assert len(r.get("combinations")) == 5 == len(r.get("gate2_looks"))
    for train, end in ((60, None), (120, days[-10])):
        with pytest.raises(SystemExit, match="20 newer"):
            look(train, end)
    assert len(r.get("gate2_looks")) == 5
    assert [a["action"] for a in r.audit_rows()].count("gate 2 looked at the unseen days") == 5


@pytest.mark.parametrize("side", [LONG, SHORT])
def test_a_stray_trade_report_does_not_set_off_a_stop(side):
    """Reports of private trades come seconds late, at an old price. In a real test 34 of 156 trades ended that way."""
    b = Bench(settings_with(short_selling=True, flow_exit=False))
    t = b.open(side=side)
    far = PRICE - side * (t.stop_dist + 0.02)
    b.extra["NVDA"] = {"l" if side == LONG else "h": far}
    b.step(5)
    assert t.id in b.trader.trades and b.trader.trades[t.id].open_qty


@pytest.mark.parametrize("side", [LONG, SHORT])
def test_real_moves_still_set_off_the_stop(side):
    # the price on offer passes the stop
    b = Bench(settings_with(short_selling=True, flow_exit=False))
    t = b.open(side=side)
    b.mid["NVDA"] = PRICE - side * (t.stop_dist + 0.05)
    b.step(2)
    assert t.id not in b.trader.trades and b.trader.closed[-1]["exit_reason"] == "stop loss"
    # it comes close, and one trade within the second goes through the stop
    b = Bench(settings_with(short_selling=True, flow_exit=False))
    t = b.open(side=side)
    b.mid["NVDA"] = PRICE - side * (t.stop_dist - 0.03)
    b.extra["NVDA"] = {"l" if side == LONG else "h": round(t.stop - side * 0.01, 2)}
    b.step(2)
    assert t.id not in b.trader.trades and b.trader.closed[-1]["exit_reason"] == "stop loss"
