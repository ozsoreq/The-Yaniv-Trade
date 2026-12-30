"""The live runtime, driven by a fake feed and a fake clock at full speed."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from conftest import DAY, pass_gates

from yaniv import gates
from yaniv.backtest.runner import run_day
from yaniv.capabilities import SettingsError
from yaniv.clock import session
from yaniv.config import Config
from yaniv.costs import FeeTable
from yaniv.live import EngineError, LiveEngine
from yaniv.sources.alerts import Alerts
from yaniv.store import db
from yaniv.store.files import BarStore
from yaniv.store.repo import Repo


class Clock:
    def __init__(self, t: float):
        self.t = t

    def __call__(self) -> float:
        return self.t


class FakeFeed:
    """Hands out stored seconds and moves the clock along with them."""

    lag_s, connected, error, delayed = 0.0, True, None, False

    def __init__(self, bars, clock, hook=lambda ts: None, silent=()):
        self.bars, self.clock, self.hook, self.silent = bars, clock, hook, silent

    def quote(self, symbol):
        return 0.0, 0.0

    def take(self, second):
        self.clock.t = second + 2.2  # already past the next second, so the loop never sleeps
        self.hook(second)
        if second in self.silent:
            return {}
        return {s: b[second] for s, b in self.bars.items() if second in b}

    async def run(self):
        await asyncio.sleep(3600)


class Crash(BaseException):
    pass


def build(tmp_path, store, url=None):
    cfg = Config(data_dir=tmp_path)
    repo = Repo(db.connect(url or f"sqlite:///{tmp_path}/t.db"))
    repo.seed()
    as_of = DAY
    repo.save_profiles(as_of, store.profiles_before(DAY), {})
    return cfg, repo, BarStore(tmp_path / "bars")


def engine(cfg, repo, files, bars, clock, hook=lambda e, ts: None, silent=()):
    out: list[dict] = []
    e = LiveEngine(cfg, repo, files, lambda ch, m: out.append(m), Alerts("", ""),
                   feed_factory=lambda: FakeFeed(bars, clock, lambda ts: hook(e, ts), silent), now=clock)
    e.sent = out
    return e


async def day(e):
    try:
        await e._session(session(DAY))
    finally:
        await asyncio.to_thread(e.recorder.close)


@pytest.fixture(scope="module")
def reference(store, bars, profiles):
    """The same day in the plain backtest."""
    from yaniv.capabilities import default_settings
    from yaniv.strategy.model import Weights
    from yaniv.universe import SYMBOLS, default_instructions

    repo = Repo(db.connect("sqlite://"))
    repo.seed()
    return run_day(DAY, bars, profiles, default_settings(), default_instructions(), Weights.starting(SYMBOLS), FeeTable(repo.fees()),
                   repo.events(DAY, DAY), 10_000.0)


def key(trades):
    return [(t["symbol"], t["entry_ts"], t["exit_ts"], t["qty"], round(t["net"], 2)) for t in sorted(trades, key=lambda t: (t["entry_ts"], t["symbol"]))]


async def test_paper_day_matches_backtest_exactly(tmp_path, store, bars, reference):
    cfg, repo, files = build(tmp_path, store)
    e = engine(cfg, repo, files, bars, Clock(session(DAY).open_ts))
    await day(e)
    saved = repo.trades("paper")
    assert reference.trades, "the made-up day should produce trades"
    assert key(saved) == key(reference.trades)
    row = repo.daily("paper")[0]
    assert row["net"] == pytest.approx(sum(t["net"] for t in saved), abs=0.01)
    assert row["end_equity"] - row["start_equity"] == pytest.approx(row["net"], abs=0.02)
    assert e.live_store.has(DAY, "NVDA")
    assert e.trader is None and repo.decisions("paper", DAY)


async def test_restart_in_the_middle_of_a_trade(tmp_path, store, bars, reference):
    first = reference.trades[0]
    crash_at = (first["entry_ts"] + first["exit_ts"]) // 2
    cfg, repo, files = build(tmp_path, store)
    s = session(DAY)

    def hook(e, ts):
        if ts == crash_at:
            e._checkpoint(s)
            raise Crash

    clock = Clock(s.open_ts)
    e1 = engine(cfg, repo, files, bars, clock, hook)
    with pytest.raises(Crash):
        await day(e1)
    e2 = engine(cfg, repo, files, bars, clock)
    await day(e2)
    saved = repo.trades("paper")
    assert key(saved)[0] == key(reference.trades)[0]
    assert len({t["id"] for t in saved}) == len(saved)
    row = repo.daily("paper")[0]
    assert row["trades"] == len(saved)
    assert row["end_equity"] - row["start_equity"] == pytest.approx(sum(t["net"] for t in saved), abs=0.02)


async def test_kill_switch_survives_restart_and_can_be_released(tmp_path, store, bars, reference):
    first = reference.trades[0]
    at = (first["entry_ts"] + first["exit_ts"]) // 2
    cfg, repo, files = build(tmp_path, store)
    s = session(DAY)

    def hook(e, ts):
        if ts == at:
            assert e.trader.trades
            e.trader.kill()
            e.kill_record("test")
        if ts == at + 4:
            assert not e.trader.trades, "positions close within seconds"
        if ts == at + 600:
            e._checkpoint(s)
            raise Crash

    clock = Clock(s.open_ts)
    with pytest.raises(Crash):
        await day(engine(cfg, repo, files, bars, clock, hook))
    e2 = engine(cfg, repo, files, bars, clock)
    assert e2.status()["killed"]
    await day(e2)
    assert len(repo.trades("paper")) == 1
    e2.rearm("test")
    assert not e2.status()["killed"]


async def test_database_down_blocks_new_trades_but_closes_open_ones(tmp_path, store, bars, reference):
    first = reference.trades[0]
    at = first["entry_ts"] + 1
    cfg, repo, files = build(tmp_path, store)
    good = repo.save_batch

    def broken(*a):
        raise ConnectionError("no database")

    def hook(e, ts):
        if ts == at:
            repo.save_batch = broken
            repo_ping[0] = True
            e.recorder.ok = False
        if ts > at:
            e.recorder.ok = False if repo_ping[0] else e.recorder.ok
        if ts == first["exit_ts"] + 1800:
            assert not e.trader.trades
            assert e.recorder.waiting
            repo.save_batch, repo_ping[0] = good, False
            e.recorder.retry_s = 0.01
            raise Crash

    repo_ping = [False]
    e = engine(cfg, repo, files, bars, Clock(session(DAY).open_ts), hook)
    e.recorder.retry_s = 0.05
    with pytest.raises(Crash):
        await day(e)
    assert key(repo.trades("paper")) == key(reference.trades)[:1]


async def test_silent_feed_raises_one_alert(tmp_path, store, bars):
    s = session(DAY)
    cfg, repo, files = build(tmp_path, store)

    def hook(e, ts):
        if ts == s.open_ts + 700:
            raise Crash

    e = engine(cfg, repo, files, bars, Clock(s.open_ts), hook, silent=range(s.open_ts + 600, s.open_ts + 630))
    with pytest.raises(Crash):
        await day(e)
    assert [m["r"]["kind"] for m in e.sent if m["t"] == "note"].count("feed_silent") == 1


async def test_modes_and_locks(tmp_path, store, bars, monkeypatch):
    cfg, repo, files = build(tmp_path, store)
    e = engine(cfg, repo, files, bars, Clock(session(DAY).open_ts))
    with pytest.raises(EngineError, match="Gate 1"):
        e.request_mode("live", "TRADE REAL MONEY", "test")
    pass_gates(repo)
    with pytest.raises(EngineError, match="tastytrade"):
        e.request_mode("live", "TRADE REAL MONEY", "test")
    v, fine = repo.settings()
    for key, change, words in (("trades_a_day", {"at_least": 30}, "only to reach a number"), ("cost_filter", {"multiple": 0.5}, "pay for the trade")):
        repo.add_version(db.capabilities, {**fine, "all": {**fine["all"], key: {**fine["all"][key], **change}}})
        with monkeypatch.context() as m, pytest.raises(SettingsError, match=words):
            m.setattr(gates, "live_allowed", lambda repo: None)
            e.request_mode("live", "TRADE REAL MONEY", "test")
    repo.add_version(db.capabilities, fine)
    e.cfg = replace(cfg, tasty_secret="x", tasty_refresh="x", tasty_account="x")
    with pytest.raises(EngineError, match="Type"):
        e.request_mode("live", "yes", "test")
    repo.set("trial", {"active": True, "start": DAY.isoformat()})
    with pytest.raises(EngineError, match="locked"):
        e.check_unlocked()
    e.request_mode("live", "trade real money", "test")
    assert e.mode == "live" == repo.get("mode") and repo.get("live_cap")["usd"] == 750
    assert not e.trial_running()
    with pytest.raises(EngineError, match="Gate 5"):
        e.scale_up("test")
    await asyncio.to_thread(e.recorder.close)


async def test_live_falls_back_to_paper_after_a_5_percent_drop(tmp_path, store, bars, reference):
    """Uses the pretend broker in live mode: only the account watch is under test."""
    cfg, repo, files = build(tmp_path, store)
    e = engine(cfg, repo, files, bars, Clock(session(DAY).open_ts))
    from yaniv.broker.sim import SimBroker

    e.day = session(DAY)
    broker = SimBroker(FeeTable(repo.fees()), 10_000)
    e.mode = "live"
    t = e._make_trader(session(DAY), broker)
    assert t.risk.position_cap_usd == 750
    e._start_peak(t)
    ts = session(DAY).open_ts
    e.feed = FakeFeed(bars, e.now)
    e.step(t, broker, ts, e.feed.take(ts))
    assert e.mode == "live"
    t.realized = -501.0
    e.step(t, broker, ts + 1, e.feed.take(ts + 1))
    assert e.mode == "paper" and e._reload
    await asyncio.to_thread(e.recorder.close)
    assert repo.get("mode") == "paper"


async def test_mock_uses_every_stored_day_and_not_an_old_copy(tmp_path, store, bars, reference):
    """The saved profiles came from the evening before, when four days were stored. Every stock stayed blocked, while tests traded."""
    import shutil

    cfg, repo, _ = build(tmp_path, store)
    shutil.copytree(store.root, tmp_path / "all")
    files = BarStore(tmp_path / "all")
    few = [d for d in store.days() if d < DAY][:4]
    repo.save_profiles(DAY, store.profiles_before(DAY, few), {})
    why = set()
    e = engine(cfg, repo, files, bars, Clock(session(DAY).open_ts), lambda e, ts: why.update(x["why"] for x in (e.trader.view()["stocks"].values() if ts % 900 == 0 and e.trader else ())))
    await day(e)
    assert key(repo.trades("paper")) == key(reference.trades), why
    assert repo.profiles()[1]["NVDA"].days == len(store.days()), "the Stocks screen shows the same"
