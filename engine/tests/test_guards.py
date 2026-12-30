"""What stands between a mistake and real money: one engine, recovery, the chain of gates, and fresh checks."""

from __future__ import annotations

import asyncio
import copy
import json
import time
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from conftest import DAY, pass_gates
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from test_algorithm import Bench, S, _days, settings_with
from test_live import Clock, Crash, build, day, engine
from test_security import bearer, enroll, fresh, make_app, sign_in
from test_tastytrade import A, FakeTasty, broker_for

from yaniv import cli, gates, jobs
from yaniv.backtest import walkforward as wf
from yaniv.broker.sim import SimBroker
from yaniv.broker.tastytrade import TastyBroker, TastyClient
from yaniv.clock import ny_today, session, trading_days
from yaniv.costs import FeeTable
from yaniv.feed.alpaca import flow_strength, thin
from yaniv.live import OTHER_ENGINE, EngineError
from yaniv.market.events import CalendarEvent
from yaniv.model import BrokerPosition, EntryOrder, Sec
from yaniv.store import db
from yaniv.store.repo import Repo
from yaniv.store.seed import CALENDAR
from yaniv.strategy.model import Weights
from yaniv.trader import Trader
from yaniv.universe import SYMBOLS


@pytest.fixture
def repo(tmp_path):
    r = Repo(db.connect(f"sqlite:///{tmp_path}/g.db"))
    r.seed()
    return r


@pytest.fixture
def app(tmp_path):
    return make_app(tmp_path)


@pytest.fixture
def c(app):
    return TestClient(app, raise_server_exceptions=False)


def again(b: Bench, broker) -> Trader:
    t = Trader(session=S, broker=broker, rules=b.trader.rules, profiles=b.trader.profiles, weights=b.trader.weights, fees=FeeTable())
    t.ts = b.ts
    return t


# -- restarts with real positions -----------------------------------------------------------------------


async def test_shares_from_yesterday_are_sold_at_tastytrade():
    """The broker lists no order of today for them, so the engine's own journal must be enough to sell them."""
    b, fake = Bench(), FakeTasty()
    t = b.open()
    journal = {**b.trader.journal(), "day": "2026-11-30"}
    fake.positions = [{"symbol": "NVDA", "instrument-type": "Equity", "quantity": str(t.filled), "quantity-direction": "Long",
                       "average-open-price": str(t.avg_entry)}]
    broker = broker_for(fake)
    await broker.load()
    trader = again(b, broker)
    trader.recover(journal)
    await broker.settle()
    sold = [o for o in fake.orders.values() if o["legs"][0]["action"] == "Sell to Close" and o["order-type"] == "Market"]
    assert [o["legs"][0]["quantity"] for o in sold] == [t.filled]
    assert not trader.foreign


def test_shares_that_vanished_are_booked_as_a_loss_with_an_alert():
    b = Bench()
    t = b.open()

    class Fewer(SimBroker):
        def positions(self):
            return [BrokerPosition(t.id, "NVDA", 1, t.filled - 2, t.avg_entry, t.stop, t.target)]

    trader, notes = again(b, Fewer(FeeTable())), []
    trader.emit = lambda k, r: notes.append(r["kind"]) if k == "note" else None
    trader.recover(b.trader.journal())
    assert trader.trades[t.id].open_qty == t.filled - 2
    assert trader.day_pnl() < 0 and "unknown_exit" in notes


async def test_open_shares_at_the_close_raise_an_alert(tmp_path, store, bars):
    cfg, repo, files = build(tmp_path, store)
    e = engine(cfg, repo, files, bars, Clock(session(DAY).open_ts))
    fake = FakeTasty()
    broker = broker_for(fake)
    trader = e._make_trader(session(DAY), broker)
    trader.trades["x"] = trader._adopt(BrokerPosition("x", "NVDA", 1, 5, 100.0, 99.0, None))
    await e._close_day(trader, broker, session(DAY))
    await asyncio.to_thread(e.recorder.close)
    note = next(m["r"] for m in e.sent if m["t"] == "note" and m["r"]["kind"] == "held_overnight")
    assert note["alert"] and "5 NVDA" in note["text"]


async def test_real_slippage_is_measured_from_the_decision():
    """By the time a fill is reported the quote has moved with it, which would hide the cost."""
    fake, now = FakeTasty(), [(141.82, 141.83)]
    broker = TastyBroker(TastyClient("s", "r", transport=httpx.MockTransport(fake.handle)), "5WT00000", lambda s: now[0], cancel_wait_s=0.5)
    broker.submit_entry(EntryOrder("abc", "NVDA", 1, 10, 141.85, 141.60, 142.20, 0))
    await broker.settle()
    now[0] = (141.90, 141.91)
    broker.on_order(fake.fill("-e", 10, 141.85))
    await broker.settle()
    now[0] = (141.40, 141.41)
    broker.on_order(fake.fill("-s", 10, 141.55))
    entry, stop = (e for e in broker.drain() if e.kind == "fill")
    assert (entry.bid, entry.ask) == (141.82, 141.83)
    assert stop.bid == 141.60, "a stop is measured from its own price"


# -- one engine only -------------------------------------------------------------------------------------


async def test_a_second_engine_cannot_open_the_live_account(tmp_path, store, bars):
    cfg, repo, files = build(tmp_path, store)
    other = db.OneEngine(repo.engine)
    assert other.take()
    pass_gates(repo)
    repo.set("mode", "live")
    e = engine(cfg, repo, files, bars, Clock(session(DAY).open_ts))
    e.tasty, e.feed, e.day = object(), object(), session(DAY)
    try:
        with pytest.raises(EngineError, match="Another copy"):
            await e._open_broker([])
        assert e.mode == "live", "it waits instead of changing the mode"
    finally:
        other.release()
        await asyncio.to_thread(e.recorder.close)


async def test_a_lost_lock_stops_new_trades_and_alerts_once(tmp_path, store, bars, monkeypatch):
    monkeypatch.setattr("yaniv.live.LOCK_CHECK_S", 0.02)
    cfg, repo, files = build(tmp_path, store)
    e = engine(cfg, repo, files, bars, Clock(session(DAY).open_ts))
    mine = False
    e.one_engine = SimpleNamespace(take=lambda: mine, release=lambda: None)
    task = asyncio.create_task(e._stay_the_only_one())
    await asyncio.sleep(0.3)
    assert e._hold == OTHER_ENGINE
    assert [m["r"]["kind"] for m in e.sent] == ["lock_lost"]
    trader = e._make_trader(session(DAY), SimBroker(FeeTable()))
    trader.hold = e._hold
    assert trader._waiting() == OTHER_ENGINE
    mine = True
    await asyncio.sleep(0.2)
    task.cancel()
    await asyncio.to_thread(e.recorder.close)
    assert e._hold is None


# -- the account's highest point --------------------------------------------------------------------------


async def test_only_real_deposits_and_withdrawals_move_the_peak():
    fake = FakeTasty()
    rows = [{"transaction-sub-type": "Withdrawal", "value": "500.0", "value-effect": "Debit", "executed-at": "2026-12-01T15:00:00.000+00:00"},
            {"transaction-sub-type": "Deposit", "value": "200.0", "value-effect": "Credit", "executed-at": "2026-12-01T16:00:00.000+00:00"},
            {"transaction-sub-type": "Deposit", "value": "999.0", "value-effect": "Credit", "executed-at": "2026-12-01T10:00:00.000+00:00"},
            {"transaction-sub-type": "Dividend", "value": "3.0", "value-effect": "Credit", "executed-at": "2026-12-01T16:00:00.000+00:00"}]
    old = fake.handle
    asked = []

    def handle(req):
        if req.url.path == f"{A}/transactions":
            asked.append(dict(req.url.params))
            return httpx.Response(200, json={"data": {"items": rows}})
        return old(req)

    broker = TastyBroker(TastyClient("s", "r", transport=httpx.MockTransport(handle)), "5WT00000", lambda s: (0, 0))
    assert await broker.cash_moved(datetime(2026, 12, 1, 14, tzinfo=UTC)) == -300
    assert asked[0]["start-date"] == "2026-12-01"


# -- kill switch -------------------------------------------------------------------------------------------


async def test_the_engine_never_releases_the_kill_switch_itself(tmp_path, store, bars):
    """Only the saved day remembers it here. When records disagree, trading stays stopped."""
    cfg, repo, files = build(tmp_path, store)
    s, seen = session(DAY), []

    def first(e, ts):
        if ts == s.open_ts + 30:
            e.trader.kill()
        if ts == s.open_ts + 40:
            raise Crash

    def second(e, ts):
        seen.append(e.trader.killed)
        raise Crash

    with pytest.raises(Crash):
        await day(engine(cfg, repo, files, bars, Clock(s.open_ts), first))
    assert not repo.get("killed")
    with pytest.raises(Crash):
        await day(engine(cfg, repo, files, bars, Clock(s.open_ts), second))
    assert seen == [True]


def test_release_needs_the_database_and_a_newer_press_wins(app):
    e, repo = app.state.engine, app.state.repo
    e.kill("test")
    save, repo.set = repo.set, lambda *a: (_ for _ in ()).throw(ConnectionError("down"))
    with pytest.raises(ConnectionError):
        e.rearm("test")
    assert e.killed

    def pressed_meanwhile(key, value):
        save(key, value)
        if key == "killed":
            e.kill_record("someone")

    repo.set = pressed_meanwhile
    with pytest.raises(EngineError, match="pressed again"):
        e.rearm("test")
    assert e.killed and e.recorder.flush(5) and repo.get("killed")
    repo.set = save
    e.rearm("test")
    assert not e.killed and not repo.get("killed")


# -- sessions and passkeys ------------------------------------------------------------------------------------


def test_sign_out_everywhere_ends_tokens_and_open_pages(app, c):
    _, token = enroll(c)
    h = {"authorization": f"Bearer {token}"}
    with c, c.websocket_connect("/ws", headers={"origin": "http://localhost:3000"}) as ws:
        ws.send_text(json.dumps({"token": token}))
        ws.send_text(json.dumps({"sub": ["live"]}))
        assert "snapshot" in ws.receive_text()
        assert c.post("/auth/sign-out-everywhere", headers=h).status_code == 200
        assert ws.receive()["code"] == 4401
        assert c.get("/status", headers=h).status_code == 401
    assert make_app(app.state.engine.cfg.data_dir).state.auth.valid(token) is False, "also after a restart"


def test_a_lost_passkey_can_be_removed_but_never_the_last(app, c):
    first, token = enroll(c)
    h = {"authorization": f"Bearer {token}"}
    lost, _ = enroll(c, headers=h, check=first)
    keys = c.get("/auth/passkeys", headers=h).json()
    assert len(keys) == 2 and "public_key" not in keys[0]
    gone = next(k["id"] for k in keys if k["id"].rstrip("=") == __import__("test_security").b64(lost.id))
    assert c.post(f"/auth/passkeys/{gone}/remove", json={}, headers=h).status_code == 403, "needs a fresh check"
    r = c.post(f"/auth/passkeys/{gone}/remove", json={"passkey": fresh(c, first, h)}, headers=h)
    assert r.status_code == 200
    assert sign_in(c, lost).status_code == 403
    assert c.get("/status", headers=h).status_code == 401, "the lost device may still be signed in"
    h = {"authorization": f"Bearer {r.json()['token']}"}
    last = c.get("/auth/passkeys", headers=h).json()[0]["id"]
    assert c.post(f"/auth/passkeys/{last}/remove", json={"passkey": fresh(c, first, h)}, headers=h).status_code == 409


def test_live_asks_for_the_passkey_again(app, c):
    key, token = enroll(c)
    h, repo, e = {"authorization": f"Bearer {token}"}, app.state.repo, app.state.engine
    pass_gates(repo)
    e.cfg = replace(e.cfg, tasty_secret="x", tasty_refresh="x", tasty_account="x")
    go = {"mode": "live", "confirm": "TRADE REAL MONEY"}
    assert c.post("/mode", json=go, headers=h).status_code == 403
    login = key.get(c.post("/auth/login/options").json())
    assert c.post("/mode", json={**go, "passkey": login}, headers=h).status_code == 400, "an answer meant for signing in"
    assert e.mode == "paper"
    answer = fresh(c, key, h)
    assert c.post("/mode", json={**go, "passkey": answer}, headers=h).status_code == 200
    assert e.mode == "live"
    assert c.post("/mode", json={"mode": "paper"}, headers=h).status_code == 200, "back to paper needs nothing"
    assert c.post("/mode", json={**go, "passkey": answer}, headers=h).status_code in (400, 403), "each answer works once"


def test_refused_sign_ins_are_noted_without_filling_the_log(app, c):
    from test_security import SoftPasskey

    enroll(c)
    for _ in range(15):
        sign_in(c, SoftPasskey())
    rows = [a for a in app.state.repo.audit_rows() if a["action"] == "sign-in refused"]
    assert len(rows) == 1 and rows[0]["who"] == "unknown"
    app.state.auth._noted -= 700
    sign_in(c, SoftPasskey())
    rows = [a for a in app.state.repo.audit_rows() if a["action"] == "sign-in refused"]
    assert len(rows) == 2 and rows[0]["detail"]["times"] == 15


def test_a_page_gets_only_known_channels(app):
    with TestClient(app).websocket_connect("/ws", headers={"origin": "http://localhost:3000"}) as ws:
        ws.send_text(json.dumps({"token": app.state.auth.issue()}))
        t = time.perf_counter()
        ws.send_text(json.dumps({"sub": ["secrets", *["live"] * 40]}))
        assert json.loads(ws.receive_text())["ch"] == "live"
        ws.send_text(json.dumps({"sub": ["test:nothing"]}))
        assert json.loads(ws.receive_text()) == {"ch": "test:nothing", "t": "gone"}, "each channel answers once"
        assert time.perf_counter() - t < 2


# -- the chain of gates ----------------------------------------------------------------------------------------


def test_the_calendar_must_cover_the_tested_days():
    past = [CalendarEvent.from_dict(r) for r in CALENDAR]
    reports = [CalendarEvent("earnings", date(2024, 12, 20) + timedelta(days=91 * k), s) for s in SYMBOLS for k in range(9)]
    assert gates.calendar_gap(past + reports, date(2024, 12, 20), date(2026, 12, 28)) is None
    assert "earnings" in gates.calendar_gap(past, date(2025, 1, 2), date(2026, 12, 1))
    no_june = [e for e in past if not (e.kind == "cpi" and e.day == date(2026, 6, 10))]
    assert "inflation report between 2026-05-12 and 2026-07-14" in gates.calendar_gap(no_june + reports, date(2025, 1, 2), date(2026, 12, 1))
    assert "Fed" in gates.calendar_gap(past + reports, date(2023, 1, 3), date(2026, 12, 1))


def test_seeded_dates_are_trading_days_and_match_the_shutdown():
    seeded = {k: [r["day"] for r in CALENDAR if r["kind"] == k and r["day"] < date(2027, 1, 1)] for k in ("fed", "cpi", "jobs")}
    assert {k: len(v) for k, v in seeded.items()} == {"fed": 17, "cpi": 24, "jobs": 24}
    known = set(trading_days(date(2024, 12, 1), date(2026, 12, 31))) | {date(2026, 4, 3)}  # jobs came out on Good Friday
    assert not [d for v in seeded.values() for d in v if d not in known]
    assert date(2025, 10, 24) in seeded["cpi"] and date(2025, 11, 20) in seeded["jobs"]
    assert not [d for d in seeded["jobs"] if date(2025, 9, 6) < d < date(2025, 11, 20)]


def test_from_gate_2_to_the_trial_and_what_breaks_the_chain(repo, monkeypatch):
    """A passed gate 2 proposes weights made the same way. Only those, with the same settings, may go on."""
    days = trading_days(date(2025, 1, 2), date(2026, 12, 1))
    monkeypatch.setattr(cli, "_open", lambda cfg: (repo, SimpleNamespace(days=lambda: days, source=lambda d: "alpaca")))
    monkeypatch.setattr(wf, "walk_forward", lambda *a, **k: {1.0: _days(90, 6, 0.9), 2.0: _days(90, 6, 0.4)})
    monkeypatch.setattr(gates, "calendar_gap", lambda *a: None)
    w = Weights.starting(SYMBOLS)
    monkeypatch.setattr(wf, "final_weights", lambda *a, **k: (w, days[-120], days[-1]))
    for n in (1, 3):
        gates.record(repo, n, {"passed": True, "checks": []})
    cli.gate(SimpleNamespace(number=2, start=None, end=None, train=120, step=20, money=10_000, json=None), SimpleNamespace())
    assert gates.passed(repo, 2)
    v = repo.weight_versions()[0]
    assert v["status"] == "proposed" and v["trained_to"] == days[-1]
    before = datetime(2026, 12, 2, 13, tzinfo=UTC).timestamp()  # 8:00 in New York
    with pytest.raises(gates.GateError, match="starting guesses"):
        gates.start_trial(repo, before, "test")
    repo.decide_weights(v["version"], True)

    _, ins = repo.instructions()
    noted = copy.deepcopy(ins)
    noted["NVDA"]["notes"] = "only a note"
    repo.add_version(db.stock_instructions, noted)
    assert gates.setup_problem(repo) is None, "a note changes no trade"
    _, doc = repo.settings()
    repo.add_version(db.capabilities, settings_with(snapback=True))
    with pytest.raises(gates.GateError, match="Snap-back"):
        gates.start_trial(repo, before, "test")
    assert gates.lineage(repo, repo.settings()[1], noted, 120, "ridge") is None
    repo.add_version(db.capabilities, doc)
    assert gates.lineage(repo, doc, noted, 120, "ridge") and gates.lineage(repo, doc, noted, 60, "ridge") is None
    assert gates.lineage(repo, doc, noted, 120, "trees") is None, "another kind of model was not tested"

    assert gates.start_trial(repo, before, "test")["start"] == "2026-12-02"
    gates.end_trial(repo, "test")
    trial = gates.start_trial(repo, before + 3 * 3600, "test")
    assert trial["start"] == "2026-12-03", "a session that has begun does not count"
    gates.record(repo, 4, {"passed": True, "checks": [], "setup": {"gate2": trial["gate2"], "trading": trial["trading"]}})
    assert gates.live_allowed(repo) is None
    gates.end_trial(repo, "test")
    assert "Gate 4" in gates.live_allowed(repo), "ending the trial also takes back its result"


def test_changes_after_going_live_are_named(repo):
    pass_gates(repo)
    assert gates.differences(repo) == []
    repo.add_version(db.capabilities, settings_with(stop_loss={"vol_mult": 2.0}))
    assert gates.live_revoked(repo) is None and "Stop loss" in gates.differences(repo)[0]


async def test_a_paper_trial_day_matches_its_replay(tmp_path, store, bars):
    """The whole of gate 4 on one real paper session, replayed with the versions the trial recorded."""
    cfg, repo, files = build(tmp_path, store)
    pass_gates(repo, 3)
    w = repo.active_weights()[0].version
    repo.set("trial", {"start": DAY.isoformat(), "active": True, "settings_version": repo.settings()[0], "instructions_version": 1, "weights_version": w,
                       "fees": repo.fees(), "gate2": "tested", "trading": "x"})
    await day(engine(cfg, repo, files, bars, Clock(session(DAY).open_ts)))
    repo.add_version(db.capabilities, settings_with(breakout=False, pullback=False))  # today's settings must not matter
    replay = gates.replay_trial(repo, store)
    checks = {x["name"]: x for x in gates.check_paper(repo, replay)["checks"]}
    assert replay["trades"]
    same = next(v for k, v in checks.items() if "are the same" in k)
    assert same["ok"] and same["detail"].startswith(f"{len(replay['trades'])} the same")
    assert checks["The same setup on every day"]["ok"] and not checks["At least 20 trading days"]["ok"]


def test_gate_4_is_not_checked_during_a_session(app, c):
    app.state.engine.trader = object()
    r = c.post("/gates/4/check", headers=bearer(app))
    app.state.engine.trader = None
    assert r.status_code == 409 and "after the market closes" in r.json()["detail"]


def test_prices_of_the_trial_stay_even_if_a_later_table_starts(repo):
    old = repo.fees()
    repo.set("trial", {"active": True, "fees": old})
    repo.add_version(db.fee_rates, {**old, "slippage_per_share": 0.5}, applies_from=ny_today())
    assert repo.fees() == old
    repo.set("trial", {"active": False})
    assert repo.fees()["slippage_per_share"] == 0.5


# -- calendar, data ------------------------------------------------------------------------------------------------


def test_a_far_event_is_confirmed_first_and_then_listed(app, c):
    h = bearer(app)
    far = {"kind": "other", "day": (ny_today() + timedelta(days=200)).isoformat(), "title": "Far"}
    assert c.post("/calendar", json=far, headers=h).status_code == 409
    assert c.post("/calendar", json={**far, "far": True}, headers=h).status_code == 200
    assert "Far" in [e["title"] for e in c.get("/calendar", headers=h).json()["events"]]


def sec(ofi):
    return Sec(1, 1, 1, 1, 1, 1, 1, 0, 1, 1, 1.01, 1, 1, ofi, 0)


async def test_past_quotes_are_thinned_like_the_live_feed():
    quotes = [{"t": f"1970-01-01T00:00:10{x}Z"} for x in ("", ".01", ".05", ".09", ".12", ".300000001", ".39")]
    assert [t for t, _ in thin(quotes)] == [10.09, 10.12, 10.39]
    full = {t: sec((-1) ** (t // 30) * 100) for t in range(1000)}
    half = {t: sec(x.ofi / 2) for t, x in full.items()}
    assert flow_strength(half, full) == pytest.approx(0.5, abs=0.01)
    assert flow_strength({}, full) is None


async def test_real_prices_are_never_mixed_into_made_up_ones(tmp_path, store):
    e = SimpleNamespace(store=store, live_store=store, cfg=None, repo=None)
    with pytest.raises(ValueError, match="made-up"):
        await jobs.fetch_day(e, DAY)


def test_an_older_database_gets_the_new_columns(tmp_path):
    url = f"sqlite:///{tmp_path}/old.db"
    e = db.connect(url)
    with e.begin() as con:
        con.exec_driver_sql("ALTER TABLE stock_profiles DROP COLUMN price")
    r = Repo(db.connect(url))
    r.seed()
    assert r.profiles() == (None, {})
    with r.engine.connect() as con:
        con.execute(db.stock_profiles.select()).all()


# -- what the screens say ------------------------------------------------------------------------------------------


def test_status_still_answers_without_a_database(app, c):
    h = bearer(app)
    assert c.get("/status", headers=h).json()["db_ok"]
    app.state.repo.settings = lambda: (_ for _ in ()).throw(OperationalError("x", {}, Exception("down")))
    r = c.get("/status", headers=h)
    assert r.status_code == 200 and r.json()["db_ok"] is False and r.json()["weights"]["version"]


def test_a_stocks_own_choice_can_be_removed_while_it_changes_nothing(app, c):
    h, repo = bearer(app), app.state.repo
    v, doc = repo.settings()
    doc["all"]["breakout"]["enabled"] = False  # like the stocks that never trade breakouts
    v = c.put("/capabilities", json={"doc": doc, "base_version": v}, headers=h).json()["version"]
    _, doc = repo.settings()
    assert "enabled" in doc["stocks"]["AAPL"]["breakout"]
    for s in doc["stocks"].values():
        s.pop("breakout", None)
    r = c.put("/capabilities", json={"doc": doc, "base_version": v}, headers=h).json()
    assert r == {"version": v + 1, "changes": []}
    assert "breakout" not in repo.settings()[1]["stocks"].get("AAPL", {})


def test_practice_losses_stay_out_of_the_running_profit(monkeypatch):
    from yaniv.testlab.lab import PRACTICE
    from yaniv.testlab.worker import Worker

    b = Bench()
    assert b.open()
    own = Worker._own_pnl(b.trader)
    assert own == round(b.trader.day_pnl(), 2) != 0
    for t in b.trader.trades.values():
        t.setup = PRACTICE
    assert Worker._own_pnl(b.trader) == 0


def test_odd_setups_for_a_comparison_are_refused_politely(app, c, monkeypatch):
    from yaniv.capabilities import default_settings

    good = {"label": "A", "settings": default_settings()}
    for variants in ([good], [good, {}], [good, {"settings": None}], [good, good, good]):
        r = c.post("/tests", json={"kind": "compare", "from": "2026-12-01", "to": "2026-12-01", "variants": variants}, headers=bearer(app))
        assert 400 <= r.status_code < 500, (len(variants), r.status_code, r.text)
