"""The Test tab's own engine: the real Trader, the pretend broker, and buttons that break things.

A LabEngine never holds a real broker, so it cannot place a real order.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..broker.sim import SimBroker
from ..model import LONG, Sec
from ..risk import ALWAYS_ON
from ..strategy.setups import Candidate
from ..trader import FEED_LOST_S, Trader

DRILL_ROOM_S = 180  # time a drill may need before the day's last entry
PRACTICE = "practice"  # setup name of positions that drills open; left out of a run's results


class LabEngine:
    def __init__(self, make_trader: Callable[[SimBroker, Callable[[str, dict], None]], Trader], broker: SimBroker,
                 emit: Callable[[str, dict], None]):
        self._make = make_trader
        self._out = emit
        self.broker = broker
        self.queue: list[tuple[str, dict]] = []  # records waiting for the database
        self.saved: dict[str, Any] | None = None  # last journal that reached the "database"
        self.db_up = True
        self.feed_up = True
        self.crashed = False
        self.shock = 1.0
        self.practice_loss = 0.0  # made up by the daily-loss emergency
        self.drills: list[Drill] = []
        self.drill_results: list[dict[str, Any]] = []
        self.trader = make_trader(broker, self.emit)
        self.ts = 0
        self.secs: dict[str, Sec] = {}

    # The engine writes to the database in the background. When it is down, records wait here.
    def emit(self, kind: str, record: dict[str, Any]) -> None:
        if not self.db_up and kind != "note":
            self.queue.append((kind, record))
            return
        if kind == "journal":
            self.saved = record
        else:
            self._out(kind, record)

    def set_db(self, up: bool) -> None:
        self.db_up = up
        self.trader.db_ok = up
        if up:
            queued, self.queue = self.queue, []
            for k, r in queued:
                self.emit(k, r)

    def crash(self) -> None:
        self.crashed = True

    def restart(self) -> None:
        old = self.trader
        self.trader = self._make(self.broker, self.emit)
        self.trader.ts = self.ts
        # Bars of today are on disk, so signals are rebuilt before trading resumes
        self.trader.states = old.states
        self.trader.markets = old.markets
        self.trader.feed_ts = self.ts
        self.trader.db_ok = self.db_up
        self.trader.recover(self.saved)
        self.crashed = False

    def on_second(self, ts: int, secs: dict[str, Sec]) -> None:
        if self.shock != 1.0:
            secs = {k: _scaled(v, self.shock) for k, v in secs.items()}
        self.ts, self.secs = ts, secs
        self.broker.on_second(ts, secs)
        if self.crashed:
            self.trader.warm(ts, secs)  # stands in for bars that will be read back after the restart
        else:
            self.trader.on_second(ts, secs if self.feed_up else {})
        for d in list(self.drills):
            d.step()
            if d.result is not None:
                self.drills.remove(d)
                self.drill_results.append(d.result)
                self._out("drill", d.result)

    def start_drill(self, key: str) -> str | None:
        """Returns a sentence when the drill cannot start."""
        cls = DRILLS.get(key)
        if cls is None:
            return "Unknown drill."
        if self.drills:
            return "Another drill is still running."
        if self.trader.halted and key != "kill_switch":
            return f"Trading is stopped ({self.trader.halted}). Start a new test to practice again."
        if not self.secs:
            return "Wait until prices arrive."
        if self.ts >= self.trader.last_entry_ts - DRILL_ROOM_S:
            return "It is too close to the end of the day to practice this. Start a test on a full day and press it earlier."
        if len(self.trader.symbols) < cls.needs_stocks:
            return f"This practice needs at least {cls.needs_stocks} stocks. Start a new test with more stocks."
        self.drills.append(cls(self))
        self._out("note", {"ts": self.ts, "kind": "drill", "text": f"Drill started: {cls.label}.", "alert": False})
        return None

    def practice_entry(self, skip: tuple[str, ...] = (), *, everyone: bool = False) -> str | None:
        """Open one position on purpose, through the normal risk gate. Returns its trade ID."""
        t = self.trader
        for sym in t.symbols:
            st = t.states[sym]
            if sym in skip or st.sec is None or not st.usable or any(x.symbol == sym for x in t.trades.values()):
                continue
            before = set(t.trades)
            t._enter(Candidate(sym, PRACTICE, LONG, 0.0, "opened on purpose for a practice emergency"), 0.0, 2.3)
            new = set(t.trades) - before
            if new:
                return new.pop()
            if not everyone:
                continue
        return None


def _scaled(s: Sec, k: float) -> Sec:
    return Sec(s.o * k, s.h * k, s.l * k, s.c * k, s.v, s.n, s.bv, s.sv, s.pv * k,
               round(s.bid * k, 2), max(round(s.ask * k, 2), round(s.bid * k, 2) + 0.01), s.bsz, s.asz, s.ofi, s.age)


class Drill:
    """One practice emergency: it breaks something, watches, and says whether the engine coped."""

    key = label = expects = ""
    needs_position = True
    needs_stocks = 1
    timeout = 60

    def __init__(self, lab: LabEngine):
        self.lab = lab
        self.t0 = lab.ts
        self.began: int | None = None
        self.result: dict[str, Any] | None = None
        self.notes: list[str] = []

    @property
    def elapsed(self) -> int:
        return self.lab.ts - (self.began if self.began is not None else self.t0)

    def step(self) -> None:
        if self.began is None:
            if self.needs_position and not any(t.open_qty for t in self.lab.trader.trades.values()):
                if not self.lab.trader.trades and not self.lab.practice_entry() or self.lab.ts - self.t0 > 90:
                    self.finish(False, "Could not open a practice position, so the drill did not run.", ran=False)
                return
            self.began = self.lab.ts
            self.begin()
            return
        self.watch()
        if self.result is None and self.elapsed > self.timeout:
            self.finish(False, "The expected reaction did not happen in time.")

    def begin(self) -> None: ...
    def watch(self) -> None: ...

    def finish(self, ok: bool, text: str, ran: bool = True) -> None:
        self.result = {"ts": self.lab.ts, "key": self.key, "label": self.label, "passed": ok, "ran": ran,
                       "text": text, "seconds": self.elapsed}


class FeedLost(Drill):
    key, label = "feed_lost", "Lost price feed"
    expects = "New entries stop after 2 seconds. Open positions are closed after 10."

    def begin(self) -> None:
        self.lab.feed_up = False
        self.entries = self.lab.broker.sent
        self.closed_at: int | None = None
        self.refused = False

    def watch(self) -> None:
        if not self.lab.trader.trades and self.closed_at is None:
            self.closed_at = self.elapsed
            self.refused = self.lab.practice_entry() is None  # try to open one with no prices arriving
        if self.elapsed >= FEED_LOST_S + 6:
            self.lab.feed_up = True
            quiet = self.lab.broker.sent == self.entries and self.refused
            ok = quiet and self.closed_at is not None
            self.finish(ok, f"No new orders while prices were missing. Open positions were closed {self.closed_at} seconds after the feed went silent."
                        if ok else "A position stayed open or an order was sent without prices.")


class EngineCrash(Drill):
    key, label = "engine_crash", "Engine crash and restart"
    expects = "Stop orders keep resting at the broker. After the restart the engine reads its real positions first."

    def begin(self) -> None:
        self.before = {p.symbol: p.stop for p in self.lab.broker.positions()}
        self.lab.crash()

    def watch(self) -> None:
        if self.lab.crashed:
            held = self.lab.broker.positions()
            if any(p.stop is None for p in held if self.before.get(p.symbol) is not None):
                self.lab.restart()
                self.finish(False, "A position lost its stop order while the engine was down.")
            elif self.elapsed >= 8:
                self.lab.restart()
        elif self.elapsed >= 10:
            broker = {p.symbol: p.qty for p in self.lab.broker.positions()}
            engine = {t.symbol: t.open_qty for t in self.lab.trader.trades.values() if t.open_qty}
            ok = broker == engine
            what = ", ".join(f"{q} {s}" for s, q in broker.items()) or "no open positions; the stop or target had already closed them"
            self.finish(ok, f"The engine was down for 8 seconds with stops resting at the broker, then picked up from the broker's records: {what}."
                        if ok else f"After the restart the engine shows {engine} but the broker holds {broker}.")


class PriceDrop(Drill):
    key, label = "price_drop", "Sudden 3% price drop"
    expects = "Stops close every long position. The fill is worse than the stop price, because the price jumped past it."

    def begin(self) -> None:
        self.stops = {t.id: (t.symbol, t.stop, t.open_qty) for t in self.lab.trader.trades.values() if t.open_qty and t.side == LONG}
        self.lab.shock *= 0.97

    def watch(self) -> None:
        still = [i for i in self.stops if i in self.lab.trader.trades]
        if not still:
            done = [r for r in self.lab.trader.closed if r["id"] in self.stops]
            worst = max((r["stop"] - r["exit_price"]) / r["stop"] * 100 for r in done)
            loss = sum(r["net"] for r in done)
            self.finish(True, f"{'The long position was' if len(done) == 1 else f'All {len(done)} long positions were'} closed, up to {worst:.1f}% below the "
                              f"stop price. {'Loss' if loss < 0 else 'Profit'}: ${abs(loss):,.2f}.")


class DailyLoss(Drill):
    key, label = "daily_loss", "Daily loss limit"
    expects = "Everything closes and nothing new opens until tomorrow."

    def begin(self) -> None:
        t = self.lab.trader
        gap = t.day_pnl() + ALWAYS_ON.daily_loss_pct / 100 * t.day_start_equity + 0.01
        t.realized -= gap
        self.lab.broker.cash -= gap
        self.lab.practice_loss += gap

    def watch(self) -> None:
        t = self.lab.trader
        if t.halted == "daily loss limit reached" and not t.trades and not self.lab.broker.positions():
            sent = self.lab.broker.sent
            refused = self.lab.practice_entry() is None and self.lab.broker.sent == sent
            self.finish(refused, "All positions were closed and a new order was refused. Trading is over for this day."
                        if refused else "A new order was accepted after the limit.")


class NoReply(Drill):
    key, label = "no_reply", "An order gets no reply"
    expects = "The order is looked up by its unique ID and never sent twice."
    needs_position = False

    def begin(self) -> None:
        self.lab.broker.mute = True
        self.id = self.lab.practice_entry()
        if self.id is None:
            self.lab.broker.mute = False
            self.finish(False, "Could not place a practice order, so the drill did not run.", ran=False)

    def watch(self) -> None:
        if self.elapsed < 12:
            return
        self.lab.broker.mute = False
        self.lab.broker.lookup(self.id)
        t = self.lab.trader.trades.get(self.id)
        looked = self.lab.trader._events_seen["lookup"] > 0
        once = self.lab.broker.received[self.id] == 1  # the strategy may trade meanwhile; that is another ID
        held = sum(p.qty for p in self.lab.broker.positions() if p.trade_id == self.id)
        known = t.open_qty if t else 0
        ok = looked and once and held == known
        self.finish(ok, "The order was found by its ID, sent exactly once, and the engine's share count matches the broker's."
                    if ok else f"Looked up: {looked}. Sent once: {once}. Broker holds {held}, engine shows {known}.")


class DatabaseDown(Drill):
    key, label = "database_down", "Database is down"
    expects = "Open trades are finished, records are queued, and nothing new opens."

    def begin(self) -> None:
        self.sent = self.lab.broker.sent
        self.lab.set_db(False)
        self.lab.trader._note("database_down", "The database is not answering. Finishing open trades and opening nothing new.")

    def watch(self) -> None:
        t = self.lab.trader
        if self.elapsed == 5:
            for x in list(t.trades.values()):
                if x.open_qty and not x.exit_sent_ts:
                    t._exit(x, "practice emergency")
        if self.elapsed >= 15:
            queued = len(self.lab.queue)
            quiet = self.lab.practice_entry() is None and self.lab.broker.sent == self.sent
            ok = quiet and queued > 0 and not t.trades
            self.lab.set_db(True)
            ok = ok and not self.lab.queue
            self.finish(ok, f"The open trade was finished, no new order was sent, and {queued} records were kept and saved once the database returned."
                        if ok else f"New orders blocked: {quiet}. Records queued: {queued}. Trades still open: {len(t.trades)}.")


class PositionLimits(Drill):
    key, label = "position_limits", "Position limits"
    expects = "A fourth position is refused, and so is a trade above the daily limit. Needs at least three stocks."
    needs_position = False
    needs_stocks = ALWAYS_ON.max_open_positions

    def begin(self) -> None:
        self.used: list[str] = []

    def watch(self) -> None:
        t = self.lab.trader
        if self.elapsed > 40 and len(t.trades) < ALWAYS_ON.max_open_positions:
            self.finish(False, "Could not fill three positions, so the drill did not run.", ran=False)
            return
        if len(t.trades) < ALWAYS_ON.max_open_positions:
            self.lab.practice_entry()
            return
        sent = self.lab.broker.sent
        fourth = self.lab.practice_entry(everyone=True)
        biggest = max(x.notional() / t.equity() * 100 for x in t.trades.values())
        keep, t.entries_today = t.entries_today, t.trades_limit
        v = t.risk.approve(ts=t.ts, price=100, price_age=0, stop_dist=0.2, cost_per_share=0.02, equity=t.equity(),
                           day_start_equity=t.day_start_equity, day_pnl=0, open_positions=0, exposure=0,
                           trades_today=t.entries_today, group_open=0, group_limit=None, risk_pct=0.1, size_pct=100,
                           leverage=1, stop_on=True, most_trades=t.trades_limit)
        t.entries_today = keep
        ok = fourth is None and self.lab.broker.sent == sent and v.qty == 0 and biggest <= ALWAYS_ON.max_position_pct + 0.1
        t._close_all("practice emergency")
        self.finish(ok, f"Three positions were open, the largest {biggest:.1f}% of the account. A fourth position was refused, and so was trade {t.trades_limit + 1} of the day."
                    if ok else f"Fourth position refused: {fourth is None}. One trade too many refused: {v.qty == 0}. Largest position {biggest:.1f}%.")


class SanityChecks(Drill):
    key, label = "sanity_checks", "Bad orders"
    expects = "Orders on an old price, with an odd size, too large, or too many in a minute are refused."
    needs_position = False

    def begin(self) -> None:
        from ..risk import RiskGate

        gate, eq, ts = RiskGate(), self.lab.trader.equity(), self.lab.ts
        ok = dict(ts=ts, qty=5, price=100.0, price_age=0, equity=eq)
        tries = {
            "old price": gate.sanity(**{**ok, "price_age": 3}),
            "odd size": gate.sanity(**{**ok, "qty": 1.5}),
            "zero shares": gate.sanity(**{**ok, "qty": 0}),
            "too large": gate.sanity(**{**ok, "qty": int(eq * 0.26 // 100) + 1}),
        }
        good = gate.sanity(**ok)
        for _ in range(ALWAYS_ON.max_orders_per_minute):
            gate.count_order(ts)
        tries["too many"] = gate.sanity(**ok)
        passed = [k for k, why in tries.items() if why is None]
        self.finish(not passed and good is None, f"All {len(tries)} bad orders were refused and a normal one was allowed."
                    if not passed else f"These bad orders got through: {', '.join(passed)}.")


class KillSwitch(Drill):
    key, label = "kill_switch", "Kill switch"
    expects = "One press closes everything, cancels all orders, and trading stays off."

    def begin(self) -> None:
        self.lab.trader.kill()

    def watch(self) -> None:
        if self.lab.broker.positions() or self.lab.trader.trades:
            return
        sent = self.lab.broker.sent
        refused = self.lab.practice_entry() is None and self.lab.broker.sent == sent
        self.finish(refused, f"Everything was closed within {self.elapsed} second{'' if self.elapsed == 1 else 's'} and a new order was refused.")
        self.lab.trader.rearm()


DRILLS: dict[str, type[Drill]] = {
    d.key: d for d in (FeedLost, EngineCrash, PriceDrop, DailyLoss, NoReply, DatabaseDown, PositionLimits,
                       SanityChecks, KillSwitch)
}


def describe_drills() -> list[dict[str, str]]:
    return [{"key": d.key, "label": d.label, "expects": d.expects} for d in DRILLS.values()]
