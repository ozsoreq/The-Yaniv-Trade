"""Small trades with fixed rules: what they see, what they pay, and what counts as a gain."""

from __future__ import annotations

from datetime import date

import numpy as np
import pytest
from test_wide import NAMES, made

from yaniv import micro_search as ms
from yaniv import wide_search as ws
from yaniv.clock import trading_days

SPY = NAMES.index("SPY")


def flat(n: int = 3, price: float = 100.0) -> np.ndarray:
    """A day on which nothing happens: open, high, low, close, volume, average."""
    x = np.full((n, ws.BARS, 6), price)
    x[:, :, ms.VOLUME] = 1000
    return x


def bar(x, i, k, o, h, low, c):
    x[i, k, :4] = o, h, low, c


def test_no_way_sees_what_comes_later(tmp_path, monkeypatch):
    """Change every price after noon on the last day. All that was bought until then stays the same."""
    job = made(tmp_path, 70, seed=4)
    seen: list[tuple] = []
    monkeypatch.setattr(ms.Book, "add", lambda self, way, day, x, market, i, a, into, b, out, waiting=0: seen.append((way, day, int(i), int(a), round(float(into), 6), int(b), round(float(out), 6))))
    for way, value in (("JUMP", 0.2), ("JUMP_VOLUME", 0.5), ("WEAK", -0.1), ("DROP", -1.5), ("FUND_DROP", -1.0)):
        monkeypatch.setattr(ms, way, value)  # easier, so that the last day has trades of every kind
    ms.measure(job)
    one, last = seen.copy(), 69
    seen.clear()
    file = ws.Path(job["prices"]) / f"{job['days'][-1]}.npz"
    x = ws.read_day(ws.Path(job["prices"]), job["days"][-1]).copy()
    noon = 29
    x[:, noon + 1:, :4] *= np.random.default_rng(1).uniform(0.9, 1.1, (len(x), ws.BARS - noon - 1, 1))
    np.savez_compressed(file, x=x, symbols=np.array(NAMES))
    ms.measure(job)
    bought = [{r[:5] for r in rows if r[1] < last or r[3] <= noon} for rows in (one, seen)]
    sold = [{r for r in rows if r[1] < last or r[5] < noon} for rows in (one, seen)]
    assert bought[0] == bought[1] and sold[0] == sold[1] and one != seen
    assert {r[0] for r in one if r[1] == last and r[3] <= noon} >= {"opening", "jump", "weak_morning", "rebound", "patient", "fund_rebound"}


def test_the_opening_trade_waits_for_the_high_and_stops_close_by():
    x, usual, reach, ok = flat(4), np.full(4, 100.0), np.full(4, 5.0), np.array([True, True, True, False])
    for i in range(4):
        bar(x, i, 0, 100, 101, 99.9, 100.8)
        x[i, 1:, :4] = 100.9
    bar(x, 0, 4, 100.9, 101.6, 100.9, 101.5)  # passes 101, and is sold at the end
    x[0, 5:, :4] = 103
    bar(x, 1, 4, 101.2, 101.6, 101.1, 101.5)  # opens above it already
    bar(x, 1, 6, 100.5, 100.6, 100.4, 100.5)  # and falls through the stop at 100.7 at once
    x[1, 5, :4] = 101.4
    got = {r[0]: r[1:] for r in ms.opening(x, usual, reach, ok)}
    assert got == {0: (4, 101.01, ws.OUT, 103.0), 1: (4, 101.2, 6, 100.5)}, "the third never passes its high, the fourth is not to be traded"
    bar(x, 0, 4, 100.9, 101.6, 100.3, 101.5)
    assert ms.opening(x, usual, reach, ok)[0] == (0, 4, 101.01, 4, 100.51), "high and stop in one bar count as a loss"
    x[:, 0, ms.CLOSE] = 99.95
    assert not ms.opening(x, usual, reach, ok), "it started downwards"


class U:
    square = np.full((3, ws.BARS), 100.0)  # ten bps in a usual bar, so 24.5 in a usual half hour


def test_a_rebound_trade_buys_after_the_fall_and_a_waiting_order_must_be_passed():
    x, ok = flat(), np.array([True, True, False])
    x[0, 20:, :4] = 99  # down 100 bps within one bar, four usual half hours
    now = ms.rebound(x, U, 2, ok, -3.0, False)
    assert now[0] == (0, 21, 99.0, 32, 99.0, 0) and {r[0] for r in now} == {0}
    assert len(now) == 1, "one trade at a time, and after an hour the fall is over"
    limit = 99 * (1 - 0.25 * 24.4949e-4)
    x[0, 22, ms.LOW] = limit - 0.005
    assert not ms.rebound(x, U, 2, ok, -3.0, True), "only touched, so somebody else may have been first"
    x[0, 22, ms.LOW] = limit - 0.02
    x[0, 22, ms.HIGH] = 105  # may have been before the purchase
    i, a, into, b, out, waiting = ms.rebound(x, U, 2, ok, -3.0, True)[0]
    assert (i, a, b, waiting) == (0, 22, 32, 1) and into == pytest.approx(limit) and out == 99
    x[0, 25, ms.HIGH] = 99.6
    i, a, into, b, out, waiting = ms.rebound(x, U, 2, ok, -3.0, True)[0]
    assert (b, waiting) == (25, 2) and out == pytest.approx(limit * (1 + 0.5 * np.log(100 / 99)))
    x[2] = x[0]
    assert not ms.rebound(x, U, 2, ok, -3.0, False), "the market fell as well"


def test_an_index_fund_is_held_while_it_is_out_of_its_range():
    x, gap = flat(1, 500), np.full(ws.BARS, 0.002)
    x[0, 10:30, :4] = x[0, 10:30, ms.AVERAGE, None] = 503
    assert ms.fund_break(x, 0, gap, 499) == [(0, 12, 503.0, 35, 500.0)], "in after 10:30, out after 12:30"
    assert not ms.fund_break(x, 0, gap, 503), "it was that high yesterday"
    x[0, 30:, :4] = 506
    assert ms.fund_break(x, 0, gap, 499) == [(0, 12, 503.0, ws.OUT, 506.0)]


def test_costs_depend_on_the_hour_and_on_the_order():
    b = ms.Book({"symbols": ["A", "SPY"], "costs": {"A": 4.0, "SPY": 0.5}, "fees": {"A": 0.4, "SPY": 0.1}})
    x = flat(2)
    for k, (a, waiting) in enumerate(((10, 0), (2, 0), (10, 1), (10, 2))):
        b.add("rebound", k, x, 1, 0, a, 100.0, a + 3, 100.0, waiting)
    assert [round(-r[2], 2) for r in b.rows["rebound"]] == [4.0, 6.0, 2.2, 0.4]


def rows(per_day):
    return np.array([(d, g, g - 3, 0, 12) for d, gs in enumerate(per_day) for g in gs], dtype=float)


def test_verdicts():
    r = np.random.default_rng(2)
    days = list(range(200))

    def of(mean, wild=20.0, n=200):
        return ms.told(rows([r.normal(mean, wild, 3) for _ in range(n)]), days)["verdict"]
    assert of(20) == "pays" and of(2.0, 1) == "costs" and of(0) == "no" and of(30, n=20) == "early"
    late = ms.told(rows([r.normal(-5 if d < 100 else 40, 10, 3) for d in range(200)]), days)
    assert late["net_bps"] > 0 and late["verdict"] == "no", "it only worked in one half"
    assert ms.told(np.zeros((0, 5)), days)["verdict"] == "early"


def test_a_real_bounce_is_found_and_waiting_orders_save_costs(tmp_path):
    """Give back what a stock lost within half an hour during the hour that follows."""
    job = made(tmp_path, 90, seed=5)
    r = np.random.default_rng(3)
    for d in job["days"]:
        f = ws.Path(job["prices"]) / f"{d}.npz"
        with np.load(f) as z:
            x = z["x"].astype(float)
        for i in range(len(NAMES) - 2):
            k = int(r.integers(12, 50))
            path = np.zeros(ws.BARS)
            path[k:k + 3] = [-0.01, -0.02, -0.03]
            path[k + 3:k + 15] = np.linspace(-0.03, -0.005, 12)
            path[k + 15:] = -0.005
            before = np.r_[0, path[:-1]]
            x[i, :, :4] *= np.exp(np.stack([before, np.maximum(path, before), np.minimum(path, before), path], 1))
        np.savez_compressed(f, x=x.astype(np.float32), symbols=np.array(NAMES))
    w = ms.measure(job)["ways"]
    assert w["rebound"]["verdict"] == "pays" and w["rebound"]["net_bps"] > 50 and w["rebound"]["halves"][0] > 0, w["rebound"]
    assert w["patient"]["gross_bps"] - w["patient"]["net_bps"] < 2 < w["rebound"]["gross_bps"] - w["rebound"]["net_bps"]
    assert w["fund_rebound"]["verdict"] != "pays"


def walked(folder, n_days: int, seed: int, steps: int = 60) -> dict:
    """Random prices whose highs and lows come from the path itself, as in a real market. Anything else flatters orders that wait for a price."""
    r = np.random.default_rng(seed)
    n, days = len(NAMES), trading_days(date(2026, 1, 2), date(2026, 12, 18))[-n_days:]
    px, vol = np.full(n, 200.0), r.uniform(120, 300, n)
    for d in days:
        first = px * np.exp(r.normal(0, 0.6, n) * vol / 1e4)
        path = np.c_[first, first[:, None] * np.exp(np.cumsum(r.normal(0, 1, (n, ws.BARS * steps)) * vol[:, None] / 1e4 / (ws.BARS * steps) ** 0.5, 1))]
        part = np.stack([path[:, k * steps:(k + 1) * steps + 1] for k in range(ws.BARS)], 1)
        x = np.stack([part[:, :, 0], part.max(2), part.min(2), part[:, :, -1], r.lognormal(9, 0.8, (n, ws.BARS)), part.mean(2)], 2)
        px = path[:, -1]
        np.savez(folder / f"{d}.npz", x=x.astype(np.float32), symbols=np.array(NAMES))
    return {"prices": str(folder), "days": [str(d) for d in days], "symbols": list(NAMES), "guides": ["SPY", "QQQ"], "costs": dict.fromkeys(NAMES, 3.0), "fees": dict.fromkeys(NAMES, 0.3)}


def test_random_prices_earn_nothing_before_costs(tmp_path, monkeypatch):
    kept: dict[str, list] = {}
    real = ms.told
    monkeypatch.setattr(ms, "told", lambda r, tried: real(r, tried) if len(r) else {})
    monkeypatch.setattr(ms.Book, "add", lambda self, way, *a, add=ms.Book.add: (add(self, way, *a), kept.setdefault(way, []).append(self.rows[way][-1]))[0])
    for seed in (1, 2, 3):
        (tmp_path / str(seed)).mkdir()
        ms.measure(walked(tmp_path / str(seed), 90, seed))
    for way in ("opening", "rebound", "patient", "fund_break", "fund_rebound"):
        gross = np.array([r[1] for r in kept[way]])
        assert len(gross) > 100 and gross.mean() < 3 * gross.std() / len(gross) ** 0.5 + 1, (way, gross.mean())
