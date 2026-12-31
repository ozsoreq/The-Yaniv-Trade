"""The chart reader: what it sees, that it knows nothing of later minutes, and that Mock decides as a test of the same day does."""

from __future__ import annotations

import asyncio
import time
from datetime import date, datetime

import numpy as np
import pytest
from plays_market import LEARNED, read_charts, small

from yaniv.clock import NY, session
from yaniv.plays import chart_bars, chart_mock, chart_replay, charts
from yaniv.plays.chart_bars import Bars, Record, days_before, full_days, grid
from yaniv.plays.charts import END, MINUTES, Chart, Desk, day
from yaniv.store import db
from yaniv.store.repo import Repo

MONDAY, FRIDAY = date(2026, 12, 14), date(2026, 12, 18)


def at(d: date, clock: str) -> float:
    return datetime.combine(d, datetime.strptime(clock, "%H:%M").time(), tzinfo=NY).timestamp()


def rows(path: list[float]) -> list[tuple[float, ...]]:
    """A day that goes in straight lines through these prices, minute by minute."""
    p = np.interp(np.linspace(0, len(path) - 1, MINUTES + 1), range(len(path)), path)
    return [(a, max(a, b), min(a, b), b, 100.0, (a + b) / 2) for a, b in zip(p[:-1].tolist(), p[1:].tolist(), strict=True)]


CALM = [100, 101, 99, 100]  # a day that moves 2%


def warm(markets=("A", "B", "C")) -> Desk:
    desk = Desk({m: Chart() for m in markets})
    for _ in range(16):
        day(desk, {m: rows(CALM) for m in markets})
    return desk


# -- reading -----------------------------------------------------------------------------------------------------------


def test_it_finds_the_highs_and_lows_and_the_balance_point():
    c = warm(("A",)).charts["A"]
    c.begin(100)
    for i, r in enumerate(rows([100, 102, 100, 103, 99])):
        c.add(i, *r)
    seen = c.seen()
    assert [(t["side"], round(t["price"])) for t in seen["turns"]] == [(1, 102), (-1, 100), (1, 103)]
    assert [round(t["minute"] / (MINUTES / 4)) for t in seen["turns"]] == [1, 2, 3], "where they were, not when they were noticed"
    assert seen["balance"] == pytest.approx(np.mean([r[5] for r in rows([100, 102, 100, 103, 99])]))
    assert seen["points"] == -1 and seen["above"] > 99 and (seen["below"] is None or seen["below"] < 99)


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize(("kind", "path"), [
    ("double", [103, 102, 104, 102, 103.5, 102.02, 104.5, 104.5]),
    ("shoulders", [103, 104, 102.4, 103.9, 101.2, 103.95, 102.35, 105, 105]),
    ("triangle", [103, 102, 106, 101, 105, 102.5, 106, 106]),
])
def test_it_knows_the_shapes_of_the_books_both_ways_up(kind, path, side):
    c = Chart()
    flip = (lambda p: p) if side > 0 else (lambda p: 200 - p)
    for _ in range(16):
        d = rows([flip(p) for p in (103, 104, 102, 103)])
        c.begin(d[0][0])
        for i, r in enumerate(d):
            c.add(i, *r)
    c.turns, c._way = [], 0
    d = rows([flip(p) for p in path])
    c.begin(d[0][0])
    found = [b for i, r in enumerate(d) for b in c.add(i, *r)]
    mine = [b for b in found if b.kind == kind]
    assert mine and all(b.side == side for b in mine), found
    assert (mine[0].level - mine[0].stop) * side > 0


def test_it_never_knows_a_later_minute():
    m, d = small(), MONDAY
    past = [{n: _grid(m, n, x) for n in m.markets} for x in days_before(d, 20)]
    today = {n: _grid(m, n, d) for n in m.markets}
    for cut in (61, 150, 300):
        a, b = (chart_bars.fresh(m.markets) for _ in range(2))
        for desk in (a, b):
            for x in past:
                day(desk, x)
            desk.begin({n: r[0][0] for n, r in today.items()})
        wild = {n: [*r[:cut], *((*(x * 3 for x in y[:4]), y[4], y[5] * 3) for y in r[cut:])] for n, r in today.items()}
        for i in range(cut):
            a.add(i, {n: r[i] for n, r in today.items()})
            b.add(i, {n: r[i] for n, r in wild.items()})
        assert [c.seen() for c in a.charts.values()] == [c.seen() for c in b.charts.values()] and a._in == b._in and a.open == b.open


def _grid(m, name, d):
    s = session(d)
    return grid(m.bars(name, "1Min", s.open_ts, s.close_ts - 1, True, d), s.open_ts, 0, MINUTES, None)


def test_a_split_is_no_break():
    c = warm(("A",)).charts["A"]
    c.begin(25)  # four for one
    assert c.split and c.points == 0 and not c.turns
    assert not [b for i, r in enumerate(rows([25, 25.1])) for b in c.add(i, *r) if b.kind == "yesterday"]


# -- trading -----------------------------------------------------------------------------------------------------------

UP = [100, 100.4, 100.2, 103]


def test_it_trades_a_break_only_when_the_charts_agree():
    done = day(warm(), dict.fromkeys("ABC", rows(UP)))
    assert {t.market for t in done} == set("ABC") and all(t.side == 1 and t.why == "end" and t.leave == END for t in done)
    for t in done:
        assert t.enter > charts.FIRST and t.entry == rows(UP)[t.enter][0], "at the first price after the minute that decided"
        assert t.entry > t.level > t.stop
    assert not day(warm(), {"A": rows(UP), "B": rows(UP), "C": rows([200 - p for p in UP])})
    down = day(warm(), dict.fromkeys("ABC", rows([200 - p for p in UP])))
    assert len(down) == 3 and all(t.side == -1 for t in down)


def test_it_has_four_places():
    names = tuple("ABCDEFG")
    done = day(warm(names), dict.fromkeys(names, rows(UP)))
    assert [t.market for t in done] == list("ABCD")


def test_it_leaves_when_the_chart_was_wrong_or_the_others_turn():
    fall = rows([100, 100.4, 100.2, 102, 98])
    assert {t.why for t in day(warm(), dict.fromkeys("ABC", fall))} <= {"wrong", "charts"}
    turned = day(warm(), {"A": rows(UP), "B": fall, "C": fall})
    a = next(t for t in turned if t.market == "A")
    assert a.why == "charts" and a.leave < END


def test_the_kill_switch_closes_everything_at_the_next_price():
    desk, bars = warm(), rows(UP)
    desk.begin(dict.fromkeys("ABC", bars[0][0]))
    for i in range(MINUTES):
        desk.stopped = i >= 300
        desk.add(i, dict.fromkeys("ABC", bars[i]))
    assert desk.done and all(t.leave == 301 and t.why == "stopped" and t.exit == bars[301][0] for t in desk.done)


def test_a_decision_takes_far_less_than_a_millisecond():
    names = tuple(f"M{i}" for i in range(27))
    r = np.random.default_rng(1)
    desk = warm(names)
    bars = {m: rows([100, *(100 + r.normal(0, 1.5, 30)).tolist()]) for m in names}
    desk.begin({m: x[0][0] for m, x in bars.items()})
    took = []
    for i in range(MINUTES):
        now = {m: x[i] for m, x in bars.items()}
        t0 = time.perf_counter()
        desk.add(i, now)
        took.append(time.perf_counter() - t0)
    assert np.median(took) < 0.001, "with all 27 charts"  # here it is about 0.04 milliseconds


# -- past days ---------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def past(tmp_path_factory):
    m, folder = small(), tmp_path_factory.mktemp("charts")
    return m, folder, read_charts(m, folder, date(2026, 10, 1), FRIDAY)


def test_a_minute_without_a_trade_repeats_the_price():
    bar = lambda i, o, c: {"t": f"2026-12-14T14:{30 + i}:00Z", "o": o, "h": max(o, c), "l": min(o, c), "c": c, "v": 5, "vw": (o + c) / 2}  # noqa: E731
    t0 = session(MONDAY).open_ts
    got = grid([bar(1, 10, 11), bar(3, 12, 12.5)], t0, 0, 5, None)
    assert [x[3] for x in got] == [10, 11, 11, 12.5, 12.5] and [x[4] for x in got] == [0, 5, 0, 5, 0]
    assert grid([bar(3, 12, 12.5)], t0, 2, 4, 11.0) == [(11.0, 11.0, 11.0, 11.0, 0.0, 11.0), (12, 12.5, 12, 12.5, 5.0, 12.25)]
    assert grid([], t0, 0, 5, None) == []


def test_the_charts_are_loaded_once_and_grow_day_by_day(past, tmp_path):
    m, _, _ = past
    asked = []
    bars = Bars(tmp_path / "bars", m.alpaca(lambda: at(FRIDAY, "20:00")), markets=m.markets, first=date(2026, 11, 2))
    fetch = bars.fetch
    bars.fetch = lambda days: (asked.append(days), fetch(days))[1]
    asyncio.run(bars.collect(LEARNED))
    assert [d[0].month for d in asked] == [12, 11], "the newest first"
    record = Record(tmp_path / "read")
    assert record.update(bars) == 2 and record.update(bars) == 0
    asked.clear()
    asyncio.run(bars.collect(MONDAY))
    assert asked == [[MONDAY]] and bars.newest() == MONDAY and record.span()[1] == LEARNED
    assert record.update(bars) == 1 and record.span() == (date(2026, 11, 2), MONDAY)
    assert date(2026, 11, 27) not in record.days(date(2026, 11, 1), MONDAY), "a short day"
    (d, stored), = bars.read("2026-12", {MONDAY})
    assert d == MONDAY and stored["QQQ"] == _grid(m, "QQQ", MONDAY)


def test_other_rules_read_everything_again(past, tmp_path, monkeypatch):
    _, folder, record = past
    assert record.span()
    monkeypatch.setattr(chart_bars, "CODE", "other")
    assert record.span() is None


def test_a_replay_adds_up_and_doubled_costs_cost_more(past):
    _, _, record = past
    repo = Repo(db.connect("sqlite://"))
    repo.seed()
    fees = repo.fees()
    first, last = record.span()
    days, trades = chart_replay.run(record, first, last, 10_000, fees)["charts"]
    assert trades and len(days) == len(full_days(first, last))
    assert days[-1]["end_equity"] == pytest.approx(10_000 + sum(t["net"] for t in trades), abs=0.02 * len(days))
    assert all(t["qty"] * t["entry_price"] <= 1.3 * 2_500 for t in trades)
    dear = chart_replay.run(record, first, last, 10_000, fees, doubled=True)["charts"][0]
    assert dear[-1]["end_equity"] < days[-1]["end_equity"]


# -- Mock --------------------------------------------------------------------------------------------------------------


class Bench:
    def __init__(self, m, folder, tmp_path):
        self.m, self.folder, self.t, self.said, self.killed = m, folder, 0.0, [], False
        self.repo = Repo(db.connect(f"sqlite:///{tmp_path}/t.db"))
        self.repo.seed()
        self.start()

    def start(self):
        """Also what a restart does."""
        self.mock = chart_mock.ChartMock(self.repo, self.folder, self.m.alpaca(lambda: self.t), lambda: self.t, lambda play, text, alert: self.said.append(text), lambda: self.killed)
        self.mock.bars.markets = self.m.markets

    def go(self, *moments: float):
        async def all_():
            for t in moments:
                self.t = t
                await self.mock.step()

        asyncio.run(all_())


def through(d: date, step: int = 7) -> list[float]:
    s = session(d)
    return [s.open_ts - 600, *(s.open_ts + 65 + k * 60 for k in range(0, 400, step))]


@pytest.fixture
def bench(past, tmp_path):
    m, folder, _ = past
    return Bench(m, folder, tmp_path)


def busy(record: Record) -> date:
    """The day after what was learned with the most trades."""
    days = record.days(MONDAY, FRIDAY)
    d = max(days, key=lambda k: len(days[k]))
    assert days[d], "the made-up market has a day with trades"
    return d


def test_mock_trades_what_a_test_of_the_day_shows(past, bench):
    record = past[2]
    d = busy(record)
    bench.go(*through(d))
    got = bench.repo.trades("charts")
    want = chart_replay.run(record, d, d, 10_000, bench.repo.fees())["charts"]
    same = lambda ts: sorted((t["id"], t["qty"], t["entry_price"], t["exit_price"], t["net"]) for t in ts)  # noqa: E731
    assert same(got) == same(want[1])
    line, = bench.repo.daily("charts")
    assert line["net"] == want[0][0]["net"] and bench.mock.money == pytest.approx(10_000 + line["net"])
    assert bench.mock.view()["over"] and not bench.mock.open() and "done for today" in bench.said[-1]
    bench.go(at(d, "16:30"))
    assert len(bench.repo.daily("charts")) == 1


def test_a_restart_changes_nothing(past, bench, tmp_path):
    record = past[2]
    d = busy(record)
    for t in through(d, 50):
        bench.go(t)
        bench.start()
        bench.go(t + 1)
    bench.go(at(d, "16:10"))
    assert sorted(t["id"] for t in bench.repo.trades("charts")) == sorted(t["id"] for t in chart_replay.run(record, d, d, 10_000, bench.repo.fees())["charts"][1])
    assert len(bench.repo.daily("charts")) == 1


def test_a_day_that_the_engine_missed_the_end_of_is_ended_first(past, bench):
    record = past[2]
    d = busy(record)
    t = record.days(d, d)[d][0]
    bench.go(session(d).open_ts + (t[4] + 3) * 60)
    assert bench.mock.open() and not bench.repo.daily("charts")
    bench.start()
    bench.go(at(date(2026, 12, 19), "12:00"))  # a Saturday
    assert [x["day"] for x in bench.repo.daily("charts")] == [d] and not bench.mock.open()


def test_the_kill_switch_in_mock(past, bench):
    record = past[2]
    d = busy(record)
    enter = min(t[4] for t in record.days(d, d)[d])
    bench.go(*(t for t in through(d, 1) if t < session(d).open_ts + (enter + 3) * 60))
    assert bench.mock.open()
    bench.killed = True
    now = bench.t
    bench.go(now + 60, now + 120)
    bench.killed = False
    bench.start()
    bench.go(at(d, "16:10"))
    got = bench.repo.trades("charts")
    assert got and all(t["exit_ts"] <= now + 120 for t in got) and not bench.mock.open()


def test_money_that_is_set_counts_from_the_next_whole_day(past, bench):
    d = busy(past[2])
    enter = min(t[4] for t in past[2].days(d, d)[d])
    bench.go(session(d).open_ts + (enter + 3) * 60)
    bench.mock.set_money(50_000)
    bench.go(at(d, "16:10"))
    assert bench.mock.money == 50_000 and not bench.repo.trades("charts") and not bench.mock.open()
    assert bench.mock.state["counts"] > d.isoformat()


def test_the_screen_gets_the_chart_with_what_was_read(past, bench):
    d = busy(past[2])
    bench.go(at(d, "15:00") + 6)
    v, c = bench.mock.view(), bench.mock.chart("QQQ")
    assert v["minutes"] == 330 == len(c["price"]) == len(c["balance"]) and v["speed"]["decisions"] == 330
    assert {x["market"] for x in v["charts"]} == set(bench.m.markets) and -1 <= v["agree"] <= 1
    assert c["turns"] and all(c["open_ts"] <= t["ts"] for t in c["turns"])
    assert bench.mock.chart("NOPE") is None


# -- the interface -----------------------------------------------------------------------------------------------------


@pytest.fixture
def client(past, tmp_path):
    import shutil

    from fastapi.testclient import TestClient

    from yaniv.api.app import create_app
    from yaniv.config import Config

    m, folder, record = past
    shutil.copytree(folder, tmp_path / "charts")
    d = busy(record)
    app = create_app(Config(data_dir=tmp_path, no_login=True, alpaca_key="k", alpaca_secret="s", tasty_secret="", tasty_refresh="", tasty_account="", auto_stop=False), now=lambda: at(d, "16:10") + 17 * 60)
    e = app.state.engine
    e.plays.alpaca = m.alpaca(lambda: 0)
    e.nightly.alpaca = e.chart_study.alpaca = None
    e.charts.alpaca = e.charts.bars.alpaca = m.alpaca(e.now)
    e.charts.bars.markets = m.markets
    app.state.repo.set("jobs_after_close", "2999-01-01")
    with TestClient(app) as c:
        for _ in range(200):
            if c.get("/charts").json()["over"]:
                break
            time.sleep(0.1)
        yield c, e, d


def test_who_decides_can_be_chosen_and_is_remembered(client):
    c, e, d = client
    assert c.get("/plays").json()["brain"] == "model" and c.get("/status").json()["plays_today"] == 0
    assert c.post("/plays/brain", json={"brain": "both"}).status_code == 422
    assert c.post("/plays/brain", json={"brain": "charts"}).json() == {"ok": True}
    assert c.get("/plays").json()["brain"] == "charts" and e.repo.get("play:brain") == "charts"
    now, r = c.get("/charts").json(), c.get("/charts/results").json()
    assert c.get("/status").json()["plays_today"] == r["both"]["net"] == pytest.approx(now["money"] - 10_000, abs=0.01)
    assert r["both"]["count"] == len(r["trades"]) > 0 and "night" not in r and r["both"]["by"]["reason"]
    assert c.get("/charts/of/QQQ").json()["day"] == d.isoformat() and c.get("/charts/of/NOPE").json() == {}
    text = c.get("/charts/log").text
    assert text.count("\n") > 20 and "The chart reader" in text and "night strategy" not in text


def test_a_test_of_past_charts(client):
    c, _, d = client
    o = c.get("/charts/test/options").json()
    assert o["to"] == FRIDAY.isoformat()
    r = c.get("/charts/test", params={"start": d, "end": d}).json()
    assert r["both"]["net"] == c.get("/charts/results").json()["both"]["net"]
    whole = c.get("/charts/test", params={"start": o["from"], "end": o["to"], "money": 20_000}).json()
    assert whole["both"]["start_money"] == 20_000 and len(whole["curve"]) == whole["both"]["days"]
    assert c.get("/charts/test", params={"start": "2020-01-01", "end": "2020-02-01"}).status_code >= 400
    assert "## The chart reader" in c.get("/charts/test/log", params={"start": d, "end": d}).text
    assert c.post("/charts/money", json={"money": 5}).status_code == 422
    assert c.post("/charts/money", json={"money": 5_000}).json() == {"ok": True} and c.get("/charts").json()["money"] == 5_000


def test_the_evening_loads_and_reads_the_new_charts(past, tmp_path):
    from yaniv.config import Config
    from yaniv.plays.chart_study import ChartStudy
    from yaniv.store.files import BarStore

    m = past[0]
    repo = Repo(db.connect(f"sqlite:///{tmp_path}/t.db"))
    repo.seed()
    t = [at(LEARNED, "17:00")]
    study = ChartStudy(repo, BarStore(tmp_path / "data"), Config(data_dir=tmp_path), lambda r, n: None, alpaca=m.alpaca(lambda: t[0]), now=lambda: t[0])
    study.bars.markets, study.bars.first = m.markets, date(2026, 11, 2)

    async def night():
        assert await study.due()
        study.start()
        await study._task

    asyncio.run(night())
    assert study.error is None and study.record.span() == (date(2026, 11, 2), LEARNED) and study.waits_for() == {"next": True}
    t[0] = at(MONDAY, "15:40")
    assert study.waits_for() == {"close": True}
    t[0] = at(MONDAY, "17:00")
    study._not_before = 0
    asyncio.run(night())
    assert study.record.span()[1] == MONDAY
