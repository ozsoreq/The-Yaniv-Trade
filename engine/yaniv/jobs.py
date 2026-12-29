"""Work done after the market closes, and on Saturdays. A failed step is reported and the rest go on."""

from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import numpy as np

from .clock import next_trading_day, previous_trading_day
from .feed.alpaca import AlpacaHistory, completeness, flow_strength
from .market.profiles import MAX_DAYS
from .retune import retune
from .sources import calendars, fx
from .sources.sec import SOURCE, Sec
from .store.files import BarStore
from .store.repo import Repo
from .universe import ALL_SYMBOLS, STOCKS, SYMBOLS

if TYPE_CHECKING:
    from .live import LiveEngine

log = logging.getLogger(__name__)
RETUNE_DAYS = 60
LOW_COVERAGE = 0.95
FLOW_RANGE = (0.8, 1.25)  # outside this, live signals are clearly weaker or stronger than the tested ones


async def after_close(e: LiveEngine, day: date) -> None:
    steps: list[tuple[str, Callable[[], Awaitable[Any]]]] = [
        ("Saving the day's prices", lambda: fetch_day(e, day)),
        ("Refreshing stock profiles", lambda: asyncio.to_thread(refresh_profiles, e.repo, e.store)),
        ("Refreshing the calendar", lambda: refresh_calendar(e.repo, e.cfg.sec_user_agent, day)),
        ("Refreshing company results", lambda: refresh_companies(e.repo, e.cfg, day)),
        ("Refreshing exchange rates", lambda: refresh_fx(e.repo, day)),
        ("Cleaning up", lambda: asyncio.to_thread(clean_up, e.repo, e.store, day)),
    ]
    for name, step in steps:
        e.job = name
        try:
            await step()
        except asyncio.CancelledError:
            raise
        except Exception as err:
            log.warning("%s failed: %s", name, err)
            why = str(err) if isinstance(err, ValueError) else type(err).__name__
            e._say("job_failed", f"{name} did not finish: {why}. It is tried again tomorrow.")


async def saturday(e: LiveEngine, train_days: int) -> None:
    if len(e.store.days()) < RETUNE_DAYS:
        return
    try:
        # One worker process, so the small server is not overloaded
        r = await asyncio.to_thread(retune, e.repo, e.store, train_days=train_days, parallel=1)
        e._say("retune", f"Weekly re-tuning: {r['note']} " + ("Waiting for your approval." if r["better"] else "The current weights stay."), alert=r["better"])
    except Exception as err:
        log.exception("re-tuning failed")
        e._say("job_failed", f"Weekly re-tuning did not finish: {err}", alert=True)


async def fetch_day(e: LiveEngine, day: date) -> None:
    """Prefer Alpaca's full copy of the day for testing. Without it, keep what we recorded live."""
    if any(e.store.source(d) == "synthetic" for d in e.store.days()):
        raise ValueError("this data folder holds made-up prices, and real ones must not be mixed in")
    live = {s: e.live_store.load(day, (s,))[s] for s in ALL_SYMBOLS if e.live_store.has(day, s)}
    if e.cfg.has_alpaca:
        a = AlpacaHistory(e.cfg.alpaca_key, e.cfg.alpaca_secret)
        if e.store.days() or live:
            await a.download(e.store, [day], today=day)
        if live and not e.delay_s:  # late prices are Alpaca's own copy, so there is nothing to compare
            low, odd = [], []
            for sym, r in (await completeness(a, day, live)).items():
                flow = flow_strength(live[sym], e.store.load(day, (sym,))[sym]) if e.store.has(day, sym) else None
                e.repo.save_feed_check(day, sym, **r, flow=flow)
                if flow is not None and not FLOW_RANGE[0] <= flow <= FLOW_RANGE[1]:
                    odd.append(f"{sym} {flow:.2f}×")
                if r["coverage"] < LOW_COVERAGE:
                    low.append(f"{sym} {r['coverage']:.0%}")
            if low:
                e._say("feed_check", f"The live feed missed volume that Alpaca shows: {', '.join(low)}. It may not cover every exchange.", alert=True)
            if odd:
                e._say("flow_check", f"Order flow in the live feed differs from the prices used for testing: {', '.join(odd)}. Signals may be weaker or stronger than tested.", alert=True)
    elif live:
        for sym in live:
            src, dst = e.live_store.path(day, sym), e.store.path(day, sym)
            if not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)


def refresh_profiles(repo: Repo, store: BarStore) -> date | None:
    """Profiles for the next session, and each stock's longer-term habits."""
    days = store.days()
    if not days:
        return None
    as_of = next_trading_day(days[-1])
    repo.save_profiles(as_of, store.profiles_before(as_of, days), behavior(repo, store, days[-MAX_DAYS:]))
    return as_of


def behavior(repo: Repo, store: BarStore, days: list[date]) -> dict[str, dict[str, Any]]:
    """How strongly each stock follows QQQ and the rest of its group, from one-minute returns."""
    minute: dict[str, list[np.ndarray]] = {s: [] for s in ALL_SYMBOLS}
    for d in days:
        for s in ALL_SYMBOLS:
            c = store.columns(d, s)
            grid = np.arange(c["ts"][0], c["ts"][-1], 60)
            px = c["c"][np.searchsorted(c["ts"], grid, side="right") - 1]
            r = np.full(390, np.nan)
            step = np.diff(px) / px[:-1]
            r[:len(step)] = step[:390]
            minute[s].append(r)
    rets = {s: np.concatenate(v) for s, v in minute.items()}

    def follow(a: np.ndarray, b: np.ndarray) -> dict[str, float | None]:
        ok = ~(np.isnan(a) | np.isnan(b))
        if ok.sum() < 100 or a[ok].std() == 0 or b[ok].std() == 0:
            return {"beta": None, "correlation": None}
        c = np.cov(a[ok], b[ok])
        return {"beta": round(float(c[0, 1] / c[1, 1]), 2), "correlation": round(float(np.corrcoef(a[ok], b[ok])[0, 1]), 2)}

    out = {}
    for s in SYMBOLS:
        guide = "KBE" if STOCKS[s].rules.get("guide") == "KBE" else "QQQ"
        peers = [p for p in SYMBOLS if p != s and STOCKS[p].group == STOCKS[s].group]
        out[s] = {
            "days": len(days), "guide": guide, "vs_guide": follow(rets[s], rets[guide]),
            "group": STOCKS[s].group, "peers": peers,
            "vs_group": follow(rets[s], np.mean([rets[p] for p in peers], axis=0)) if peers else None,
        }
    return out


async def refresh_calendar(repo: Repo, user_agent: str, day: date) -> None:
    if user_agent:
        rows = [r for r in await calendars.bls(user_agent) if r["day"] >= day]
        if rows:
            repo.replace_calendar("BLS", day, rows)


async def refresh_companies(repo: Repo, cfg: Any, day: date) -> None:
    """New filings, and how each stock moved after past reports."""
    if not cfg.sec_user_agent:
        return
    sec = Sec(cfg.sec_user_agent)
    daily: dict[str, dict[date, float]] = {}
    if cfg.has_alpaca:
        a = AlpacaHistory(cfg.alpaca_key, cfg.alpaca_secret)
        bars = await a.bars(SYMBOLS, "1Day", (day - timedelta(days=2200)).isoformat(), day.isoformat())
        daily = {s: {date.fromisoformat(b["t"][:10]): b["c"] for b in rows} for s, rows in bars.items()}
    for s in STOCKS.values():
        repo.save_fundamentals(s.symbol, await sec.fundamentals(s.cik))
        reports = await sec.report_dates(s.cik, [{k: e[k] for k in ("day", "time", "confirmed", "source")} for e in repo.earnings(s.symbol) if e["source"] == SOURCE])
        for r in reports:
            r["reaction_pct"] = reaction(daily.get(s.symbol, {}), r["day"], r["time"])
        repo.save_past_earnings(s.symbol, reports, SOURCE)
        await asyncio.sleep(0.2)  # well under the SEC's ten requests a second


def reaction(closes: dict[date, float], day: date, at: str) -> float | None:
    """Close-to-close move of the first session that could react to a report."""
    late = at >= "12:00"
    after = next_trading_day(day) if late else day
    before = day if late else previous_trading_day(day)
    a, b = closes.get(before), closes.get(after)
    return round((b / a - 1) * 100, 2) if a and b else None


async def refresh_fx(repo: Repo, day: date) -> None:
    repo.save_fx(await fx.usd_ils(day - timedelta(days=14), day), "Bank of Israel")


def clean_up(repo: Repo, store: BarStore, day: date) -> None:
    store.prune_raw(day)
    for d, rows in repo.pop_old_decisions(day - timedelta(days=90)).items():
        store.archive_decisions(d, rows)
        repo.delete_decisions(d)

