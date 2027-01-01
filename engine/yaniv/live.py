"""Runs the trading day: Paper and Live sessions, and the daily and weekly jobs around them."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, TypeVar

from sqlalchemy.exc import SQLAlchemyError

from . import gates
from .broker.sim import SimBroker
from .broker.tastytrade import TastyBroker, TastyClient
from .capabilities import SettingsError, resolve_all, stop_loss_off, validate
from .clock import Session, is_trading_day, next_trading_day, ny_datetime, ny_today, session
from .coach import Coach, in_words
from .config import Config
from .costs import FeeTable
from .day_news import DayNews
from .day_news import in_words as news_in_words
from .feed.alpaca import AlpacaHistory
from .feed.delayed import DELAY_S, DelayedFeed
from .feed.dxlink import DxLinkFeed
from .history import History
from .market.events import session_blocks
from .market.profiles import MIN_DAYS, Profile
from .model import Sec
from .modes import NAMES, Modes
from .modes import in_words as modes_in_words
from .pace import limits
from .plays import records, runner
from .plays.chart_mock import ChartMock
from .plays.chart_study import ChartStudy
from .plays.nightly import READY_S, Nightly
from .plays.nightly import in_words as plays_in_words
from .plays.runner import Plays
from .recorder import Recorder
from .risk import ALWAYS_ON
from .slow import Slow
from .slow import in_words as slow_in_words
from .sources.alerts import Alerts
from .store import db
from .store.files import BarStore
from .store.repo import Repo
from .testlab.manager import RunManager
from .trader import Trader
from .universe import ALL_SYMBOLS
from .wide import Wide
from .wide import in_words as wide_in_words

log = logging.getLogger(__name__)
T = TypeVar("T")

STARTS = "play:starts"  # the usual amount that Mock was last started with
EARLY_S = 600  # connect ten minutes before the open
CLOSE_DELAY_S = 0.15  # wait this long after a second ends for its last events
CHECKPOINT_S = 60
CATCH_UP_S = 20
HISTORY = 1800
IDLE_STOP_S = 600
LOCK_CHECK_S = 5
KILL_SAVE_S = 2  # the kill switch answers after this long, saved or not
STUCK_S = 1800  # give up a mock day on late prices when nothing has come for this long after the close
OTHER_ENGINE = "another copy of the engine may be trading this account"


class Feed(Protocol):
    lag_s: float
    connected: bool
    error: str | None

    @property
    def delayed(self) -> bool: ...
    def quote(self, symbol: str) -> tuple[float, float]: ...
    def take(self, second: int) -> dict[str, Sec]: ...
    async def run(self) -> None: ...


class EngineError(ValueError):
    """A sentence for the user explaining why something was refused."""


class LiveEngine:
    def __init__(self, cfg: Config, repo: Repo, store: BarStore, publish: Callable[[str, dict], None],
                 alerts: Alerts, *, feed_factory: Callable[[], Feed] | None = None, now: Callable[[], float] = time.time):
        self.cfg, self.repo, self.store, self.publish, self.alerts = cfg, repo, store, publish, alerts
        self.live_store = BarStore(Path(store.root) / "live", store.remote and _Prefixed(store.remote, "live/"))
        self.now = now
        self.recorder = Recorder(repo)
        self.runs = RunManager(repo, store, publish)
        self.history = History(cfg, store, self._refresh_profiles)
        self.coach = Coach(repo, store, self._coach_done)
        self.modes = Modes(repo, store, self._modes_done)
        self.runs.trained = self.modes.latest
        self.day_news = DayNews(repo, store, cfg, self._day_news_done)
        self.wide = Wide(repo, store, cfg, self._wide_done, now=self.now, trained=self.modes.latest)
        self.slow = Slow(repo, store, cfg, self._slow_done, now=self.now)
        self.runs.make_room = self._rest
        self.tasty = TastyClient(cfg.tasty_secret, cfg.tasty_refresh) if cfg.has_broker else None
        # Without a broker, Mock runs on Alpaca's free prices, and then the engine's clock is as late as they are
        self.delay_s = 0 if feed_factory or self.tasty or not cfg.has_alpaca else DELAY_S
        if self.delay_s:
            self.runs.live_source = "alpaca"
            self.now = lambda: now() - DELAY_S
        self._feed_factory = feed_factory or (self._dxlink if self.tasty else self._late if self.delay_s else None)
        self.mode: str = repo.get("mode", "paper")
        # Mock on late prices trades the day and the night strategy. The five-minute trades lost money, so they only run when they are asked for
        self.five_minutes = not self.delay_s or bool(repo.get("five_minutes"))
        self.nightly = Nightly(repo, store, cfg, self._nightly_done, now=self.now)
        self.plays = Plays(repo, self.nightly.folder, self.nightly.alpaca if self.delay_s else None, self.now, self._plays_say, lambda: self.killed)
        self.plays.on = lambda: self.mode == "paper"
        self.chart_study = ChartStudy(repo, store, cfg, lambda _result, _runs: None, alpaca=self.nightly.alpaca, now=self.now)
        self.charts = ChartMock(repo, self.chart_study.folder, self.chart_study.alpaca if self.delay_s else None, self.now, self._plays_say, lambda: self.killed)
        self.charts.on = self.plays.on
        self.plays.purses += [*(b.purse for b in self.charts.books.values()), *self.charts.older.values()]
        self.brain = {"model": "model", "live": "live"}.get(repo.get("play:brain") or "model", "charts")  # whose money the screens show. All trade every day, each with money of its own
        self._report_before: dict[str, Any] | None = None
        self.trader: Trader | None = None
        self.broker: SimBroker | TastyBroker | None = None
        self.feed: Feed | None = None
        self.day: Session | None = None
        self.buffer: dict[str, list[tuple[int, Sec]]] = {}
        self.px: dict[str, deque] = {}
        self.log: deque[dict] = deque(maxlen=300)
        self.job: str | None = None
        self.problem: str | None = None  # why no session is running, if something is wrong
        self.slowest_ms = 0.0
        self.behind = 0
        self._reload = False
        self._plays_tasks: list[asyncio.Task] = []
        self.killed = bool(repo.get("killed"))  # known here first, so that no database is needed to stay stopped
        self._kills = 0
        self._known: dict[str, Any] = {"trial": {}, "weights": None, "live_cap": None, "stop_loss_off": [], "not_as_tested": [], "today": None}
        self.one_engine = db.OneEngine(repo.engine)
        self.changing = threading.Lock()  # held by a request while it checks, saves and applies a change
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread = 0
        self._switching = False
        self._hold: str | None = None  # why live trading opens nothing new
        self._told: str | None = None
        self._logged: tuple[date, str] | None = None  # the day and mode that `log` and `px` show
        self._balance_at = ""  # when the broker's balance was read
        self._demote: str | None = None
        self._peak = 0.0
        self._drop = 0.0
        self._high = 0.0
        self._feed_was_silent = False
        self.viewers: Callable[[], int] = lambda: 0
        self.last_used = time.monotonic()
        self.on_idle: Callable[[], None] | None = None
        if self.delay_s:
            self._start_with(runner.MONEY)

    # ------------------------------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------------------------------

    async def run(self) -> None:
        self._loop, self._loop_thread = asyncio.get_running_loop(), threading.get_ident()
        await asyncio.to_thread(self.repo.close_stale_runs)
        self._plays_tasks = [asyncio.create_task(x.run()) for x in (self.plays, self.charts)]
        while True:
            try:
                now = self.now()
                today = ny_datetime(now).date()
                if is_trading_day(today):
                    s = session(today)
                    if s.open_ts - EARLY_S <= now < s.close_ts and self._can_run():
                        self.problem = None
                        await self._rest()
                        await self._session(s)
                        continue
                await self._drop_feed()  # kept when only the mode changed, and not needed when nothing trades on it now
                await self._jobs(today, now)
                await self._background(today)
                self._maybe_stop(now)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                # The full error can name the database's address and user, so it goes to the server's log only
                log.exception("engine loop failed")
                why = str(e) if isinstance(e, EngineError) else f"an error in the engine ({type(e).__name__}). The server's log has the details."
                self.problem = f"The trading session could not run: {why}"
                if self.problem != self._told:
                    self._told = self.problem
                    self._say("engine_error", self.problem, alert=True)
                await asyncio.sleep(10)
            await asyncio.sleep(5)

    def _can_run(self) -> bool:
        if self.delay_s and self.trial_running():
            self.problem = "The mock trial needs live prices from tastytrade. End the trial on the Control screen to go on with late prices."
            return False
        return self._feed_factory is not None and (self.five_minutes or self.mode == "live")

    def _late(self) -> DelayedFeed:
        return DelayedFeed(AlpacaHistory(self.cfg.alpaca_key, self.cfg.alpaca_secret), lambda: self.now() + self.delay_s)

    def _dxlink(self) -> DxLinkFeed:
        assert self.tasty is not None
        tasty = self.tasty

        async def credentials() -> tuple[str, str]:
            d = await tasty.call("GET", "/api-quote-tokens")
            return d["dxlink-url"], d["token"]

        return DxLinkFeed(ALL_SYMBOLS, credentials)

    async def _session(self, s: Session) -> None:
        """One stretch of trading. Ends at the close, or early when the mode changes."""
        self.day, self._reload = s, False
        tasks: list[asyncio.Task] = []
        try:
            assert self._feed_factory is not None
            if self.feed is None:
                self.feed = self._feed_factory()
                self._feed_task = asyncio.create_task(self.feed.run())
            broker = await self._open_broker(tasks)
            trader = await asyncio.to_thread(self._make_trader, s, broker)
            await self._warm_up(trader, s)
            journal, killed, shown = await asyncio.to_thread(self._saved, s)
            begin = max(int(self.now()), s.open_ts)
            if isinstance(self.feed, DelayedFeed):
                begin = await self._go_back(self.feed, trader, s, journal)
            self._show_again(s, shown)
            trader.recover(journal)
            # Whoever remembers the kill switch is believed: this process, the database or the saved day.
            # Only the user releases it.
            self.killed = trader.killed = self.killed or killed or trader.killed
            self.trader = trader
            self._told = None
            await asyncio.to_thread(self._start_peak, trader, await self._cash_moved(broker))
            await self._seconds(trader, broker, s, begin)
            if self._reload:
                self._keep_peak()
                await asyncio.to_thread(self._checkpoint, s)
                return
            await self._close_day(trader, broker, s)
        finally:
            for t in tasks:
                t.cancel()
            if self.mode != "live":
                await asyncio.to_thread(self.one_engine.release)
            if not self._reload:
                await self._drop_feed()
            self.trader = None

    async def _drop_feed(self) -> None:
        if self.feed is None:
            return
        self._feed_task.cancel()
        if isinstance(self.feed, DelayedFeed):
            await self.feed.close()
        self.feed = None

    async def _open_broker(self, tasks: list[asyncio.Task]) -> SimBroker | TastyBroker:
        self._hold = None
        if self.mode == "live":
            why, ours = await asyncio.to_thread(lambda: (gates.live_revoked(self.repo), self._open_trades("live")))
            if why and not ours:
                self.set_mode_now("paper", "engine", why)
                self._reload = False
                self._say("mode", f"Live trading is locked: {why}", alert=True)
            else:
                if not await asyncio.to_thread(self.one_engine.take):
                    raise EngineError("Another copy of the engine is already trading this account. This copy waits until that one stops.")
                self._hold = why and "live trading is locked"  # look after what is open, and open nothing new
                assert self.tasty is not None and self.feed is not None
                broker = TastyBroker(self.tasty, self.cfg.tasty_account, self.feed.quote)
                self._balance_at = datetime.now(UTC).isoformat()
                await broker.load()
                tasks += [asyncio.create_task(broker.listen()), asyncio.create_task(self._stay_the_only_one())]
                self.broker = broker
                return broker
        self.broker = await asyncio.to_thread(self._pretend_broker)
        return self.broker

    def _pretend_broker(self) -> SimBroker:
        sim = SimBroker(FeeTable(self.repo.fees()), float(self.repo.get("paper_money", 10_000.0)))
        journal = self.repo.get("journal:paper")
        if journal and self.day and journal.get("day") == self.day.day.isoformat():
            _restore_sim(sim, journal)
        return sim

    async def _stay_the_only_one(self) -> None:
        """Keep checking the lock on the real account. Without it nothing new is opened."""
        while True:
            await asyncio.sleep(LOCK_CHECK_S)
            try:
                mine = await asyncio.wait_for(asyncio.to_thread(self.one_engine.take), 2 * LOCK_CHECK_S)
            except Exception:
                mine = False
            if not mine and self._hold is None:
                self._hold = OTHER_ENGINE
                self._say("lock_lost", "The engine can no longer prove that it is the only one trading this account. It opens nothing new and keeps "
                                       "looking after open trades.", alert=True)
            elif mine and self._hold == OTHER_ENGINE:
                self._hold = None
                self._say("lock_back", "The engine is again the only one trading this account. New trades are allowed.")

    async def _cash_moved(self, broker: SimBroker | TastyBroker) -> float:
        """Real money paid in or taken out since the balance was last read."""
        if not isinstance(broker, TastyBroker):
            return 0.0
        saved = await asyncio.to_thread(self.repo.get, "live_peak")
        if not saved or not saved.get("at"):
            return 0.0
        try:
            return await broker.cash_moved(datetime.fromisoformat(saved["at"]))
        except Exception as e:
            log.warning("could not read deposits and withdrawals: %s", type(e).__name__)
            self._say("cash_unknown", "Deposits and withdrawals could not be read. A withdrawal may look like a loss to the 5% limit.")
            return 0.0

    def _open_trades(self, mode: str) -> bool:
        """Did the last saved second of this mode still have open trades?"""
        return bool((self.repo.get(f"journal:{mode}") or {}).get("trades"))

    def _saved(self, s: Session) -> tuple[dict | None, bool, list[dict]]:
        """What a restarted engine reads back: the day so far, the kill switch, and what the screen showed."""
        shown = []
        if self._logged != (s.day, self.mode):
            shown = [{"t": "trade", "r": r} for r in self.repo.trades(self.mode, s.day, s.day)]
            shown += [{"t": "decision", "r": r} for r in self.repo.decisions(self.mode, s.day)]
        return self.repo.get(f"journal:{self.mode}"), bool(self.repo.get("killed")), shown

    def _show_again(self, s: Session, shown: list[dict]) -> None:
        if self._logged == (s.day, self.mode):
            return
        self._logged = (s.day, self.mode)
        notes = [m for m in self.log if m["t"] == "note" and m["r"]["ts"] >= s.open_ts - 6 * 3600]
        self.log = deque(sorted([*notes, *shown], key=lambda m: m["r"].get("exit_ts") or m["r"]["ts"]), maxlen=300)
        self.px = {k: deque(((ts, _mid(x)) for ts, x in rows[-HISTORY:]), maxlen=HISTORY) for k, rows in self.buffer.items()}

    def _make_trader(self, s: Session, broker: SimBroker | TastyBroker) -> Trader:
        sv, settings = self.repo.settings()
        iv, instructions = self.repo.instructions()
        profiles = self._profiles(s.day)
        rules = resolve_all(settings, instructions, profiles)
        weights, _ = self.repo.active_weights()
        cap = None
        if self.mode == "live":
            cap = (self.repo.get("live_cap") or {"usd": gates.SMALL_LIVE_USD})["usd"]
        self.alerts.enabled = settings["all"]["phone_alerts"]["enabled"]
        self._alert_trades = bool(settings["all"]["phone_alerts"]["trades"])
        return Trader(session=s, broker=broker, rules=rules, profiles=profiles, weights=weights, fees=FeeTable(self.repo.fees()),
                      blocks=session_blocks(rules, self.repo.events(s.day, s.day), s.day), mode=self.mode, versions=(sv, iv),
                      position_cap_usd=cap, emit=self._emit)

    def _profiles(self, day: date) -> dict[str, Profile]:
        """What is normal for each stock, from all days that are stored now, as in a test. The saved ones can be from the
        evening before, when fewer days were there. They are only used when the prices themselves are gone."""
        _, saved = self.repo.profiles()
        days = [d for d in self.store.days() if d < day]
        if len(days) < MIN_DAYS and any(p.usable for p in saved.values()):
            return saved
        if not days:
            return saved
        fresh = self.store.profiles_before(day, days)
        if any(s not in saved or saved[s].days != p.days for s, p in fresh.items()):
            try:
                self._refresh_profiles()  # for the Stocks screen
            except Exception:
                log.exception("the saved profiles could not be refreshed")
        return fresh

    async def _warm_up(self, trader: Trader, s: Session) -> None:
        """After a restart during the day, read today's bars back so signals are ready at once."""
        def load() -> dict[str, dict[int, Sec]]:
            return self.live_store.load(s.day, tuple(x for x in ALL_SYMBOLS if self.live_store.has(s.day, x)))

        bars = await asyncio.to_thread(load)
        if not bars:
            return
        self.buffer = {k: sorted(v.items()) for k, v in bars.items()}
        for n, ts in enumerate(sorted({t for b in bars.values() for t in b})):
            trader.warm(ts, {k: b[ts] for k, b in bars.items() if ts in b})
            if n % 500 == 0:
                await asyncio.sleep(0)

    async def _go_back(self, feed: DelayedFeed, trader: Trader, s: Session, journal: dict | None) -> int:
        """Late prices do not run away: go on where the last stop was, or start at the open, so the day has no hole."""
        have = max((rows[-1][0] for rows in self.buffer.values() if rows), default=s.open_ts - 1)
        done = journal["ts"] if journal and journal.get("day") == s.day.isoformat() else 0
        feed.start(have + 1)
        for sec in range(have + 1, done + 1):  # traded already, but its bars were not saved
            if not await self._arrived(feed, sec, s):
                break
            secs = feed.take(sec)
            for sym, x in secs.items():
                self.buffer.setdefault(sym, []).append((sec, x))
            trader.warm(sec, secs)
        return max(have, done) + 1

    async def _arrived(self, feed: Feed, sec: int, s: Session) -> bool:
        """Wait for this second's late prices. False when the session has to end or go on without them."""
        if not isinstance(feed, DelayedFeed):
            return True
        while not feed.ready(sec):
            if self._reload or self.now() > s.close_ts + STUCK_S and not feed.connected:
                return False
            self.behind = max(0, int(self.now() - sec - 2))
            await asyncio.sleep(0.2)
        return True

    async def _seconds(self, trader: Trader, broker: SimBroker | TastyBroker, s: Session, sec: int) -> None:
        """The once-a-second loop."""
        shown = 0.0
        saved = time.monotonic()
        while sec < s.close_ts and not self._reload:
            wait = sec + 1 + CLOSE_DELAY_S - self.now()
            if wait > 0:
                await asyncio.sleep(wait)
                if self._reload:
                    return  # the mode changed during the wait, so nobody would look after a new trade
            assert self.feed is not None
            await self._arrived(self.feed, sec, s)
            if self._reload:
                return
            t0 = time.perf_counter()
            secs = self.feed.take(sec)
            catching_up = self.behind > CATCH_UP_S and isinstance(self.feed, DelayedFeed)
            self.step(trader, broker, sec, secs, quiet=catching_up)
            if catching_up and time.monotonic() - shown > 2:  # the whole picture now and then, instead of every second of it
                shown = time.monotonic()
                self.publish("live", self.snapshot())
            self.slowest_ms = max(self.slowest_ms * 0.999, (time.perf_counter() - t0) * 1000)
            self.behind = max(0, int(self.now() - sec - 2))
            if time.monotonic() - saved > CHECKPOINT_S:
                saved = time.monotonic()
                self._keep_peak()
                asyncio.get_running_loop().run_in_executor(None, self._checkpoint, s)
            sec += 1
            if self.now() - sec > 5:
                await asyncio.sleep(0)  # let the feed and the interface breathe while catching up
            elif catching_up:
                self.publish("live", self.snapshot())

    def step(self, trader: Trader, broker: SimBroker | TastyBroker, sec: int, secs: dict[str, Sec], quiet: bool = False) -> None:
        for sym, x in secs.items():
            self.buffer.setdefault(sym, []).append((sec, x))
            self.px.setdefault(sym, deque(maxlen=HISTORY)).append((sec, _mid(x)))
        trader.db_ok = self.recorder.ok
        trader.hold = "the mode is being switched" if self._switching else self._hold
        if isinstance(broker, SimBroker):
            broker.on_second(sec, secs)
        trader.on_second(sec, secs)
        self._watch(trader, sec)
        self.runs.frame(sec, secs)
        if quiet:
            return
        px = {k: [_mid(x)] for k, x in secs.items() if k in trader.symbols}
        self.publish("live", {"t": "tick", "view": trader.view(), "t0": sec, "px": px})

    def _watch(self, trader: Trader, sec: int) -> None:
        """Alerts, the day's largest drop, and the 5% stop on live trading."""
        silent = trader.silent_s >= 2
        if silent and not self._feed_was_silent:
            why = "Prices are arriving late, so they are not used." if self.feed and self.feed.delayed else "Prices stopped arriving."
            self._say("feed_silent", f"{why} No new trades until they return.", alert=True)
        self._feed_was_silent = silent
        eq = trader.equity()
        self._high = max(self._high, eq)
        self._drop = max(self._drop, self._high - eq)
        if self.mode != "live":
            return
        self._peak = max(self._peak, eq)
        if self._demote is None and eq <= self._peak * (1 - ALWAYS_ON.account_stop_pct / 100):
            self._demote = f"The account fell {ALWAYS_ON.account_stop_pct:g}% from its highest point."
            trader.stop_trading("account fell 5% from its highest point")
            self._say("account_stop", f"{self._demote} Everything is being closed and the system returns to mock trading.", alert=True)
        if self._demote and not trader.trades:
            self.set_mode_now("paper", "engine", self._demote)
            # The limit has done its job. If the user goes live again, it is measured from that day's balance.
            self.recorder.put("live", "state", {"key": "live_peak", "value": None})

    def _keep_peak(self) -> None:
        if self.mode == "live" and self._demote is None:
            self.recorder.put("live", "state", {"key": "live_peak", "value": {"peak": self._peak, "at": self._balance_at}})

    def _start_peak(self, trader: Trader, moved: float = 0.0) -> None:
        """`moved` is money paid in or taken out. Only that moves the highest point; a loss never does."""
        eq = trader.day_start_equity
        self._high, self._drop, self._demote = eq, 0.0, None
        if self.mode == "live":
            saved = self.repo.get("live_peak") or {"peak": eq}
            self._peak = max(saved["peak"] + moved, eq)

    def _emit(self, kind: str, r: dict[str, Any]) -> None:
        if kind == "note":
            self._say(r["kind"], r["text"], alert=r["alert"], ts=r["ts"])
            return
        self.recorder.put(self.mode, kind, r)
        if kind in ("trade", "decision", "fill"):
            m = {"t": kind, "r": r}
            self.log.append(m)
            self.publish("live", m)
        if kind == "trade" and getattr(self, "_alert_trades", False):
            self.alerts.send(f"{self.mode_name.upper()} {r['symbol']}: {r['exit_text']}")

    def _say(self, kind: str, text: str, *, alert: bool = False, ts: float | None = None) -> None:
        m = {"t": "note", "r": {"ts": int(ts or self.now()), "kind": kind, "text": text, "alert": alert}}
        self.log.append(m)
        self.publish("live", m)
        if alert:
            log.warning("%s", text)
            self.alerts.send(f"{self.mode_name.upper()}: {text}")

    # ------------------------------------------------------------------------------------------
    # End of the day
    # ------------------------------------------------------------------------------------------

    def _checkpoint(self, s: Session) -> None:
        source = "alpaca" if self.delay_s else "tastytrade"
        for sym, rows in list(self.buffer.items()):
            self.live_store.write(s.day, sym, list(rows), source)

    async def _close_day(self, trader: Trader, broker: SimBroker | TastyBroker, s: Session) -> None:
        start = trader.day_start_equity
        if isinstance(broker, TastyBroker):
            await broker.settle()
            trader.hear()
            end = await broker.refresh_equity()
            if left := [f"{t.open_qty} {t.symbol}" for t in trader.trades.values() if t.open_qty]:
                self._say("held_overnight", f"URGENT: the market closed and the account still holds {' and '.join(left)} shares. The stop orders ended with "
                                            "the day, so nothing protects them overnight. The engine closes them at the next open. You can also "
                                            "close them yourself at tastytrade.", alert=True)
        else:
            if trader.trades:
                trader.close_out("could not be closed")
            end = broker.equity()
            self.recorder.put(self.mode, "state", {"key": "paper_money", "value": end})
        self._keep_peak()
        real = trader.closed
        self.recorder.put(self.mode, "day", {
            "day": s.day, "start_equity": start, "end_equity": end, "net": round(sum(t["net"] for t in real), 2),
            "cost": round(sum(t["cost"] for t in real), 2), "largest_drop": round(self._drop, 2), "trades": len(real),
            "wins": sum(t["net"] > 0 for t in real), "settings_version": trader.versions[0]})
        await asyncio.to_thread(self._checkpoint, s)
        self.buffer, self.px = {}, {}
        self._say("day_end", f"The day is over: {sum(t['net'] for t in real):+,.2f} dollars after costs in {len(real)} trades.")

    async def _jobs(self, today: date, now: float) -> None:
        """Run whatever has not been done yet after each close."""
        from .jobs import after_close

        last = today if is_trading_day(today) and now > session(today).close_ts + 1200 else None
        if last is None:
            d = today - timedelta(days=1)
            while not is_trading_day(d):
                d -= timedelta(days=1)
            last = d
        in_session = is_trading_day(today) and session(today).open_ts - 1800 < now < session(today).close_ts + 1200
        if in_session:
            return
        if await asyncio.to_thread(self.repo.get, "jobs_after_close") != last.isoformat():
            await self._rest()
            self.job = "Daily refresh"
            try:
                await after_close(self, last)
            finally:
                await asyncio.to_thread(self.repo.set, "jobs_after_close", last.isoformat())
                self.job = None

    async def _rest(self) -> None:
        """Stop everything that can go on later."""
        await self.history.pause()
        await self.coach.pause()
        await self.modes.pause()
        await self.day_news.pause()
        await self.wide.pause()
        await self.slow.pause()
        await self.nightly.pause()
        await self.chart_study.pause()

    async def _background(self, today: date) -> None:
        """Learning and past prices share a small server, so only one of them works at a time: first the two strategies,
        and then, only while the five-minute trades are on, the model behind the risk modes, the last months of prices,
        the coach, and with the time that is left the older days.
        None of it runs next to a test: together they can fill the memory of the server and stop the engine."""
        if self.runs.busy():
            return
        if self.chart_study.active:  # minutes, not hours, so it comes first
            if self.chart_study.busy_time():
                await self.chart_study.pause()
            return
        if self.nightly.active:
            if self.nightly.busy_time():  # the choice of the evening needs the memory
                await self.nightly.pause()
            return
        if self.delay_s and await self.chart_study.due() and not self.runs.busy():
            await self._rest()
            self.chart_study.start()
            return
        if self.delay_s and await self.nightly.due() and not self.runs.busy():
            await self._rest()
            self._report_before = self.nightly.report()
            self.nightly.start()
            return
        if not self.five_minutes:
            if self.history.active or self.coach.active or self.modes.active or self.day_news.active or self.wide.active or self.slow.active:
                await self._rest()
            return
        if self.modes.active or self.day_news.active or self.wide.active or self.slow.active:
            return
        if self.modes.next and (said := await asyncio.to_thread(self._start_chosen)):
            self._say("modes", said, alert=True)
        if self.coach.active:
            if await asyncio.to_thread(self.coach.outdated):
                await self.coach.pause()
            return
        if await self.modes.due() and not self.runs.busy():
            await self.history.pause()
            self.modes.start()
            return
        if await self.day_news.due() and not self.runs.busy():  # minutes, not hours
            await self.history.pause()
            self.day_news.start()
            return
        if await self.slow.due() and not self.runs.busy():
            await self.history.pause()
            self.slow.start()
            return
        if await self.wide.due() and not self.runs.busy():
            await self.history.pause()
            self.wide.start()
            return
        if self.history.active and not self.history.older:
            return
        await self.history.keep_up(today)
        if self.history.active and not self.history.older:
            return
        if await self.coach.due() and not self.runs.busy():
            await self.history.pause()
            self.coach.start()
        else:
            await self.history.keep_up(today, older=True)

    def _start_chosen(self) -> str | None:
        """Switch to the mode that was chosen before the model was trained."""
        with self.changing:
            mode = self.modes.next
            if mode is None or self.mode == "live" or self.trial_running() or (r := self.modes.latest()) is None:
                return None
            try:
                self.modes.use(mode, r["version"], "engine", self.check_settings)
            except (ValueError, SettingsError) as e:
                self.modes.choose(None, "engine")
                return f"{NAMES[mode]} could not start: {e}"
            self.apply_settings()
            return f"{NAMES[mode]} is now in use in Mock, as you chose before the training."

    def _modes_done(self, result: dict[str, Any], version: int) -> None:
        self._say("modes", modes_in_words(result, self.modes.next is not None), alert=not result["why"])

    def _wide_done(self, result: dict[str, Any], _runs: int) -> None:
        if said := wide_in_words(result):
            self._say("wide", said)

    def _slow_done(self, result: dict[str, Any], _runs: int) -> None:
        self._say("slow", slow_in_words(result))

    def _nightly_done(self, _result: dict[str, Any], _runs: int) -> None:
        if said := plays_in_words(self._report_before, self.nightly.report()):
            self._say("plays", said, alert=True)

    def _start_with(self, money: float) -> None:
        """Once after the usual amount was changed, every pot of Mock starts again with it. What somebody sets later stays."""
        if self.repo.get(STARTS) == money:
            return
        if self.plays.pot["began"] != money:
            self.plays.set_money(money)
            self._plays_say("day", f"The money of the model was set to {money:,.0f} dollars. It starts again from there.", False)
        for k, b in self.charts.books.items():
            if b.state["began"] != money:
                b.set_money(money)
                self._plays_say(k, f"The money of {b.way.name.lower()} was set to {money:,.0f} dollars. It starts again from there.", False)
        self.repo.set("paper_money", money)  # of the older model
        self.repo.set(STARTS, money)

    def _plays_say(self, play: str, text: str, alert: bool) -> None:
        self._say(play, text, alert=alert)
        try:
            records.say(self.repo, self.now(), play, text)
        except Exception:  # it is only a note, and must not stop a trade
            log.exception("A note of Mock could not be kept")

    def _day_news_done(self, result: dict[str, Any], _runs: int) -> None:
        if said := news_in_words(result):
            self._say("day_news", said)

    def _coach_done(self, result: dict[str, Any], version: int) -> None:
        self._say("coach", in_words(result), alert=result["better"])

    def _refresh_profiles(self) -> None:
        from .jobs import refresh_profiles

        refresh_profiles(self.repo, self.store)

    def _maybe_stop(self, now: float) -> None:
        """On a server that bills by the hour, stop when there is nothing to do."""
        if self.viewers() or self.runs.busy() or self.job or self.history.active or self.coach.active or self.modes.active or self.day_news.active or self.wide.active or self.slow.active or self.nightly.active or self.chart_study.active:
            self.last_used = time.monotonic()
        today = ny_datetime(now).date()
        s = session(today) if is_trading_day(today) else None
        if s and self._feed_factory and s.open_ts - 3 * 3600 < now < s.close_ts + 1500 + (READY_S if self.delay_s else 0):
            return  # woken for today, or waiting for the after-close jobs and the learning
        if self.cfg.auto_stop and self.on_idle and time.monotonic() - self.last_used > IDLE_STOP_S:
            log.info("nothing to do; stopping")
            self.on_idle()

    # ------------------------------------------------------------------------------------------
    # Commands from the interface
    # ------------------------------------------------------------------------------------------

    # Except for the kill switch these use the database, so requests call them from a worker thread. What
    # the trading loop reads is then changed on the loop itself, between two seconds.

    def _on_loop(self, fn: Callable[[], T]) -> T:
        if self._loop is None or threading.get_ident() == self._loop_thread:
            return fn()

        async def run() -> T:
            return fn()

        return asyncio.run_coroutine_threadsafe(run(), self._loop).result(10)

    def kill(self, who: str) -> None:
        """Stop first: memory, then the broker. Writing it down comes last and can wait."""
        self.killed = True
        try:
            if self.trader:
                self.trader.kill()
        finally:
            self.kill_record(who)

    async def saved(self, wait_s: float = KILL_SAVE_S) -> bool:
        """Give the recorder a moment. It needs no thread of its own, because all of them may be stuck."""
        end = time.monotonic() + wait_s
        while self.recorder.waiting and time.monotonic() < end:
            await asyncio.sleep(0.05)
        return not self.recorder.waiting

    def kill_record(self, who: str) -> None:
        """Remember the kill switch across restarts. The recorder keeps trying until the database takes it."""
        self.killed = True
        self._kills += 1
        self.recorder.put(self.mode, "state", {"key": "killed", "value": True})
        self.recorder.put(self.mode, "audit", {"who": who, "action": "kill switch pressed", "detail": {"mode": self.mode}})

    def rearm(self, who: str) -> None:
        if not self.recorder.flush(KILL_SAVE_S):
            raise EngineError("The database does not answer, so trading stays stopped. Try again when it is back.")
        kills = self._kills
        # Also in the saved trading days, where a restart would find it again. The switch itself comes last.
        for mode in ("paper", "live"):
            if (saved := self.repo.get(f"journal:{mode}")) and saved.get("killed"):
                self.repo.set(f"journal:{mode}", {**saved, "killed": False})
        self.repo.set("killed", False)
        self.repo.audit(who, "kill switch released", {"mode": self.mode})

        def release() -> None:
            if self._kills != kills:
                self.kill_record(who)  # pressed again in the meantime: the newer press wins, also in the database
                raise EngineError("The kill switch was pressed again, so trading stays stopped.")
            self.killed = False
            if self.trader:
                self.trader.rearm()

        self._on_loop(release)

    def trial_running(self) -> bool:
        return bool((self.repo.get("trial") or {}).get("active"))

    @property
    def mode_name(self) -> str:
        """What the owner calls it: pretend money on live prices is Mock on screen, and paper in the records."""
        return "mock" if self.mode == "paper" else self.mode

    def check_unlocked(self) -> None:
        if self.mode == "paper" and self.trial_running():
            raise EngineError("Settings are locked while the mock trial runs. End the trial first; its days then start over.")

    def check_settings(self, doc: dict, confirm: str = "") -> dict:
        """Validate a settings change for the current mode."""
        self.check_unlocked()
        clean = validate(doc, self.mode)
        if self.mode == "live":
            _, old = self.repo.settings()
            newly = [s for s in stop_loss_off(clean) if s not in stop_loss_off(old)]
            if newly and confirm.strip().upper() != "NO STOP LOSS":
                raise EngineError(f"This turns off the stop loss for {', '.join(newly)}. Type NO STOP LOSS to confirm. The position limit is then halved.")
        return clean

    def use_five_minutes(self, on: bool, who: str) -> None:
        """Turn the five-minute trades of Mock on or off. Only while Mock runs on late prices; a broker's prices are for them alone."""
        if not self.delay_s:
            raise EngineError("With live prices from tastytrade the five-minute trades are always on.")
        if not on and self.trader and self.mode == "paper" and self.trader.trades:
            raise EngineError("There are open trades. Close them with the kill switch, or wait until they end.")
        self.repo.set("five_minutes", on)
        self.repo.audit(who, f"five-minute trades switched {'on' if on else 'off'}")

        def switch() -> None:
            self.five_minutes = on
            if not on and self.trader and self.mode == "paper":
                self._reload = True

        self._on_loop(switch)

    def apply_settings(self) -> None:
        """New trades use the new version at once; open trades keep theirs."""
        if self.trader is None:
            return
        sv, settings = self.repo.settings()
        iv, instructions = self.repo.instructions()
        rules = resolve_all(settings, instructions, self.trader.profiles)
        day = ny_datetime(self.now()).date() if self.day is None else self.day.day
        blocks = session_blocks(rules, self.repo.events(day, day), day)
        weights, _ = self.repo.active_weights()

        def apply() -> None:
            if self.trader:
                self.trader.use_rules(rules, blocks, (sv, iv))
                self.trader.weights = weights
            self.alerts.enabled = settings["all"]["phone_alerts"]["enabled"]
            self._alert_trades = bool(settings["all"]["phone_alerts"]["trades"])

        self._on_loop(apply)

    def request_mode(self, mode: str, confirm: str, who: str, check: Callable[[], None] = lambda: None) -> None:
        """`check` asks for the passkey once more, after everything else is in order."""
        if mode == self.mode:
            return
        if mode not in ("paper", "live"):
            raise EngineError("Choose mock or live.")
        if self.mode == "live" and self.trader is None and self._open_trades("live"):
            raise EngineError("The last saved state still has open trades, and the trading session is not running right now to close them. Try again when it runs.")
        if mode == "live":
            _, settings = self.repo.settings()
            if off := stop_loss_off(settings):
                raise EngineError(f"The stop loss is off for {', '.join(off)}. Turn it on in Capabilities before switching to real money.")
            if why := gates.live_allowed(self.repo):
                raise EngineError(f"Live trading is locked. {why}")
            validate(settings, "live")  # they were saved for pretend money, which allows more
            if not self.cfg.has_broker:
                raise EngineError("No tastytrade account is connected to the engine.")
            if confirm.strip().upper() != "TRADE REAL MONEY":
                raise EngineError("Type TRADE REAL MONEY to confirm.")
            check()

        def hold() -> None:
            if self.trader and self.trader.trades:
                raise EngineError("There are open trades. Close them before switching.")
            self._switching = True

        self._on_loop(hold)  # from here on nothing new is opened, however long the database takes
        try:
            if mode == "live":
                gates.finish_trial(self.repo)
                if not self.repo.get("live_cap"):
                    self.repo.set("live_cap", {"usd": gates.SMALL_LIVE_USD, "since": ny_today().isoformat()})
            self.repo.set("mode", mode)
            self.repo.audit(who, f"switched to {mode}")
            self._on_loop(lambda: self._switch(mode))
        finally:
            self._switching = False

    def _switch(self, mode: str) -> None:
        self.mode = mode
        self._reload = True

    def set_mode_now(self, mode: str, who: str, why: str = "") -> None:
        """The engine's own decision to go back to paper. It holds at once, and is saved as soon as possible."""
        self.recorder.put(self.mode, "state", {"key": "mode", "value": mode})
        self.recorder.put(self.mode, "audit", {"who": who, "action": f"switched to {mode}", "detail": {"why": why} if why else None})
        self._switch(mode)

    def scale_up(self, who: str) -> float:
        if why := gates.scale_up_blocked(self.repo, ny_today()):
            raise EngineError(why)
        cap = self.repo.get("live_cap")["usd"] * 2
        self.repo.set("live_cap", {"usd": cap, "since": ny_today().isoformat()})
        self.repo.audit(who, "position size doubled", {"new_limit": cap})
        if self.trader and self.mode == "live":
            self.trader.risk.position_cap_usd = cap
        return cap

    # ------------------------------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        now = self.now()
        today = ny_datetime(now).date()
        d = today if is_trading_day(today) and now < session(today).close_ts else next_trading_day(today)
        s = session(d)
        why = None
        if self.trader is None:
            if self.problem:
                why = self.problem
            elif self._feed_factory is None:
                why = "No prices of today. Mock needs Alpaca keys or a tastytrade account in the engine's secrets."
            elif not self.five_minutes and self.mode == "paper":
                why = "The five-minute trades are off."
            elif now < s.open_ts:
                why = "The market is closed."
        db_ok = self.recorder.ok
        try:
            self._known = self._from_records()
        except SQLAlchemyError:
            db_ok = False  # show what was known last, so the page can say what is wrong
        return {
            "mode": self.mode, "delay_s": self.delay_s, "running": self.trader is not None, "why_not": why, "job": self.job,
            "next_open": s.open_ts, "next_close": s.close_ts, "early_close": s.is_early_close, "now": int(now),
            "killed": self.killed, "five_minutes": self.five_minutes, "plays_today": self.plays_today(),
            "feed": {"connected": bool(self.feed and self.feed.connected), "delayed": bool(self.feed and self.feed.delayed),
                     "error": self.feed.error if self.feed else None},
            "connections": self.cfg.connections(), "db_ok": db_ok, "records_waiting": self.recorder.waiting,
            "speed": {"slowest_ms": round(self.slowest_ms, 1), "behind_s": self.behind}, "coach_waiting": self.coach.waiting,
            **self._known,
        }

    def plays_today(self) -> float | None:
        """What the chosen way of deciding made today."""
        if not self.plays.alpaca or self.mode != "paper":
            return None
        return self.plays.today() if self.brain == "model" else self.charts.books[self.brain].made_today()

    def _from_records(self) -> dict[str, Any]:
        _, info = self.repo.active_weights()
        _, settings = self.repo.settings()
        return {
            "trial": {k: v for k, v in (self.repo.get("trial") or {}).items() if k != "fees"},
            "weights": {"version": info["version"], "kind": (info["metrics"] or {}).get("kind", "fitted")},
            "live_cap": self.repo.get("live_cap"), **dict(zip(("trades_goal", "trades_limit"), limits(settings["all"]["trades_a_day"]), strict=True)), "stop_loss_off": stop_loss_off(settings),
            "not_as_tested": gates.differences(self.repo) if self.mode == "live" else [],
            "today": next(iter(self.repo.daily(self.mode, ny_today())), None),
        }

    def snapshot(self) -> dict[str, Any]:
        view = self.trader.view() if self.trader and self.trader.ts else None
        return {"t": "snapshot", "view": view, "px": {s: list(d) for s, d in self.px.items()}, "log": list(self.log)}

    def live_day(self) -> date | None:
        """Today, if live prices are arriving."""
        t = self.trader
        return t.session.day if t and t.silent_s < 10 and t.ts else None

    def live_profiles(self) -> dict[str, Profile]:
        return self.trader.profiles if self.trader else {}

    def catch_up(self, run_id: str) -> None:
        """Send a new follow run the part of today it missed, so its signals are ready."""
        rows: dict[int, dict[str, Sec]] = {}
        for sym, xs in self.buffer.items():
            for ts, x in xs:
                rows.setdefault(ts, {})[sym] = x
        for ts in sorted(rows):
            self.runs.frame(ts, rows[ts], warm=True, only=run_id)

    async def close(self) -> None:
        await self.history.pause()
        await self.coach.pause()
        await self.modes.pause()
        await self.day_news.pause()
        await self.wide.pause()
        await self.slow.pause()
        await self.nightly.pause()
        await self.chart_study.pause()
        for task in self._plays_tasks:
            task.cancel()
        await asyncio.gather(*self._plays_tasks, return_exceptions=True)
        await self.runs.stop_all()
        if self.day and self.buffer:
            await asyncio.to_thread(self._checkpoint, self.day)
        if self.tasty:
            with contextlib.suppress(Exception):
                await self.tasty.close()
        await asyncio.to_thread(self.recorder.close)
        await asyncio.to_thread(self.one_engine.release)


def _mid(x: Sec) -> float:
    return round((x.bid + x.ask) / 2, 3)


def _restore_sim(sim: SimBroker, journal: dict[str, Any]) -> None:
    """The pretend broker lives inside the engine, so after a restart it is rebuilt from the journal."""
    from .broker.sim import _Position
    from .model import BrokerEvent, Trade

    sim.cash = journal["day_start_equity"] + journal["realized"]
    for d in journal["trades"]:
        t = Trade.from_dict(d)
        for f in t.fills:
            sim.cash -= (t.side if f.leg == "entry" else -t.side) * f.price * f.qty + sum(f.fees.values())
        if t.open_qty:
            sim.pos[t.id] = _Position(t.id, t.symbol, t.side, t.open_qty, t.avg_entry, t.stop, t.target, journal["ts"])
        sim.log[t.id] = [BrokerEvent("fill", t.id, f.ts, f.leg, f.qty, f.price) for f in t.fills]


class _Prefixed:
    """The same R2 bucket under another folder."""

    def __init__(self, remote: Any, prefix: str):
        self.r, self.p = remote, prefix

    def put(self, path: Path, key: str) -> None:
        self.r.put(path, self.p + key)

    def get(self, key: str, path: Path) -> bool:
        return self.r.get(self.p + key, path)

    def keys(self, prefix: str) -> list[str]:
        return [k[len(self.p):] for k in self.r.keys(self.p + prefix)]

    def delete(self, keys: list[str]) -> None:
        self.r.delete([self.p + k for k in keys])

