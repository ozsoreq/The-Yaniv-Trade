"""Holding for weeks, on daily prices: honest accounts, no hindsight, and an index fund to beat."""

from __future__ import annotations

import json
import sys
from datetime import date

import httpx
import numpy as np
import pytest
from test_day_news import Files, at

from yaniv import slow
from yaniv import slow_search as ss
from yaniv.clock import trading_days
from yaniv.config import Config
from yaniv.feed.alpaca import AlpacaHistory
from yaniv.slow import FAILED, GONE, LIVING, SHRUNK, Slow, in_words
from yaniv.store import db
from yaniv.store.repo import Repo

D = date(2026, 12, 1)


def walk(n_days: int, n: int = 60, seed: int = 1, lasting: float = 0.0) -> tuple[np.ndarray, list[str]]:
    """Daily prices. With `lasting`, some stocks go on rising for years, others go on falling."""
    r = np.random.default_rng(seed)
    drift = np.repeat(r.normal(0, lasting, (n_days // 500 + 1, n)), 500, 0)[:n_days]
    step = 0.0003 + drift + 0.008 * r.normal(size=(n_days, 1)) + 0.015 * r.normal(size=(n_days, n))
    c = 100 * np.exp(np.cumsum(step, 0))
    o = np.vstack([c[:1], c[:-1]]) * np.exp(r.normal(0, 0.003, (n_days, n)))
    fund = np.vstack([o.mean(1), c.mean(1)])
    x = np.stack([np.c_[o, fund[0]], np.c_[c, fund[1]], np.c_[r.lognormal(12, 0.3, (n_days, n)), np.ones(n_days)]])
    return x.astype(np.float32), [*(f"S{i}" for i in range(n)), "SPY"]


def study(tmp_path, x, symbols, **more):
    days = [str(d) for d in trading_days(date(2016, 1, 4), date(2026, 12, 18))][:x.shape[1]]
    np.savez(tmp_path / "p.npz", x=x, days=np.array(days), symbols=np.array(symbols))
    r = ss.study({"prices": str(tmp_path / "p.npz"), "failed": [], "gone": [], "shrunk": [], "source": "alpaca", **more})
    json.dumps(r, allow_nan=False)
    return r


def test_the_accounts_add_up():
    """Two stocks: buy the first at the open of the next day, change to the second, and pay for both."""
    c = np.array([[100, 50], [110, 50], [121, 50], [121, 60], [121, 60]], float)
    o = np.array([[100, 50], [100, 50], [115, 50], [125, 55], [121, 66]], float)
    x = np.zeros((3, ss.YEAR + 10, 3))
    x[:2] = 100
    x[2] = 1
    x[0, -5:, :2], x[1, -5:, :2] = o, c
    p = ss.Prices(x, ["A", "B", "SPY"], [])
    first = p.days - 5
    out, moved = ss.trade(p, lambda t: np.array([1.0, 0, 0]) if t < first + 2 else np.array([0, 1.0, 0]), False, 2, first)
    fee = ss.COST_BPS / 1e4
    want = [(1 - fee) * 110 / 100, 121 / 110, 125 / 121 * (1 - 2 * fee) * 60 / 55, 66 / 60 * 60 / 66]
    np.testing.assert_allclose(out, np.array(want) - 1, rtol=1e-9)
    assert moved == pytest.approx(1.5), "all in, then out of one and into the other"


def test_a_company_that_fails_costs_everything_and_one_that_is_bought_does_not():
    x = np.full((3, ss.YEAR + 40, 3), 100.0)
    x[:, -20:, :2] = np.nan
    p = ss.Prices(x, ["BAD", "BOUGHT", "SPY"], ["BAD"])
    first = p.days - 30
    out, _ = ss.trade(p, lambda t: np.array([0.5, 0.5, 0]), False, 5, first)
    assert np.prod(1 + out) == pytest.approx(0.5, abs=0.01) and (out < -0.4).sum() == 1
    assert not {0, 1} & set(p.pool(p.days - 1).tolist()), "neither can be picked any more"


def test_the_brake_needs_a_clear_fall_and_a_clear_recovery():
    x, names = walk(ss.YEAR + 400, 3)
    f = np.r_[np.full(ss.YEAR, 100.0), np.full(100, 97.0), np.full(100, 99.0), np.full(200, 110.0)]
    x[0, :, 3] = x[1, :, 3] = f
    calm = ss.Prices(x, names, []).calm
    assert calm[ss.YEAR - 1] and not calm[ss.YEAR] and not calm[ss.YEAR + 150] and calm[ss.YEAR + 201], "99 is inside the band, so it stays braked"
    p = ss.Prices(x, names, [])
    out, _ = ss.trade(p, lambda t: np.array([0, 0, 0, 1.0]), True, 0, ss.YEAR - 5)
    assert out[(f[ss.YEAR - 4:] == 110).argmax()] == pytest.approx(0.5 * 11 / 99, rel=0.03), "only half was in the fund when it jumped"


def test_nothing_is_known_early():
    """Other prices from a day on change nothing before it, neither what is picked nor what it makes."""
    x, names = walk(1500, 130)
    cut = 1200
    y = x.copy()
    y[:, cut + 1:] = walk(1500, 130, seed=9)[0][:, cut + 1:]
    a, b = ss.Prices(x, names, []), ss.Prices(y, names, [])
    for rule in (lambda p: ss.rising(p, 10), lambda p: ss.learned(p, 10)[0]):
        first = ss.YEAR + ss.LEARN_DAYS
        ra, rb = (ss.trade(p, rule(p), True, 5, first)[0] for p in (a, b))
        np.testing.assert_array_equal(ra[:cut - first], rb[:cut - first])
        assert not np.allclose(ra[cut - first:], rb[cut - first:])
    assert len(a.pool(cut)) == ss.MOST_TRADED and a.fund not in a.pool(cut)


def test_luck_does_not_pass_and_a_lasting_difference_does(tmp_path):
    passed = 0
    for seed in range(8):
        r = study(tmp_path, *walk(2700, 130, seed=seed))
        passed += sum(r["rules"][k][b]["verdict"] == "pays" for k in ss.PICKED for b in ("plain", "brake"))
    assert passed == 0
    r = study(tmp_path, *walk(2700, 130, lasting=0.0012))
    best = r["rules"]["best10"]["plain"]
    assert best["verdict"] == "pays" and best["ahead_of_fund"] > 7 and best["score"] > 2 and "passed the check" in in_words(r), best
    assert r["clear"] == ss.FLATTERED and len(r["now"]["picks"]) == 10 and r["now"]["of"] == 100
    rises = [p["rise_pct"] for p in r["now"]["picks"]]
    assert rises == sorted(rises, reverse=True) and set(best["by_year"]) == {str(y) for y in range(2017, 2027)}


def test_missing_companies_raise_the_bar(tmp_path):
    x, names = walk(1500, 30)
    names[0], names[1] = "OLD 2019", "OLDER 2018"
    assert study(tmp_path, x, names, gone=["OLD 2019", "OLDER 2018"])["clear"] == ss.CLEAR
    r = study(tmp_path, x, names, gone=["OLD 2019", "OLDER 2018", "LOST 2020"])
    assert r["clear"] == ss.FLATTERED and (r["gone"], r["gone_found"]) == (3, 2)


# -- collecting --------------------------------------------------------------------------------------------


def server(asked, days, unknown=()):
    def answer(q: httpx.Request) -> httpx.Response:
        asked.append(q)
        syms = q.url.params["symbols"].split(",")
        if any(s in unknown for s in syms):
            return httpx.Response(400, json={"message": "invalid symbol"})
        end = q.url.params["end"]

        def price(s: str) -> float:
            return 100.0 + sum(map(ord, "FI" if s == "RENAMED" else s)) / 7
        bars = {s: [{"t": f"{d}T05:00:00Z", "o": price(s) + i, "c": price(s) + i + 0.5, "h": 0, "l": 0, "v": 10, "vw": 1} for i, d in enumerate(days) if d <= end] for s in syms}
        return httpx.Response(200, json={"bars": bars, "next_page_token": None})
    return AlpacaHistory("k", "s", httpx.MockTransport(answer), per_minute=1_000_000)


def study_of(tmp_path, monkeypatch, asked, command=None, n=30, **kw):
    monkeypatch.setattr(slow, "FEWEST_DAYS", 20)
    monkeypatch.setattr(slow, "LIVING", ("SPY", "NVDA", "FI", "BAD"))
    monkeypatch.setattr(slow, "GONE", {2025: "LOST RENAMED", 2026: "XX"})
    monkeypatch.setattr(slow, "AT_ONCE", 3)
    repo = Repo(db.connect(f"sqlite:///{tmp_path}/s.db"))
    repo.seed()
    days = [str(d) for d in trading_days(date(2025, 12, 1), date(2026, 3, 1))][:n]
    return Slow(repo, Files(tmp_path, [D], "alpaca"), Config(data_dir=tmp_path), lambda *_: None, command, alpaca=server(asked, days, **kw), now=lambda: at(D, "20:00"))


async def test_prices_are_collected_with_those_that_are_gone_but_nothing_twice(tmp_path, monkeypatch):
    asked: list[httpx.Request] = []
    w = study_of(tmp_path, monkeypatch, asked, unknown=("BAD",))
    await w.collect()
    with np.load(w.prices) as z:
        x, days, names = z["x"], z["days"].tolist(), z["symbols"].tolist()
    assert names == ["SPY", "NVDA", "FI", "LOST 2025", "XX 2026"], "a company under its old name is the same company"
    assert x.shape == (3, 30, 5) and x[1, 0, 0] == pytest.approx(x[0, 0, 0] + 0.5) and np.isfinite(x[:, :, 1]).all()
    lost = x[1, :, 3]
    assert np.isfinite(lost).tolist() == [d <= "2025-12-31" for d in days], "nothing after its last year"
    p = [q.url.params for q in asked]
    assert all(q["adjustment"] == "all" and q["timeframe"] == "1Day" for q in p) and [q.get("asof") for q in p] == [None, None, "2025-01-15", "2026-01-15"]
    assert p[0]["end"] == "2026-11-30", "today may still be running"


async def test_it_runs_by_itself_keeps_the_result_and_waits_a_month(tmp_path, monkeypatch):
    side = {"year_pct": 9.0, "verdict": "no"}
    result = {"version": ss.VERSION, "newest": "2026-11-30", "from": "2017-01-04", "rules": {"best10": {"plain": side}, "fund": {"plain": {"year_pct": 12.0}}}}
    told = []
    w = study_of(tmp_path, monkeypatch, [], command=[sys.executable, "-c", f"import json; print(json.dumps({{'result': {result!r}}}), flush=True)"])
    w.tell = lambda r, n: told.append(in_words(r))
    assert w.waits_for() is None and await w.due()
    w.start()
    await w._task
    assert w.error is None and w.view()["result"]["runs"] == 1 and not w.prices.exists()
    assert "9.0% a year" in told[0] and "12.0%" in told[0] and "did not pass" in told[0]
    assert w.waits_for() == {"new_days": 0, "needs_new": 21}
    w.now = lambda: at(date(2027, 1, 4), "20:00")
    assert w.waits_for() is None


async def test_too_little_is_said_and_tried_again(tmp_path, monkeypatch):
    w = study_of(tmp_path, monkeypatch, [], n=10)
    w.start()
    await w._task
    assert "half an hour" in w.error and not await w.due() and w.view()["result"] is None


def test_the_lists():
    gone = [f"{s} {y}" for y, names in GONE.items() for s in names.split()]
    assert len(set(gone)) == len(gone) >= 90 and set(FAILED) <= set(gone) and LIVING[0] == "SPY"
    assert len(set(LIVING)) == len(LIVING) > 400 and not set(SHRUNK) & set(slow.MANY)
