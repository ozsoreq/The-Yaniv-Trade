"""The trading engine's core: what happens every second.

One `Trader` runs one session. It is plain synchronous code with no clock, network or database of
its own, so exactly the same object runs in history tests, in the Test tab, in Paper and in Live.

    driver, each second:  broker.on_second(...)   (pretend broker only)
                          trader.on_second(ts, secs)
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from .broker.base import Broker
from .capabilities import Rules, quiet
from .clock import Session, iso_utc
from .costs import FeeTable
from .market.events import Window, active_block
from .market.profiles import Profile
from .market.regime import UNKNOWN, WILD, MarketMode
from .market.signals import SymbolState
from .model import LONG, BrokerEvent, BrokerPosition, EntryOrder, Fill, Sec, Trade
from .pace import EASES, Pace, eased, hours, limits, raised
from .risk import ALWAYS_ON, RiskGate
from .strategy.model import Weights, inputs
from .strategy.setups import WARMUP_S, Candidate, find, instruction_veto
from .universe import GUIDES, SETUP_LABELS, STOCKS

FEED_SILENT_S = 2
FEED_LOST_S = 10
ENTRY_TIMEOUT_S = 3
REPLY_TIMEOUT_S = 2
EXIT_RETRY_S = 5
STOP_BACKUP_S = 3
MAX_LOOKUPS = 5
DECISION_REPEAT_S = 10

Emit = Callable[[str, dict[str, Any]], None]


def _nothing(kind: str, record: dict[str, Any]) -> None:
    pass


class Trader:
    def __init__(
        self,
        *,
        session: Session,
        broker: Broker,
        rules: dict[str, Rules],
        profiles: dict[str, Profile],
        weights: Weights,
        fees: FeeTable,
        blocks: dict[str, list[Window]] | None = None,
        symbols: tuple[str, ...] | None = None,
        mode: str = "test",
        versions: tuple[int, int] = (0, 0),
        position_cap_usd: float | None = None,
        emit: Emit = _nothing,
        id_factory: Callable[[], str] | None = None,
    ):
        self.session = session
        self.broker = broker
        self.fees = fees  # what is really paid, and doubled in the doubled-cost test
        self.plan_fees = fees.normal()  # what decisions assume, so that test makes the same trades
        self.weights = weights
        self.mode = mode
        self.versions = versions
        self.emit = emit
        self.blocks = blocks or {}
        self.profiles = profiles
        self.symbols = tuple(symbols or STOCKS)
        self.risk = RiskGate(live=mode == "live", position_cap_usd=position_cap_usd)
        self._new_id = id_factory or (lambda: uuid.uuid4().hex[:16])

        self.rules = rules
        self.next_rules: dict[str, Rules] | None = None
        extended = any(rules[s].on("extended_hours") for s in self.symbols)
        self.start_ts = session.open_ts - 5400 if extended else session.open_ts
        self.end_ts = session.close_ts + 7200 if extended else session.close_ts
        offset = session.open_ts - self.start_ts
        self.states = {
            s: SymbolState(s, profiles.get(s), offset=offset, window=_window(rules[s]) if s in rules else 300)
            for s in (*STOCKS, *GUIDES)
        }
        self.markets = markets(rules)
        self._use_pace()

        self.ts = 0
        self.feed_ts = 0  # last second in which any price arrived
        self.trades: dict[str, Trade] = {}  # open or pending
        self.trade_rules: dict[str, Rules] = {}
        self.closed: list[dict[str, Any]] = []
        self.day_start_equity = broker.equity()
        self.entries_today = 0
        self.last_entry = 0  # when the last trade opened, or when trading began today
        self.realized = 0.0
        self.loss_streak: Counter[str] = Counter()
        self.paused_until: dict[str, int] = {}
        self.foreign: dict[str, str] = {}  # stocks with shares we did not buy
        self.stopped: str | None = None  # why trading is over for the day; only a new day clears it
        self.killed = False  # the kill switch; only the user clears it
        self.db_ok = True
        self.hold: str | None = None  # why nothing new may open for the moment, set by the driver
        self.status: dict[str, str] = {}  # why each stock is not being traded now
        self.skipped: Counter[str] = Counter()
        self._said: dict[tuple[str, str], int] = {}
        self._feed_alerted = False
        self._events_seen: Counter[str] = Counter()  # what the safety limits did, for the drills

    # ------------------------------------------------------------------------------------------
    # The loop
    # ------------------------------------------------------------------------------------------

    def warm(self, ts: int, secs: dict[str, Sec]) -> None:
        """Take in a second that has already passed: signals are updated, nothing is traded."""
        self.ts = ts
        if secs:
            self.feed_ts = ts
        self._update_signals(ts, secs)
        self._update_market()

    def on_second(self, ts: int, secs: dict[str, Sec]) -> None:
        self.ts = ts
        self.last_entry = self.last_entry or ts
        # 1. Update bars and signals
        if secs:
            self.feed_ts = ts
            if self._feed_alerted:
                self._feed_alerted = False
                self._note("feed_back", "Prices are arriving again.")
        elif not self.feed_ts:
            self.feed_ts = ts
        self._update_signals(ts, secs)

        # 2. Classify the market
        self._update_market()

        # Hear from the broker, then look after what is open before considering anything new
        self.hear()
        self._check_limits()
        for t in list(self.trades.values()):
            self._manage(t)
        if self.next_rules is not None:
            self.rules, self.next_rules = self.next_rules, None
            self.markets = markets(self.rules, self.markets)
            self._use_pace()
            for sym, r in self.rules.items():
                self.states[sym].set_window(_window(r))
        if secs:
            self._consider_entries()

    def _update_signals(self, ts: int, secs: dict[str, Sec]) -> None:
        i = ts - self.start_ts
        for sym, sec in secs.items():
            st = self.states.get(sym)
            if st is None:
                continue
            st.update(i, sec)
            if st.usable:
                st.compute()
        for sym, st in self.states.items():
            rules = self.rules.get(sym)
            if rules is not None and st.usable and st.i >= 0:
                guide = self.states[rules.guide]
                if guide.usable and guide.i >= 0:
                    st.sig.vs_market_60s_bps = st.sig.momentum_60s_bps - guide.sig.momentum_60s_bps

    def _update_market(self) -> None:
        for m in self.markets.values():
            m.update(self.states, self.ts - self.start_ts)

    @property
    def market(self) -> MarketMode:
        """The market as the first stock sees it, for the interface."""
        return self.markets[market_key(self.rules[self.symbols[0]])]

    def market_mode(self, symbol: str) -> str:
        return self.markets[market_key(self.rules[symbol])].mode

    # ------------------------------------------------------------------------------------------
    # Limits that apply to everything
    # ------------------------------------------------------------------------------------------

    @property
    def halted(self) -> str | None:
        """Why nothing trades, or None."""
        return "kill switch" if self.killed else self.stopped

    @property
    def silent_s(self) -> int:
        return self.ts - self.feed_ts if self.feed_ts else 0

    def unrealized(self) -> float:
        total = 0.0
        for t in self.trades.values():
            s = self.states[t.symbol].sec
            if s is not None:
                total += t.unrealized(s.bid, s.ask)
        return total

    def day_pnl(self) -> float:
        """Today's profit after costs, open positions included."""
        return self.realized + sum(t.net() for t in self.trades.values()) + self.unrealized()

    def equity(self) -> float:
        return self.day_start_equity + self.day_pnl()

    def _check_limits(self) -> None:
        if self.silent_s >= FEED_LOST_S and self.trades:
            if not self._feed_alerted:
                self._feed_alerted = True
                self._note("feed_lost", f"No prices for {self.silent_s} seconds. Closing open positions.", alert=True)
            self._close_all("price feed lost")
        if not self.stopped:  # also while the kill switch is on, so that releasing it cannot skip this
            limit = ALWAYS_ON.daily_loss_pct / 100 * self.day_start_equity
            if self.day_pnl() <= -limit:
                self.stopped = "daily loss limit reached"
                self._note("daily_loss", f"Down ${-self.day_pnl():,.2f} today. Everything is being closed and trading stops until tomorrow.", alert=True)
        if self.halted:
            self._close_all(self.halted)

    def kill(self) -> None:
        """The kill switch: close everything, cancel all orders, stay stopped."""
        self.killed = True
        self._note("kill", "Kill switch pressed. Everything is being closed and all orders cancelled.", alert=True)
        self.broker.cancel_all()
        self._close_all("kill switch")
        self._journal()

    def rearm(self) -> None:
        if self.killed:
            self.killed = False
            self._note("rearm", "The kill switch was released." + (f" Trading stays off for today: {self.stopped}." if self.stopped else ""))
            self._journal()

    def stop_trading(self, why: str) -> None:
        self.stopped = why
        self._close_all(why)
        self._journal()

    def close_out(self, why: str) -> None:
        """Pretend money only: the day or the test is over, so book whatever is still open now."""
        for t in self.trades.values():
            if t.open_qty:
                t.exit_reason = why
                self._note("not_closed", f"{t.symbol} was still open. It is booked at its last price: {why}.")
        self.broker.close_out()
        self.hear()

    def use_rules(self, rules: dict[str, Rules], blocks: dict[str, list[Window]], versions: tuple[int, int]) -> None:
        """New settings apply to new trades at once. Open trades keep the rules they started with."""
        self.next_rules, self.blocks, self.versions = rules, blocks, versions

    def _close_all(self, why: str) -> None:
        for t in self.trades.values():
            if not t.entry_done and not t.cancel_sent:
                self._cancel(t)
            if t.open_qty and not t.exit_sent_ts:
                self._exit(t, why)

    # ------------------------------------------------------------------------------------------
    # Broker events
    # ------------------------------------------------------------------------------------------

    def hear(self) -> None:
        """Take in everything the broker reported."""
        for e in self.broker.drain():
            self._on_broker_event(e)

    def _on_broker_event(self, e: BrokerEvent) -> None:
        t = self.trades.get(e.trade_id)
        if e.kind == "error":
            self._note("broker_error", e.info, alert=True)
            return
        if t is None:
            return
        if e.kind == "ack":
            t.acked = True
        elif e.kind == "lookup":
            t.acked = t.acked or e.info == "found"
            if e.info == "unknown" and t.lookups >= 2 and not t.filled:
                # The broker never received it. It is dropped, not resent.
                t.entry_done = True
                self._note("order_dropped", f"The broker has no record of the {t.symbol} order. It was dropped, not resent.")
            if t.missing and t.open_qty:
                self._book_unknown(t, t.open_qty)
        elif e.kind == "reject":
            t.acked = t.entry_done = True
            self._note("rejected", f"The broker refused the {t.symbol} order: {e.info}", alert=True)
        elif e.kind == "done":
            t.acked = t.entry_done = True
        elif e.kind == "fill":
            self._on_fill(t, e)
        if t.done:
            self._finish(t)

    def _on_fill(self, t: Trade, e: BrokerEvent) -> None:
        t.acked = True
        buying = (t.side == LONG) == (e.leg == "entry")
        mid = (e.bid + e.ask) / 2 if e.ask else e.price
        touch = (e.ask if buying else e.bid) if e.ask else e.price
        first = not any(f.leg == e.leg for f in t.fills)
        fees = self.fees.side_fees(e.price, e.qty, not buying, first)
        t.fills.append(Fill(e.ts, e.leg, e.qty, e.price, mid, touch, fees))
        if e.leg == "entry":
            t.avg_entry = (t.avg_entry * t.filled + e.price * e.qty) / (t.filled + e.qty)
            t.filled += e.qty
            if not t.entry_ts:
                t.entry_ts = e.ts
                t.best = e.price
                self.entries_today += 1
                self.last_entry = e.ts
            if t.filled >= t.qty:
                t.entry_done = True
            if t.exit_sent_ts and not self.halted:
                t.exit_sent_ts = 0
            elif self.halted:
                self._exit(t, self.halted)
        else:
            t.closed += e.qty
            t.exit_ts = e.ts
            if e.leg == "stop":
                t.exit_reason = t.stop_kind
            elif e.leg == "target":
                t.exit_reason = "profit target"
        self.emit("fill", {"trade_id": t.id, "symbol": t.symbol, "ts": e.ts, "leg": e.leg, "qty": e.qty,
                           "price": e.price, "mid": mid, "touch": touch, "fees": fees, "buy": buying})
        self._journal()

    def _rules_of(self, t: Trade) -> Rules:
        """The rules a trade was opened with. A settings change never alters an open trade."""
        return self.trade_rules.get(t.id) or self.rules[t.symbol]

    def _finish(self, t: Trade) -> None:
        del self.trades[t.id]
        self.emit("order", {"trade_id": t.id, "symbol": t.symbol, "ts": self.ts, "status": "closed" if t.filled else "not filled"})
        if not t.filled:
            self.trade_rules.pop(t.id, None)
            self.skipped["order was not filled within 3 seconds"] += 1
            self._journal()
            return
        r = t.result()
        r["exit_text"] = self._exit_sentence(t, r)
        self.closed.append(r)
        self.realized += r["net"]
        rules = self._rules_of(t)
        if r["net"] < 0:
            self.loss_streak[t.symbol] += 1
            if rules.on("losing_streak") and self.loss_streak[t.symbol] >= rules.get("losing_streak", "losses"):
                minutes = rules.get("losing_streak", "minutes")
                self.paused_until[t.symbol] = self.ts + int(minutes * 60)
                self.loss_streak[t.symbol] = 0
                self._note("streak", f"{t.symbol} is paused for {minutes:g} minutes after losses in a row.", alert=True)
        else:
            self.loss_streak[t.symbol] = 0
        self.trade_rules.pop(t.id, None)
        self.emit("trade", r)
        self._journal()

    @staticmethod
    def _exit_sentence(t: Trade, r: dict) -> str:
        held = max(0, r["exit_ts"] - r["entry_ts"])
        verb = "Sold" if t.side == LONG else "Bought back"
        sign = "+" if r["net"] >= 0 else "−"
        return f"{verb} after {held // 60}m {held % 60:02d}s ({t.exit_reason}): {sign}${abs(r['net']):.2f} after costs."

    # ------------------------------------------------------------------------------------------
    # Open positions
    # ------------------------------------------------------------------------------------------

    def _cancel(self, t: Trade) -> None:
        t.cancel_sent = self.ts
        self.broker.cancel_entry(t.id)

    def _exit(self, t: Trade, why: str, qty: int | None = None) -> None:
        qty = qty or t.open_qty
        t.exit_sent_ts = self.ts
        if qty == t.open_qty:
            t.exit_reason = why
        self.risk.count_order(self.ts)
        self.broker.exit_market(t.id, qty)

    def _manage(self, t: Trade) -> None:
        # Unanswered orders are looked up by ID and never resent
        waited = self.ts - t.submitted_ts
        if not t.acked and waited >= REPLY_TIMEOUT_S * (t.lookups + 1) and t.lookups < MAX_LOOKUPS:
            t.lookups += 1
            self._note("lookup", f"No reply for the {t.symbol} order. Looking it up by its ID.", alert=t.lookups == 1)
            self.broker.lookup(t.id)
        if not t.entry_done:
            if waited >= ENTRY_TIMEOUT_S and not t.cancel_sent:
                self._cancel(t)
            elif t.cancel_sent and self.ts - t.cancel_sent >= EXIT_RETRY_S:
                self._cancel(t)
                self.broker.lookup(t.id)
        if not t.open_qty:
            return
        if t.exit_sent_ts:
            # An exit that has not filled is asked for again; it can only ever close what is open.
            # That does not wait for prices: a closing order that got no answer matters most when they are gone.
            if self.ts - t.exit_sent_ts >= EXIT_RETRY_S:
                self._exit(t, t.exit_reason or "exit", t.open_qty)
            return

        s = self.states[t.symbol].sec
        if s is None:
            return
        rules = self._rules_of(t)
        bid = s.bid if t.side == LONG else s.ask
        gain = (bid - t.avg_entry) * t.side
        t.best = max(t.best, bid) if t.side == LONG else min(t.best, bid)

        # The stop rests at the broker. If price is clearly past it and we still hold, close it ourselves.
        t.past_stop_s = t.past_stop_s + 1 if t.stop is not None and self.silent_s == 0 and (bid - t.stop) * t.side <= 0 else 0
        if t.past_stop_s >= STOP_BACKUP_S:
            self._note("stop_backup", f"The {t.symbol} stop did not fill at the broker. Closing it directly.", alert=True)
            self._exit(t, "stop loss")
            return
        if self.ts >= self._flatten_ts(rules):
            self._exit(t, "end of day")
            return
        if rules.on("time_limit") and self.ts - t.entry_ts >= rules.get("time_limit", "seconds"):
            self._exit(t, "time limit")
            return
        if rules.on("flow_exit") and self.silent_s == 0:
            g = self.states[t.symbol].sig
            t.against_s = t.against_s + 1 if -t.side * g.flow_10s >= rules.get("flow_exit", "strength") else 0
            if t.against_s >= rules.get("flow_exit", "seconds"):
                self._exit(t, "flow reversal")
                return

        partial = rules.on("partial_profit")
        if partial and not t.partial_done and gain >= t.stop_dist * rules.get("profit_target", "stop_mult"):
            t.partial_done = True
            qty = int(t.open_qty * rules.get("partial_profit", "pct") / 100)
            if qty >= t.open_qty or qty < 1:
                self._exit(t, "profit target")
            else:
                self.broker.exit_market(t.id, qty)
                self.risk.count_order(self.ts)
                self._note("partial", f"Sold {qty} of {t.open_qty} {t.symbol} at the target. The rest keeps running.")
        if t.stop is None:
            return
        new, kind = t.stop, t.stop_kind
        if rules.on("break_even_stop") and gain >= t.stop_dist * rules.get("break_even_stop", "trigger_mult"):
            cost = t.cost_bps / 1e4 * t.avg_entry
            even = t.avg_entry + t.side * cost
            if (even - new) * t.side > 0:
                new, kind = even, "break-even stop"
        if rules.on("trailing_stop"):
            d = rules.get("trailing_stop", "distance_bps") / 1e4 * t.best
            trail = t.best - t.side * d
            # Move in steps of at least 1 bp so the broker is not flooded with changes
            if (trail - new) * t.side >= t.avg_entry * 1e-4:
                new, kind = trail, "trailing stop"
        new = round(new, 2)
        if (new - t.stop) * t.side > 0 and (bid - new) * t.side > 0:
            t.stop, t.stop_kind = new, kind
            self.broker.amend_stop(t.id, new)
            self.emit("order", {"trade_id": t.id, "symbol": t.symbol, "ts": self.ts, "status": "stop moved", "stop": new})
            self._journal()

    def _flatten_ts(self, rules: Rules) -> int:
        if rules.on("extended_hours"):
            return self.end_ts - 600
        if not rules.on("close_eod"):
            return self.session.close_ts - 60
        # Keep the same distance from the close on days that end early
        before_close = 57600 - rules.caps["close_eod"]["_at"]
        return self.session.close_ts - before_close

    # ------------------------------------------------------------------------------------------
    # Entries
    # ------------------------------------------------------------------------------------------

    def _use_pace(self) -> None:
        """Read from the rules how many trades there should be today, and when."""
        least, self.trades_limit = limits(self.rules[self.symbols[0]].caps["trades_a_day"])  # the same for every stock
        spans = [x for s in self.symbols if (r := self.rules[s]).active
                 for x in hours(r, self.session, (self.start_ts if r.on("extended_hours") else self.session.open_ts) + WARMUP_S, self._flatten_ts(r) - 60)]
        self.pace = Pace(spans, 0 if self.mode == "live" else least, self.trades_limit)  # real money never trades only to reach a number
        self.loose = {s: self.rules[s].loose() for s in self.symbols}

    @property
    def last_entry_ts(self) -> int:
        """After this second no stock may open a new trade today."""
        return max(self._flatten_ts(self.rules[s]) for s in self.symbols) - 60

    def _blocked(self, sym: str, st: SymbolState, rules: Rules) -> str:
        """Why this stock cannot be entered right now, or an empty string."""
        ts, ny = self.ts, self.session.ny_seconds(self.ts)
        if self.halted:
            return self.halted
        if why := self._waiting():
            return why
        if self.entries_today >= self.trades_limit:
            return f"all {self.trades_limit} trades of today are made"
        if not rules.active:
            return "switched off"
        if sym not in self.weights.symbols:
            return "new here: the model has not been trained on it yet"
        if sym in self.foreign:
            return self.foreign[sym]
        if not st.usable:
            return "no behavior profile yet (needs 5 earlier days)"
        regular = self.session.open_ts <= ts < self.session.close_ts
        if not regular and not rules.on("extended_hours"):
            return "outside regular hours"
        if ts >= self._flatten_ts(rules) - 60:
            return "too close to the end of the day"
        if (until := self.paused_until.get(sym, 0)) > ts:
            return f"paused after losses until {_hhmm(self.session.ny_seconds(until))}"
        if why := active_block(self.blocks.get(sym, ()), ts):
            return why
        if regular and rules.on("quiet_hours"):
            if why := quiet(rules, ny):
                return why
        if rules.on("spread_filter"):
            widest = rules.get("spread_filter", "max_bps")
            if not regular:
                widest *= rules.get("extended_hours", "max_spread_mult")
            if st.sig.spread_bps > widest:
                return "spread is too wide"
        if st.sec is None or self.ts - (self.start_ts + st.i) + st.sec.age > ALWAYS_ON.max_price_age_s:
            return "price is stale"
        if rules.on("market_filter"):
            mode = self.market_mode(sym)
            if mode == WILD:
                return "market is too wild"
            if mode == UNKNOWN:
                return "waiting for enough market data"
        return ""

    def _waiting(self) -> str | None:
        return self.hold or (None if self.db_ok else "database is down")

    def _consider_entries(self) -> None:
        if self.silent_s >= FEED_SILENT_S:
            return
        candidates: list[tuple[Candidate, float, float, bool]] = []
        waiting = any(not t.filled for t in self.trades.values())
        late = 0.0 if waiting else self.pace.late(self.ts, self.last_entry, self.entries_today)
        ahead = self.pace.ahead(self.ts, self.entries_today)
        trading = free = False  # whether any stock may trade now, and whether there is a place for one more
        for sym in self.symbols:
            st, usual = self.states[sym], self.rules[sym]
            rules = self.loose[sym] if late > EASES else usual
            why = self._blocked(sym, st, rules) if st.i >= 0 else "waiting for prices"
            if why:
                self.status[sym] = why
                continue
            trading = True
            if any(t.symbol == sym for t in self.trades.values()):
                self.status[sym] = "in a trade"
                continue
            self.status[sym] = ""
            free = free or self._has_place(sym, rules)
            minutes = (self.ts - self.session.open_ts) / 60
            mode = self.market_mode(sym)
            good = find(st, usual, mode) if rules is usual or not self._blocked(sym, st, usual) else []
            for c in good if rules is usual else find(st, rules, mode):
                g = st.sig
                if not self.weights.has(sym, c.setup):
                    self._refuse(c, "no fitted weights for this setup", 0.0, 0.0)
                    continue
                expected = self.weights.expected_bps(sym, c.setup, inputs(self.states, sym, rules.guide, c.side, c.stretch_bps, self.weights.symbols), g.vol_2min_bps)
                spread = st.sec.ask - st.sec.bid
                nominal = max(1, int(self.equity() * 0.25 * rules.get("volatility_sizing", "size_pct") / 100 // g.price))
                cost = self.plan_fees.round_trip_bps(g.price, nominal, spread)
                multiple = rules.get("cost_filter", "multiple") if rules.on("cost_filter") else 0
                needed = multiple * cost
                if veto := instruction_veto(c, self.states, rules, minutes):
                    self._refuse(c, veto, expected, cost)
                elif expected > 0 and expected >= needed and c in good:
                    if expected < raised(needed, cost, ahead):
                        self._refuse(c, "kept back, so that the trades of today last until the evening", expected, cost)
                    else:
                        candidates.append((c, expected, cost, False))
                elif late > EASES and expected >= eased(needed, cost, late):
                    candidates.append((c, expected, cost, True))
                elif expected <= 0:
                    self._refuse(c, "the model expects no gain", expected, cost)
                else:
                    self._refuse(c, f"expected move is under {multiple:g}× the cost", expected, cost)
        # The best opportunity gets the first claim on the limits
        candidates.sort(key=lambda x: x[2] - x[1])
        for c, expected, cost, pace in candidates:
            if pace and any(not t.filled for t in self.trades.values()):
                continue  # one at a time is enough to catch up
            if not any(t.symbol == c.symbol for t in self.trades.values()):
                self._enter(c, expected, cost, pace)
        if late >= 1 and trading and not free and all(t.open_qty and t.entry_done and not t.exit_sent_ts for t in self.trades.values()):
            self._exit(min(self.trades.values(), key=lambda t: t.entry_ts), "made room for the next trade")

    def _has_place(self, sym: str, rules: Rules) -> bool:
        similar = sum(STOCKS[t.symbol].group == STOCKS[sym].group for t in self.trades.values())
        return len(self.trades) < ALWAYS_ON.max_open_positions and not (rules.on("similar_limit") and similar >= rules.get("similar_limit", "per_group"))

    def _enter(self, c: Candidate, expected: float, cost: float, pace: bool = False) -> None:
        st, rules = self.states[c.symbol], self.rules[c.symbol]
        s, g = st.sec, st.sig
        touch = s.ask if c.side == LONG else s.bid
        if c.side != LONG and touch < rules.get("short_selling", "min_price"):
            self._refuse(c, "price is too low to short", expected, cost)
            return
        dist = max(rules.get("stop_loss", "vol_mult") * g.vol_2min_bps / 1e4 * touch, 2 * (s.ask - s.bid), 0.02)
        stop_on = rules.on("stop_loss")
        group = STOCKS[c.symbol].group
        equity = self.equity()
        verdict = self.risk.approve(
            ts=self.ts, price=touch, price_age=s.age + self.ts - (self.start_ts + st.i), stop_dist=dist,
            cost_per_share=cost / 1e4 * touch, equity=equity, day_start_equity=self.day_start_equity,
            day_pnl=self.day_pnl(), open_positions=len(self.trades),
            exposure=sum(t.notional() for t in self.trades.values()),
            trades_today=self.entries_today + sum(1 for t in self.trades.values() if not t.filled),
            group_open=sum(1 for t in self.trades.values() if STOCKS[t.symbol].group == group),
            group_limit=int(rules.get("similar_limit", "per_group")) if rules.on("similar_limit") else None,
            risk_pct=rules.get("volatility_sizing", "risk_pct") if rules.on("volatility_sizing") else None,
            size_pct=rules.get("volatility_sizing", "size_pct"),
            leverage=rules.get("leverage", "multiple") if rules.on("leverage") else 1.0, stop_on=stop_on,
            stopped=self.halted or self._waiting(), most_trades=self.trades_limit,
        )
        if not verdict.qty:
            self._refuse(c, verdict.why, expected, cost)
            return

        slip = self.fees.table["slippage_per_share"]
        limit = round(touch + c.side * max(2 * slip, touch * 0.5e-4), 2)
        stop = round(touch - c.side * dist, 2)
        target_on = rules.on("profit_target") and not rules.on("partial_profit")
        target = round(touch + c.side * dist * rules.get("profit_target", "stop_mult"), 2) if target_on else None
        verb = "Buy" if c.side == LONG else "Sell short"
        reason = f"{verb} {verdict.qty} {c.symbol}: {c.why}. Expected {expected:.1f} bps against {cost:.1f} bps of cost."
        if pace:
            reason += f" Only taken to reach {self.pace.least} trades today."
        t = Trade(
            id=self._new_id(), symbol=c.symbol, side=c.side, setup=c.setup, qty=verdict.qty, limit=limit,
            stop0=stop, stop=stop if stop_on else None, target=target, stop_dist=dist, submitted_ts=self.ts,
            expected_bps=expected, cost_bps=cost, reason=reason, signals=g.to_dict(),
            settings_version=self.versions[0], instructions_version=self.versions[1], weights_version=self.weights.version, pace=pace,
        )
        self.trade_rules[t.id] = rules
        self.trades[t.id] = t
        self.risk.count_order(self.ts)
        self.emit("decision", self._snapshot(c, expected, cost, "BUY" if c.side == LONG else "SHORT", reason, verdict.qty, t.id))
        self.emit("order", {"trade_id": t.id, "symbol": t.symbol, "ts": self.ts, "status": "sent", "side": c.side,
                            "qty": t.qty, "limit": limit, "stop": t.stop, "target": target})
        # Written down before it is sent, so a crash in between cannot lose track of it
        self._journal()
        self.broker.submit_entry(EntryOrder(t.id, t.symbol, t.side, t.qty, limit, t.stop, target, self.ts))

    def _refuse(self, c: Candidate, why: str, expected: float, cost: float) -> None:
        key = (c.symbol, c.setup)
        if self._said.get(key, -DECISION_REPEAT_S) > self.ts - DECISION_REPEAT_S:
            return  # the same signal usually lasts several seconds; record it once
        self._said[key] = self.ts
        self.skipped[why] += 1
        self.status[c.symbol] = f"{SETUP_LABELS.get(c.setup, "Practice")} signal refused: {why}"
        self.emit("decision", self._snapshot(c, expected, cost, "SKIP", why, 0, None))

    def _snapshot(self, c: Candidate, expected: float, cost: float, action: str, why: str, qty: int, trade_id: str | None) -> dict[str, Any]:
        """Everything needed to explain the decision later."""
        st = self.states[c.symbol]
        s = st.sec
        return {
            "symbol": c.symbol, "time": iso_utc(self.ts), "ts": self.ts,
            "bar_1s": {"open": s.o, "high": s.h, "low": s.l, "close": s.c, "volume": int(s.v)},
            "quote": {"bid": s.bid, "ask": s.ask, "bid_size": int(s.bsz), "ask_size": int(s.asz),
                      "spread_bps": round(st.sig.spread_bps, 2)},
            "signals": st.sig.to_dict(),
            "context": {"market_mode": self.market_mode(c.symbol),
                        "minutes_to_close": (self.session.close_ts - self.ts) // 60, "event_block": False},
            "decision": {"setup": c.setup, "side": "long" if c.side == LONG else "short",
                         "expected_move_bps": round(expected, 2), "cost_bps": round(cost, 2), "action": action,
                         "shares": qty, "why": why, "signal": c.why},
            "trade_id": trade_id,
        }

    # ------------------------------------------------------------------------------------------
    # Restart
    # ------------------------------------------------------------------------------------------

    def journal(self) -> dict[str, Any]:
        """Everything a restarted engine needs besides what the broker knows."""
        return {
            "day": self.session.day.isoformat(), "ts": self.ts, "day_start_equity": self.day_start_equity,
            "entries_today": self.entries_today, "last_entry": self.last_entry, "realized": self.realized, "stopped": self.stopped,
            "killed": self.killed, "loss_streak": dict(self.loss_streak), "paused_until": self.paused_until,
            "trades": [t.to_dict() for t in self.trades.values()],
            "trade_rules": {i: r.state() for i, r in self.trade_rules.items()},
        }

    def _journal(self) -> None:
        self.emit("journal", self.journal())

    def recover(self, journal: dict[str, Any] | None) -> list[str]:
        """Rebuild state after a restart. The broker's records are the truth; the journal adds detail."""
        notes: list[str] = []
        self.ts = self.ts or self.session.open_ts
        today = bool(journal) and journal.get("day") == self.session.day.isoformat()
        if journal:
            if today:
                self.day_start_equity = journal["day_start_equity"]
                self.entries_today = journal["entries_today"]
                self.last_entry = journal.get("last_entry", 0)
                self.realized = journal["realized"]
                self.stopped, self.killed = journal["stopped"], journal["killed"]
                self.loss_streak = Counter(journal["loss_streak"])
                self.paused_until = dict(journal["paused_until"])
            for d in journal["trades"]:
                t = Trade.from_dict(d)
                # Of an earlier day only shares that were never closed matter. Their whole result counts today.
                if today or t.open_qty:
                    self.trades[t.id] = t
                    self.trade_rules[t.id] = Rules.restore(journal["trade_rules"][t.id])

        # What was bought and sold while the engine was down
        positions = self.broker.positions()
        for t in list(self.trades.values()):
            t.recovered = True
            for e in _not_booked(t, self.broker.history(t.id)):
                if e.kind == "done":
                    t.entry_done = True
                else:
                    self._on_fill(t, e)
                    if e.leg != "entry":
                        notes.append(f"{t.symbol}: {e.qty} shares were closed at {e.price:,.2f} while the engine was down.")
            t.exit_sent_ts = 0

        held: set[str] = set()
        for p in positions:
            t = self.trades.get(p.trade_id) if p.trade_id else self._ours(p, held)
            if t is None and p.trade_id is None:
                # Shares this engine never bought may be the owner's own. Leave them alone.
                self._foreign(p.symbol, p.qty)
                continue
            qty = p.qty
            if t is None:
                t = self.trades[p.trade_id] = self._adopt(p)
                notes.append(f"Found {qty} {p.symbol} at the broker from an order the engine had lost track of. Closing it.")
            elif p.trade_id is None:
                qty = min(p.qty, t.open_qty)
                if p.qty > qty:
                    self._foreign(p.symbol, p.qty - qty)
                self.broker.adopt(t.id, BrokerPosition(t.id, p.symbol, p.side, qty, p.avg_price, p.stop, p.target))
            held.add(t.id)
            if qty > t.open_qty:
                notes.append(f"{p.symbol}: the broker holds {qty} shares, the engine remembered {t.open_qty}. Using the broker's number.")
                self._backfill(t, qty - t.open_qty, p.avg_price)
            elif qty < t.open_qty:
                self._book_unknown(t, t.open_qty - qty)
            else:
                notes.append(f"{p.symbol}: position of {qty} shares confirmed with the broker.")
            if not t.entry_done:
                self.broker.cancel_entry(t.id)
            t.acked = t.entry_done = True
            t.stop = p.stop

        for t in list(self.trades.values()):
            if t.id in held:
                if t.setup == "recovered" or not today or (t.stop is None and self._rules_of(t).on("stop_loss")):
                    self._exit(t, "found without protection after a restart" if today or t.setup == "recovered" else "held over from an earlier day")
            elif t.done:
                self._finish(t)
            elif not today and not self.broker.is_real_money:
                del self.trades[t.id]  # pretend positions end with their day
            else:
                # Remembered but not held: the broker closed it, or it never filled. Ask what happened.
                t.missing = t.open_qty > 0
                t.acked = False
                t.lookups = 1
                self.broker.lookup(t.id)
                notes.append(f"{t.symbol}: no open position at the broker. Looking up what happened to the order.")
        for n in notes:
            self._note("recovered", n)
        self._journal()
        return notes

    def _ours(self, p: BrokerPosition, held: set[str]) -> Trade | None:
        """Our own trade behind a position that no order of today explains, such as one left from yesterday."""
        return next((t for t in self.trades.values() if t.id not in held and t.symbol == p.symbol and t.side == p.side and t.open_qty), None)

    def _foreign(self, symbol: str, qty: int) -> None:
        self.foreign[symbol] = f"the account already holds {qty} shares that the engine did not buy"
        self._note("foreign", f"{symbol}: {self.foreign[symbol]}. They are left untouched and {symbol} is not traded today.", alert=True)

    def _book_unknown(self, t: Trade, qty: int) -> None:
        """Shares that are gone from the broker without a record. A loss must never vanish, so assume the stop price."""
        price = t.stop0 if t.stop0 > 0 else t.avg_entry
        t.missing, t.entry_done = False, True
        self._note("unknown_exit", f"The broker no longer holds {qty} {t.symbol} and shows no sale. The trade is booked at {price:,.2f}, "
                                   "its stop price. Check the real price in your tastytrade account.", alert=True)
        t.exit_reason = "closed outside the engine"
        self._on_fill(t, BrokerEvent("fill", t.id, self.ts, "exit", qty, price))

    def _adopt(self, p: BrokerPosition) -> Trade:
        return Trade(
            id=p.trade_id or f"adopted-{self._new_id()}", symbol=p.symbol, side=p.side, setup="recovered", qty=p.qty,
            limit=p.avg_price, stop0=p.stop or 0.0, stop=p.stop, target=p.target, stop_dist=abs(p.avg_price - (p.stop or p.avg_price)),
            submitted_ts=self.ts, expected_bps=0.0, cost_bps=0.0, reason="Found at the broker after a restart.",
            signals={}, acked=True, entry_done=True, filled=p.qty, avg_entry=p.avg_price, entry_ts=self.ts,
            fills=[Fill(self.ts, "entry", p.qty, p.avg_price, p.avg_price, p.avg_price, {})],
        )

    def _backfill(self, t: Trade, extra: int, price: float) -> None:
        """Entry shares that the broker holds but does not explain."""
        t.fills.append(Fill(self.ts, "entry", extra, price, price, price, {}))
        if not t.filled:
            self.entries_today += 1
            self.last_entry = max(self.last_entry, t.submitted_ts)
            t.entry_ts = t.submitted_ts
            t.best = price
        t.filled += extra
        t.avg_entry = price

    # ------------------------------------------------------------------------------------------

    def _note(self, kind: str, text: str, alert: bool = False) -> None:
        self._events_seen[kind] += 1
        self.emit("note", {"ts": self.ts, "kind": kind, "text": text, "alert": alert})

    def view(self) -> dict[str, Any]:
        """The compact message the interface receives every second."""
        tiles = {}
        for sym in self.symbols:
            st = self.states[sym]
            if st.sec is None:
                tiles[sym] = {"why": self.status.get(sym, "waiting for prices")}
                continue
            s, g = st.sec, st.sig
            tiles[sym] = {
                "p": round((s.bid + s.ask) / 2, 4), "bid": s.bid, "ask": s.ask, "v": int(s.v),
                "chg": round((st.mid[st.i] / st.mid[st.first] - 1) * 100, 3),
                "why": self.status.get(sym, ""),
                **({"flow": round(g.flow_10s, 2), "spread": round(g.spread_bps, 2), "vol": round(g.vol_2min_bps, 1),
                    "vwap": round(g.vwap_bps, 1), "rvol": round(g.volume_vs_normal, 2)} if st.usable else {}),
            }
        positions = []
        for t in self.trades.values():
            s = self.states[t.symbol].sec
            positions.append({
                "id": t.id, "symbol": t.symbol, "side": "long" if t.side == LONG else "short", "setup": t.setup,
                "qty": t.open_qty, "ordered": t.qty, "entry": round(t.avg_entry, 4), "stop": t.stop, "target": t.target,
                "since": t.entry_ts, "pnl": round(t.unrealized(s.bid, s.ask) + t.realized_gross() - t.fees(), 2) if s else 0.0,
                "reason": t.reason, "closing": bool(t.exit_sent_ts),
            })
        return {
            "ts": self.ts, "mode": self.mode, "market": self.market.mode, "pnl": round(self.day_pnl(), 2),
            "equity": round(self.equity(), 2), "trades_today": self.entries_today, "trades_limit": self.trades_limit, "trades_goal": self.pace.least, "halted": self.halted,
            "killed": self.killed, "feed_silent_s": self.silent_s, "db_ok": self.db_ok,
            "stocks": tiles, "positions": positions,
        }


def _not_booked(t: Trade, history: list[BrokerEvent]) -> list[BrokerEvent]:
    """The part of the broker's history that the trade does not have yet, leg by leg."""
    have = Counter()
    for f in t.fills:
        have[f.leg] += f.qty
    out = []
    for e in history:
        known = min(have[e.leg], e.qty) if e.kind == "fill" else 0
        have[e.leg] -= known
        if e.kind != "fill" or e.qty > known:
            out.append(replace(e, qty=e.qty - known))
    return out


def market_key(rules: Rules) -> tuple[str, float]:
    return rules.guide, rules.get("market_filter", "trend_strength")


def markets(rules: dict[str, Rules], old: dict[tuple[str, float], MarketMode] | None = None) -> dict[tuple[str, float], MarketMode]:
    """One market reading for each pair of index funds and strength that some stock uses."""
    return {k: (old or {}).get(k) or MarketMode((k[0], "SPY"), k[1]) for k in map(market_key, rules.values())}


def _window(rules: Rules) -> int:
    return int(rules.get("breakout", "window_minutes") * 60)


def _hhmm(seconds: int) -> str:
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}"
