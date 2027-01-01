"""The live model: that it knows nothing of later minutes, that its money stays its own, and that Mock decides as a test of the same day does."""

from __future__ import annotations

import asyncio
import shutil
import time
from datetime import date

import numpy as np
import pytest
from plays_market import LEARNED, read_charts, small, teach_live
from test_charts import FRIDAY, MONDAY, Bench, at, through

from yaniv.clock import session
from yaniv.costs import FeeTable
from yaniv.plays import chart_replay, live_learn, live_model
from yaniv.plays.chart_bars import Bars
from yaniv.plays.chart_replay import LIVE_MODEL
from yaniv.plays.charts import END, EVERY, MINUTES
from yaniv.plays.live_model import (
    CLOCKS,
    EACH,
    HISTORY,
    LAST,
    NAMES,
    PLACES,
    Before,
    LiveDesk,
    expects_enough,
    goal,
    marks,
    past_day,
)

MARKETS = ("SPY", "QQQ", "SMH")


def days(n: int, seed: int = 1, markets: int = 3) -> list[np.ndarray]:
    """Days as markets × minutes × fields, whose prices wander."""
    r, out, p = np.random.default_rng(seed), [], np.full(markets, 100.0)
    for _ in range(n):
        c = p[:, None] * np.exp(np.cumsum(r.normal(0, 0.0006, (markets, MINUTES)), 1))
        o = np.concatenate([p[:, None], c[:, :-1]], 1)
        out.append(np.stack([o, np.maximum(o, c) * 1.0002, np.minimum(o, c) * 0.9998, c, r.integers(100, 900, c.shape), (o + c) / 2], -1))
        p = c[:, -1]
    return out


def known(n: int = HISTORY) -> tuple[Before, np.ndarray]:
    *past, today = days(n + 1)
    b = Before(MARKETS)
    for x in past:
        b.add(x)
    return b, today


# -- what it knows -----------------------------------------------------------------------------------------------------


def test_it_never_knows_a_later_minute():
    b, x = known()
    for clock in CLOCKS:
        at_ = marks(clock)
        whole = b.facts(x, at_)
        assert whole.shape == (3, len(at_), len(NAMES)) and np.isfinite(whole).all()
        for j, m in enumerate(at_.tolist()):
            np.testing.assert_array_equal(b.facts(x[:, :m + 1], np.array([m]))[:, 0], whole[:, j], "live it sees the same as when it learned")


def test_the_facts_say_what_their_names_say():
    b, x = known()
    f = dict(zip(NAMES, np.moveaxis(b.facts(x, np.array([99])), -1, 0)[:, :, 0], strict=True))
    now, u = x[:, 99, 3], b.usual
    np.testing.assert_allclose(f["since_close"], (now / b.close[-1] - 1) / u, rtol=1e-4)
    np.testing.assert_allclose(f["last30"], (now / x[:, 69, 3] - 1) / u, rtol=1e-4)
    np.testing.assert_allclose(f["last120"], (now / x[:, 0, 0] - 1) / u, rtol=1e-4, err_msg="since the open while the day is younger")
    np.testing.assert_allclose(f["SPY_since_open"], f["since_open"][0], rtol=1e-4)
    np.testing.assert_allclose(f["more_last60"], f["last60"] - f["last60"].mean(), atol=1e-5)
    assert (f["minute"] == 99).all() and (f["from_high"] <= 0).all() and (f["from_low"] >= 0).all()


def test_what_it_learns_is_the_next_hour_at_prices_it_could_get():
    b, x = known()
    at_ = marks(0)
    g = goal(x, b.usual, at_)
    assert g[1, 0] == pytest.approx((x[1, 90, 0] / x[1, 30, 0] - 1) / b.usual[1], rel=1e-4)
    assert g[1, -1] == pytest.approx((x[1, END, 0] / x[1, at_[-1] + 1, 0] - 1) / b.usual[1], rel=1e-4), "never after the end"


def test_a_split_and_a_missing_chart_are_unknown_and_no_fall():
    b, x = known()
    x = x.copy()
    x[1, :, :4] /= 4
    x[2] = np.nan
    f = b.facts(x, np.array([59]))[:, 0]
    assert np.isfinite(f[0]).all() and np.isnan(f[1, NAMES.index("since_close")]) and np.isfinite(f[1, NAMES.index("since_open")]) and np.isnan(f[2, NAMES.index("since_open")])
    b.add(x)
    assert b.close[-1, 1] == x[1, -1, 3] and np.isnan(b.close[-2, 1]) and np.isfinite(b.close[:, 2]).all()
    assert b.usual[1] < 0.1, "the range of a day is not about the split"


# -- its trades --------------------------------------------------------------------------------------------------------


def through_day(says, stop: int | None = None, markets=MARKETS) -> LiveDesk:
    desk = LiveDesk(says)
    for i in range(MINUTES):
        desk.stopped = stop is not None and i >= stop
        desk.add(i, {m: 100 + i / 10 for m in markets})
    return desk


def test_it_buys_what_should_pay_and_keeps_it_until_nothing_more_is_expected():
    enough = expects_enough("SPY")
    desk = through_day(lambda minute, clock: {"SPY": enough * 1.1 if minute < 60 else 1e-6 if minute < 200 else -1e-6, "QQQ": expects_enough("QQQ") * 0.9})
    assert {(t.market, t.clock) for t in desk.done} == {("SPY", c) for c in CLOCKS}, "QQQ would not pay for its costs"
    for t in desk.done:
        assert (t.enter - t.clock) % EVERY == 0 and t.entry == 100 + t.enter / 10 and t.why == "faded" and 200 < t.leave <= 200 + EVERY


def test_it_holds_the_best_and_ends_the_day_with_nothing():
    names = tuple(f"M{i}" for i in range(9))
    desk = through_day(lambda minute, clock: {m: 0.01 * (i + 1) for i, m in enumerate(names)}, markets=names)
    assert len(desk.done) == PLACES and {t.market for t in desk.done} == set(names[-EACH:]) and not desk.open
    assert all(t.why == "end" and t.leave == END and t.enter <= LAST + 1 for t in desk.done)
    stopped = through_day(lambda minute, clock: dict.fromkeys(names, 0.01), 200, names)
    assert stopped.done and all(t.why == "stopped" and t.leave == 201 for t in stopped.done)


def test_a_past_day_is_the_same_as_minute_by_minute():
    r = np.random.default_rng(3)
    opens = np.tile(100 + np.arange(MINUTES) / 10, (3, 1))
    e = [r.normal(0, 0.001, (3, len(marks(c)))) for c in CLOCKS]
    live = through_day(lambda minute, clock: {m: float(e[CLOCKS.index(clock)][i, (minute + 1 - clock) // EVERY - 1]) for i, m in enumerate(MARKETS)})
    assert live.done and live.done == past_day(MARKETS, opens, e)


# -- learning ----------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def taught(tmp_path_factory):
    m, folder = small(), tmp_path_factory.mktemp("live")
    old = live_model.LEAST, live_model.ROUNDS, dict(live_model.SHAPE)
    read_charts(m, folder, date(2026, 9, 1), FRIDAY)
    yield m, folder, teach_live(folder)
    live_model.LEAST, live_model.ROUNDS = old[:2]
    live_model.SHAPE.update(old[2])


def test_every_month_is_decided_by_a_model_that_did_not_know_it(taught, tmp_path):
    m, folder, record = taught
    assert live_model.names(folder / "models") == ["2026-12"] and live_model.name_for(folder / "models", "2026-11") is None
    assert record.span() == (date(2026, 12, 1), FRIDAY)
    bars = Bars(folder / "bars", markets=m.markets, first=date(2026, 9, 1))
    assert live_learn.update(folder, bars) == {"learned": [], "months": 0}, "nothing is done twice"
    bars.first = date(2026, 8, 3)
    shutil.copytree(folder / "bars", tmp_path / "y" / "bars")
    bars.folder = tmp_path / "y" / "bars"
    assert live_learn.update(tmp_path / "y", bars) == {"learned": [], "months": 0}, "it waits for all of the past"
    shutil.copytree(folder, tmp_path / "x")
    bars = Bars(tmp_path / "x" / "bars", markets=m.markets, first=date(2026, 9, 1))
    with np.load(bars.folder / "2026-12.npz") as z:
        kept = {k: z[k] for k in z.files}
    kept["x"][-1, :, 200:, :4] = kept["x"][-1, :, 200:, :4] * 9 // 10  # the last day falls
    np.savez(bars.folder / "2026-12.npz", **kept)
    shutil.rmtree(tmp_path / "x" / "models")
    shutil.rmtree(tmp_path / "x" / "live")
    again = live_learn.LiveRecord(tmp_path / "x" / "live")
    assert live_learn.update(tmp_path / "x", bars)["learned"] == ["2026-12"]
    a, b = (r.days(date(2026, 12, 1), FRIDAY) for r in (record, again))
    first = lambda ts: [t[:2] for t in ts if t[1] <= 200]  # noqa: E731
    assert {d: t for d, t in a.items() if d != FRIDAY} == {d: t for d, t in b.items() if d != FRIDAY}, "what it learned did not change"
    assert first(a[FRIDAY]) == first(b[FRIDAY]), "nor what it did before the fall"


def test_it_says_nothing_about_a_market_it_cannot_see(taught):
    b, x = known()
    x = x.copy()
    x[2] = np.nan
    models = live_model.load(taught[1] / "models", "2026-12")
    e = live_model.expected(models[0], b.facts(x, marks(0)))
    assert np.isfinite(e[:2]).all() and np.isnan(e[2]).all()


def test_the_months_for_which_it_learns():
    names = live_learn.wanted(date(2026, 11, 30))
    assert names[0] == "2019-01" and names[-2:] == ["2026-01", "2026-12"] and live_learn.wanted(date(2026, 12, 31))[-1] == "2027-01"


# -- Mock --------------------------------------------------------------------------------------------------------------


@pytest.fixture
def bench(taught, tmp_path):
    m, folder, _ = taught
    return Bench(m, folder, tmp_path)


def busy(record) -> date:
    past = record.days(MONDAY, FRIDAY)
    d = max(past, key=lambda k: len(past[k]))
    assert len(past[d]) > 3, "the made-up market has a day with trades"
    return d


def test_mock_trades_what_a_test_of_the_day_shows(taught, bench):
    record = taught[2]
    d = busy(record)
    for t in through(d, 25):
        bench.go(t)
        view = bench.mock.view_live()
        assert sum(x["qty"] * x["entry_price"] for x in view["open"]) <= view["money"]
        if view["looked"]:
            assert view["learned_before"] == "2026-12" and [x["expects_pct"] for x in view["expects"]] == sorted((x["expects_pct"] for x in view["expects"]), reverse=True)
        bench.start()  # a restart changes nothing
    bench.go(at(d, "16:10"))
    got = bench.repo.trades("live")
    (day,), want = chart_replay.run(record, d, d, 10_000, bench.repo.fees(), way=LIVE_MODEL)["live"]
    same = lambda ts: sorted((t["id"], t["qty"], t["entry_price"], t["exit_price"]) for t in ts)  # noqa: E731
    assert same(got) == same(want) and sum(t["net"] for t in got) == pytest.approx(sum(t["net"] for t in want), abs=0.01) and all(t["side"] == "long" and t["setup"] == "live" for t in got)
    line, = bench.repo.daily("live")
    assert line["net"] == day["net"] and bench.mock.live.money == pytest.approx(10_000 + line["net"]) and bench.mock.view_live()["over"]
    assert any(x.startswith("The live model is done for today") for x in bench.said)
    assert bench.book.money == pytest.approx(10_000 + sum(x["net"] for x in bench.repo.daily("charts"))), "each has money of its own"


def test_without_a_model_it_waits_and_chart_reading_goes_on(taught, tmp_path):
    shutil.copytree(taught[1] / "bars", tmp_path / "x" / "bars")
    b = Bench(taught[0], tmp_path / "x", tmp_path)
    b.go(*through(MONDAY, 60), at(MONDAY, "16:10"))
    v = b.mock.view_live()
    assert v["learned_before"] is None and v["over"] and v["expects"] == [] and not b.repo.trades("live") and b.mock.view()["over"] and b.mock.error is None


def test_the_kill_switch_sells_what_it_holds(taught, bench):
    d = busy(taught[2])
    first = min(taught[2].days(d, d)[d], key=lambda t: t[1])
    bench.go(session(d).open_ts + (first[1] + 3) * 60)
    assert bench.mock.live.open()
    bench.killed = True
    bench.go(session(d).open_ts + (first[1] + 6) * 60, at(d, "16:10"))
    assert bench.repo.trades("live") and {t["exit_reason"] for t in bench.repo.trades("live")} <= {"kill switch", "no rise expected"} and not bench.mock.live.open()


def test_a_look_takes_little_time(taught, bench):
    bench.go(at(MONDAY, "15:00"))
    assert bench.mock.view_live()["speed"]["usual_ms"] < 100


def test_only_the_money_that_is_there_is_used(taught):
    fees = FeeTable().table
    for start, doubled in ((2_500.0, False), (10_000.0, True)):  # in whole shares: a twelfth of less buys none of these
        ((days_, trades),) = chart_replay.run(taught[2], date(2026, 12, 1), FRIDAY, start, fees, doubled, way=LIVE_MODEL).values()
        assert trades and days_[-1]["end_equity"] == pytest.approx(start + sum(t["net"] for t in trades), abs=0.02 * len(days_))
        cash = start
        for _, _, flow in sorted(s for t in trades for s in ((t["entry_ts"], 1, -t["qty"] * t["entry_price"]), (t["exit_ts"], 0, t["qty"] * t["entry_price"] + t["net"]))):
            cash += flow
            assert cash >= -0.005


def test_the_screens_of_the_live_model(taught, tmp_path):
    from fastapi.testclient import TestClient

    from yaniv.api.app import create_app
    from yaniv.config import Config

    m, folder, record = taught
    shutil.copytree(folder, tmp_path / "charts")
    d = busy(record)
    app = create_app(Config(data_dir=tmp_path, no_login=True, alpaca_key="k", alpaca_secret="s", tasty_secret="", tasty_refresh="", tasty_account="", auto_stop=False), now=lambda: at(d, "16:10") + 17 * 60)
    e = app.state.engine
    e.plays.alpaca, e.nightly.alpaca, e.chart_study.alpaca = m.alpaca(lambda: 0), None, None
    e.charts.alpaca = e.charts.bars.alpaca = m.alpaca(e.now)
    e.charts.bars.markets = m.markets
    app.state.repo.set("jobs_after_close", "2999-01-01")
    with TestClient(app) as c:
        for _ in range(200):
            if c.get("/live-model").json()["over"]:
                break
            time.sleep(0.1)
        assert c.get("/plays").json()["brains"] == ["model", "charts", "live"]
        assert c.post("/plays/brain", json={"brain": "live"}).json() == {"ok": True} and c.get("/plays").json()["brain"] == "live"
        now, r = c.get("/live-model").json(), c.get("/live-model/results").json()
        assert now["began"] == 10_000 and c.get("/status").json()["plays_today"] == r["both"]["net"] == pytest.approx(now["money"] - 10_000, abs=0.01)
        assert r["live"]["count"] == r["both"]["count"] > 0 == r["night"]["count"]
        assert c.get("/live-model/of/QQQ").json()["enough"] is None
        o = c.get("/live-model/test/options").json()
        assert (o["from"], o["to"]) == ("2026-12-01", FRIDAY.isoformat())
        assert c.get("/live-model/test", params={"start": d, "end": d}).json()["both"]["net"] == r["both"]["net"]
        assert "## The live model" in c.get("/live-model/test/log", params={"start": d, "end": d}).text and "## The live model" in c.get("/live-model/log").text
        assert {"live", "charts"} <= {p["key"] for p in c.get("/mock/days").json()["pots"]}
        one = c.get(f"/mock/days/{d}", params={"pot": "live"}).json()
        assert len(one["trades"]) == r["both"]["count"] and any("live model is done" in s["text"] for s in one["said"])
        assert c.post("/live-model/money", json={"money": 5_000}).json() == {"ok": True}
        assert c.get("/live-model").json()["money"] == 5_000 and c.get("/charts").json()["began"] == 10_000


def test_the_evening_teaches_it(taught, tmp_path):
    """In a process of its own, which here has to wait for the older charts."""
    from yaniv.config import Config
    from yaniv.plays.chart_study import ChartStudy
    from yaniv.store import db
    from yaniv.store.files import BarStore
    from yaniv.store.repo import Repo

    repo = Repo(db.connect(f"sqlite:///{tmp_path}/t.db"))
    repo.seed()
    t = at(LEARNED, "17:00")
    study = ChartStudy(repo, BarStore(tmp_path / "data"), Config(data_dir=tmp_path), lambda r, n: None, alpaca=taught[0].alpaca(lambda: t), now=lambda: t)
    study.bars.markets, study.bars.first = taught[0].markets, date(2026, 11, 2)

    async def night():
        assert await study.due()
        study.start()
        await study._task

    asyncio.run(night())
    assert study.error is None and repo.get("charts")["live"] == {"learned": [], "months": 0} and study.live.span() is None
