"""All database reads and writes in one place."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import Engine, Table, delete, desc, func, insert, select, update

from ..capabilities import complete, default_settings, trading_id
from ..clock import ny_datetime, ny_today
from ..costs import DEFAULT_FEES
from ..market.events import CalendarEvent
from ..market.profiles import Profile
from ..strategy.model import Weights
from ..universe import STOCKS, SYMBOLS, default_instructions
from . import db as t
from .seed import CALENDAR


class Repo:
    def __init__(self, engine: Engine):
        self.engine = engine

    # -- helpers ---------------------------------------------------------------------------------

    def _rows(self, q) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(q)]

    def _one(self, q) -> dict[str, Any] | None:
        rows = self._rows(q.limit(1))
        return rows[0] if rows else None

    def _add(self, table: Table, **values: Any) -> None:
        with self.engine.begin() as c:
            c.execute(insert(table).values(**values))

    def _upsert(self, table: Table, keys: dict[str, Any], values: dict[str, Any]) -> None:
        with self.engine.begin() as c:
            _upsert(c, table, keys, values)

    def ping(self) -> None:
        with self.engine.connect() as c:
            c.execute(select(1))

    # -- first run -------------------------------------------------------------------------------

    def seed(self) -> None:
        """Load the design's starting values into an empty database."""
        with self.engine.begin() as c:
            before = tuple(s for (s,) in c.execute(select(t.stocks.c.symbol)) if s in STOCKS)
            if new := [s for s in STOCKS.values() if s.symbol not in before]:
                c.execute(insert(t.stocks), [{"symbol": s.symbol, "name": s.name, "group_name": s.group, "cik": s.cik, "active": True} for s in new])
                rows = []
                for s in new:
                    last = int(s.year_ends.split()[1])
                    for k, rev in enumerate(s.revenue_bn):
                        year = last - len(s.revenue_bn) + 1 + k
                        rows.append({"symbol": s.symbol, "period": f"FY{year}", "revenue": rev * 1e9,
                                     "eps": s.eps if year == last else None, "source": "design document"})
                c.execute(insert(t.stock_fundamentals), rows)
                c.execute(insert(t.earnings_events), [
                    {"symbol": s.symbol, "day": date.fromisoformat(s.next_report[0]), "end_day": date.fromisoformat(s.next_report[1]),
                     "time": s.report_time or None, "confirmed": bool(s.report_time), "source": s.report_source or "estimate from past schedules"} for s in new])
            if not before:
                c.execute(insert(t.market_calendar), CALENDAR)
            if not c.execute(select(func.count()).select_from(t.capabilities)).scalar():
                c.execute(insert(t.capabilities).values(version=1, doc=default_settings(), note="Starting settings"))
            if not c.execute(select(func.count()).select_from(t.stock_instructions)).scalar():
                c.execute(insert(t.stock_instructions).values(version=1, doc=default_instructions(), note="Starting instructions"))
            if not c.execute(select(func.count()).select_from(t.fee_rates)).scalar():
                c.execute(insert(t.fee_rates).values(version=1, doc=DEFAULT_FEES, note="Prices from the design document",
                                                     applies_from=date.fromisoformat(DEFAULT_FEES["applies_from"])))
            if not c.execute(select(func.count()).select_from(t.weights)).scalar():
                c.execute(insert(t.weights).values(version=1, status="active", doc=Weights.starting(SYMBOLS).table,
                                                   note="Hand-set starting weights, not fitted on data", metrics={"kind": "starting"}))
        if before and new:
            self._join(before, tuple(s.symbol for s in new))

    def _join(self, before: tuple[str, ...], new: tuple[str, ...]) -> None:
        """Give stocks that were added to a running engine their starting settings. The others keep theirs, and so does the risk mode."""
        old, ins = self.settings()[1], self.instructions()[1]
        mode = self.get("risk_mode") or {}
        same = mode.get("trading") == trading_id(old, ins, before)
        own = default_settings()["stocks"]
        doc = {**old, "stocks": {**old["stocks"], **{s: own[s] for s in new if s in own}}}
        self.add_version(t.capabilities, doc, f"{len(new)} stocks added: {', '.join(new)}")
        self.add_version(t.stock_instructions, ins, f"{len(new)} stocks added: {', '.join(new)}")
        if same:
            self.set("risk_mode", {**mode, "trading": trading_id(doc, ins)})
        self.audit("engine", "stocks added", {"stocks": list(new)})

    # -- versioned documents -----------------------------------------------------------------------

    def latest(self, table: Table) -> tuple[int, dict]:
        r = self._one(select(table).order_by(desc(table.c.version)))
        assert r is not None, f"{table.name} is empty; seed() has not run"
        return r["version"], complete(r["doc"]) if table is t.capabilities else r["doc"]

    def add_version(self, table: Table, doc: dict, note: str = "", **extra: Any) -> int:
        with self.engine.begin() as c:
            v = (c.execute(select(func.max(table.c.version))).scalar() or 0) + 1
            c.execute(insert(table).values(version=v, doc=doc, note=note, **extra))
        return v

    def version(self, table: Table, v: int) -> dict:
        r = self._one(select(table.c.doc).where(table.c.version == v))
        if r is None:
            raise KeyError(f"{table.name} has no version {v}")
        return complete(r["doc"]) if table is t.capabilities else r["doc"]

    def versions(self, table: Table, limit: int = 50) -> list[dict]:
        extra = [table.c.applies_from] if "applies_from" in table.c else []
        return self._rows(select(table.c.version, table.c.note, table.c.created_at, *extra).order_by(desc(table.c.version)).limit(limit))

    def settings(self) -> tuple[int, dict]:
        return self.latest(t.capabilities)

    def instructions(self) -> tuple[int, dict]:
        v, doc = self.latest(t.stock_instructions)
        return v, doc if all(s in doc for s in SYMBOLS) else {**default_instructions(), **doc}

    def fees(self) -> dict:
        """The price table that applies today. During a paper trial it is the trial's own."""
        trial = self.get("trial") or {}
        if trial.get("active") and trial.get("fees"):
            return trial["fees"]
        r = self._one(select(t.fee_rates).where(t.fee_rates.c.applies_from <= ny_today())
                      .order_by(desc(t.fee_rates.c.applies_from), desc(t.fee_rates.c.version)))
        return r["doc"] if r else self.latest(t.fee_rates)[1]

    def active_weights(self) -> tuple[Weights, dict]:
        r = self._one(select(t.weights).where(t.weights.c.status == "active").order_by(desc(t.weights.c.version)))
        assert r is not None
        kind = (r["metrics"] or {}).get("kind", "fitted")
        info = {k: r[k] for k in ("version", "status", "note", "metrics", "trained_from", "trained_to", "created_at")}
        return Weights(r["doc"], r["version"], kind), info

    def weight_versions(self) -> list[dict]:
        w = t.weights.c
        return self._rows(select(w.version, w.status, w.note, w.metrics, w.trained_from, w.trained_to, w.created_at)
                          .order_by(desc(w.version)).limit(30))

    def decide_weights(self, version: int, approve: bool) -> bool:
        with self.engine.begin() as c:
            ok = c.execute(update(t.weights).where(t.weights.c.version == version, t.weights.c.status == "proposed")
                           .values(status="active" if approve else "rejected")).rowcount
            if ok and approve:
                c.execute(update(t.weights).where(t.weights.c.version != version, t.weights.c.status == "active").values(status="retired"))
        return bool(ok)

    # -- stocks ------------------------------------------------------------------------------------

    def fundamentals(self, symbol: str) -> list[dict]:
        f = t.stock_fundamentals
        return self._rows(select(f).where(f.c.symbol == symbol).order_by(f.c.period))

    def save_fundamentals(self, symbol: str, rows: list[dict]) -> None:
        for r in rows:
            r = dict(r)
            self._upsert(t.stock_fundamentals, {"symbol": symbol, "period": r.pop("period")}, r)

    def earnings(self, symbol: str | None = None) -> list[dict]:
        q = select(t.earnings_events).order_by(t.earnings_events.c.day)
        return self._rows(q.where(t.earnings_events.c.symbol == symbol) if symbol else q)

    def confirm_earnings(self, symbol: str, day: date, at: str | None, source: str) -> None:
        """Set the next report date. It replaces any unconfirmed estimate for the same quarter."""
        e = t.earnings_events
        with self.engine.begin() as c:
            c.execute(delete(e).where(e.c.symbol == symbol, e.c.day >= date.today() - timedelta(days=1), e.c.day <= day + timedelta(days=45)))
            c.execute(insert(e).values(symbol=symbol, day=day, time=at, confirmed=True, source=source))

    def save_past_earnings(self, symbol: str, rows: list[dict], source: str) -> None:
        """Store the reports found by `source`. What it gave before for the same period and no longer does was no report."""
        if not rows:
            return
        e, days = t.earnings_events, [r["day"] for r in rows]
        with self.engine.begin() as c:
            c.execute(delete(e).where(e.c.symbol == symbol, e.c.source == source, e.c.day >= min(days), e.c.day.not_in(days)))
        for r in rows:
            r = dict(r)
            self._upsert(t.earnings_events, {"symbol": symbol, "day": r.pop("day")}, r)

    def save_profiles(self, as_of: date, profiles: dict[str, Profile], behavior: dict[str, dict]) -> None:
        p, b = t.stock_profiles, t.stock_behavior
        with self.engine.begin() as c:
            c.execute(delete(p).where(p.c.as_of == as_of))
            c.execute(delete(b).where(b.c.as_of == as_of))
            for sym, prof in profiles.items():
                c.execute(insert(p), [{"symbol": sym, "as_of": as_of, "days": prof.days, **r} for r in prof.rows()])
            for sym, doc in behavior.items():
                c.execute(insert(b).values(symbol=sym, as_of=as_of, doc=doc))
            # Keep the last few refreshes; older ones can be rebuilt from the bars
            keep = [r[0] for r in c.execute(select(p.c.as_of).distinct().order_by(desc(p.c.as_of)).limit(4))]
            c.execute(delete(p).where(p.c.as_of.not_in(keep)))
            c.execute(delete(b).where(b.c.as_of.not_in(keep)))

    def profiles(self) -> tuple[date | None, dict[str, Profile]]:
        p = t.stock_profiles
        with self.engine.connect() as c:
            as_of = c.execute(select(func.max(p.c.as_of))).scalar()
        if as_of is None:
            return None, {}
        by: dict[str, list[dict]] = {}
        for r in self._rows(select(p).where(p.c.as_of == as_of)):
            by.setdefault(r["symbol"], []).append(r)
        return as_of, {s: Profile.from_rows(rows[0]["days"], rows) for s, rows in by.items()}

    def behavior(self, symbol: str) -> dict | None:
        b = t.stock_behavior
        return self._one(select(b).where(b.c.symbol == symbol).order_by(desc(b.c.as_of)))

    # -- calendar ------------------------------------------------------------------------------------

    def calendar_rows(self, start: date, end: date) -> list[dict]:
        c = t.market_calendar
        return self._rows(select(c).where(func.coalesce(c.c.end_day, c.c.day) >= start, c.c.day <= end).order_by(c.c.day, c.c.time))

    def add_calendar(self, **row: Any) -> None:
        self._add(t.market_calendar, **row)

    def replace_calendar(self, source: str, start: date, rows: list[dict]) -> None:
        c = t.market_calendar
        with self.engine.begin() as con:
            con.execute(delete(c).where(c.c.source == source, c.c.day >= start))
            if rows:
                con.execute(insert(c), rows)

    def delete_calendar(self, row_id: int) -> None:
        with self.engine.begin() as c:
            c.execute(delete(t.market_calendar).where(t.market_calendar.c.id == row_id))

    def events(self, start: date, end: date) -> list[CalendarEvent]:
        """Economic, company and earnings events that may touch the days from `start` to `end`."""
        lo = start - timedelta(days=7)
        out = [CalendarEvent.from_dict(r) for r in self.calendar_rows(lo, end)]
        e = t.earnings_events
        for r in self._rows(select(e).where(func.coalesce(e.c.end_day, e.c.day) >= lo, e.c.day <= end)):
            out.append(CalendarEvent.from_dict({**r, "kind": "earnings", "title": ""}))
        return out

    # -- records from the engine -----------------------------------------------------------------------

    def save_batch(self, mode: str, batch: list[tuple[str, dict[str, Any]]]) -> None:
        """Write queued engine records in one transaction. Safe to repeat for trades."""
        with self.engine.begin() as c:
            for kind, r in batch:
                if kind == "decision":
                    d = r["decision"]
                    c.execute(insert(t.decisions).values(mode=mode, ts=r["ts"], day=_day(r["ts"]), symbol=r["symbol"], setup=d["setup"],
                                                         action=d["action"], why=d["why"], trade_id=r["trade_id"], doc=r))
                elif kind == "order":
                    c.execute(insert(t.orders).values(mode=mode, trade_id=r["trade_id"], ts=r["ts"], symbol=r["symbol"], status=r["status"], doc=r))
                elif kind == "fill":
                    c.execute(insert(t.fills).values(mode=mode, **{k: r[k] for k in ("trade_id", "ts", "symbol", "leg", "qty", "price", "mid", "touch", "fees")}))
                elif kind == "trade":
                    c.execute(delete(t.trades).where(t.trades.c.id == r["id"]))
                    keys = ("id", "symbol", "setup", "side", "qty", "entry_ts", "exit_ts", "entry_price", "exit_price", "gross", "cost",
                            "net", "settings_version", "instructions_version", "weights_version")
                    c.execute(insert(t.trades).values(mode=mode, day=_day(r["entry_ts"]), doc=r, **{k: r[k] for k in keys}))
                elif kind == "journal":
                    _set_state(c, f"journal:{mode}", r)
                elif kind == "state":
                    _set_state(c, r["key"], r["value"])
                elif kind == "audit":
                    c.execute(insert(t.audit_log).values(**r))
                elif kind == "day":
                    r = dict(r)
                    _upsert(c, t.daily_results, {"day": r.pop("day"), "mode": mode}, r)

    def save_day(self, mode: str, day: date, **values: Any) -> None:
        self._upsert(t.daily_results, {"day": day, "mode": mode}, values)

    def daily(self, mode: str, start: date | None = None) -> list[dict]:
        d = t.daily_results
        q = select(d).where(d.c.mode == mode).order_by(d.c.day)
        return self._rows(q.where(d.c.day >= start) if start else q)

    def trades(self, mode: str, start: date | None = None, end: date | None = None) -> list[dict]:
        x = t.trades.c
        q = select(x.doc).where(x.mode == mode).order_by(x.entry_ts)
        if start:
            q = q.where(x.day >= start)
        if end:
            q = q.where(x.day <= end)
        return [r["doc"] for r in self._rows(q)]

    def trade_lines(self, modes: tuple[str, ...]) -> list[dict]:
        """The numbers of every trade of these, without the rest of what was saved about them."""
        x = t.trades.c
        return self._rows(select(x.mode, x.exit_ts, x.qty, x.entry_price, x.exit_price, x.gross, x.cost, x.net).where(x.mode.in_(modes)))

    def decisions(self, mode: str, day: date, limit: int = 200) -> list[dict]:
        x = t.decisions.c
        return [r["doc"] for r in self._rows(select(x.doc).where(x.mode == mode, x.day == day).order_by(desc(x.ts)).limit(limit))]

    def pop_old_decisions(self, before: date) -> dict[date, list[dict]]:
        x = t.decisions
        out: dict[date, list[dict]] = {}
        for r in self._rows(select(x.c.day, x.c.doc).where(x.c.day < before)):
            out.setdefault(r["day"], []).append(r["doc"])
        return out

    def delete_decisions(self, day: date) -> None:
        with self.engine.begin() as c:
            c.execute(delete(t.decisions).where(t.decisions.c.day == day))

    # -- test runs ---------------------------------------------------------------------------------------

    def create_run(self, **row: Any) -> None:
        self._add(t.test_runs, **row)

    def update_run(self, run_id: str, **values: Any) -> None:
        with self.engine.begin() as c:
            c.execute(update(t.test_runs).where(t.test_runs.c.id == run_id).values(**values))

    def finish_run(self, run_id: str, status: str, result: dict) -> None:
        self.update_run(run_id, status=status, result=result, finished_at=datetime.now(UTC))

    def run(self, run_id: str) -> dict | None:
        return self._one(select(t.test_runs).where(t.test_runs.c.id == run_id))

    def runs(self, limit: int = 60) -> list[dict]:
        r = t.test_runs.c
        return self._rows(select(r.id, r.kind, r.status, r.label, r.source, r.config, r.result, r.created_at, r.finished_at)
                          .order_by(desc(r.created_at)).limit(limit))

    def delete_run(self, run_id: str) -> None:
        with self.engine.begin() as c:
            c.execute(delete(t.test_runs).where(t.test_runs.c.id == run_id))

    def close_stale_runs(self) -> None:
        with self.engine.begin() as c:
            c.execute(update(t.test_runs).where(t.test_runs.c.status == "running").values(status="interrupted"))

    # -- small things --------------------------------------------------------------------------------------

    def audit(self, who: str, action: str, detail: Any = None) -> None:
        self._add(t.audit_log, who=who, action=action, detail=detail)

    def audit_rows(self, limit: int = 100) -> list[dict]:
        return self._rows(select(t.audit_log).order_by(desc(t.audit_log.c.id)).limit(limit))

    def get(self, key: str, default: Any = None) -> Any:
        r = self._one(select(t.engine_state.c.value).where(t.engine_state.c.key == key))
        return default if r is None else r["value"]

    def set(self, key: str, value: Any) -> None:
        with self.engine.begin() as c:
            _set_state(c, key, value)

    def add_news(self, rows: list[dict[str, Any]]) -> None:
        """Keep what is not there yet. The same news may be given twice."""
        rows = list({(r["id"], r["symbol"]): r for r in rows}.values())
        if not rows:
            return
        x = t.news.c
        with self.engine.begin() as c:
            lo, hi = min(r["ts"] for r in rows), max(r["ts"] for r in rows)
            have = {tuple(r) for r in c.execute(select(x.id, x.symbol).where(x.ts >= lo, x.ts <= hi))}
            if new := [r for r in rows if (r["id"], r["symbol"]) not in have]:
                c.execute(insert(t.news), new)

    def news(self, since: int) -> list[dict]:
        x = t.news.c
        return self._rows(select(x.symbol, x.ts, x.kind, x["items"], x.tagged).where(x.ts >= since).order_by(x.ts))

    def news_counts(self) -> dict[str, int]:
        with self.engine.connect() as c:
            return {k: n for k, n in c.execute(select(t.news.c.kind, func.count(func.distinct(t.news.c.id))).group_by(t.news.c.kind))}

    def save_feed_check(self, day: date, symbol: str, **values: Any) -> None:
        self._upsert(t.feed_checks, {"day": day, "symbol": symbol}, values)

    def feed_checks(self, limit: int = 130) -> list[dict]:
        return self._rows(select(t.feed_checks).order_by(desc(t.feed_checks.c.day), t.feed_checks.c.symbol).limit(limit))

    def fx(self, day: date) -> tuple[date, float] | None:
        """The Bank of Israel rate for a date, or the last one published before it."""
        f = t.fx_rates.c
        r = self._one(select(t.fx_rates).where(f.day <= day, f.day >= day - timedelta(days=10)).order_by(desc(f.day)))
        return (r["day"], r["usd_ils"]) if r else None

    def save_fx(self, rates: dict[date, float], source: str) -> None:
        for d, v in rates.items():
            self._upsert(t.fx_rates, {"day": d}, {"usd_ils": v, "source": source})

    def passkeys(self) -> list[dict]:
        return self._rows(select(t.passkeys))

    def add_passkey(self, **row: Any) -> None:
        self._add(t.passkeys, **row)

    def delete_passkey(self, credential_id: bytes) -> None:
        with self.engine.begin() as c:
            c.execute(delete(t.passkeys).where(t.passkeys.c.credential_id == credential_id))

    def touch_passkey(self, credential_id: bytes, sign_count: int) -> None:
        with self.engine.begin() as c:
            c.execute(update(t.passkeys).where(t.passkeys.c.credential_id == credential_id).values(sign_count=sign_count))


def _upsert(c, table: Table, keys: dict[str, Any], values: dict[str, Any]) -> None:
    if not c.execute(update(table).where(*(table.c[k] == v for k, v in keys.items())).values(**values)).rowcount:
        c.execute(insert(table).values(**keys, **values))


def _set_state(c, key: str, value: Any) -> None:
    if not c.execute(update(t.engine_state).where(t.engine_state.c.key == key).values(value=value)).rowcount:
        c.execute(insert(t.engine_state).values(key=key, value=value))


def _day(ts: int) -> date:
    return ny_datetime(ts).date()
