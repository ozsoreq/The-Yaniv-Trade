"""HTTP and WebSocket interface of the engine. The web app talks only to this."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
from contextlib import asynccontextmanager
from datetime import date, time, timedelta
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .. import __version__, capabilities, gates, results
from ..capabilities import SettingsError, diff_settings, validate
from ..clock import is_trading_day, ny_today
from ..config import Config
from ..costs import FeeTable, expenses
from ..live import EngineError, LiveEngine
from ..market.events import KINDS
from ..sources.alerts import Alerts
from ..store import db
from ..store.files import R2, BarStore
from ..store.repo import Repo
from ..testlab.lab import describe_drills
from ..testlab.manager import RunError
from ..universe import SETUP_LABELS, STOCKS, SYMBOLS
from .auth import Auth
from .hub import Hub

log = logging.getLogger(__name__)
Who = Any  # the signed-in user, from Depends


class Confirm(BaseModel):
    confirm: str = ""


class ModeIn(Confirm):
    mode: Literal["paper", "live"]


class SettingsIn(Confirm):
    doc: dict
    base_version: int
    note: str = Field("", max_length=200)


class StockIn(BaseModel):
    base_version: int
    active: bool
    moves_it: str = Field(max_length=600)
    how: str = Field(max_length=600)
    stay_out: str = Field(max_length=600)
    notes: str = Field("", max_length=2000)


class EventIn(BaseModel):
    kind: str
    day: date
    end_day: date | None = None
    time: str | None = None
    symbol: str | None = None
    title: str = Field("", max_length=120)


class EarningsIn(BaseModel):
    day: date
    time: str | None = None


class FeesIn(BaseModel):
    doc: dict
    applies_from: date


class RunIn(BaseModel):
    kind: Literal["replay", "follow", "compare"]
    from_: str | None = Field(None, alias="from")
    to: str | None = None
    speed: float = 1
    symbols: list[str] | None = None
    start_money: float = 10_000
    settings: dict | None = None
    variants: list[dict] | None = None
    double_costs: bool = False
    label: str = ""


class RunCommand(BaseModel):
    cmd: Literal["pause", "resume", "stop", "speed", "drill", "kill", "rearm"]
    value: float | None = None
    key: str | None = None


class CopyIn(Confirm):
    variant: int | None = None


class Passkey(BaseModel):
    credential: dict
    name: str = "Passkey"
    code: str = ""


class SetupCode(BaseModel):
    code: str = ""


def _time(v: str | None) -> str | None:
    if not v:
        return None
    try:
        return time.fromisoformat(v).strftime("%H:%M")
    except ValueError:
        raise HTTPException(422, "Write the time as HH:MM, New York time.") from None


def create_app(cfg: Config | None = None, **engine_options: Any) -> FastAPI:
    cfg = cfg or Config()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    repo = Repo(db.connect(cfg.db_url))
    repo.seed()
    remote = R2(cfg.r2_endpoint, cfg.r2_bucket, cfg.r2_key, cfg.r2_secret) if cfg.r2_endpoint and cfg.r2_bucket else None
    store = BarStore(cfg.data_dir, remote)
    auth, hub = Auth(cfg, repo), Hub()
    engine = LiveEngine(cfg, repo, store, hub.publish, Alerts(cfg.telegram_token, cfg.telegram_chat), **engine_options)
    engine.viewers = lambda: len(hub)
    engine.on_idle = lambda: os.kill(os.getpid(), signal.SIGTERM)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if remote:
            asyncio.get_running_loop().run_in_executor(None, store.restore)
        task = asyncio.create_task(engine.run())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await engine.close()

    app = FastAPI(title="Yaniv Trade engine", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(CORSMiddleware, allow_origins=[cfg.ui_origin], allow_methods=["*"], allow_headers=["authorization", "content-type"])
    app.state.engine, app.state.repo, app.state.store, app.state.auth = engine, repo, store, auth
    me = Depends(auth.require)

    for err in (EngineError, SettingsError, RunError):
        app.add_exception_handler(err, lambda _, e: JSONResponse({"detail": str(e)}, 409))

    # -- open to everyone ----------------------------------------------------------------------------

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True}

    @app.get("/auth/status")
    def auth_status() -> dict[str, bool]:
        return auth.status()

    @app.post("/auth/register/options")
    def register_options(body: SetupCode, request: Request) -> dict:
        auth.may_register(body.code, request.headers.get("authorization", "").partition(" ")[2])
        return auth.register_options()

    @app.post("/auth/register")
    def register(body: Passkey, request: Request) -> dict[str, str]:
        auth.may_register(body.code, request.headers.get("authorization", "").partition(" ")[2])
        return {"token": auth.register(body.credential, body.name)}

    @app.post("/auth/login/options")
    def login_options() -> dict:
        return auth.login_options()

    @app.post("/auth/login")
    def login(body: Passkey) -> dict[str, str]:
        return {"token": auth.login(body.credential)}

    @app.websocket("/ws")
    async def ws(socket: WebSocket) -> None:
        if (origin := socket.headers.get("origin")) and origin != cfg.ui_origin:
            await socket.close(4403)
            return

        def snapshot(ch: str) -> dict | None:
            if ch == "live":
                return engine.snapshot()
            run = engine.runs.active.get(ch.partition(":")[2])
            return {"t": "snapshot", **run.snapshot()} if run else {"t": "gone"}

        await hub.serve(socket, auth.valid, snapshot)

    # -- status and control ----------------------------------------------------------------------------

    @app.get("/status")
    def status(_: Who = me) -> dict:
        today = [d for d in repo.daily(engine.mode, ny_today())]
        return {**engine.status(), "today": today[0] if today else None, "version": __version__}

    # The kill switch runs on the event loop itself, so a busy database or thread pool cannot hold it up
    @app.post("/kill")
    async def kill(who: Who = me) -> dict:
        if engine.trader:
            engine.trader.kill()
        await asyncio.to_thread(engine.kill_record, who)
        return {"killed": True}

    @app.post("/rearm")
    async def rearm(body: Confirm, who: Who = me) -> dict:
        if body.confirm.strip().upper() != "RESUME":
            raise EngineError("Type RESUME to release the kill switch.")
        engine.rearm(who)
        return {"killed": False}

    @app.post("/mode")
    async def set_mode(body: ModeIn, who: Who = me) -> dict:
        engine.request_mode(body.mode, body.confirm, who)
        return {"mode": engine.mode}

    @app.get("/audit")
    def audit(_: Who = me) -> list[dict]:
        return repo.audit_rows()

    @app.get("/feed-checks")
    def feed_checks(_: Who = me) -> list[dict]:
        return repo.feed_checks()

    # -- gates -------------------------------------------------------------------------------------------

    @app.get("/gates")
    def get_gates(_: Who = me) -> dict:
        trial = repo.get("trial") or {}
        days = len(repo.daily("paper", date.fromisoformat(trial["start"]))) if trial.get("start") else 0
        return {"gates": gates.status(repo), "live_locked": gates.live_allowed(repo), "trial": {**trial, "days": days, "needed": gates.TRIAL_DAYS},
                "live_cap": repo.get("live_cap"), "scale_up_blocked": gates.scale_up_blocked(repo, ny_today())}

    @app.post("/gates/{n}/check")
    def check_gate(n: int, who: Who = me) -> dict:
        match n:
            case 1:
                r = gates.check_data(store)
            case 3:
                r = gates.check_drills(repo)
            case 4:
                r = gates.check_paper(repo, _replay_trial(repo, store))
            case 5:
                r = gates.check_small_live(repo)
            case 2:
                raise EngineError("This gate replays two years of prices, so it runs from the command line: yaniv gate 2")
            case _:
                raise HTTPException(404)
        return gates.record(repo, n, r, who)

    @app.post("/trial/start")
    async def start_trial(who: Who = me) -> dict:
        if engine.mode != "paper":
            raise EngineError("The paper trial runs in Paper mode.")
        for n in (1, 2, 3):
            if not gates.passed(repo, n):
                raise EngineError(f"Gate {n} ({gates.TITLES[n].lower()}) must pass before the paper trial.")
        weights, _info = repo.active_weights()
        trial = {"start": ny_today().isoformat(), "active": True, "settings_version": repo.settings()[0],
                 "instructions_version": repo.instructions()[0], "weights_version": weights.version}
        repo.set("trial", trial)
        repo.audit(who, "paper trial started", trial)
        return trial

    @app.post("/trial/end")
    async def end_trial(body: Confirm, who: Who = me) -> dict:
        if body.confirm.strip().upper() != "END TRIAL":
            raise EngineError("Type END TRIAL to confirm. Its days will not count.")
        repo.set("trial", {**(repo.get("trial") or {}), "active": False})
        repo.audit(who, "paper trial ended early")
        return repo.get("trial")

    @app.post("/scale-up")
    async def scale_up(body: Confirm, who: Who = me) -> dict:
        if body.confirm.strip().upper() != "DOUBLE":
            raise EngineError("Type DOUBLE to confirm.")
        return {"usd": engine.scale_up(who)}

    # -- capabilities --------------------------------------------------------------------------------------

    @app.get("/capabilities")
    def get_capabilities(_: Who = me) -> dict:
        v, doc = repo.settings()
        return {"version": v, "doc": doc, "meta": capabilities.describe(), "symbols": SYMBOLS, "locked": engine.mode == "paper" and engine.trial_running(),
                "mode": engine.mode, "versions": repo.versions(db.capabilities)}

    @app.put("/capabilities")
    async def put_capabilities(body: SettingsIn, who: Who = me) -> dict:
        v, old = repo.settings()
        if body.base_version != v:
            raise EngineError("The settings changed since you opened this page. Reload it and try again.")
        clean = engine.check_settings(body.doc, body.confirm)
        changes = diff_settings(old, clean)
        if not changes:
            return {"version": v, "changes": []}
        new = repo.add_version(db.capabilities, clean, body.note)
        repo.audit(who, "capabilities changed", {"from": v, "to": new, "changes": changes})
        engine.apply_settings()
        return {"version": new, "changes": changes}

    # -- stocks ------------------------------------------------------------------------------------------------

    @app.get("/stocks")
    def get_stocks(_: Who = me) -> list[dict]:
        _v, ins = repo.instructions()
        today = ny_today()
        coming: dict[str, dict] = {}
        for e in repo.earnings():
            if (e["end_day"] or e["day"]) >= today:
                coming.setdefault(e["symbol"], e)
        return [{"symbol": s.symbol, "name": s.name, "group": s.group, "active": ins[s.symbol]["active"], "how": ins[s.symbol]["how"],
                 "next_report": coming.get(s.symbol)} for s in STOCKS.values()]

    @app.get("/stocks/{symbol}")
    def get_stock(symbol: str, _: Who = me) -> dict:
        s = _stock(symbol)
        v, ins = repo.instructions()
        sv, settings = repo.settings()
        today = ny_today()
        reports = repo.earnings(s.symbol)
        as_of, profiles = repo.profiles()
        p = profiles.get(s.symbol)
        trades = [t for t in repo.trades(engine.mode) if t["symbol"] == s.symbol]
        own = {c.key: capabilities.effective(settings, s.symbol, c.key) for c in capabilities.CAPABILITIES}
        return {
            "symbol": s.symbol, "name": s.name, "group": s.group, "instructions": ins[s.symbol], "instructions_version": v,
            "settings_version": sv, "settings": own, "overrides": settings["stocks"].get(s.symbol, {}),
            "company": {"earnings_move": s.earnings_move, "earnings_source": s.earnings_source}, "fundamentals": repo.fundamentals(s.symbol),
            "next_reports": [r for r in reports if (r["end_day"] or r["day"]) >= today], "past_reports": [r for r in reports if r["day"] < today][-20:][::-1],
            "events": [r for r in repo.calendar_rows(today, today + timedelta(days=60)) if r["symbol"] in (None, s.symbol)],
            "profile": {"as_of": as_of, **p.to_dict()} if p else None, "behavior": (repo.behavior(s.symbol) or {}).get("doc"),
            "by": results.breakdown(trades), "setup_labels": SETUP_LABELS, "versions": repo.versions(db.stock_instructions, 10),
        }

    @app.put("/stocks/{symbol}")
    async def put_stock(symbol: str, body: StockIn, who: Who = me) -> dict:
        s = _stock(symbol)
        engine.check_unlocked()
        v, ins = repo.instructions()
        if body.base_version != v:
            raise EngineError("The instructions changed since you opened this page. Reload it and try again.")
        new = {**ins, s.symbol: {**ins[s.symbol], **body.model_dump(exclude={"base_version"})}}
        nv = repo.add_version(db.stock_instructions, new, f"{s.symbol} edited")
        repo.audit(who, "stock instructions changed", {"stock": s.symbol, "from": v, "to": nv})
        engine.apply_settings()
        return {"version": nv}

    @app.put("/stocks/{symbol}/earnings")
    async def put_earnings(symbol: str, body: EarningsIn, who: Who = me) -> dict:
        s = _stock(symbol)
        if body.day < ny_today():
            raise HTTPException(422, "That date has already passed.")
        if not is_trading_day(body.day):
            raise HTTPException(422, "The market is closed on that day.")
        repo.confirm_earnings(s.symbol, body.day, _time(body.time), "entered by you")
        repo.audit(who, "earnings date set", {"stock": s.symbol, "day": body.day.isoformat(), "time": body.time})
        engine.apply_settings()
        return {"ok": True}

    @app.get("/calendar")
    def get_calendar(_: Who = me) -> dict:
        today = ny_today()
        return {"events": repo.calendar_rows(today, today + timedelta(days=90)), "kinds": KINDS}

    @app.post("/calendar")
    async def add_event(body: EventIn, who: Who = me) -> dict:
        if body.kind not in KINDS or body.kind == "earnings":
            raise HTTPException(422, "Choose a kind of event. Earnings dates are set on the stock's page.")
        if body.symbol and body.symbol not in STOCKS:
            raise HTTPException(422, "That is not one of the ten stocks.")
        if body.end_day and body.end_day < body.day:
            raise HTTPException(422, "The last day is before the first.")
        repo.add_calendar(**{**body.model_dump(), "time": _time(body.time), "symbol": body.symbol or None}, confirmed=True, source="entered by you")
        repo.audit(who, "event added", body.model_dump(mode="json"))
        engine.apply_settings()
        return {"ok": True}

    @app.delete("/calendar/{row_id}")
    async def delete_event(row_id: int, who: Who = me) -> dict:
        repo.delete_calendar(row_id)
        repo.audit(who, "event deleted", {"id": row_id})
        engine.apply_settings()
        return {"ok": True}

    # -- results ---------------------------------------------------------------------------------------------------

    @app.get("/results")
    def get_results(mode: Literal["paper", "live"] = "paper", start: date | None = None, end: date | None = None, _: Who = me) -> dict:
        trades = repo.trades(mode, start, end)
        days = [d for d in repo.daily(mode, start) if end is None or d["day"] <= end]
        costs: dict[str, float] = {}
        for t in trades:
            for k, v in t["costs"].items():
                costs[k] = costs.get(k, 0.0) + v
        return {"days": days, "trades": trades[-500:], "count": len(trades), "net": round(sum(t["net"] for t in trades), 2),
                "gross": round(sum(t["gross"] for t in trades), 2), "cost": round(sum(costs.values()), 2), "costs": costs,
                "win_rate": sum(t["net"] > 0 for t in trades) / len(trades) if trades else None,
                "largest_drop": max((d["largest_drop"] or 0 for d in days), default=0), "by": results.breakdown(trades),
                "by_version": results.by_version(trades), "running_monthly": FeeTable(repo.fees()).running_monthly(), "setup_labels": SETUP_LABELS}

    @app.get("/results/export.csv")
    def export(mode: Literal["paper", "live"] = "live", start: date | None = None, end: date | None = None, _: Who = me) -> Response:
        text = results.export_csv(repo, repo.trades(mode, start, end), mode)
        return Response(text, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="trades-{mode}.csv"'})

    @app.get("/decisions")
    def get_decisions(day: date | None = None, _: Who = me) -> list[dict]:
        return repo.decisions(engine.mode, day or ny_today())

    @app.get("/prices/{symbol}")
    def get_prices(symbol: str, day: date, start: int, end: int, _: Who = me) -> dict:
        """Up to an hour of stored one-second prices, to draw a finished trade."""
        s = _stock(symbol)
        src = next((x for x in (store, engine.live_store) if x.has(day, s.symbol)), None)
        if src is None:
            return {"t": [], "p": []}
        c = src.columns(day, s.symbol)
        m = (c["ts"] >= start) & (c["ts"] <= min(end, start + 3600))
        return {"t": c["ts"][m].tolist(), "p": ((c["bid"][m] + c["ask"][m]) / 2).round(3).tolist()}

    # -- fees and weights ----------------------------------------------------------------------------------------------

    @app.get("/fees")
    def get_fees(_: Who = me) -> dict:
        return {"doc": repo.fees(), "versions": repo.versions(db.fee_rates)}

    @app.put("/fees")
    async def put_fees(body: FeesIn, who: Who = me) -> dict:
        doc = {**body.doc, "applies_from": body.applies_from.isoformat()}
        try:
            for b in doc["brokers"]:
                FeeTable(doc, b).round_trip_bps(200, 10, 0.02)
                FeeTable(doc, b).running_monthly()
            assert doc["active_broker"] in doc["brokers"] and 0 <= float(doc["tax_pct"]) <= 100
            assert _numbers(doc)
        except (KeyError, TypeError, ValueError, AssertionError):
            raise HTTPException(422, "The price table is incomplete or has a number that is not valid.") from None
        v = repo.add_version(db.fee_rates, doc, "Edited in the app", applies_from=body.applies_from)
        repo.audit(who, "prices changed", {"version": v, "applies_from": body.applies_from.isoformat()})
        return {"version": v}

    @app.get("/weights")
    def get_weights(_: Who = me) -> list[dict]:
        return repo.weight_versions()

    @app.post("/weights/{version}/{decision}")
    async def decide(version: int, decision: Literal["approve", "reject"], who: Who = me) -> dict:
        engine.check_unlocked()
        if not repo.decide_weights(version, decision == "approve"):
            raise EngineError("Those weights are no longer waiting for a decision.")
        repo.audit(who, f"weights {decision}d" if decision == "approve" else "weights rejected", {"version": version})
        if engine.trader and decision == "approve":
            engine.trader.weights = repo.active_weights()[0]
        return {"ok": True}

    # -- test tab ----------------------------------------------------------------------------------------------------------

    @app.get("/tests/options")
    def test_options(_: Who = me) -> dict:
        days = store.days()
        usable = days[5:]
        return {"days": [d.isoformat() for d in usable], "sources": {d.isoformat(): store.source(d) for d in usable[-120:]},
                "drills": describe_drills(), "live_prices": engine.live_day() is not None, "drill_state": repo.get("drills", {})}

    @app.get("/tests")
    def list_tests(_: Who = me) -> list[dict]:
        out = []
        for r in repo.runs():
            res = r.pop("result") or {}
            cfg_ = r.pop("config")
            r["summary"] = res.get("summary")
            r["variants"] = [{"label": v["label"], "summary": v["summary"]} for v in res.get("variants", [])]
            r["error"] = res.get("error")
            r["days"] = [cfg_["days"][0], cfg_["days"][-1]]
            out.append(r)
        return out

    @app.post("/tests")
    async def start_test(body: RunIn, who: Who = me) -> dict:
        req = body.model_dump(by_alias=True)
        if body.kind != "follow" and not body.from_:
            raise RunError("Choose a day.")
        for k in ("from", "to"):
            if req.get(k):
                try:
                    date.fromisoformat(req[k])
                except ValueError:
                    raise HTTPException(422, "Write dates as YYYY-MM-DD.") from None
        day = engine.live_day()
        run_id = await engine.runs.start(req, live_day=day, profiles=engine.live_profiles() if body.kind == "follow" else None)
        if body.kind == "follow":
            engine.catch_up(run_id)
        return {"id": run_id}

    @app.get("/tests/{run_id}")
    def get_test(run_id: str, _: Who = me) -> dict:
        return _run(run_id)

    @app.delete("/tests/{run_id}")
    async def delete_test(run_id: str, who: Who = me) -> dict:
        if run_id in engine.runs.active:
            raise EngineError("Stop the test first.")
        _run(run_id)
        repo.delete_run(run_id)
        repo.audit(who, "test deleted", {"id": run_id})
        return {"ok": True}

    @app.post("/tests/{run_id}/command")
    async def command(run_id: str, body: RunCommand, _: Who = me) -> dict:
        if not await engine.runs.command(run_id, body.model_dump(exclude_none=True)):
            raise EngineError("That test is not running.")
        return {"ok": True}

    @app.get("/tests/{run_id}/expenses")
    def test_expenses(run_id: str, variant: int | None = None, trade_share: float = 1.0, size_mult: float = 1.0, slippage_mult: float = 1.0,
                      _: Who = me) -> dict:
        r = _run(run_id)
        res = r["result"] or {}
        part = res["variants"][variant or 0] if res.get("variants") else res
        if "trades" not in part:
            raise EngineError("This test has no results yet.")
        c = r["config"]
        return expenses(part["trades"], part["summary"]["days"], c["start_money"], c["fees"], stress=c["stress"], run_hours=res.get("hours", 0.0),
                        storage_gb=store.size_gb([date.fromisoformat(d) for d in c["days"]]), trade_share=min(max(trade_share, 0.05), 3),
                        size_mult=min(max(size_mult, 0.1), 10), slippage_mult=min(max(slippage_mult, 0), 10))

    def _copy_doc(run_id: str, variant: int | None) -> dict:
        c = _run(run_id)["config"]
        doc = c["variants"][variant or 0]["settings"] if c.get("variants") else c["settings"]
        return validate(doc, engine.mode)

    @app.get("/tests/{run_id}/copy")
    def preview_copy(run_id: str, variant: int | None = None, _: Who = me) -> dict:
        v, old = repo.settings()
        return {"version": v, "changes": diff_settings(old, _copy_doc(run_id, variant))}

    @app.post("/tests/{run_id}/copy")
    async def copy_settings(run_id: str, body: CopyIn, who: Who = me) -> dict:
        v, old = repo.settings()
        clean = engine.check_settings(_copy_doc(run_id, body.variant), body.confirm)
        changes = diff_settings(old, clean)
        if changes:
            v = repo.add_version(db.capabilities, clean, f"Copied from test {run_id}")
            repo.audit(who, "settings copied from a test", {"test": run_id, "to": v, "changes": changes})
            engine.apply_settings()
        return {"version": v, "changes": changes}

    def _run(run_id: str) -> dict:
        r = repo.run(run_id)
        if r is None:
            raise HTTPException(404, "That test does not exist.")
        r["running"] = run_id in engine.runs.active
        return r

    def _stock(symbol: str):
        if symbol.upper() not in STOCKS:
            raise HTTPException(404, "That is not one of the ten stocks.")
        return STOCKS[symbol.upper()]

    return app


def _numbers(x: Any) -> bool:
    """No negative or infinite prices anywhere in the table."""
    if isinstance(x, dict):
        return all(_numbers(v) for v in x.values())
    if isinstance(x, bool) or isinstance(x, str):
        return True
    return isinstance(x, int | float) and 0 <= x < 1e9


def _replay_trial(repo: Repo, store: BarStore) -> dict[str, float] | None:
    """Replay the paper trial's days with the trial's own settings, for gate 4."""
    from ..backtest.runner import run_days

    trial = repo.get("trial") or {}
    if not trial.get("start"):
        return None
    days = [d["day"] for d in repo.daily("paper", date.fromisoformat(trial["start"]))]
    have = store.days()
    if not days or not set(days) <= set(have):
        return None
    first = repo.daily("paper", days[0])[0]
    r = run_days(store, days, repo.settings()[1], repo.instructions()[1], repo.active_weights()[0], FeeTable(repo.fees()),
                 repo.events(days[0], days[-1]), first["start_equity"])
    return {"net": sum(t["net"] for t in r.trades), "trades": len(r.trades)}

