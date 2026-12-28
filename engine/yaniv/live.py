"""Runs the trading day: Paper and Live sessions, and the daily and weekly jobs around them."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Protocol

from . import gates
from .broker.sim import SimBroker
from .broker.tastytrade import TastyBroker, TastyClient
from .capabilities import resolve_all, stop_loss_off, validate
from .clock import Session, is_trading_day, next_trading_day, ny_datetime, ny_today, session
from .config import Config
from .costs import FeeTable
from .feed.dxlink import DxLinkFeed
from .market.events import session_blocks
from .market.profiles import Profile
from .model import Sec
from .recorder import Recorder
from .risk import ALWAYS_ON
from .sources.alerts import Alerts
from .store.files import BarStore
from .store.repo import Repo
from .testlab.manager import RunManager
from .trader import Trader
from .universe import ALL_SYMBOLS

log = logging.getLogger(__name__)

EARLY_S = 600  # connect ten minutes before the open
CLOSE_DELAY_S = 0.15  # wait this long after a second ends for its last events
CHECKPOINT_S = 60
HISTORY = 1800
IDLE_STOP_S = 600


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
        self.tasty = TastyClient(cfg.tasty_secret, cfg.tasty_refresh) if cfg.has_broker else None
        self._feed_factory = feed_factory or (self._dxlink if self.tasty else None)
        self.mode: str = repo.get("mode", "paper")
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
        self._demote: str | None = None
        self._peak = 0.0
        self._drop = 0.0
        self._high = 0.0
        self._feed_was_silent = False
        self.viewers: Callable[[], int] = lambda: 0
        self.last_used = time.monotonic()
        self.on_idle: Callable[[], None] | None = None

    # ------------------------------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------------------------------

    async def run(self) -> None:
        self.repo.close_stale_runs()
        while True:
            try:
                now = self.now()
                today = ny_datetime(now).date()
                if is_trading_day(today):
                    s = session(today)
                    if s.open_ts - EARLY_S <= now < s.close_ts and self._feed_factory:
                        self.problem = None
                        await self._session(s)
                        continue
                await self._jobs(today, now)
                self._maybe_stop(now)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.exception("engine loop failed")
                self.problem = f"{type(e).__name__}: {e}"
                self._say("engine_error", f"The trading session could not run: {e}", alert=True)
                await asyncio.sleep(10)
            await asyncio.sleep(5)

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
            trader = self.trader = await asyncio.to_thread(self._make_trader, s, broker)
            await self._warm_up(trader, s)
            journal = await asyncio.to_thread(self.repo.get, f"journal:{self.mode}")
            trader.recover(journal)
            if self.repo.get("killed"):
                trader.killed, trader.halted = True, "kill switch"
            elif trader.killed:
                trader.rearm()  # released while the engine was down
            self._start_peak(trader)
            await self._seconds(trader, broker, s)
            if self._reload:
                await asyncio.to_thread(self._checkpoint, s)
                return
            await self._close_day(trader, broker, s)
        finally:
            for t in tasks:
                t.cancel()
            if not self._reload:
                self._feed_task.cancel()
                self.feed = None
            self.trader = None

    async def _open_broker(self, tasks: list[asyncio.Task]) -> SimBroker | TastyBroker:
        if self.mode == "live":
            if why := gates.live_allowed(self.repo):
                self.set_mode_now("paper", "engine")
                self._say("mode", f"Live trading is locked: {why}", alert=True)
            else:
                assert self.tasty is not None and self.feed is not None
                broker = TastyBroker(self.tasty, self.cfg.tasty_account, self.feed.quote)
                await broker.load()
                tasks.append(asyncio.create_task(broker.listen()))
                self.broker = broker
                return broker
        cash = float(self.repo.get("paper_money", 10_000.0))
        sim = SimBroker(FeeTable(self.repo.fees()), cash)
        journal = self.repo.get("journal:paper")
        if journal and self.day and journal.get("day") == self.day.day.isoformat():
            _restore_sim(sim, journal)
        self.broker = sim
        return sim

    def _make_trader(self, s: Session, broker: SimBroker | TastyBroker) -> Trader:
        sv, settings = self.repo.settings()
        iv, instructions = self.repo.instructions()
        rules = resolve_all(settings, instructions)
        weights, _ = self.repo.active_weights()
        _, profiles = self.repo.profiles()
        cap = None
        if self.mode == "live":
            cap = (self.repo.get("live_cap") or {"usd": gates.SMALL_LIVE_USD})["usd"]
        self.alerts.enabled = settings["all"]["phone_alerts"]["enabled"]
        self._alert_trades = bool(settings["all"]["phone_alerts"]["trades"])
        return Trader(session=s, broker=broker, rules=rules, profiles=profiles, weights=weights, fees=FeeTable(self.repo.fees()),
                      blocks=session_blocks(rules, self.repo.events(s.day, s.day), s.day), mode=self.mode, versions=(sv, iv),
                      position_cap_usd=cap, emit=self._emit)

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

    async def _seconds(self, trader: Trader, broker: SimBroker | TastyBroker, s: Session) -> None:
        """The once-a-second loop."""
        sec = max(int(self.now()), s.open_ts)
        saved = time.monotonic()
        while sec < s.close_ts and not self._reload:
            wait = sec + 1 + CLOSE_DELAY_S - self.now()
            if wait > 0:
                await asyncio.sleep(wait)
            t0 = time.perf_counter()
            assert self.feed is not None
            secs = self.feed.take(sec)
            self.step(trader, broker, sec, secs)
            self.slowest_ms = max(self.slowest_ms * 0.999, (time.perf_counter() - t0) * 1000)
            self.behind = max(0, int(self.now() - sec - 2))
            if time.monotonic() - saved > CHECKPOINT_S:
                saved = time.monotonic()
                asyncio.get_running_loop().run_in_executor(None, self._checkpoint, s)
            sec += 1
            if self.now() - sec > 5:
                await asyncio.sleep(0)  # let the feed and the interface breathe while catching up

    def step(self, trader: Trader, broker: SimBroker | TastyBroker, sec: int, secs: dict[str, Sec]) -> None:
        for sym, x in secs.items():
            self.buffer.setdefault(sym, []).append((sec, x))
            self.px.setdefault(sym, deque(maxlen=HISTORY)).append((sec, round((x.bid + x.ask) / 2, 3)))
        trader.db_ok = self.recorder.ok
        if isinstance(broker, SimBroker):
            broker.on_second(sec, secs)
        trader.on_second(sec, secs)
        self._watch(trader, sec)
        self.runs.frame(sec, secs)
        px = {k: [round((x.bid + x.ask) / 2, 3)] for k, x in secs.items() if k in trader.symbols}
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
            self._say("account_stop", f"{self._demote} Everything is being closed and the system returns to paper trading.", alert=True)
        if self._demote and not trader.trades:
            self.set_mode_now("paper", "engine", self._demote)

    def _start_peak(self, trader: Trader) -> None:
        eq = trader.day_start_equity
        self._high, self._drop, self._demote = eq, 0.0, None
        if self.mode == "live":
            saved = self.repo.get("live_peak") or {"peak": eq, "last": eq}
            # Money paid in or taken out moves the high-water mark with it
            self._peak = saved["peak"] + (eq - saved["last"])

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
            self.alerts.send(f"{self.mode.upper()} {r['symbol']}: {r['exit_text']}")

    def _say(self, kind: str, text: str, *, alert: bool = False, ts: float | None = None) -> None:
        m = {"t": "note", "r": {"ts": int(ts or self.now()), "kind": kind, "text": text, "alert": alert}}
        self.log.append(m)
        self.publish("live", m)
        if alert:
            log.warning("%s", text)
            self.alerts.send(f"{self.mode.upper()}: {text}")

    # ------------------------------------------------------------------------------------------
    # End of the day
    # ------------------------------------------------------------------------------------------

    def _checkpoint(self, s: Session, source: str = "tastytrade") -> None:
        for sym, rows in list(self.buffer.items()):
            self.live_store.write(s.day, sym, list(rows), source)

    async def _close_day(self, trader: Trader, broker: SimBroker | TastyBroker, s: Session) -> None:
        start = trader.day_start_equity
        if isinstance(broker, TastyBroker):
            await broker.settle()
            end = await broker.refresh_equity()
            self.repo.set("live_peak", {"peak": self._peak, "last": end})
        else:
            end = broker.equity()
            self.repo.set("paper_money", end)
        real = trader.closed
        self.repo.save_day(self.mode, s.day, start_equity=start, end_equity=end, net=round(sum(t["net"] for t in real), 2),
                           cost=round(sum(t["cost"] for t in real), 2), largest_drop=round(self._drop, 2), trades=len(real),
                           wins=sum(t["net"] > 0 for t in real), settings_version=trader.versions[0])
        await asyncio.to_thread(self._checkpoint, s)
        self.buffer, self.px = {}, {}
        self._say("day_end", f"The day is over: {sum(t['net'] for t in real):+,.2f} dollars after costs in {len(real)} trades.")

    async def _jobs(self, today: date, now: float) -> None:
        """Run whatever has not been done yet: after each close, and on Saturdays."""
        from .jobs import after_close, saturday

        last = today if is_trading_day(today) and now > session(today).close_ts + 1200 else None
        if last is None:
            d = today - timedelta(days=1)
            while not is_trading_day(d):
                d -= timedelta(days=1)
            last = d
        in_session = is_trading_day(today) and session(today).open_ts - 1800 < now < session(today).close_ts + 1200
        if in_session:
            return
        if self.repo.get("jobs_after_close") != last.isoformat():
            self.job = "Daily refresh"
            try:
                await after_close(self, last)
            finally:
                self.repo.set("jobs_after_close", last.isoformat())
                self.job = None
        _, settings = self.repo.settings()
        if today.weekday() == 5 and settings["all"]["weekly_retune"]["enabled"] and self.repo.get("jobs_saturday") != today.isoformat():
            self.job = "Weekly re-tuning"
            try:
                await saturday(self, int(settings["all"]["weekly_retune"]["train_days"]))
            finally:
                self.repo.set("jobs_saturday", today.isoformat())
                self.job = None

    def _maybe_stop(self, now: float) -> None:
        """On a server that bills by the hour, stop when there is nothing to do."""
        if self.viewers() or self.runs.active or self.job:
            self.last_used = time.monotonic()
        today = ny_datetime(now).date()
        s = session(today) if is_trading_day(today) else None
        if s and s.open_ts - 3 * 3600 < now < s.close_ts + 1500:
            return  # woken for today, or waiting for the after-close jobs
        if self.cfg.auto_stop and self.on_idle and time.monotonic() - self.last_used > IDLE_STOP_S:
            log.info("nothing to do; stopping")
            self.on_idle()

    # ------------------------------------------------------------------------------------------
    # Commands from the interface
    # ------------------------------------------------------------------------------------------

    def kill_record(self, who: str) -> None:
        """Remember the kill switch across restarts. The trader itself has already been stopped."""
        self.repo_safe(lambda: self.repo.set("killed", True))
        self.repo_safe(lambda: self.repo.audit(who, "kill switch pressed", {"mode": self.mode}))

    def rearm(self, who: str) -> None:
        self.repo.set("killed", False)
        if self.trader:
            self.trader.rearm()
        self.repo.audit(who, "kill switch released", {"mode": self.mode})

    def repo_safe(self, fn: Callable[[], None]) -> None:
        """The kill switch must work even when the database does not."""
        try:
            fn()
        except Exception as e:
            log.error("could not record it: %s", type(e).__name__)

    def trial_running(self) -> bool:
        return bool((self.repo.get("trial") or {}).get("active"))

    def check_unlocked(self) -> None:
        if self.mode == "paper" and self.trial_running():
            raise EngineError("Settings are locked while the paper trial runs. End the trial first; its days then start over.")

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

    def apply_settings(self) -> None:
        """New trades use the new version at once; open trades keep theirs."""
        if self.trader:
            sv, settings = self.repo.settings()
            iv, instructions = self.repo.instructions()
            rules = resolve_all(settings, instructions)
            day = self.trader.session.day
            self.trader.use_rules(rules, session_blocks(rules, self.repo.events(day, day), day), (sv, iv))
            self.alerts.enabled = settings["all"]["phone_alerts"]["enabled"]
            self._alert_trades = bool(settings["all"]["phone_alerts"]["trades"])

    def request_mode(self, mode: str, confirm: str, who: str) -> None:
        if mode == self.mode:
            return
        if mode not in ("paper", "live"):
            raise EngineError("Choose paper or live.")
        if self.trader and self.trader.trades:
            raise EngineError("There are open trades. Close them before switching.")
        if mode == "live":
            if why := gates.live_allowed(self.repo):
                raise EngineError(f"Live trading is locked. {why}")
            if not self.cfg.has_broker:
                raise EngineError("No tastytrade account is connected to the engine.")
            if confirm.strip().upper() != "TRADE REAL MONEY":
                raise EngineError("Type TRADE REAL MONEY to confirm.")
            if self.trial_running():
                self.repo.set("trial", {**self.repo.get("trial"), "active": False})
            if not self.repo.get("live_cap"):
                self.repo.set("live_cap", {"usd": gates.SMALL_LIVE_USD, "since": ny_today().isoformat()})
        self.set_mode_now(mode, who)

    def set_mode_now(self, mode: str, who: str, why: str = "") -> None:
        self.repo_safe(lambda: self.repo.set("mode", mode))
        self.repo_safe(lambda: self.repo.audit(who, f"switched to {mode}", {"why": why} if why else None))
        self.mode = mode
        self._reload = True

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
                why = "No live prices. Connect a tastytrade account to the engine to run Paper and Live."
            elif now < s.open_ts:
                why = "The market is closed."
        _, info = self.repo.active_weights()
        return {
            "mode": self.mode, "running": self.trader is not None, "why_not": why, "job": self.job,
            "next_open": s.open_ts, "next_close": s.close_ts, "early_close": s.is_early_close, "now": int(now),
            "killed": bool(self.repo.get("killed")), "trial": self.repo.get("trial"),
            "feed": {"connected": bool(self.feed and self.feed.connected), "delayed": bool(self.feed and self.feed.delayed),
                     "error": self.feed.error if self.feed else None},
            "connections": self.cfg.connections(), "db_ok": self.recorder.ok, "records_waiting": self.recorder.waiting,
            "speed": {"slowest_ms": round(self.slowest_ms, 1), "behind_s": self.behind},
            "weights": {"version": info["version"], "kind": (info["metrics"] or {}).get("kind", "fitted")},
            "live_cap": self.repo.get("live_cap"), "stop_loss_off": stop_loss_off(self.repo.settings()[1]),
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
        await self.runs.stop_all()
        if self.day and self.buffer:
            await asyncio.to_thread(self._checkpoint, self.day)
        if self.tasty:
            with contextlib.suppress(Exception):
                await self.tasty.close()
        await asyncio.to_thread(self.recorder.close)


def _restore_sim(sim: SimBroker, journal: dict[str, Any]) -> None:
    """The pretend broker lives inside the engine, so after a restart it is rebuilt from the journal."""
    from .broker.sim import _Position
    from .model import Trade

    sim.cash = journal["day_start_equity"] + journal["realized"]
    for d in journal["trades"]:
        t = Trade.from_dict(d)
        for f in t.fills:
            sim.cash -= (t.side if f.leg == "entry" else -t.side) * f.price * f.qty + sum(f.fees.values())
        if t.open_qty:
            sim.pos[t.id] = _Position(t.id, t.symbol, t.side, t.open_qty, t.avg_entry, t.stop, t.target, journal["ts"])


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

