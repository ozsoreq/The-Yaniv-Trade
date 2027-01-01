"""The day and the night strategy: nothing from the future, the same trades in Mock as in a replay, and money that adds up."""

from __future__ import annotations

import asyncio
import json
import shutil
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from plays_market import AUCTION, LEARNED, learn, ready, small

from yaniv.clock import NY, next_trading_day, session
from yaniv.config import Config
from yaniv.costs import FeeTable
from yaniv.plays import (
    features,
    ideas,
    lab,
    night,
    nightly,
    ranker,
    replay,
    runner,
    show,
    tonight,
    trend,
    watch,
    weights,
)
from yaniv.plays.account import RESERVE, buys, free, shares
from yaniv.plays.calm import DAYS, calm
from yaniv.plays.funds import copies
from yaniv.plays.minutes import KEPT, LOSS, MARKETS, Inside, Minutes, day_values
from yaniv.plays.moments import Moments
from yaniv.plays.night import Past, how_many, outcomes
from yaniv.plays.prices import Prices
from yaniv.store import db
from yaniv.store.files import BarStore
from yaniv.store.repo import Repo

MONDAY, TUESDAY = date(2026, 12, 14), date(2026, 12, 15)


@pytest.fixture(scope="module")
def learned() -> Path:
    """A folder in which everything up to a Friday was learned."""
    return ready(small(), LEARNED)


@pytest.fixture
def folder(learned, tmp_path) -> Path:
    return Path(shutil.copytree(learned, tmp_path / "plays"))


@pytest.fixture
def repo(tmp_path) -> Repo:
    r = Repo(db.connect(f"sqlite:///{tmp_path}/t.db"))
    r.seed()
    return r


def at(d: date, clock: str) -> float:
    return datetime.combine(d, datetime.strptime(clock, "%H:%M").time(), tzinfo=NY).timestamp()


class Bench:
    """The strategies with a clock that the test sets."""

    def __init__(self, repo, folder, m):
        self.t, self.said, self.killed, self.m, self.repo, self.folder = 0.0, [], False, m, repo, folder
        self.start()

    def start(self):
        """Also what a restart does."""
        self.plays = runner.Plays(self.repo, self.folder, self.m.alpaca(lambda: self.t), lambda: self.t, lambda play, text, alert: self.said.append((play, text)), lambda: self.killed)

    def go(self, *moments: float):
        async def all_():
            for t in moments:
                self.t = t
                self.plays._read_at = -1e9
                await self.plays.step()

        asyncio.run(all_())


# -- features and rules ------------------------------------------------------------------------------------------------


def test_the_features_know_nothing_of_the_future():
    m = small()
    n = 400
    x = [a[:n].astype(np.float32) for a in (m.o, np.maximum(m.o, m.c), np.minimum(m.o, m.c), m.c, m.c, m.v)]
    p = features.Panel(np.array(m.days[:n], "datetime64[D]"), np.array(m.names), *x)
    whole = features.build(p)
    short = features.build(p.tail(n)) if n > 400 else features.build(features.Panel(p.days[:350], p.names, *(a[:350] for a in x)))
    a = whole.of(349, 350)
    b = short.of(349, 350)
    assert b.stop - b.start > 30 and np.array_equal(whole.x[a], short.x[b]), "the same with and without the fifty days after"
    wild = [a.copy() for a in x]
    for k, a_ in enumerate(wild[1:3] + wild[4:], 1):
        a_[349] *= 3 + k  # the high, the low, the traded price and the volume of today are not known before the close
    again = features.build(features.Panel(p.days[:350], p.names, *(a[:350] for a in wild)))
    assert np.array_equal(again.x[again.of(349, 350)], short.x[b])


def test_bars_of_one_and_of_five_minutes_give_the_same_marks():
    m = small()
    s = session(MONDAY)
    one, five = (day_values(m.bars("QQQ", f"{k}Min", s.open_ts, s.close_ts, True, MONDAY), s.open_ts, True, k) for k in (1, 5))
    for k in ("open", "close", *KEPT):
        np.testing.assert_allclose(one[k], five[k], rtol=1e-6, err_msg=k)
    assert np.isfinite(one["price"]).sum() == trend.MARKS


def flat(days=20):
    """Days that move 1% from the open to every mark, so that the band is 1% wide."""
    side = np.where(np.arange(days) % 2, 1.01, 0.99)
    price = np.repeat(100 * side[:, None], trend.MARKS, 1)
    m = trend.Minutes(np.full(days, 100.0), np.full(days, 100.0), np.full(days, 100.0), price, price.copy(), np.full(price.shape, 100.0))
    m.price[-1], m.fill[-1] = 100.0, 100.0
    return m


def test_the_day_strategy_follows_a_strong_move_and_leaves_when_it_fades():
    m = flat()
    rules = trend.START
    assert not [x for x in trend.moves(m, rules) if x.day == 19], "nothing moved"
    m.price[-1, 11:] = 102  # an hour after the open it is above the band of 1%
    m.fill[-1, 11:] = 102.1
    m.fill[-1, trend.LAST] = 102.8  # a quarter of an hour before the close
    m.close[-1] = 103
    x, = (x for x in trend.moves(m, rules) if x.day == 19)
    assert (x.side, x.enter, x.leave, x.entry, x.exit, x.open) == (1, 11, trend.LAST, 102.1, 102.8, False)
    m.price[-1, 20:] = 100.5  # back inside: it leaves at the next look, which is at the end of the second hour
    m.fill[-1, 20:] = 100.4
    x, = (x for x in trend.moves(m, rules) if x.day == 19)
    assert (x.leave, x.exit) == (23, 100.4)
    m.price[-1, 11:], m.fill[-1, 11:] = 98, 97.9
    assert not [x for x in trend.moves(m, rules) if x.day == 19], "it never sells what it does not own"
    m.price[-1, 11:], m.fill[-1, 11:] = 102, 102.1
    assert not [x for x in trend.moves(m, rules, stop=5) if x.day == 19], "the kill switch was pressed before"


def test_the_band_is_that_of_each_market_and_moves_with_its_last_days():
    calm_, wild = flat(40), flat(40)
    wild.price[:-1] = 100 + 4 * (wild.price[:-1] - 100)
    ups = [trend.bands(m, 1.0, 14)[0] / 100 - 1 for m in (calm_, wild)]
    assert ups[0][39, 20] == pytest.approx(0.01) and ups[1][39, 20] == pytest.approx(0.04), "the same rule, four times as wide for a market that moves four times as much"
    calm_.price[30:39] = 100 + 3 * (calm_.price[30:39] - 100)
    assert trend.bands(calm_, 1.0, 14)[0][39, 20] / 100 - 1 > 0.02, "and it follows what the market did on its last days"


def test_a_market_can_learn_a_band_of_its_own_from_the_days_before(learned):
    inside = Inside(Minutes(learned / "minutes", markets=MARKETS[:3]))
    rules = {**trend.START, "own": 125}
    own = inside.own(rules)
    assert own.shape[1:] == (3, 2) and len(own) == len(inside.markets[MARKETS[0]].price) + 1 and len(np.unique(own[300:, :, 0])) > 1 and (inside.own(trend.START) == [1.0, 1.0]).all()
    later = Inside(Minutes(learned / "minutes", markets=MARKETS[:3]))
    for x in later.markets.values():
        for k in ("price", "fill", "close"):
            getattr(x, k)[-600:] *= 0.9 + 0.2 * np.random.default_rng(1).random((600, *getattr(x, k).shape[1:]))
    np.testing.assert_array_equal(later.own(rules)[:-601], own[:-601])


def test_every_market_gets_its_own_numbers_each_evening(learned):
    table = json.loads((learned / "report.json").read_text())["own"]
    assert [x["market"] for x in table] == list(MARKETS[:3]) and len({x["now"]["usual"] for x in table}) == 3
    for x in table:
        assert x["now"]["rise"] > 0 and x["now"]["usual"] != x["before"]["usual"], "new every day"
        if x["charts"]:
            assert x["now"]["stop"] == pytest.approx(x["now"]["usual"] * 0.5, abs=0.001)


def test_what_the_day_strategy_trades_is_chosen_from_the_years_before(learned):
    inside = Inside(Minutes(learned / "minutes", markets=MARKETS[:3]))
    rules = trend.START
    before = inside.chosen(rules, 2024)
    assert before
    for x in inside.markets.values():
        for k in ("price", "fill", "close"):
            getattr(x, k)[-600:] *= 0.5  # whatever happens later
    inside._each = ("", np.zeros(0))
    assert inside.chosen(rules, 2024) == before


# -- prices ------------------------------------------------------------------------------------------------------------


def test_all_prices_are_loaded_once_and_then_day_by_day(tmp_path, monkeypatch):
    from yaniv.plays import prices as pr

    monkeypatch.setattr(pr, "SINCE", 2025)
    (tmp_path / "known.txt").write_text("ZAA ZAB SPY QQQ")
    monkeypatch.setattr(pr, "KNOWN", tmp_path / "known.txt")
    monkeypatch.setattr(pr, "every_name", lambda: [f"Z{a}{b}" for a in "AB" for b in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"])
    m = small()
    now = [at(LEARNED, "20:00")]
    p = Prices(tmp_path / "days", m.alpaca(lambda: now[0]))
    split, gone = "ZAE", "ZAF"

    async def go():
        await p.load_all(LEARNED)
        assert p.waiting() and p.newest() is None
        p.gather()
        assert not p.waiting() and p.newest() == LEARNED and not (p.folder / "parts").exists()
        whole = p.panel(companies=False)
        i = [m.at[d.item()] for d in whole.days]
        np.testing.assert_allclose(whole.c, m.c[i][:, [m.names.index(n) for n in whole.names]], rtol=1e-6)
        # On Monday one stock is split. All its older prices change at Alpaca, and here the new ones are moved instead
        assert {"ZAA", "ZAB", split, gone} <= set(whole.names.tolist()) and len(whole.names) > 30
        m.split[split] = (MONDAY, 4.0)
        m.gone[gone] = LEARNED
        now[0] = at(MONDAY, "20:00")
        await p.add_days(MONDAY, look_for_new=True)
        await p.add_days(MONDAY, look_for_new=False)

    asyncio.run(go())
    grown = p.panel(companies=False)
    assert p.newest() == MONDAY and len(set(grown.days.tolist())) == len(grown.days)
    b, c = (grown.names.tolist().index(n) for n in (split, gone))
    np.testing.assert_allclose(grown.c[-1, b], m.c[m.at[MONDAY], m.names.index(split)], rtol=1e-6)
    np.testing.assert_allclose(grown.raw_c[-1, b] * 4, grown.c[-1, b], rtol=1e-6)
    assert np.isnan(grown.c[-1, c]) and np.isfinite(grown.c[-2, c])


def test_minutes_are_collected_and_go_on_where_they_stopped(tmp_path, monkeypatch):
    from yaniv.plays import minutes as mi

    monkeypatch.setattr(mi, "FIRST", date(2026, 6, 1))
    m = small()
    now = [at(LEARNED, "20:00")]
    x = Minutes(tmp_path / "minutes", m.alpaca(lambda: now[0]), markets=MARKETS[:3])
    asyncio.run(x.collect(LEARNED))
    first = x.read("QQQ", 2026)
    assert x.newest() == LEARNED and first["days"][-1] == np.datetime64(LEARNED) and np.datetime64("2026-11-27") not in first["days"], "no short days"
    n = len(m.asked)
    asyncio.run(x.collect(LEARNED))
    assert len(m.asked) == n, "nothing is asked for twice"
    now[0] = at(TUESDAY, "20:00")
    asyncio.run(x.collect(TUESDAY))
    assert len(m.asked) == n + 1 and x.read("SPY", 2026)["days"].tolist()[-2:] == [MONDAY, TUESDAY]
    bars = m.bars("SPY", "5Min", session(MONDAY).open_ts, session(TUESDAY).close_ts, True, MONDAY)
    x._add("SPY", 2026, [MONDAY, TUESDAY], bars)
    assert np.unique(x.read("SPY", 2026)["days"], return_counts=True)[1].max() == 1, "no day counts twice, whatever happened"


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="reads the state of a process from Linux")
async def test_the_learning_holds_still_while_a_test_runs(repo, tmp_path):
    n = nightly.Nightly(repo, BarStore(tmp_path), Config(data_dir=tmp_path), lambda *_: None)
    n._proc = p = await asyncio.create_subprocess_exec("sleep", "60")

    def state() -> str:
        return Path(f"/proc/{p.pid}/stat").read_text().rsplit(")", 1)[1].split()[0]

    async def becomes(want: str) -> bool:
        for _ in range(100):
            if (state() == "T") == (want == "still"):
                return True
            await asyncio.sleep(0.02)
        return False

    try:
        with n.quiet():
            assert await becomes("still")
            with n.quiet():
                pass
            assert await becomes("still"), "the first test still runs"
        assert await becomes("goes on")
        with pytest.raises(ValueError), n.quiet():
            raise ValueError
        assert await becomes("goes on"), "also after a test that failed"
        with n.quiet():
            p.kill()
            await p.wait()
    finally:
        if p.returncode is None:
            p.kill()
            await p.wait()


# -- learning ----------------------------------------------------------------------------------------------------------


class FakeLab(lab.Lab):
    """Recipes whose results are made up: each has an edge over the first one."""

    start = {"edge": 0.0}

    def __init__(self, folder, n):
        self.n = n
        super().__init__(folder)

    def days(self):
        return np.datetime64("2024-01-01") + np.arange(self.n)

    def words(self, recipe, before):
        return f"edge {recipe['edge']}"

    def series(self, recipe):
        r = np.random.default_rng(int(recipe["edge"] * 1e7) + 1)
        out = 0.001 + recipe["edge"] + 0.002 * r.normal(size=5000)
        if recipe.get("fades"):
            out[1000:] -= 0.002
        return out[:self.n]

    def change(self, recipe, rng):
        return self.next

    def attempt(self, recipe, mine):
        return self.series(recipe), True


def test_a_change_must_beat_luck_then_new_days_and_can_be_taken_back(tmp_path):
    x = FakeLab(tmp_path, 1000)
    x.next = {"edge": 0.00001}
    assert not x.experiment()["good"] and not x.doc["watched"], "no better than luck"
    x.next = {"edge": 0.0009, "fades": True}
    assert x.experiment()["good"]
    assert x.recipe == {"edge": 0.0}, "it does not take over yet"
    assert x.experiment() is None, "nothing is tried twice"
    x = FakeLab(tmp_path, 1000 + lab.WATCH - 1)
    x.update()
    assert x.recipe == {"edge": 0.0} and x.doc["watched"][0]["days"] == lab.WATCH - 1
    x.doc["watched"][0]["recipe"] = {"edge": 0.0009}  # it goes on being good
    x.n += 1
    x.update()
    assert x.recipe == {"edge": 0.0009} and x.doc["changes"][-1]["what"] == "new" and [w["role"] for w in x.doc["watched"]] == ["before"]
    x.doc["use"]["recipe"] = {"edge": 0.0009, "fades": True}  # and now it stops
    x.n += lab.GIVE_UP
    x.update()
    assert x.recipe == {"edge": 0.0} and x.doc["changes"][-1]["what"] == "back"
    assert json.loads(x.file.read_text())["use"] == x.doc["use"]


def test_the_mark_rises_with_everything_that_was_tried():
    assert ideas.bar(1) < ideas.bar(10) < ideas.bar(1000)
    r = np.random.default_rng(0)
    luck = [ideas.passes(0.001 * r.normal(size=2000), 300) for _ in range(300)]
    assert sum(luck) <= 1


def test_every_change_can_be_said_in_words():
    rng = np.random.default_rng(1)
    night, day = object.__new__(lab.NightLab), object.__new__(lab.DayLab)
    a, b = ranker.START, trend.START
    for _ in range(300):
        n, d = night.change(a, rng), day.change(b, rng)
        assert ranker.in_words(n, a) != "the same" and trend.in_words(d, b) != "the same"
        a, b = n, d


def test_the_learning_leaves_what_is_needed_and_goes_on_the_next_day(folder):
    report = json.loads((folder / "report.json").read_text())
    assert report["newest"] == "2026-12-11" and report["night"]["lab"]["tried"] == 1
    assert report["night"]["year_pct"] > 20 and report["night"]["days"] > 1900, "the made-up market has an edge that can be learned"
    assert replay.span(folder) == (date(2019, 1, 2), LEARNED)
    name = json.loads((folder / "model" / "model.json").read_text())["name"]
    m = small()
    shutil.rmtree(folder / "days")
    shutil.rmtree(folder / "minutes")
    m.fill(folder, MONDAY)
    said = learn(folder, 0, 0)
    assert said[-1]["result"]["newest"] == "2026-12-14"
    assert replay.span(folder) == (date(2019, 1, 2), MONDAY)
    assert json.loads((folder / "model" / "model.json").read_text())["name"] == name, "one more day is no reason for a new model"
    seen = json.loads((folder / "watch.json").read_text())
    assert seen["began"] == "2026-12-11" and not seen["nights"], "the night of Monday is not over"
    assert list(seen["fades"]) == ["2026-12-14"]
    m.fill(folder, TUESDAY)
    learn(folder, 0, 0)
    seen = json.loads((folder / "watch.json").read_text())
    assert list(seen["nights"]) == ["2026-12-14"] and list(seen["fades"]) == ["2026-12-14", "2026-12-15"]
    told = json.loads((folder / "report.json").read_text())["watch"]
    monday = seen["nights"]["2026-12-14"]
    assert told["nights"] == 1 and told["days"] == 2 and told["made"] == pytest.approx(monday["made"] * 100, abs=0.01)
    r = night.read(next(x for x in (folder / "lab" / "night").iterdir() if x.is_dir()))
    assert monday["made"] == pytest.approx(r["returns"][r["days"] == np.datetime64("2026-12-14")][0], abs=1e-6), "beside what the night strategy itself made"


def test_what_is_only_watched_bets_against_stocks_that_rose_and_open_still_higher():
    days = np.arange("2026-01-01", "2026-01-31", dtype="datetime64[D]")
    c = np.full((30, 4), 100.0)
    c[28:, :3] = [[120, 120, 120]] * 2  # the day before, three rose by a fifth
    o = c.copy()
    o[29] = [126, 120, 130, 110]  # one does not open higher, one did not rise, and SPY is no company
    p = features.Panel(days, np.array(["AAA", "BBB", "SPY", "DDD"]), o, o, c, c, c, np.full((30, 4), 1e6))
    assert watch.fades(p, 29) == {29: [("AAA", pytest.approx(1 - 120 / 126 - watch.FADE_COST))]}


def test_the_other_goals_of_the_vote_know_what_they_are_about():
    rows = features.Rows(np.zeros((6, 1), np.uint8), np.repeat([0, 1], 3), np.tile([0, 1, 2], 2), np.array([0, 3, 6]))
    made = np.array([0.0, 0.01, 0.09, 0.0, 0.01, np.nan], np.float32)
    g = watch.value_goal(made, rows.start)
    assert g[2] - g[1] > 5 * (g[1] - g[0]) > 0 and np.isnan(g[5]), "how much counts, not only the place"
    np.testing.assert_allclose(watch.alpha_goal(made.reshape(2, 3), rows)[:3], [-0.5, 0, 0.5])


def test_the_own_weights_of_a_stock_say_what_is_its_own_and_know_nothing_later():
    r = np.random.default_rng(5)
    days, stocks, features_ = 900, 12, 4
    rank = r.integers(0, 255, (days * stocks, features_)).astype(np.uint8)
    day, stock = np.divmod(np.arange(days * stocks), stocks)
    rows = features.Rows(rank, day, stock, np.arange(0, days * stocks + 1, stocks))
    x = weights.values(rank)
    goal = x[:, 0] + np.where(stock == 3, -2 * x[:, 0], 0) + 0.1 * r.normal(size=len(x))  # for one stock the first signal means the opposite
    said, newest = weights.learn(rows, goal, 700, rank[700 * stocks:], stocks)
    assert newest[3, 0] < -0.12 and np.abs(newest[np.arange(stocks) != 3, 0]).max() < 0.06, "carefully, because a few years are few nights"
    late = stock[700 * stocks:] == 3
    assert np.corrcoef(said[late], x[700 * stocks:][late, 0])[0, 1] < -0.9
    other = goal.copy()
    other[800 * stocks:] = 99  # whatever happens later
    again, _ = weights.learn(rows, other, 700, rank[700 * stocks:], stocks)
    k = (800 + weights.KNOWN - 700) * stocks
    np.testing.assert_array_equal(said[:k], again[:k])
    assert not np.array_equal(said[k:], again[k:])


# -- trading -----------------------------------------------------------------------------------------------------------


def test_the_evening_ranks_as_the_replay_does(folder, repo):
    """The choice before the close is the one that the same model makes in the study with all prices of the day."""
    m = small()
    m.split["ZAD"] = (TUESDAY, 2.0)  # known at Alpaca, not in the files
    b = Bench(repo, folder, m)
    b.go(at(MONDAY, "15:44"))
    assert b.plays.night["picked"] is None, "too early"
    b.go(at(MONDAY, "15:45") + 5)
    picked = b.plays.night["picked"]
    assert picked["ranked"] >= 40 and len(picked["best"]) >= 30 and picked["day"] == "2026-12-14"

    shutil.rmtree(folder / "days")
    m.fill(folder, MONDAY)
    past = Past(Prices(folder / "days").panel, lambda days: Prices(folder / "days").one("SPY", days), moments=Moments(folder / "moments"))
    doc = json.loads((folder / "model" / "model.json").read_text())
    models = ranker.load(folder / "model", doc["name"], doc["recipe"])
    assert doc["recipe"]["own"] > 0, "what the own weights of each stock say counts too"
    order = past.names[past.rows.stock[past.judge(doc["recipe"], 2026, models)[-1]]].tolist()
    assert [x["symbol"] for x in picked["best"][:10]] == order[:10] and all(x["own"] for x in picked["best"])
    fund = Prices(folder / "days").one("SPY", past.days)
    assert picked["share"] == pytest.approx(past.brake[-1] * calm(fund)[-1], abs=1e-3) and picked["weak"] == (past.brake[-1] < 1)


def fits(m, picked, day) -> list[str]:
    """Which of the ten best the money buys. While the market is weak only half of it is used, and that can be too little for a dear stock."""
    ten = [x["symbol"] for x in picked["best"][:10]]
    n = shares([m.c[m.at[day], m.names.index(x)] for x in ten], picked["share"] * 10_000)
    assert sum(k > 0 for k in n) >= 8
    return [x for x, k in zip(ten, n, strict=True) if k]


def test_with_less_money_fewer_stocks_are_bought():
    """So that one share of each still fits into its part, and only the best are left."""
    assert [how_many(30, x) for x in (1.0, 0.75, 0.5, 0.2, 0.0)] == [20, 15, 10, 10, 10]
    assert how_many(40, 1.0) == 27 and how_many(10, 0.5) == 10 and how_many(8, 1.0) == 8


def test_a_night_from_the_choice_to_the_money(folder, repo):
    m = small()
    b = Bench(repo, folder, m)
    b.go(at(MONDAY, "15:45") + 5, at(MONDAY, "15:58"))
    picked = b.plays.night["picked"]
    b.start()  # a restart in between changes nothing
    b.go(at(MONDAY, "16:02"))
    held = b.plays.night["holding"]
    assert held["day"] == "2026-12-14" and [x["symbol"] for x in held["stocks"]] == fits(m, picked, MONDAY)
    spent = sum(x["qty"] * x["price"] for x in held["stocks"])
    assert 0.9 * held["share"] * 10_000 < spent <= held["share"] * 10_000
    assert held["weak"] or held["wild"]
    assert f"That is {spent / b.plays.money:.0%} of the money, because" in b.said[-1][1], "what was really paid, not what it may use"
    for x in held["stocks"]:
        assert x["price"] == pytest.approx(m.c[m.at[MONDAY], m.names.index(x["symbol"])], abs=1e-3)
    first, second = held["stocks"][0], held["stocks"][1]
    m.split[first["symbol"]] = (TUESDAY, 3.0)
    m.gone[second["symbol"]] = MONDAY
    b.start()
    b.go(at(TUESDAY, "09:20"))
    assert b.plays.night["holding"], "the market is not open yet"
    with pytest.raises(ConnectionError):
        b.go(at(TUESDAY, "09:34"))  # one has no price yet, so it waits
    b.go(at(TUESDAY, "11:00"))
    assert b.plays.night["holding"]
    b.go(at(TUESDAY, "15:59") + 30)
    assert b.plays.night["holding"] is None and b.plays.night["picked"], "sold late, and the next choice is made at once"
    trades = repo.trades("night")
    assert len(trades) == len(held["stocks"])
    by = {t["symbol"]: t for t in trades}
    assert by[second["symbol"]]["gross"] == 0 and by[second["symbol"]]["exit_reason"] == "no opening price"
    for t in trades:
        if t["symbol"] != second["symbol"]:
            j = m.names.index(t["symbol"])
            assert t["exit_price"] / t["entry_price"] == pytest.approx(m.o[m.at[TUESDAY], j] * AUCTION / m.c[m.at[MONDAY], j], rel=1e-4), "the price of the auction, and a split changes nothing"
        assert t["net"] == pytest.approx(t["gross"] - t["cost"], abs=1e-3) and t["cost"] > 0 and t["entry_ts"] == session(MONDAY).close_ts and t["exit_ts"] == session(TUESDAY).open_ts
    line, = repo.daily("night")
    assert line["day"] == TUESDAY and line["trades"] == len(trades) and line["net"] == pytest.approx(sum(t["net"] for t in trades), abs=0.02)
    assert b.plays.night["made"] == line["net"] and b.plays.money == pytest.approx(10_000 + line["net"] + b.plays.day["made"], abs=0.005)


def test_a_company_that_fails_overnight_is_lost_in_mock_and_in_the_study(folder, repo):
    day = lambda c: {"o": c, "c": c}  # noqa: E731
    assert runner.failed({"2026-12-11": day(10.0), "2026-12-14": day(7.0)}, "2026-12-14") and not runner.failed({"2026-12-11": day(10.0), "2026-12-14": day(9.5)}, "2026-12-14")
    nan = np.nan
    c = np.array([[10.0, 10.0, 10.0, 10.0], [7.0, 10.0, 10.0, 10.0], [nan, nan, nan, 10.0], [nan, nan, 11.0, 10.0]])
    made = outcomes(c.copy(), c, np.full(c.shape, 0.999))
    assert made[1].tolist() == pytest.approx([-1, 0, 11 * 0.999 / 10 - 1, 0.999 - 1]), "failed, taken over, halted for a day, and as usual"
    assert made[0, 0] == pytest.approx(7 * 0.999 / 10 - 1), "a crash counts in full"
    assert np.isnan(made[3]).all(), "the last day is not known yet"


def test_funds_and_copies_are_not_companies():
    r = np.random.default_rng(1)
    a, b = r.normal(0, 0.02, (2, 120))
    close = 100 * np.exp(np.cumsum(np.stack([a, 2 * a + r.normal(0, 1e-4, 120), b, -a], 1), 0))
    usd = np.tile([9e9, 1e8, 5e8, 2e8], (120, 1))
    same = copies(close, usd, np.ones(close.shape, bool))
    assert same[-1].tolist() == [False, True, False, True], "what follows another name twice as fast, or the other way round"
    assert not same[:10].any()


def test_after_a_long_stop_the_night_is_caught_up_with_the_prices_of_then(folder, repo):
    m = small()
    b = Bench(repo, folder, m)
    b.go(at(MONDAY, "22:00"))
    late = b.plays.night["holding"]
    second = Repo(db.connect(f"sqlite:///{folder}/other.db"))
    second.seed()
    other = Bench(second, folder, m)
    other.go(at(MONDAY, "15:46"), at(MONDAY, "16:03"))
    assert late == other.plays.night["holding"], "late or on time, the same choice for the same prices"
    b.go(at(date(2026, 12, 17), "12:00"))
    assert len(repo.trades("night")) == len(late["stocks"]) and repo.daily("night")[0]["day"] == TUESDAY and b.plays.night["holding"] is None, "what was missed since is not made up"


def test_the_kill_switch_keeps_both_out(folder, repo):
    b = Bench(repo, folder, small())
    b.killed = True
    b.go(at(MONDAY, "15:51"), at(MONDAY, "16:02"))
    assert b.plays.night["holding"] is None and b.plays.night["last"] == "2026-12-14" and not repo.trades("day")
    b.killed = False
    b.go(at(MONDAY, "18:00"))
    assert b.plays.night["holding"] is None, "the evening is over"


def test_the_day_strategy_trades_in_mock_as_in_a_replay(folder, repo):
    """Step by step with the prices of each moment, and in one go from the stored prices: the same trades."""
    m = small()
    b = Bench(repo, folder, m)
    days = [MONDAY, TUESDAY, date(2026, 12, 16), date(2026, 12, 17)]
    for d in days:
        s = session(d)
        seen_open = 0
        for t in range(s.open_ts + 60, s.close_ts, 420):
            b.go(t)
            seen_open += bool(b.plays.now_open)
            if t == s.open_ts + 60 + 420 * 20:
                b.start()
        b.go(s.close_ts + 90, s.close_ts + 200)
        assert b.plays.now_open == [] and b.plays.day["last"] == d.isoformat()
    done = repo.trades("day")
    shutil.rmtree(folder / "minutes")
    m.fill(folder, days[-1])
    rules = json.loads((folder / "day.json").read_text())
    inside = Inside(Minutes(folder / "minutes", markets=MARKETS[:3]))
    want = [(d.item(), who, x) for d, who, x in inside.moves(rules["rules"], 2026) if d >= np.datetime64(MONDAY) and who in rules["chosen"]["2026"]]
    assert len(want) >= 3, "a test without trades proves nothing"
    s = lambda d, k: session(d).open_ts + (k + 1) * 300  # noqa: E731
    assert sorted((t["symbol"], t["side"], t["entry_ts"], t["exit_ts"]) for t in done) == sorted((w, "long", s(d, x.enter), s(d, x.leave)) for d, w, x in want)
    for t in done:
        d, w, x = next(z for z in want if z[1] == t["symbol"] and s(z[0], z[2].enter) == t["entry_ts"])
        assert t["entry_price"] == pytest.approx(x.entry, abs=0.01) and t["exit_price"] == pytest.approx(x.exit, abs=0.01)
    lines = repo.daily("day")
    assert [x["day"] for x in lines] == days and b.plays.day["made"] == pytest.approx(sum(t["net"] for t in done), abs=0.05)


def test_one_pot_for_both_and_no_dollar_works_twice_at_once(folder, repo):
    """In Mock and in a replay, moment by moment: what is in the market is never more than there is."""
    m = small()
    b = Bench(repo, folder, m)
    for d in (MONDAY, TUESDAY, date(2026, 12, 16)):
        b.go(at(d, "09:40"))
        start = b.plays.money
        for clock in ("11:20", "13:40", "15:46"):
            b.go(at(d, clock))
            pot = b.plays.view()["pot"]
            assert pot["night"] == 0 and pot["day"] <= start and b.plays.day["start"] == start
        b.go(at(d, "15:51") + 5)
        assert b.plays.now_open == [] and b.plays.night["picked"], "the day has ended before the night begins"
        b.go(at(d, "16:02"))
        pot = b.plays.view()["pot"]
        assert pot["day"] == 0 < pot["night"] <= pot["money"] == b.plays.money
    assert b.plays.night["made"] and b.plays.day["made"]
    lines = {p: repo.daily(p) for p in ("night", "day")}
    assert lines["day"][1]["start_equity"] == lines["night"][0]["end_equity"] == pytest.approx(10_000 + lines["day"][0]["net"] + lines["night"][0]["net"], abs=0.02), "what the night made works by day"

    parts = replay.run(folder, date(2025, 1, 2), date(2026, 12, 11), 10_000, FeeTable().table)
    trades = [t for _, ts in parts.values() for t in ts]
    # Closings before openings of the same second. A change of sign closes one trade before it opens the next
    moments = sorted([(t["exit_ts"], 0, t) for t in trades] + [(t["entry_ts"], 1, t) for t in trades], key=lambda x: x[:2])
    money, used = 10_000.0, 0.0
    for _, opens, t in moments:
        size = t["entry_price"] * t["qty"]
        used += size if opens else -size
        money += 0 if opens else t["net"]
        assert used <= money, "nothing is ever borrowed, also after a loss"
    assert used == pytest.approx(0, abs=1e-3) and {t["side"] for t in trades} == {"long"}


def test_the_money_of_an_older_version_becomes_one_pot(folder, repo):
    repo.set("play:night", {"money": 10_050.0, "began": 10_000.0, "since": "2026-12-10", "holding": None, "picked": None, "last": None})
    repo.set("play:day", {"money": 9_996.64, "began": 10_000.0, "since": "2026-12-14", "day": "2026-12-14", "done": [], "stop": None, "last": None, "start": 9_990.0, "rules": trend.START, "markets": ["SPY"]})
    b = Bench(repo, folder, small())
    assert b.plays.money == 10_046.64 and b.plays.day["before"] == -10.0 and b.plays.pot == {"began": 10_000.0, "counts": None}
    b.start()
    assert b.plays.money == 10_046.64, "only once"


def test_a_day_that_the_engine_missed_the_end_of_is_ended_first(folder, repo):
    b = Bench(repo, folder, small())
    b.go(at(MONDAY, "13:00"))
    b.start()
    b.go(at(TUESDAY, "03:00"))
    assert repo.daily("day")[0]["day"] == MONDAY and b.plays.day["last"] == "2026-12-14" and b.plays.night["holding"]["day"] == "2026-12-14"


def test_money_can_be_changed_and_starts_a_new_count(folder, repo):
    b = Bench(repo, folder, small())
    b.go(at(MONDAY, "16:05"))
    b.plays.set_money(25_000)
    v = b.plays.view()
    assert v["pot"] == {"money": 25_000, "began": 25_000, "since": None, "night": 0, "day": 0} and v["night"] == {"made": 0, "since": None, "holding": None, "picked": None}
    assert b.plays.pot["counts"] == "2026-12-15", "the old trades no longer count"
    assert Bench(repo, folder, b.m).plays.money == 25_000

    b.t = at(TUESDAY, "15:51") + 5
    ask = b.plays._daily

    async def meanwhile(*a):
        b.plays.set_money(5_000)
        return await ask(*a)

    b.plays._daily = meanwhile
    b.go(b.t)
    assert b.plays.money == 5_000 and b.plays.night["picked"] is None and repo.get("play:night")["picked"] is None, "what was under way no longer counts"


def test_every_market_has_a_measured_cost():
    assert set(LOSS) == set(MARKETS)


def test_whole_shares_for_the_same_money_in_each():
    assert shares([100.0, 50.0, 300.0], 902) == [3, 6, 1]
    n = shares([333.0, 7.0, 95.0], 1002)
    assert sum(a * b for a, b in zip(n, [333.0, 7.0, 95.0], strict=True)) <= 1002 and n[0] == 1
    assert shares([500.0, 10.0], 600) == [0, 30 + 0] or shares([500.0, 10.0], 600)[0] == 0, "one share too expensive for its part is left out"
    assert shares([], 100) == [] and shares([5.0], 0) == [0]


# -- replays and numbers -----------------------------------------------------------------------------------------------


def test_less_money_while_the_market_is_wild():
    rng = np.random.default_rng(3)
    move = rng.normal(0, 0.01, 600)
    move[400:430] *= 4
    close = 100 * np.cumprod(1 + move)
    s = calm(close)
    assert s[:DAYS].min() == 1 and s[300:400].min() > 0.75 and s[425] < 0.5 and s[500:].min() > 0.75 and 0 < s.min() <= s.max() == 1
    later = close.copy()
    later[425:] *= 3
    assert (calm(later)[:426] == s[:426]).all(), "the evening itself is not known yet"
    assert (calm(np.full(50, 100.0)) == 1).all() and (calm(np.full(50, np.nan)) == 1).all()


def test_a_replay_adds_up_and_knows_its_limits(folder):
    fees = FeeTable().table
    parts = replay.run(folder, date(2025, 3, 3), date(2025, 6, 30), 10_000, fees)
    for _, trades in parts.values():
        assert trades
        assert all(date(2025, 3, 3) <= datetime.fromtimestamp(t["exit_ts"], NY).date() <= date(2025, 6, 30) for t in trades)
    panel = show.panel({p: ([{**d, "day": d["day"].isoformat()} for d in ds], ts) for p, (ds, ts) in parts.items()}, 10_000, replay.fund(folder))
    json.dumps(panel, allow_nan=False)
    last = panel["curve"][-1]
    net = {p: sum(t["net"] for t in ts) for p, (_, ts) in parts.items()}
    assert panel["both"]["end_money"] == last["both"] == pytest.approx(10_000 + net["night"] + net["day"], abs=1) and last["night"] == pytest.approx(10_000 + net["night"], abs=1)
    assert panel["both"]["years"]["2025"] == pytest.approx(panel["night"]["years"]["2025"] + panel["day"]["years"]["2025"], abs=0.11) and panel["both"]["count"] == panel["night"]["count"] + panel["day"]["count"]
    assert panel["curve"][0]["fund"] == 10_000
    dear = replay.run(folder, date(2025, 3, 3), date(2025, 6, 30), 10_000, fees, doubled=True)
    assert sum(t["cost"] for t in dear["night"][1]) > 1.8 * sum(t["cost"] for t in parts["night"][1])
    text = show.log_text("Test", {"from": "x"}, parts, 10_000, [{"ts": 0, "text": "hello"}], None)
    assert "## The night strategy" in text and text.count("\n") > len(parts["night"][1])


def test_one_day_has_the_night_that_ended_on_it(folder):
    """The stocks were bought on the evening before, which is not one of the days that were asked for."""
    fees = FeeTable().table
    d = date(2025, 3, 4)
    one = replay.run(folder, d, d, 10_000, fees)
    assert [x["day"] for x in one["night"][0]] == [d] and len(one["night"][1]) > 5
    assert {t["entry_ts"] for t in one["night"][1]} == {session(date(2025, 3, 3)).close_ts}
    assert [x["day"] for x in one["day"][0]] == [d]
    two = replay.run(folder, date(2025, 3, 3), d, 10_000, fees)["night"]
    assert [x["day"] for x in two[0]] == [date(2025, 3, 3), d]


def test_a_trade_of_the_day_strategy_gets_a_quarter_or_what_is_free():
    move = lambda enter, leave, price, end, open_=False: trend.Move(0, 1, enter, leave, price, end, open_)  # noqa: E731
    fees, order = FeeTable(), ["A", "B", "C", "D", "E", "F"]
    five = [(m, move(5, 60, 100.0, 101.0)) for m in "EDCBA"]
    got = replay.of_day(five, order, MONDAY, 10_000, fees)
    assert [(t["symbol"], t["qty"]) for _, t in got] == [("A", 24), ("B", 24), ("C", 24), ("D", 24), ("E", 3)], "the fifth gets what is left"
    lost = [*five, ("F", move(60, 70, 100.0, 100.0))]
    lost[-2] = "A", move(5, 60, 100.0, 50.0)
    got = replay.of_day(lost, order, MONDAY, 10_000, fees)
    assert got[-1][1]["symbol"] == "F" and got[-1][1]["qty"] == 24, "what was closed at that mark is free again"
    held = [("A", move(5, 9, 30.0, 31.0, True)), ("B", move(9, 9, 7_000.0, 7_000.0, True)), ("C", move(9, 9, 20.0, 20.0, True))]
    got = replay.of_day(held, order, MONDAY, 10_000, fees)
    assert [(t["symbol"], t["qty"]) for _, t in got] == [("A", 83), ("C", 124)], "an open trade keeps its money, and a share that is too dear is left out"
    assert [t["qty"] for _, t in replay.of_day(five, order, MONDAY, 10_000, fees, 8)] == [12] * 5


def test_what_is_free_has_the_profits_and_the_losses_of_the_day():
    t = lambda qty, leave, net: {"qty": qty, "entry_price": 100.0, "exit_ts": leave, "net": net}  # noqa: E731
    assert free(1_000, [t(5, 10, -200.0), t(3, 30, 50.0)], 20) == pytest.approx(800 - 300 * (1 + RESERVE))
    assert buys(100.0, 100.0) == 0 and buys(100.0, 100.2) == 1 and buys(100.0, -5) == 0, "the costs of buying must be there too"


def test_a_replay_agrees_with_what_the_learning_measured(folder):
    """The returns that decide about recipes, and the trades with whole shares and real fees, tell the same story."""
    recipe, r = replay.night_records(folder)
    days, _ = replay.run(folder, date(2024, 1, 2), date(2024, 12, 31), 1_000_000, FeeTable().table, plays=("night",))["night"]
    ok = (r["days"] >= np.datetime64("2023-12-29")) & (r["days"] < np.datetime64("2024-12-31"))  # the first is sold on January 2
    want = np.nancumsum(np.log1p(replay.returns_of(recipe, r, replay.shares_of_money(folder, r))[ok]))[-1]
    assert np.log(days[-1]["end_equity"] / 1_000_000) == pytest.approx(want, abs=0.02)
    assert next_trading_day(r["days"][ok][0].item()) == days[0]["day"]


# -- the nightly study -------------------------------------------------------------------------------------------------


def test_the_study_runs_once_an_evening_and_not_around_the_close(repo, tmp_path):
    from yaniv.config import Config
    from yaniv.store.files import BarStore

    t = [at(MONDAY, "16:10")]
    n = nightly.Nightly(repo, BarStore(tmp_path), Config(data_dir=tmp_path), lambda *_: None, alpaca=small().alpaca(lambda: t[0]), now=lambda: t[0])
    assert n.evening() == LEARNED and n.waits_for() is None, "the prices of Monday are not final yet"
    t[0] = at(MONDAY, "15:45")
    assert n.waits_for() == {"close": True}
    t[0] = at(MONDAY, "17:00")
    assert n.evening() == MONDAY
    n.job()
    n.save({"newest": "2026-12-14", "tried": 3})
    assert n.waits_for() is None, "what an older version learned about the day has another end of the day"
    (n.folder / "day.json").write_text(json.dumps({"leave": trend.LAST}))
    assert n.waits_for() == {"next": True}
    t[0] += 86400
    assert n.waits_for() is None
    t[0] = at(date(2026, 12, 19), "12:00")
    assert n.night() == "2026-12-19" and n.evening() == date(2026, 12, 18), "it also learns on a Saturday"
    assert tonight.SAY >= max(ranker.KNOBS["stocks"]) + 10 and timedelta(seconds=nightly.SECONDS) < timedelta(hours=8)


# -- the interface -----------------------------------------------------------------------------------------------------


@pytest.fixture
def client(learned, tmp_path):
    from fastapi.testclient import TestClient

    from yaniv.api.app import create_app
    from yaniv.config import Config

    shutil.copytree(learned, tmp_path / "plays")
    now = at(MONDAY, "16:10") + 17 * 60
    app = create_app(Config(data_dir=tmp_path, no_login=True, alpaca_key="k", alpaca_secret="s", tasty_secret="", tasty_refresh="", tasty_account="", auto_stop=False), now=lambda: now)
    e = app.state.engine
    e.plays.alpaca = small().alpaca(e.now)
    e.nightly.alpaca = e.chart_study.alpaca = e.charts.alpaca = None  # no learning in this test
    app.state.repo.set("jobs_after_close", "2999-01-01")
    with TestClient(app) as c:
        yield c, e, app.state.repo


def test_the_screens_say_that_the_learning_waits_for_a_test(client, monkeypatch):
    c, e, _ = client
    seen = {"running": False, "error": None, "waits_for": None}
    monkeypatch.setattr(e.nightly, "view", lambda: dict(seen))
    assert c.get("/plays").json()["learning"]["waits_for"] is None
    monkeypatch.setattr(e.runs, "busy", lambda: True)
    assert c.get("/plays").json()["learning"]["waits_for"] == c.get("/plays/test/options").json()["learning"]["waits_for"] == {"test": True}
    seen["running"] = True
    assert c.get("/plays").json()["learning"]["waits_for"] is None


def test_the_screens_get_what_they_show(client):
    c, e, repo = client
    end = time.time() + 40
    while not e.plays.night["holding"] or e.plays.day["last"] != "2026-12-14":
        assert time.time() < end, e.plays.error
        time.sleep(0.1)
    v = c.get("/plays").json()
    assert v["on"] and v["ready"] and not v["five_minutes"] and v["error"] is None and len(v["night"]["holding"]["stocks"]) >= 8 and v["report"]["night"]["year_pct"]
    r = c.get("/plays/results?start=2026-12-01").json()
    assert r["both"]["count"] == len(repo.trades("day")) == r["day"]["count"] and r["night"]["count"] == 0 and r["curve"][-1]["date"] == "2026-12-14"
    assert "What the engine said" in c.get("/plays/log").text
    assert c.get("/results").json()["count"] == 0, "the five-minute trades have results of their own"

    o = c.get("/plays/test/options").json()
    assert (o["from"], o["to"]) == ("2019-01-02", "2026-12-11")
    r = c.get("/plays/test?start=2026-01-01&end=2026-06-30&money=20000").json()
    assert r["night"]["start_money"] == 20000 and r["both"]["count"] == r["night"]["count"] + r["day"]["count"] > 500 and len(r["trades"]) == 200 and "fund" in r["curve"][0]
    assert c.get("/plays/test/log?start=2026-05-01&end=2026-05-31").text.count("night") > 3
    assert c.get("/plays/test?start=2016-01-01&end=2016-06-30").status_code == 409
    assert c.get("/plays/test?start=2026-01-01&end=2026-06-30&money=nan").status_code == 422
    assert c.post("/plays/money", json={"money": 50}).status_code == 422
    assert c.post("/plays/money", json={"money": 5000}).json() == {"ok": True} and c.get("/plays").json()["pot"]["money"] == 5000
    assert c.post("/five-minutes", json={"on": True}).json() == {"ok": True} and c.get("/status").json()["five_minutes"]
