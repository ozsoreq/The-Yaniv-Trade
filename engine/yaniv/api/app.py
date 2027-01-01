"""HTTP and WebSocket interface of the engine. The web app talks only to this."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
from contextlib import asynccontextmanager
from datetime import date, time, timedelta
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request, Response, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

from .. import __version__, capabilities, diagnose, gates, results
from ..capabilities import SettingsError, diff_settings, validate
from ..clock import is_trading_day, ny_today
from ..config import Config
from ..costs import FeeTable, expenses
from ..live import EngineError, LiveEngine
from ..market.events import BY_USER, KINDS
from ..sources.alerts import Alerts
from ..store import db
from ..store.files import R2, BarStore
from ..store.repo import Repo
from ..testlab import report
from ..testlab.lab import describe_drills
from ..testlab.manager import RunError
from ..universe import SETUP_LABELS, STOCKS, SYMBOLS
from .auth import Auth
from .hub import Hub
from .limit import BodyLimit
from .plays import add_charts, add_plays, add_records

log = logging.getLogger(__name__)
Who = Any  # the signed-in user, from Depends
RowId = Annotated[int, Path(ge=1, lt=2**31)]
Slider = Annotated[float, Query(allow_inf_nan=False)]
LIST_DAYS = 90  # how far ahead the calendar shows public events
FAR_DAYS = 730


class Confirm(BaseModel):
    confirm: str = ""


class ModeIn(Confirm):
    mode: Literal["paper", "live"]
    passkey: dict | None = None  # a fresh answer, needed for live


class RiskModeIn(BaseModel):
    version: int | None = None  # None before the first training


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
    far: bool = False  # yes, more than 90 days ahead


class EarningsIn(BaseModel):
    day: date
    time: str | None = None


Price = Annotated[float, Field(strict=True, ge=0, lt=1e9, allow_inf_nan=False)]


class BrokerPrices(BaseModel):
    label: str = Field(min_length=1, max_length=60)
    commission_per_share: Price
    commission_min: Price
    clearing_per_share: Price
    data_monthly: Price
    note: str = Field("", max_length=300)


class Regulatory(BaseModel):
    sec_per_million: Price
    finra_per_share: Price
    finra_max: Price


class Hosting(BaseModel):
    server_monthly: Price
    database_monthly: Price
    interface_monthly: Price
    storage_monthly: Price
    server_hourly: Price
    storage_gb_monthly: Price


class PriceTable(BaseModel):
    active_broker: str
    brokers: dict[str, BrokerPrices] = Field(max_length=12)
    regulatory: Regulatory
    slippage_per_share: Price
    hosting: Hosting
    tax_pct: Annotated[Price, Field(le=100)]


class FeesIn(BaseModel):
    doc: dict
    applies_from: date


class SetupIn(BaseModel):
    label: str = ""
    settings: dict | None = None
    risk_mode: Literal["low", "high"] | None = None


class RunIn(BaseModel):
    kind: Literal["replay", "follow", "compare"]
    from_: str | None = Field(None, alias="from")
    to: str | None = None
    speed: float = Field(1, allow_inf_nan=False)
    symbols: list[str] | None = None
    start_money: float = Field(10_000, allow_inf_nan=False)
    settings: dict | None = None
    risk_mode: Literal["low", "high"] | None = None  # instead of settings
    variants: list[SetupIn] | None = Field(None, max_length=2)
    double_costs: bool = False
    label: str = ""


class RunCommand(BaseModel):
    cmd: Literal["pause", "resume", "stop", "speed", "drill", "kill", "rearm"]
    value: float | None = Field(None, allow_inf_nan=False)
    key: str | None = None


class CopyIn(Confirm):
    variant: int | None = None


class Passkey(BaseModel):
    credential: dict
    name: str = "Passkey"
    code: str = ""


class SetupCode(BaseModel):
    code: str = ""
    passkey: dict | None = None  # a fresh answer from an existing passkey, needed to add another


class Fresh(BaseModel):
    passkey: dict | None = None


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
    engine.on_idle = lambda: os.kill(os.getpid(), signal.SIGTERM)  # `yaniv serve` ends in a cleaner way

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
    app.add_middleware(BodyLimit)
    app.add_middleware(CORSMiddleware, allow_origins=[cfg.ui_origin], allow_methods=["*"], allow_headers=["authorization", "content-type"])
    app.state.engine, app.state.repo, app.state.store, app.state.auth = engine, repo, store, auth
    me = Depends(auth.require)

    # Handlers that use the database are plain functions: they run in worker threads, so a slow database holds up
    # neither trading nor the kill switch. `changing` lets one change at a time check, save and apply.
    changing = engine.changing

    for err in (EngineError, SettingsError, RunError, gates.GateError):
        app.add_exception_handler(err, lambda _, e: JSONResponse({"detail": str(e)}, 409))

    @app.exception_handler(RequestValidationError)
    async def not_valid(_: Request, e: RequestValidationError) -> JSONResponse:
        where = {str(x["loc"][-1]) for x in e.errors() if x.get("loc")}
        return JSONResponse({"detail": f"Something in the request is not valid: {', '.join(sorted(where)[:5])}."}, 422)

    # -- open to everyone ----------------------------------------------------------------------------

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True}

    @app.get("/auth/status")
    def auth_status() -> dict[str, bool]:
        return auth.status()

    @app.post("/auth/register/options")
    def register_options(body: SetupCode, request: Request) -> dict:
        if (kind := auth.may_register(body.code, _token(request))) == "another":
            auth.fresh(body.passkey)
        return auth.register_options(kind)

    @app.post("/auth/register")
    def register(body: Passkey, request: Request) -> dict[str, str]:
        with changing:
            kind = auth.may_register(body.code, _token(request))
            token = auth.register(body.credential, body.name, kind)
            if kind == "recovery":  # the lost device may still be signed in
                end_sessions()
                token = auth.issue()
                engine.alerts.send("A new passkey was added with the recovery code, and every device was signed out. If this was not you, remove RECOVERY_CODE and the passkey.")
            return {"token": token}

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

        await hub.serve(socket, auth.expires, snapshot)

    # -- sessions and passkeys ---------------------------------------------------------------------------

    @app.post("/auth/check/options")
    def check_options(_: Who = me) -> dict:
        return auth.ask("check")

    @app.get("/auth/passkeys")
    def list_passkeys(_: Who = me) -> list[dict]:
        return auth.passkeys()

    @app.post("/auth/passkeys/{passkey_id}/remove")
    def remove_passkey(passkey_id: str, body: Fresh, _: Who = me) -> dict[str, str]:
        """Ends every session too, because the lost device may still be signed in. The caller gets a new one."""
        auth.fresh(body.passkey)
        auth.remove_passkey(passkey_id)
        end_sessions()
        return {"token": auth.issue()}

    @app.get("/auth/look-key")
    def get_look_key(_: Who = me) -> dict:
        return auth.look_key()

    @app.post("/auth/look-key")
    def make_look_key(body: Fresh, _: Who = me) -> dict:
        """A key with which a helper sees everything on these screens, and can change nothing."""
        auth.fresh(body.passkey)
        return {"key": auth.make_look_key(), **auth.look_key()}

    @app.delete("/auth/look-key")
    def end_look_key(_: Who = me) -> dict:
        auth.end_look_key()
        return auth.look_key()

    @app.post("/auth/sign-out-everywhere")
    def sign_out_everywhere(who: Who = me) -> dict:
        end_sessions()
        repo.audit(who, "signed out everywhere")
        return {"ok": True}

    def end_sessions() -> None:
        auth.end_all_sessions()
        engine._on_loop(hub.sign_out)

    # -- status and control ----------------------------------------------------------------------------

    @app.get("/status")
    def status(_: Who = me) -> dict:
        return {**engine.status(), "version": __version__}

    # The kill switch runs on the event loop itself and needs neither the database nor a free thread
    @app.post("/kill")
    async def kill(who: Who = me) -> dict:
        engine.kill(who)
        return {"killed": True, "saved": await engine.saved()}

    @app.post("/rearm")
    def rearm(body: Confirm, who: Who = me) -> dict:
        if body.confirm.strip().upper() != "RESUME":
            raise EngineError("Type RESUME to release the kill switch.")
        with changing:
            engine.rearm(who)
        return {"killed": False}

    @app.post("/mode")
    def set_mode(body: ModeIn, who: Who = me) -> dict:
        with changing:
            engine.request_mode(body.mode, body.confirm, who, lambda: auth.fresh(body.passkey))
        return {"mode": body.mode}

    @app.get("/audit")
    def audit(_: Who = me) -> list[dict]:
        return repo.audit_rows()

    @app.get("/diagnostics")
    def diagnostics(_: Who = me) -> dict:
        return {**diagnose.machine(cfg.data_dir), "learning": engine.nightly.look(), "charts": {**engine.chart_study.look(), "now": engine.charts.view()}, "log": diagnose.last_lines(cfg.data_dir)}

    @app.get("/feed-checks")
    def feed_checks(_: Who = me) -> list[dict]:
        return repo.feed_checks()

    # -- gates -------------------------------------------------------------------------------------------

    @app.get("/gates")
    def get_gates(_: Who = me) -> dict:
        trial = {k: v for k, v in (repo.get("trial") or {}).items() if k != "fees"}
        return {"gates": gates.status(repo), "live_locked": gates.live_allowed(repo), "looks": repo.get("gate2_looks", []),
                "trial": {**trial, "days": len(gates.trial_days(repo)), "needed": gates.TRIAL_DAYS},
                "live_cap": repo.get("live_cap"), "scale_up_blocked": gates.scale_up_blocked(repo, ny_today())}

    @app.post("/gates/{n}/check")
    def check_gate(n: int, who: Who = me) -> dict:
        match n:
            case 1:
                r = gates.check_data(store)
            case 3:
                r = gates.check_drills(repo)
            case 4:
                if engine.trader:
                    raise EngineError("This check replays weeks of prices, which would slow down trading. Run it after the market closes.")
                r = gates.check_paper(repo, gates.replay_trial(repo, store))
            case 5:
                r = gates.check_small_live(repo)
            case 2:
                raise EngineError("This gate replays two years of prices, so it runs from the command line: yaniv gate 2")
            case _:
                raise HTTPException(404)
        return gates.record(repo, n, r, who)

    @app.post("/trial/start")
    def start_trial(who: Who = me) -> dict:
        if engine.mode != "paper":
            raise EngineError("The mock trial runs in Mock mode.")
        if engine.delay_s:
            raise EngineError("The mock trial needs live prices from a tastytrade account. Prices that arrive late cannot prove that live trading works.")
        with changing:
            return gates.start_trial(repo, engine.now(), who)

    @app.post("/trial/end")
    def end_trial(body: Confirm, who: Who = me) -> dict:
        if body.confirm.strip().upper() != "END TRIAL":
            raise EngineError("Type END TRIAL to confirm. Its days will not count.")
        with changing:
            return gates.end_trial(repo, who)

    @app.post("/scale-up")
    def scale_up(body: Confirm, who: Who = me) -> dict:
        if body.confirm.strip().upper() != "DOUBLE":
            raise EngineError("Type DOUBLE to confirm.")
        with changing:
            return {"usd": engine.scale_up(who)}

    # -- capabilities --------------------------------------------------------------------------------------

    @app.get("/capabilities")
    def get_capabilities(_: Who = me) -> dict:
        v, doc = repo.settings()
        return {"version": v, "doc": doc, "meta": capabilities.describe(), "symbols": SYMBOLS, "locked": engine.mode == "paper" and engine.trial_running(),
                "mode": engine.mode, "versions": repo.versions(db.capabilities)}

    @app.get("/capabilities/stocks")
    def each_stock(_: Who = me) -> dict:
        """What the settings come to for each stock, with the prices up to the last stored day."""
        as_of, profiles = repo.profiles()
        return {"as_of": as_of, "stocks": capabilities.each_day(repo.settings()[1], repo.instructions()[1], profiles)}

    @app.put("/capabilities")
    def put_capabilities(body: SettingsIn, who: Who = me) -> dict:
        with changing:
            v, old = repo.settings()
            if body.base_version != v:
                raise EngineError("The settings changed since you opened this page. Reload it and try again.")
            clean = engine.check_settings(body.doc, body.confirm)
            engine.modes.choose(None, who)  # the newest choice counts
            changes = diff_settings(old, clean)
            if not changes and clean == old:  # a stock's own value may equal the one for all stocks, and is still a choice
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
    def put_stock(symbol: str, body: StockIn, who: Who = me) -> dict:
        with changing:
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
    def put_earnings(symbol: str, body: EarningsIn, who: Who = me) -> dict:
        with changing:
            s = _stock(symbol)
            if body.day < ny_today():
                raise HTTPException(422, "That date has already passed.")
            if body.day > ny_today() + timedelta(days=FAR_DAYS):
                raise HTTPException(422, "That date is more than two years away.")
            if not is_trading_day(body.day):
                raise HTTPException(422, "The market is closed on that day.")
            repo.confirm_earnings(s.symbol, body.day, _time(body.time), BY_USER)
            repo.audit(who, "earnings date set", {"stock": s.symbol, "day": body.day.isoformat(), "time": body.time})
            engine.apply_settings()
            return {"ok": True}

    @app.get("/calendar")
    def get_calendar(_: Who = me) -> dict:
        today = ny_today()
        near = today + timedelta(days=LIST_DAYS)
        rows = repo.calendar_rows(today, today + timedelta(days=FAR_DAYS))
        return {"events": [r for r in rows if r["day"] <= near or r["source"] == BY_USER], "kinds": KINDS, "far_days": LIST_DAYS}

    @app.post("/calendar")
    def add_event(body: EventIn, who: Who = me) -> dict:
        with changing:
            if body.kind not in KINDS or body.kind == "earnings":
                raise HTTPException(422, "Choose a kind of event. Earnings dates are set on the stock's page.")
            if body.symbol and body.symbol not in STOCKS:
                raise HTTPException(422, "That is not one of the stocks that are traded.")
            if body.end_day and body.end_day < body.day:
                raise HTTPException(422, "The last day is before the first.")
            today, last = ny_today(), body.end_day or body.day
            if last < today:
                raise HTTPException(422, "That date has already passed.")
            if last > today + timedelta(days=FAR_DAYS):
                raise HTTPException(422, "That date is more than two years away.")
            if body.day > today + timedelta(days=LIST_DAYS) and not body.far:
                raise EngineError(f"That is more than {LIST_DAYS} days away. Check the year, then confirm it.")
            repo.add_calendar(**{**body.model_dump(exclude={"far"}), "time": _time(body.time), "symbol": body.symbol or None}, confirmed=True, source=BY_USER)
            repo.audit(who, "event added", body.model_dump(mode="json"))
            engine.apply_settings()
            return {"ok": True}

    @app.delete("/calendar/{row_id}")
    def delete_event(row_id: RowId, who: Who = me) -> dict:
        with changing:
            repo.delete_calendar(row_id)
            repo.audit(who, "event deleted", {"event": row_id})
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
    def put_fees(body: FeesIn, who: Who = me) -> dict:
        with changing:
            engine.check_unlocked()
            try:
                doc = PriceTable.model_validate(body.doc).model_dump()
                assert doc["active_broker"] in doc["brokers"]
            except (ValidationError, AssertionError):
                raise HTTPException(422, "The price table is incomplete or has a number that is not valid.") from None
            now = repo.fees()["applies_from"]
            if body.applies_from.isoformat() < now:
                raise HTTPException(422, f"The current prices apply from {now}. Choose that day or a later one.")
            doc["applies_from"] = body.applies_from.isoformat()
            v = repo.add_version(db.fee_rates, doc, "Edited in the app", applies_from=body.applies_from)
            repo.audit(who, "prices changed", {"version": v, "applies_from": body.applies_from.isoformat()})
            return {"version": v}

    @app.get("/weights")
    def get_weights(_: Who = me) -> list[dict]:
        return repo.weight_versions()

    @app.post("/weights/{version}/{decision}")
    def decide(version: RowId, decision: Literal["approve", "reject"], who: Who = me) -> dict:
        with changing:
            engine.check_unlocked()
            if not repo.decide_weights(version, decision == "approve"):
                raise EngineError("Those weights are no longer waiting for a decision.")
            repo.audit(who, f"weights {decision}d" if decision == "approve" else "weights rejected", {"version": version})
            engine.apply_settings()
            return {"ok": True}

    # -- risk modes ----------------------------------------------------------------------------------------------------------

    @app.get("/modes")
    def get_modes(_: Who = me) -> dict:
        return {**engine.modes.view(), "test_first": engine.runs.busy()}

    @app.post("/modes/{mode}")
    def use_mode(mode: Literal["low", "high"], body: RiskModeIn, who: Who = me) -> dict:
        with changing:
            engine.check_unlocked()
            if engine.mode == "live":
                raise EngineError("Switch to mock first. A new model is tried with pretend money before it trades real money.")
            try:
                now = engine.modes.use(mode, body.version, who, engine.check_settings)
            except ValueError as e:
                raise EngineError(str(e)) from None
            engine.apply_settings()
            return {"in_use": now}

    @app.delete("/modes/next")
    def forget_mode(who: Who = me) -> dict:
        """Stay on the custom settings when the training is done."""
        with changing:
            engine.modes.choose(None, who)
            return {"ok": True}

    # -- the coach ---------------------------------------------------------------------------------------------------------

    @app.get("/coach")
    def get_coach(_: Who = me) -> dict:
        return {**engine.coach.view(), "reports": engine.coach.reports()}

    @app.get("/day-news")
    def get_day_news(_: Who = me) -> dict:
        """Whether news and the kind of day would help. It only measures."""
        return engine.day_news.view()

    @app.get("/wide")
    def get_wide(_: Who = me) -> dict:
        """Whether holding longer, learning from many stocks and two models would choose better trades."""
        return engine.wide.view()

    @app.get("/slow")
    def get_slow(_: Who = me) -> dict:
        """Whether holding strong stocks for weeks would have beaten an index fund. It only measures."""
        return engine.slow.view()

    @app.post("/coach/{version}/{decision}")
    def decide_coach(version: RowId, decision: Literal["approve", "reject"], who: Who = me) -> dict:
        with changing:
            engine.check_unlocked()
            if decision == "approve" and engine.mode == "live":
                raise EngineError("Switch to mock first. New settings are tried with pretend money before they trade real money.")
            try:
                engine.coach.decide(version, decision == "approve", who, engine.check_settings)
            except ValueError as e:
                raise EngineError(str(e)) from None
            engine.apply_settings()
            return {"ok": True}

    add_plays(app, engine, repo, me)
    add_charts(app, engine, repo, me)
    add_records(app, engine, repo, me)

    # -- test tab ----------------------------------------------------------------------------------------------------------

    @app.get("/tests/options")
    def test_options(_: Who = me) -> dict:
        days = store.days()
        usable = days[5:]
        return {"days": [d.isoformat() for d in usable], "sources": {d.isoformat(): store.source(d) for d in usable[-120:]},
                "history": engine.history.view(), "drills": describe_drills(), "live_prices": engine.live_day() is not None, "drill_state": repo.get("drills", {})}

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
            r["risk_mode"] = cfg_.get("risk_mode") if r["kind"] != "compare" else None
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
        r = _run(run_id)
        two = [v["settings"] for v in r["config"].get("variants") or []]
        return {**r, "differences": diff_settings(*two) if len(two) == 2 else []}

    @app.delete("/tests/{run_id}")
    def delete_test(run_id: str, who: Who = me) -> dict:
        if run_id in engine.runs.active:
            raise EngineError("Stop the test first.")
        _run(run_id)
        repo.delete_run(run_id)
        report.path(store.root, run_id).unlink(missing_ok=True)
        repo.audit(who, "test deleted", {"test": run_id})
        return {"ok": True}

    @app.post("/tests/{run_id}/command")
    async def command(run_id: str, body: RunCommand, _: Who = me) -> dict:
        if not await engine.runs.command(run_id, body.model_dump(exclude_none=True)):
            raise EngineError("That test is not running.")
        return {"ok": True}

    @app.get("/tests/{run_id}/log")
    def test_log(run_id: str, _: Who = me) -> Response:
        if run_id in engine.runs.active:
            raise EngineError("The log is ready when the test has ended.")
        return Response(report.text(_run(run_id), store.root), media_type="text/plain; charset=utf-8",
                        headers={"content-disposition": f'attachment; filename="test-{run_id}.txt"'})

    @app.get("/tests/{run_id}/expenses")
    def test_expenses(run_id: str, variant: int | None = None, trade_share: Slider = 1.0, size_mult: Slider = 1.0, slippage_mult: Slider = 1.0,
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

    def _used(run_id: str, variant: int | None) -> dict:
        c = _run(run_id)["config"]
        return c["variants"][variant or 0] if c.get("variants") else c

    def _copy_doc(used: dict) -> dict:
        if not used.get("risk_mode"):
            return validate(used["settings"], engine.mode)
        r = engine.modes.latest()
        if r is None or r["version"] != used["training"]:
            raise EngineError("The model was trained again after this test. Choose the mode on the Capabilities screen instead.")
        if engine.mode == "live":
            raise EngineError("Switch to mock first. A new model is tried with pretend money before it trades real money.")
        return validate(engine.modes.settings(used["risk_mode"], r), engine.mode)

    @app.get("/tests/{run_id}/copy")
    def preview_copy(run_id: str, variant: int | None = None, _: Who = me) -> dict:
        v, old = repo.settings()
        return {"version": v, "changes": diff_settings(old, _copy_doc(_used(run_id, variant)))}

    @app.post("/tests/{run_id}/copy")
    def copy_settings(run_id: str, body: CopyIn, who: Who = me) -> dict:
        with changing:
            v, old = repo.settings()
            used = _used(run_id, body.variant)
            clean = engine.check_settings(_copy_doc(used), body.confirm)
            changes = diff_settings(old, clean)
            if mode := used.get("risk_mode"):  # its settings belong to its model
                engine.modes.use(mode, used["training"], who, engine.check_settings)
                engine.apply_settings()
                return {"version": repo.settings()[0], "changes": changes}
            engine.modes.choose(None, who)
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
            raise HTTPException(404, "That is not one of the stocks that are traded.")
        return STOCKS[symbol.upper()]

    return app


def _token(request: Request) -> str:
    return request.headers.get("authorization", "").partition(" ")[2]
