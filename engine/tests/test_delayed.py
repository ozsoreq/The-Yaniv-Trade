"""Mock on Alpaca's free prices, which are a quarter of an hour late."""

import asyncio
import json
import random
import time
from datetime import date, datetime

import httpx
import pytest

from yaniv import live
from yaniv.api.app import create_app
from yaniv.clock import iso_utc, session
from yaniv.config import Config
from yaniv.feed.alpaca import PAGE, AlpacaHistory
from yaniv.feed.delayed import DELAY_S, OLD_ENOUGH_S, DelayedFeed
from yaniv.store.files import BarStore

DAY = date(2027, 1, 11)
OPEN = session(DAY).open_ts


def market(seconds=240, seed=4):
    """Random trades and quotes for a few stocks, answered as Alpaca does: by time, several stocks in a request, in pages."""
    rng = random.Random(seed)
    data = {"quotes": {}, "trades": {}}
    for s in ("NVDA", "SPY", "QQQ"):
        t, px = OPEN - 50.0, 100.0
        while t < OPEN + seconds:
            t += rng.random() * 0.4
            px = max(50, px + rng.choice((-0.01, 0, 0.01)))
            stamp = iso_utc(int(t))[:-1] + f"{t % 1:.6f}"[1:] + "Z"
            data["quotes"].setdefault(s, []).append({"t": stamp, "bp": round(px, 2), "bs": rng.randint(1, 900), "ap": round(px + 0.02, 2), "as": rng.randint(1, 900)})
            if rng.random() < 0.4:
                data["trades"].setdefault(s, []).append({"t": stamp, "p": round(px + rng.choice((0, 0.01, 0.02)), 2), "s": rng.randint(1, 300), "c": rng.choice((["@"], ["@", "W"]))})
    return data


def alpaca(data, now=None, page=300, asked=None):
    def at(x):
        return datetime.fromisoformat(x.replace("Z", "+00:00")).timestamp()

    def handle(req):
        kind, p = req.url.path.rpartition("/")[2], dict(req.url.params)
        a, b = at(p["start"]), at(p["end"])
        if now and b > now() - 900:
            return httpx.Response(403, text="subscription does not permit querying recent SIP data")
        if asked is not None:
            asked.append((kind, int(a - OPEN), int(b - OPEN)))
        rows = [(s, r) for s in p["symbols"].split(",") for r in data[kind].get(s, []) if a <= at(r["t"]) <= b]
        n = int(p.get("page_token", 0))
        out: dict[str, list] = {}
        for s, r in rows[n:n + page]:
            out.setdefault(s, []).append(r)
        return httpx.Response(200, json={kind: out, "next_page_token": str(n + page) if n + page < len(rows) else None})

    assert PAGE == 10_000
    return AlpacaHistory("k", "s", httpx.MockTransport(handle), per_minute=1_000_000)


async def collect(feed, start, end):
    task = asyncio.create_task(feed.run())
    out = {}
    try:
        for sec in range(start, end):
            while not feed.ready(sec):
                await asyncio.sleep(0.001)
            out[sec] = feed.take(sec)
    finally:
        task.cancel()
    return out


async def test_late_bars_are_the_same_as_the_stored_ones():
    data = market()
    clock = lambda: OPEN + 240 + OLD_ENOUGH_S  # noqa: E731
    feed = DelayedFeed(alpaca(data, clock), clock, ("NVDA", "SPY"))
    feed.start(OPEN)
    got = await collect(feed, OPEN, OPEN + 200)
    for s in ("NVDA", "SPY"):
        full = dict((await alpaca(data).build_day(DAY, s))[0])
        assert [got[t][s].to_list() for t in range(OPEN, OPEN + 200)] == [full[t].to_list() for t in range(OPEN, OPEN + 200)]


async def test_nothing_younger_than_alpaca_allows_is_asked_for():
    t0, asked = time.monotonic(), []
    clock = lambda: OPEN + 60 + OLD_ENOUGH_S + (time.monotonic() - t0) * 40  # noqa: E731
    feed = DelayedFeed(alpaca(market(), clock, asked=asked), clock, ("NVDA",))
    feed.start(OPEN)
    await collect(feed, OPEN, OPEN + 100)
    assert feed.error is None and all(b - a >= 10 for _, a, b in asked)


async def test_refused_keys_are_explained(monkeypatch):
    refused = AlpacaHistory("k", "s", httpx.MockTransport(lambda r: httpx.Response(401, text="no")), per_minute=100_000)
    feed = DelayedFeed(refused, lambda: OPEN + 5000)
    feed.start(OPEN)
    task = asyncio.create_task(feed.run())
    while not feed.error:
        await asyncio.sleep(0.01)
    task.cancel()
    assert "Check the Alpaca keys" in feed.error and not feed.connected and not feed.ready(OPEN)


async def test_a_download_goes_on_where_it_was_stopped(tmp_path, monkeypatch):
    from yaniv.feed import alpaca as module

    monkeypatch.setattr(module, "PART_S", 0)  # save after every second
    data = market()
    whole = (await alpaca(data).build_day(DAY, "NVDA", keep_raw=False))[0]
    part, asked, broken = tmp_path / "parts" / "x.json", [], alpaca(data, page=50)
    get, left = broken._get, [9]

    async def dies(path, params):
        left[0] -= 1
        if left[0] < 0:
            raise ConnectionError("stopped")
        return await get(path, params)

    broken._get = dies
    with pytest.raises(ConnectionError):
        await broken.build_day(DAY, "NVDA", keep_raw=False, part=part)
    at = json.loads(part.read_text())["next"]
    assert OPEN + 20 < at < OPEN + 240
    monkeypatch.setattr(module, "PART_S", 60)
    again = (await alpaca(data, asked=asked).build_day(DAY, "NVDA", keep_raw=False, part=part))[0]
    assert [(t, x.to_list()) for t, x in again] == [(t, x.to_list()) for t, x in whole]
    assert min(a for _, a, _ in asked) == at - OPEN
    part.write_text("{broken")
    assert len((await alpaca(data).build_day(DAY, "NVDA", keep_raw=False, part=part))[0]) == len(whole)


# -- the engine on late prices -----------------------------------------------------------------------------------


class Stored(DelayedFeed):
    """Late prices out of a stored day."""

    def __init__(self, bars, now):
        super().__init__(None, now)
        self.bars, self.starts, self.closed = bars, [], False

    async def close(self):
        self.closed = True

    def start(self, second):
        super().start(second)
        self.starts.append(second)

    async def _fetch(self, start, end):
        await asyncio.sleep(0)
        for sec in range(max(start, self._first), end):
            self._bars[sec] = {s: b[sec] for s, b in self.bars.items() if sec in b}
        self._next = end


@pytest.fixture
def late(tmp_path, store, monkeypatch):
    """An engine with Alpaca keys and no broker, some minutes into a stored day."""
    day = store.days()[-1]
    bars, s, clock = store.load(day), session(day), {"t": 0.0, "at": 0.0}

    def now():
        return clock["t"] + time.monotonic() - clock["at"]

    def set_to(minutes):
        clock.update(t=s.open_ts + minutes * 60 + DELAY_S, at=time.monotonic())

    def engine():
        cfg = Config(data_dir=tmp_path, no_login=True, alpaca_key="k", alpaca_secret="s", tasty_secret="", tasty_refresh="", tasty_account="", auto_stop=False)
        e = create_app(cfg, now=now).state.engine
        e.repo.set("jobs_after_close", "2999-01-01")
        e.five_minutes, e.plays.alpaca, e.nightly.alpaca = True, None, None  # the five-minute trades alone
        feed = Stored(bars, now)
        e._late = e._feed_factory = lambda: feed
        return e, feed

    async def until(e, sec):
        task = asyncio.create_task(e.run())
        for _ in range(3000):
            await asyncio.sleep(0.02)
            if e.trader and e.trader.ts >= sec:
                break
        else:
            raise AssertionError(f"never got to {sec - s.open_ts}: {e.problem}")
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await e.close()

    return set_to, engine, until, s, bars


async def test_a_mock_day_starts_at_the_open_and_goes_on_after_a_stop(late):
    set_to, engine, until, s, bars = late
    set_to(5)
    e, feed = engine()
    assert e.delay_s == DELAY_S and e.status()["delay_s"] == DELAY_S and abs(e.now() - s.open_ts - 300) < 2
    await until(e, s.open_ts + 299)
    assert feed.starts == [s.open_ts], "the engine started five minutes late and still has the whole day"
    assert feed.closed and e.runs.live_source == "alpaca"
    kept = BarStore(e.store.root / "live")
    assert kept.source(s.day) == "alpaca"
    stopped_at = max(kept.load(s.day)["SPY"])

    set_to(9)
    e2, feed2 = engine()
    await until(e2, s.open_ts + 539)
    assert feed2.starts == [stopped_at + 1]
    got = kept.load(s.day)
    assert sorted(got["NVDA"]) == [t for t in sorted(bars["NVDA"]) if t <= max(got["NVDA"])], "no hole and nothing twice"


async def test_the_trial_and_real_money_refuse_late_prices(late):
    set_to, engine, _, s, _ = late
    set_to(5)
    e, _ = engine()
    e.repo.set("trial", {"active": True, "start": s.day.isoformat()})
    assert not e._can_run() and "needs live prices" in e.problem
    with pytest.raises(live.EngineError):
        e.request_mode("live", "TRADE REAL MONEY", "owner")
    await e.close()


async def test_the_five_minute_trades_only_run_when_they_are_asked_for(late):
    set_to, engine, _, s, _ = late
    set_to(5)
    e, feed = engine()
    e.five_minutes = False
    task = asyncio.create_task(e.run())
    await asyncio.sleep(0.5)
    assert e.trader is None and not feed.starts and e.status()["why_not"] == "The five-minute trades are off."
    e.use_five_minutes(True, "owner")
    assert e.five_minutes and e.repo.get("five_minutes") is True
    for _ in range(600):
        await asyncio.sleep(0.02)
        if e.trader and e.trader.ts:
            break
    assert feed.starts, "it starts by itself"
    await asyncio.to_thread(e.use_five_minutes, False, "owner")
    for _ in range(600):
        await asyncio.sleep(0.02)
        if e.trader is None and e.feed is None:
            break
    assert e.trader is None and e.feed is None and feed.closed, "and nothing goes on loading prices"
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await e.close()


def test_a_broker_or_no_keys_means_no_late_prices(tmp_path):
    none = create_app(Config(data_dir=tmp_path / "a", no_login=True, alpaca_key="", alpaca_secret="", tasty_secret="", tasty_refresh="", tasty_account="")).state.engine
    assert none.delay_s == 0 and none._feed_factory is None
    cfg = Config(data_dir=tmp_path / "b", session_secret="x" * 32, alpaca_key="k", alpaca_secret="s", tasty_secret="a", tasty_refresh="b", tasty_account="c")
    broker = create_app(cfg).state.engine
    assert broker.delay_s == 0 and broker._feed_factory == broker._dxlink and broker.five_minutes and broker.plays.alpaca is None
    with pytest.raises(live.EngineError):
        broker.use_five_minutes(False, "owner")


# -- sleeping --------------------------------------------------------------------------------------------------


def test_the_engine_sleeps_only_when_nothing_needs_it(late):
    set_to, engine, _, s, _ = late
    e, _ = engine()
    slept = []
    e.cfg = Config(data_dir=e.cfg.data_dir, no_login=True, auto_stop=True)
    e.on_idle = lambda: slept.append(1)

    def idle(now):
        slept.clear()
        e.last_used = time.monotonic() - 3600
        e._maybe_stop(now)
        return bool(slept)

    evening, morning = s.close_ts + 4 * 3600, s.open_ts - 3600
    assert idle(evening)
    assert not idle(morning), "a mock session is about to start"
    e._feed_factory = None
    assert idle(morning), "without prices there is nothing to wait for"
    e.viewers = lambda: 1
    assert not idle(evening)
    e.viewers = lambda: 0

    class Run:
        paused_at = None

    e.runs.active["x"] = Run
    assert not idle(evening)
    Run.paused_at = time.monotonic() - 60
    assert not idle(evening)
    Run.paused_at = time.monotonic() - 3700
    assert idle(evening), "a test that was paused and forgotten"


def test_sleeping_ends_with_code_0_and_keeps_every_setting(tmp_path):
    """The real program: change a setting, let it go to sleep, start it again."""
    import os
    import subprocess
    import sys

    code = ("import sys, threading, time, yaniv.live as l\nfrom yaniv import cli\nfrom yaniv.api import app\nfrom yaniv.store import db\n"
            "l.IDLE_STOP_S = 0\nmake = app.create_app\n"
            "def create(cfg):\n    a = make(cfg); r = a.state.repo; v, doc = r.settings()\n"
            "    print(v, doc['all']['time_limit']['seconds'], flush=True)\n"
            "    if v == 1:\n        doc['all']['time_limit']['seconds'] = 77; r.add_version(db.capabilities, doc)\n    return a\n"
            "app.create_app = create\nsys.argv = ['yaniv', 'serve', '--port', sys.argv[1]]; cli.main()\n")
    env = {**os.environ, "DATA_DIR": str(tmp_path), "LOCAL_NO_LOGIN": "1", "AUTO_STOP": "1", "ALPACA_KEY_ID": "", "ALPACA_SECRET_KEY": "", "UI_ORIGIN": "http://localhost:3000"}
    from yaniv.store import db
    from yaniv.store.repo import Repo
    repo = Repo(db.connect(f"sqlite:///{tmp_path / 'engine.db'}"))
    repo.seed()
    repo.set("jobs_after_close", "2999-01-01")
    out = []
    for _ in range(2):
        r = subprocess.run([sys.executable, "-c", code, "8391"], env=env, capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr[-800:]
        out.append(r.stdout.split())
    assert out[0][0] == "1" and out[1][0] == "2" and out[1][1] == "77"
