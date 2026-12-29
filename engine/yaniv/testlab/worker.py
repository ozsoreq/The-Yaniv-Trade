"""Runs one test in its own process.

    python -m yaniv.testlab.worker      (config as the first line of stdin, commands after it)

The process is started without any broker keys or database address in its environment. It can read
stored bars and the prices it is sent, and it has no way to place a real order.
"""

from __future__ import annotations

import json
import sys
import threading
import time
import traceback
from collections import Counter
from datetime import date
from queue import Empty, SimpleQueue
from typing import Any

from ..backtest.runner import DayResult, run_day, summarize
from ..broker.sim import SimBroker
from ..capabilities import resolve_all
from ..clock import session
from ..costs import FeeTable
from ..market.events import CalendarEvent, session_blocks
from ..market.profiles import Profile
from ..model import Sec
from ..store.files import BarStore
from ..strategy.model import Weights
from ..trader import Trader
from . import report
from .lab import PRACTICE, LabEngine

TICK_S = 0.1  # at most ten screen updates per second, however fast the replay runs


def send(kind: str, **data: Any) -> None:
    sys.stdout.write(json.dumps({"t": kind, **data}, separators=(",", ":"), default=str) + "\n")
    sys.stdout.flush()


def _mids(bars: dict[str, dict[int, Sec]]) -> report.Mid:
    def mid(symbol: str, ts: int) -> float | None:
        b = bars.get(symbol, {}).get(ts)
        return (b.bid + b.ask) / 2 if b and b.bid else None
    return mid


def _weights(setup: dict[str, Any]) -> Weights:
    w = setup["weights"]
    return Weights(w["table"], w["version"], w["kind"])


class Stop(Exception):
    pass


class Worker:
    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg
        self.commands: SimpleQueue[dict] = SimpleQueue()
        self.speed = float(cfg.get("speed", 1))
        self.paused = False
        self.lab: LabEngine | None = None
        self.symbols = tuple(cfg["symbols"])
        self.fees = FeeTable(cfg["fees"], stress=cfg.get("stress", 1.0))
        self.events = [CalendarEvent.from_dict(e) for e in cfg["events"]]
        self.weights = _weights(cfg)
        self.store = BarStore(cfg["data_root"])
        self.days: list[DayResult] = []
        self.drills: list[dict] = []
        self.hist: dict[str, list[float]] = {}
        self.hist_from = 0
        self.last_tick = 0.0
        self.events: list[tuple[str, dict]] = []  # of this day, for the log of the test
        self.mids: dict[str, dict[int, float]] = {}  # of a day that is still going on

    # -- commands ----------------------------------------------------------------------------------

    def listen(self) -> None:
        for line in sys.stdin:
            try:
                self.commands.put(json.loads(line))
            except json.JSONDecodeError:
                continue
        self.commands.put({"cmd": "stop"})  # the engine went away

    def handle(self, c: dict) -> None:
        match c.get("cmd"):
            case "stop":
                raise Stop
            case "speed":
                self.speed = max(0.0, min(60.0, float(c["value"])))
            case "pause":
                self.paused = True
            case "resume":
                self.paused = False
            case "kill" if self.lab:
                self.lab.trader.kill()
            case "rearm" if self.lab:
                self.lab.trader.rearm()
            case "drill" if self.lab:
                if why := self.lab.start_drill(c["key"]):
                    send("note", r={"ts": self.lab.ts, "kind": "drill", "text": why, "alert": False})

    def poll(self, wait: float = 0.0) -> None:
        end = time.monotonic() + wait
        while True:
            left = end - time.monotonic()
            try:
                self.handle(self.commands.get(timeout=left) if left > 0 else self.commands.get_nowait())
            except Empty:
                if left <= 0:
                    return

    # -- output --------------------------------------------------------------------------------------

    def remember(self, kind: str, r: dict[str, Any]) -> None:
        if kind in report.KEPT and (kind != "order" or r["status"] == "not filled"):
            self.events.append((kind, r))

    def write_log(self, mid: report.Mid, setup: int | None = None) -> None:
        """Once a day. A log that cannot be written never stops a test."""
        events, self.events = self.events, []
        if not (path := self.cfg.get("log_path")):
            return
        try:
            with open(path, "a") as f:
                for kind, r in events:
                    f.write(json.dumps({"kind": kind, "setup": setup, "r": report.with_hindsight(kind, r, mid)}, separators=(",", ":"), default=str) + "\n")
        except OSError as e:
            print(f"test log: {e}", file=sys.stderr)

    def emit(self, kind: str, r: dict[str, Any]) -> None:
        self.remember(kind, r)
        if kind == "drill":
            self.drills.append(r)
        if kind in ("trade", "decision", "note", "drill", "fill"):
            send(kind, r=r)

    def tick(self, force: bool = False) -> None:
        now = time.monotonic()
        lab = self.lab
        assert lab is not None
        for sym in self.symbols:
            st = lab.trader.states[sym]
            if st.sec is not None:
                self.hist.setdefault(sym, []).append(round(st.mid[-1], 3))
        if not self.hist_from:
            self.hist_from = lab.ts
        if force or now - self.last_tick >= (TICK_S if self.speed else 0.5):
            self.last_tick = now
            # A long stretch at full speed would send more points than anyone can see
            px = self.hist if lab.ts - self.hist_from <= 120 else {}
            send("tick", view={**lab.trader.view(), "pnl": self._own_pnl(lab.trader), "crashed": lab.crashed, "db_ok": lab.db_up}, t0=self.hist_from, px=px,
                 speed=self.speed, paused=self.paused, drill=lab.drills[0].label if lab.drills else None)
            self.hist, self.hist_from = {}, 0

    @staticmethod
    def _own_pnl(tr: Trader) -> float:
        """The day's profit without the practice emergencies, which the results leave out too."""
        total = sum(r["net"] for r in tr.closed if r["setup"] != PRACTICE)
        for t in tr.trades.values():
            if t.setup != PRACTICE and (s := tr.states[t.symbol].sec):
                total += t.net() + t.unrealized(s.bid, s.ask)
        return round(total, 2)

    # -- kinds of run ----------------------------------------------------------------------------------

    def _lab(self, day: date, cash: float, profiles: dict[str, Profile]) -> LabEngine:
        rules = resolve_all(self.cfg["settings"], self.cfg["instructions"])
        blocks = session_blocks(rules, self.events, day)
        n = 0

        def new_id() -> str:
            nonlocal n
            n += 1
            return f"{day:%y%m%d}-{n:03d}"

        def make(broker, emit) -> Trader:
            return Trader(session=session(day), broker=broker, rules=rules, profiles=profiles, weights=self.weights,
                          fees=self.fees, blocks=blocks, symbols=self.symbols, emit=emit, id_factory=new_id)

        return LabEngine(make, SimBroker(self.fees, cash), self.emit)

    def _close_day(self, day: date, start: float) -> float:
        assert self.lab is not None
        tr = self.lab.trader
        if tr.trades:
            tr.close_out("could not be closed" if self.lab.ts >= tr.end_ts - 1 else "test ended")
        end = self.lab.broker.equity()
        halted = "daily loss limit, in a practice emergency" if tr.stopped and self.lab.practice_loss else tr.halted
        self.days.append(DayResult(day, start, end, list(tr.closed), tr.skipped, halted))
        send("day", day=day, net=round(end - start, 2), trades=len(tr.closed), halted=halted, done=len(self.days))
        return end

    def replay(self) -> None:
        cash, killed = float(self.cfg["start_money"]), False
        for day in map(date.fromisoformat, self.cfg["days"]):
            send("progress", text=f"Loading {day}")
            bars = lab = tr = self.lab = None  # two days at once would take twice the memory
            bars = list(self.store.load(day).items())
            lab = self.lab = self._lab(day, cash, self.store.profiles_before(day))
            self.hist, self.hist_from = {}, 0
            lab.trader.killed = killed  # it stays stopped until it is released, also on the next day
            tr = lab.trader
            send("start_day", day=day, open_ts=tr.start_ts, close_ts=tr.end_ts)
            due = time.monotonic()
            try:
                for ts in range(tr.start_ts, tr.end_ts):
                    lab.on_second(ts, {s: b[ts] for s, b in bars if ts in b})
                    self.tick()
                    if self.speed:
                        due = max(due + 1 / self.speed, time.monotonic() - 0.25)
                        self.poll(max(0.0, due - time.monotonic()))
                    elif ts % 50 == 0:
                        self.poll()
                    if self.paused:
                        self.tick(force=True)
                        while self.paused:
                            self.poll(0.2)
                        due = time.monotonic()
            finally:
                self.tick(force=True)
                cash = self._close_day(day, cash)
                self.write_log(_mids(dict(bars)))
                killed = lab.trader.killed

    def follow(self) -> None:
        """Pretend trades on live prices. The engine sends each second as it is built."""
        day = date.fromisoformat(self.cfg["days"][0])
        cash = float(self.cfg["start_money"])
        profiles = {s: Profile.from_dict(p) for s, p in self.cfg["profiles"].items()}
        lab = self.lab = self._lab(day, cash, profiles)
        send("start_day", day=day, open_ts=lab.trader.start_ts, close_ts=lab.trader.end_ts)
        try:
            while True:
                c = self.commands.get()
                if c.get("cmd") != "frame":
                    self.handle(c)
                    continue
                secs = {s: Sec(*v) for s, v in c["secs"].items()}
                if c.get("warm"):
                    lab.trader.warm(c["ts"], secs)
                    lab.broker.on_second(c["ts"], secs)
                    continue
                if c["ts"] >= lab.trader.end_ts:
                    return
                for s, x in secs.items():
                    self.mids.setdefault(s, {})[c["ts"]] = (x.bid + x.ask) / 2
                lab.on_second(c["ts"], secs)
                self.tick(force=True)
        finally:
            self._close_day(day, cash)
            self.write_log(lambda s, ts: self.mids.get(s, {}).get(ts))

    def compare(self) -> list[dict[str, Any]]:
        variants = self.cfg["variants"]
        weights = [_weights(v) for v in variants]
        days = [date.fromisoformat(d) for d in self.cfg["days"]]
        cash = [float(self.cfg["start_money"])] * len(variants)
        results: list[list[DayResult]] = [[] for _ in variants]
        try:
            for n, day in enumerate(days):
                bars = None  # two days at once would take twice the memory
                bars, profiles = self.store.load(day), self.store.profiles_before(day)
                for i, v in enumerate(variants):
                    r = run_day(day, bars, profiles, v["settings"], self.cfg["instructions"], weights[i], self.fees, self.events,
                                cash[i], self.symbols, emit=self.remember)
                    self.write_log(_mids(bars), i)
                    cash[i] = r.end_equity
                    results[i].append(r)
                    self.poll()
                send("progress", text=f"Replayed {day}", done=n + 1, total=len(days),
                     nets=[round(sum(d.net for d in r), 2) for r in results])
        except Stop:
            pass
        full = min(len(r) for r in results)  # compare only days that both setups finished
        return [{"label": v["label"], **self._result(r[:full])} for v, r in zip(variants, results, strict=True)]

    def _result(self, days: list[DayResult]) -> dict[str, Any]:
        real = [DayResult(d.day, d.start_equity, d.end_equity, [t for t in d.trades if t["setup"] != PRACTICE], d.skipped, d.halted) for d in days]
        practice = [t for d in days for t in d.trades if t["setup"] == PRACTICE]
        skipped = sum((d.skipped for d in days), Counter())
        return {
            "summary": summarize(real, float(self.cfg["start_money"])),
            "trades": [t for d in real for t in d.trades], "practice_trades": len(practice),
            "skipped": [{"why": k, "count": v} for k, v in skipped.most_common(40)],
            "days": [{"day": d.day.isoformat(), "net": round(sum(t["net"] for t in d.trades), 2), "trades": len(d.trades), "halted": d.halted} for d in real],
        }

    def run(self) -> None:
        threading.Thread(target=self.listen, daemon=True).start()
        started = time.time()
        status, extra = "finished", {}
        try:
            if self.cfg["kind"] == "compare":
                extra["variants"] = self.compare()
            elif self.cfg["kind"] == "follow":
                self.follow()
            else:
                self.replay()
        except Stop:
            status = "stopped"
        result = {**(extra or self._result(self.days)), "drills": self.drills, "hours": (time.time() - started) / 3600}
        send("done", status=status, result=result)


def main() -> None:
    cfg = json.loads(sys.stdin.readline())
    try:
        Worker(cfg).run()
    except Exception as e:  # the parent shows this to the user
        traceback.print_exc()
        send("done", status="failed", result={"error": f"{type(e).__name__}: {e}"})


if __name__ == "__main__":
    main()
