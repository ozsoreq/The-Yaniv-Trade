"""Security: sign-in, the kill switch under stress, the lock on real money, and what strangers can do.

Nothing here talks to an outside service. Each test asserts the correct behaviour.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import copy
import hashlib
import json
import logging
import os
import subprocess
import sys
import threading
import time
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import cbor2
import httpx
import pytest
from conftest import DAY, made_up
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from test_live import Clock, build, engine

import yaniv
from yaniv import cli, diagnose, gates
from yaniv.api import auth as auth_mod
from yaniv.api.app import create_app
from yaniv.api.auth import Auth
from yaniv.broker.sim import SimBroker
from yaniv.broker.tastytrade import TastyClient, TastyError
from yaniv.clock import session, trading_days
from yaniv.config import Config
from yaniv.costs import FeeTable
from yaniv.live import EngineError
from yaniv.model import BrokerPosition
from yaniv.store import db

ORIGIN = "http://localhost:3000"
SECRET = "s" * 40
CODE = "open-sesame"


# -- helpers ---------------------------------------------------------------------------------------------


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


class SoftPasskey:
    """A passkey in software, so the real checks run."""

    def __init__(self, rp="localhost", origin=ORIGIN):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.id, self.rp, self.origin, self.count = os.urandom(16), rp, origin, 0

    def _client(self, kind, challenge, origin=None):
        return json.dumps({"type": kind, "challenge": challenge, "origin": origin or self.origin, "crossOrigin": False}).encode()

    def create(self, options, *, verified=True, origin=None):
        n = self.key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})
        flags = 0x41 | (0x04 if verified else 0)
        data = hashlib.sha256(self.rp.encode()).digest() + bytes([flags]) + bytes(4) + bytes(16) + len(self.id).to_bytes(2, "big") + self.id + cose
        return {"id": b64(self.id), "rawId": b64(self.id), "type": "public-key", "clientExtensionResults": {},
                "response": {"clientDataJSON": b64(self._client("webauthn.create", options["challenge"], origin)),
                             "attestationObject": b64(cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": data})), "transports": []}}

    def get(self, options, *, verified=True, origin=None, count=None, kind="webauthn.get"):
        self.count = self.count + 1 if count is None else count
        data = hashlib.sha256(self.rp.encode()).digest() + bytes([0x01 | (0x04 if verified else 0)]) + self.count.to_bytes(4, "big")
        client = self._client(kind, options["challenge"], origin)
        sig = self.key.sign(data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64(self.id), "rawId": b64(self.id), "type": "public-key", "clientExtensionResults": {},
                "response": {"clientDataJSON": b64(client), "authenticatorData": b64(data), "signature": b64(sig), "userHandle": b64(b"owner")}}


async def _nothing(*_a, **_k):
    """In place of the after-close jobs, which would ask outside services."""


def make_app(root, **kw):
    app = create_app(Config(**{"data_dir": Path(root), "database_url": "", "no_login": False, "session_secret": SECRET, "setup_code": CODE,
                               "ui_origin": ORIGIN, **kw}))
    app.state.engine._jobs = _nothing
    return app


@pytest.fixture
def app(tmp_path):
    return make_app(tmp_path)


@pytest.fixture
def c(app):
    """Not signed in. A server error comes back as a 500, as on the real server."""
    return TestClient(app, raise_server_exceptions=False)


def bearer(app):
    return {"authorization": f"Bearer {app.state.auth.issue()}"}


def fresh(c, key, headers):
    """A new answer from a passkey, for the steps that ask for it again."""
    return key.get(c.post("/auth/check/options", headers=headers).json())


def enroll(c, code=CODE, key=None, headers=None, check=None):
    key = key or SoftPasskey()
    o = c.post("/auth/register/options", json={"code": code, "passkey": fresh(c, check, headers) if check else None}, headers=headers)
    assert o.status_code == 200, o.text
    r = c.post("/auth/register", json={"credential": key.create(o.json()), "code": code, "name": "Phone"}, headers=headers)
    assert r.status_code == 200, r.text
    return key, r.json()["token"]


def sign_in(c, key, **kw):
    o = c.post("/auth/login/options").json()
    return c.post("/auth/login", json={"credential": key.get(o, **kw)})


class FakeTrader:
    """Only remembers that the kill switch reached it."""

    def __init__(self):
        self.killed = threading.Event()

    def kill(self):
        self.killed.set()


PASSED = {str(n): {"passed": True, "checks": [], "at": None} for n in (1, 2, 3, 4)}


def test_runs_against_this_checkout():
    assert Path(yaniv.__file__).parent.parent == Path(__file__).parent.parent


# -- sign-in: what already holds ---------------------------------------------------------------------------


def test_passkey_round_trip_and_first_passkey_cannot_be_replaced(app, c):
    key, token = enroll(c)
    assert c.get("/status", headers={"authorization": f"Bearer {token}"}).status_code == 200
    assert sign_in(c, key).status_code == 200
    # A stranger who learns the setup code later gains nothing
    assert c.post("/auth/register/options", json={"code": CODE}).status_code == 403
    h = {"authorization": f"Bearer {token}"}
    assert c.post("/auth/register/options", json={}, headers=h).status_code == 403, "a sign-in alone is not enough for a second one"
    enroll(c, headers=h, check=key)
    assert len(app.state.repo.passkeys()) == 2


def test_first_passkey_race_has_one_winner(app, c):
    """Both hold the setup code, but the second answer arrives after a passkey exists."""
    slow, late = SoftPasskey(), c.post("/auth/register/options", json={"code": CODE}).json()
    enroll(c)
    assert c.post("/auth/register", json={"credential": slow.create(late), "code": CODE}).status_code == 403


def test_the_recovery_code_lets_the_owner_back_in_once(app, c):
    _, token = enroll(c)
    lost = {"authorization": f"Bearer {token}"}
    assert c.post("/auth/register/options", json={"code": CODE}).status_code == 403, "the setup code is spent"
    assert c.get("/auth/status").json()["recovery"] is False
    auth, code = app.state.auth, "a-long-recovery-code"
    auth.cfg = replace(auth.cfg, recovery_code="too-short")
    assert c.post("/auth/register/options", json={"code": "too-short"}).status_code == 403
    auth.cfg = replace(auth.cfg, recovery_code=code)
    assert c.get("/auth/status").json()["recovery"] is True
    assert c.post("/auth/register/options", json={"code": "a-wrong-recovery-code"}).status_code == 403
    key, new = enroll(c, code=code)
    assert c.get("/status", headers=lost).status_code == 401, "the lost device is signed out"
    assert c.get("/status", headers={"authorization": f"Bearer {new}"}).status_code == 200 and sign_in(c, key).status_code == 200
    assert c.get("/auth/status").json()["recovery"] is False
    assert c.post("/auth/register/options", json={"code": code}).status_code == 403, "each code works once"
    assert any(a["action"] == "passkey added with the recovery code" for a in app.state.repo.audit_rows())


def test_recovery_code_guessing_is_slowed(app, c):
    enroll(c)
    app.state.auth.cfg = replace(app.state.auth.cfg, recovery_code="a-long-recovery-code")
    got = [c.post("/auth/register/options", json={"code": f"guess-number-{i:06}"}).status_code for i in range(12)]
    assert got == [403] * 10 + [429] * 2


def test_passkey_answers_are_checked(app, c):
    key, _ = enroll(c)
    assert sign_in(c, key, origin="https://evil.example").status_code == 403
    assert sign_in(c, key, verified=False).status_code == 403, "needs a fingerprint, face or PIN"
    assert sign_in(c, key, kind="webauthn.create").status_code == 403
    assert sign_in(c, SoftPasskey()).status_code == 403, "unknown passkey"
    other = SoftPasskey()
    other.id = key.id
    assert sign_in(c, other).status_code == 403, "right ID, wrong key"
    assert sign_in(c, key, count=9).status_code == 200
    assert sign_in(c, key, count=9).status_code == 403, "a copied passkey is noticed"


def test_a_challenge_works_once_and_only_for_five_minutes(app, c, monkeypatch):
    key, _ = enroll(c)
    o = c.post("/auth/login/options").json()
    answer = key.get(o)
    assert c.post("/auth/login", json={"credential": answer}).status_code == 200
    assert c.post("/auth/login", json={"credential": answer}).status_code in (400, 403)
    o = c.post("/auth/login/options").json()
    real = time.time
    monkeypatch.setattr(auth_mod.time, "time", lambda: real() + 301)
    assert c.post("/auth/login", json={"credential": key.get(o)}).status_code in (400, 403)


def test_forged_expired_and_misplaced_tokens(app, c):
    a = app.state.auth
    good = a.issue()
    body, _, sig = good.partition(".")
    later = base64.urlsafe_b64encode(json.dumps({"exp": 9999999999}).encode()).decode()
    old = base64.urlsafe_b64encode(json.dumps({"exp": int(time.time()) - 1}).encode()).decode()
    for bad in ("", ".", "a.b", body, f"{body}.", f"{later}.{sig}", f"{later}.", f"{old}.{a._sign(old)}", good[:-1], good + "0", f"{body}.{sig.upper()}"):
        assert c.get("/status", headers={"authorization": f"Bearer {bad}"}).status_code == 401, bad
    assert c.get("/status", headers={"authorization": f"Basic {good}"}).status_code == 401
    assert c.get(f"/status?token={good}").status_code == 401
    assert c.get("/status", headers={"cookie": f"token={good}"}).status_code == 401
    other = Auth(replace(app.state.engine.cfg, session_secret="t" * 40), None)
    assert not other.valid(good), "a new SESSION_SECRET signs everyone out"


def test_setup_code_guessing_is_slowed(app, c):
    codes = [c.post("/auth/register/options", json={"code": f"guess{i}"}).status_code for i in range(14)]
    assert codes[:10] == [403] * 10 and set(codes[10:]) == {429}


def test_only_the_interface_may_call_from_a_browser(app, c):
    ask = {"access-control-request-method": "POST", "access-control-request-headers": "authorization"}
    assert "access-control-allow-origin" not in c.options("/kill", headers={"origin": "https://evil.example", **ask}).headers
    assert c.options("/kill", headers={"origin": ORIGIN, **ask}).headers["access-control-allow-origin"] == ORIGIN
    with pytest.raises(Exception), c.websocket_connect("/ws", headers={"origin": "https://evil.example"}) as ws:  # noqa: B017
        ws.receive_text()


@pytest.mark.parametrize("path", ["/prices/..%2f..%2fx?day=2026-12-01&start=1&end=2", "/prices/NVDA%2f..?day=2026-12-01&start=1&end=2", "/stocks/..%2fNVDA",
                                  "/tests/..%2f..%2fengine.db", "/tests/%00", "/tests/x'%20OR%201=1--"])
def test_paths_cannot_leave_their_folder(app, c, path):
    assert c.get(path, headers=bearer(app)).status_code in (404, 422)


# -- sign-in: strangers ------------------------------------------------------------------------------------


def test_strangers_cannot_lock_the_owner_out(app, c):
    """Ten junk sign-ins must not keep the owner from the kill switch for 15 minutes."""
    key, _ = enroll(c)
    for _ in range(12):
        sign_in(c, SoftPasskey())
    r = sign_in(c, key)
    assert r.status_code == 200, r.text


def test_sign_in_requests_from_strangers_do_not_pile_up(app, c):
    key, _ = enroll(c)
    mine = c.post("/auth/login/options").json()
    for _ in range(3000):
        app.state.auth.login_options()
    assert len(getattr(app.state.auth, "_challenges", ())) <= 1000, "each request leaves something in memory for five minutes"
    assert c.post("/auth/login", json={"credential": key.get(mine)}).status_code == 200, "and the owner's own request still counts"


@pytest.mark.parametrize("path", ["/auth/login", "/auth/register", "/auth/register/options", "/mode", "/capabilities"])
def test_large_requests_are_refused_before_they_are_read(app, c, path):
    """A 60 MB request from a stranger takes 1.8 GB of memory and stops the trading loop for almost two seconds."""
    body = b'{"code":"' + b"x" * 3_000_000 + b'","credential":{}}'
    r = c.request("PUT" if path == "/capabilities" else "POST", path, content=body, headers={"content-type": "application/json"})
    assert r.status_code == 413


def test_large_requests_without_a_length_are_refused(app, c):
    def chunks():
        yield b'{"credential":{},"code":"'
        for _ in range(300):
            yield b"x" * 10_000
        yield b'"}'

    assert c.post("/auth/login", content=chunks(), headers={"content-type": "application/json"}).status_code == 413


def test_server_limits_websocket_messages(tmp_path, monkeypatch):
    """The default of 16 MB applies to the first message too, which arrives before any sign-in."""
    import uvicorn

    seen = {}
    monkeypatch.setattr(uvicorn.Server, "run", lambda self: seen.update(ws_max_size=self.config.ws_max_size))
    cli.serve(argparse.Namespace(host="127.0.0.1", port=8100), Config(data_dir=tmp_path, database_url="", session_secret=SECRET, ui_origin=ORIGIN))
    assert seen.get("ws_max_size", 16 * 1024 * 1024) <= 1024 * 1024


@pytest.mark.parametrize("header", [b"Bearer a.\xe9", b"Bearer \xff.\xff"])
def test_a_token_with_odd_letters_is_just_wrong(c, header):
    assert c.get("/status", headers={"authorization": header}).status_code == 401


def test_a_setup_code_with_odd_letters_is_just_wrong(c):
    r = c.post("/auth/register/options", content=b'{"code":"\\ud800"}', headers={"content-type": "application/json"})
    assert r.status_code in (403, 422)


def test_a_socket_token_with_odd_letters_is_just_wrong(app):
    with TestClient(app).websocket_connect("/ws", headers={"origin": ORIGIN}) as ws:
        ws.send_text(json.dumps({"token": "a.é"}))
        assert ws.receive()["code"] == 4401


# -- running without sign-in --------------------------------------------------------------------------------


def test_no_login_is_refused_on_a_public_address(tmp_path, monkeypatch):
    """UI_ORIGIN defaults to localhost, so it says nothing about who can reach the engine."""
    import uvicorn

    started = []
    monkeypatch.setattr(uvicorn.Server, "run", lambda self: started.append(self.config.host))
    cfg = Config(data_dir=tmp_path, database_url="", no_login=True, ui_origin=ORIGIN)
    cli.serve(argparse.Namespace(host="127.0.0.1", port=8100), cfg)
    assert started, "on this computer it is fine"
    started.clear()
    with pytest.raises((SystemExit, RuntimeError)):
        cli.serve(argparse.Namespace(host="0.0.0.0", port=8100), cfg)
    assert not started


@pytest.mark.parametrize("origin", ["trade.example.com", "https://localhost.example.com", ""])
def test_no_login_needs_a_real_localhost_address(tmp_path, origin):
    with pytest.raises(RuntimeError):
        Auth(Config(data_dir=tmp_path, no_login=True, ui_origin=origin), None)


# -- the live socket ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("message", [[], 5, {"sub": 5}, {"sub": [{}]}, {"unsub": 5}, {"sub": None}])
def test_odd_socket_messages_do_not_raise(app, message):
    with TestClient(app).websocket_connect("/ws", headers={"origin": ORIGIN}) as ws:
        ws.send_text(json.dumps({"token": app.state.auth.issue()}))
        ws.send_text(json.dumps(message))
        # Leaving the block closes the page and raises whatever the engine raised


def test_an_open_socket_ends_with_its_session(app, monkeypatch):
    monkeypatch.setattr(auth_mod, "SESSION_S", 2)
    with TestClient(app).websocket_connect("/ws", headers={"origin": ORIGIN}) as ws:
        ws.send_text(json.dumps({"token": app.state.auth.issue()}))
        ws.send_text(json.dumps({"sub": ["live"]}))
        assert "snapshot" in ws.receive_text()
        time.sleep(3.2)
        ws.portal.call(app.state.engine.publish, "live", {"t": "tick"})
        assert ws.receive()["type"] == "websocket.close", "account data still arrives after the session expired"


# -- the kill switch -------------------------------------------------------------------------------------------


class Press:
    """Press the kill switch from another page. `worked` waits two seconds for it to reach the trader."""

    def __init__(self, c, app, headers):
        self.trader = app.state.engine.trader
        self.thread = threading.Thread(target=lambda: c.post("/kill", headers=headers), daemon=True)
        self.thread.start()

    def worked(self):
        return self.trader.killed.wait(2)


def test_kill_works_when_every_worker_thread_is_stuck(app):
    """A database that stops answering holds every thread. The sign-in check must not need one."""
    release, h = threading.Event(), bearer(app)
    app.state.repo.audit_rows = lambda *a: release.wait(20) and []
    with TestClient(app, raise_server_exceptions=False) as c:
        app.state.engine.trader = FakeTrader()
        asks = [threading.Thread(target=lambda: c.get("/audit", headers=h), daemon=True) for _ in range(45)]
        for t in asks:
            t.start()
        time.sleep(1.5)
        kill = Press(c, app, h)
        worked = kill.worked()
        release.set()
        for t in (*asks, kill.thread):
            t.join(10)
        app.state.engine.trader = None
    assert worked, "the kill switch waited for a free thread"


@pytest.mark.parametrize("call", ["mode", "capabilities", "rearm"])
def test_kill_works_while_another_request_waits_for_the_database(app, call):
    """These handlers use the database on the event loop itself, which also runs the trading loop."""
    h, repo = bearer(app), app.state.repo
    v, doc = repo.settings()
    doc = copy.deepcopy(doc)
    doc["all"]["trailing_stop"]["enabled"] = True
    waiting, release = threading.Event(), threading.Event()

    def slow(fn):
        def f(*a, **k):
            waiting.set()
            release.wait(6)
            return fn(*a, **k)
        return f

    with TestClient(app, raise_server_exceptions=False) as c:
        app.state.engine.trader = FakeTrader()
        app.state.engine.trader.trades = {}
        app.state.engine.trader.rearm = lambda: None
        repo.get, repo.set, repo.add_version = slow(repo.get), slow(repo.set), slow(repo.add_version)
        send = {"mode": lambda: c.post("/mode", json={"mode": "live", "confirm": "TRADE REAL MONEY"}, headers=h),
                "capabilities": lambda: c.put("/capabilities", json={"doc": doc, "base_version": v}, headers=h),
                "rearm": lambda: c.post("/rearm", json={"confirm": "RESUME"}, headers=h)}[call]
        t = threading.Thread(target=send, daemon=True)
        t.start()
        assert waiting.wait(5)
        kill = Press(c, app, h)
        worked = kill.worked()
        release.set()
        t.join(10)
        kill.thread.join(10)
        app.state.engine.trader = None
    assert worked, "the kill switch waited for the database"


async def test_kill_that_could_not_be_saved_still_holds_after_the_session_restarts(tmp_path, store, bars):
    """The session starts again after any error. The engine itself must remember that it was stopped."""
    cfg, repo, files = build(tmp_path, store)
    s = session(DAY)
    save, seen = repo.set, []

    def broken(key, value):
        if key == "killed":
            raise ConnectionError("no database")
        save(key, value)

    def hook(e, ts):
        if ts == s.open_ts + 60:
            repo.set = broken
            e.trader.kill()
            e.kill_record("test")
            repo.set = save
        if ts == s.open_ts + 120 and not seen:
            seen.append("stopped")
            raise RuntimeError("something else went wrong")
        if ts == s.open_ts + 180:
            seen.append(e.trader.killed)
            e._reload = True

    e = engine(cfg, repo, files, bars, Clock(s.open_ts), hook)
    try:
        with pytest.raises(RuntimeError):
            await e._session(s)
        await e._session(s)
    finally:
        await asyncio.to_thread(e.recorder.close)
    assert seen == ["stopped", True], "trading resumed by itself after the kill switch"


@pytest.mark.parametrize("why", ["daily loss limit reached", "account fell 5% from its highest point"])
async def test_kill_and_release_does_not_lift_another_stop(tmp_path, store, bars, why):
    """An always-on limit says trading is over for the day. Two clicks must not undo that."""
    cfg, repo, files = build(tmp_path, store)
    e = engine(cfg, repo, files, bars, Clock(session(DAY).open_ts))
    t = e._make_trader(session(DAY), SimBroker(FeeTable(repo.fees()), 10_000))
    t.stop_trading(why)
    t.kill()
    t.rearm()
    await asyncio.to_thread(e.recorder.close)
    assert t.halted == why


async def test_kill_keeps_trying_while_prices_are_silent(tmp_path, store, bars):
    """A closing order that got no answer must be asked for again, also when the price feed is down."""
    cfg, repo, files = build(tmp_path, store)
    e = engine(cfg, repo, files, bars, Clock(session(DAY).open_ts))
    asked = []

    class Deaf(SimBroker):
        def exit_market(self, trade_id, qty):
            asked.append(qty)

    t, ts = e._make_trader(session(DAY), Deaf(FeeTable(repo.fees()), 10_000)), session(DAY).open_ts
    t.on_second(ts, {k: b[ts] for k, b in bars.items() if ts in b})
    t.trades["x"] = t._adopt(BrokerPosition("x", "NVDA", 1, 5, 100.0, 1.0, None))
    t.kill()
    for i in range(1, 31):
        t.on_second(ts + i, {})
    await asyncio.to_thread(e.recorder.close)
    assert len(asked) >= 3, f"asked {len(asked)} time in 30 seconds"


# -- the lock on real money ---------------------------------------------------------------------------------------


def paper_days(repo, start, n, trades=0):
    for i, d in enumerate(trading_days(start, start + timedelta(days=60))[:n]):
        repo.save_day("paper", d, start_equity=10_000.0, end_equity=10_000.0, net=0.0, cost=0.0, largest_drop=0.0, trades=trades, wins=0,
                      settings_version=i + 1)


def test_an_ended_trial_cannot_pass_gate_4(app):
    """END TRIAL says "Its days will not count", and settings are free to change from then on."""
    repo = app.state.repo
    start = date(2026, 11, 2)
    paper_days(repo, start, 20)
    repo.set("trial", {"start": start.isoformat(), "active": False, "settings_version": 1})
    assert not gates.check_paper(repo, {"net": 0.0, "trades": 0})["passed"]


def test_a_trial_without_trades_cannot_pass_gate_4(app):
    """Twenty days with nothing traded match a replay with nothing traded, and prove nothing."""
    repo = app.state.repo
    start = date(2026, 11, 2)
    paper_days(repo, start, 20)
    repo.set("trial", {"start": start.isoformat(), "active": True, "settings_version": 1})
    assert not gates.check_paper(repo, {"net": 0.0, "trades": 0})["passed"]


async def test_live_cannot_start_without_a_stop_loss_unnoticed(tmp_path, store, bars):
    """Turned off in Paper it needs no confirmation, so the switch to live has to ask."""
    cfg, repo, files = build(tmp_path, store)
    e = engine(cfg, repo, files, bars, Clock(session(DAY).open_ts))
    _, doc = repo.settings()
    doc = copy.deepcopy(doc)
    for k in ("stop_loss", "break_even_stop", "trailing_stop"):
        doc["all"][k]["enabled"] = False
    repo.add_version(db.capabilities, e.check_settings(doc))
    repo.set("gates", PASSED)
    e.cfg = replace(cfg, tasty_secret="x", tasty_refresh="x", tasty_account="x")
    try:
        with pytest.raises(EngineError, match="(?i)stop loss"):
            e.request_mode("live", "TRADE REAL MONEY", "test")
        assert e.mode == "paper" == repo.get("mode", "paper")
    finally:
        await asyncio.to_thread(e.recorder.close)


async def test_no_order_is_sent_after_the_mode_was_switched(tmp_path, store, bars):
    """The request lands while the loop waits for the next second. That second must not trade any more:
    nobody would look after a real position opened then."""
    cfg, repo, files = build(tmp_path, store)
    s, entered = session(DAY), []

    def first(e, ts):
        entered.extend(m["r"]["ts"] for m in e.sent if m["t"] == "decision" and m["r"]["decision"]["action"] != "SKIP")
        if entered:
            e._reload = True

    e = engine(cfg, repo, files, bars, Clock(s.open_ts), first)
    await e._session(s)
    await asyncio.to_thread(e.recorder.close)
    at = entered[0]  # the second of the day's first order

    (tmp_path / "again").mkdir()
    cfg, repo, files = build(tmp_path / "again", store)
    left = []

    def switch(e, ts):
        if ts == at - 1:
            left.append(e.trader)
            clock.t = at + 1 + 0.15 - 0.3  # so the loop sleeps before the next second, as it does in real time
            asyncio.get_running_loop().call_later(0.05, e.request_mode, "paper", "", "test")

    clock = Clock(s.open_ts)
    e = engine(cfg, repo, files, bars, clock, switch)
    e.mode = "live"

    async def pretend(tasks):
        e.broker = SimBroker(FeeTable(repo.fees()), 10_000)
        return e.broker

    e._open_broker = pretend
    await e._session(s)
    await asyncio.to_thread(e.recorder.close)
    assert e.mode == "paper"
    assert not left[0].trades, "a live order went out after the switch to paper, and nothing manages it"


async def test_live_cannot_be_left_while_real_positions_are_open(tmp_path, store, bars):
    """After an error there is no trader for ten seconds, but the broker still holds the shares."""
    cfg, repo, files = build(tmp_path, store)
    e = engine(cfg, repo, files, bars, Clock(session(DAY).open_ts + 600))
    e.mode, e.trader = "live", None
    repo.set("mode", "live")
    repo.set("journal:live", {"day": DAY.isoformat(), "ts": session(DAY).open_ts + 590, "trades": [{"id": "t1", "symbol": "NVDA"}]})
    try:
        with pytest.raises(EngineError):
            e.request_mode("paper", "", "test")
    finally:
        await asyncio.to_thread(e.recorder.close)


def test_prices_are_locked_during_the_trial(app, c):
    """The pretend broker charges these prices, and gate 4 replays with them."""
    app.state.repo.set("trial", {"start": "2026-12-01", "active": True})
    f = c.get("/fees", headers=bearer(app)).json()["doc"]
    f["slippage_per_share"] = 0.0
    assert c.put("/fees", json={"doc": f, "applies_from": "2026-12-28"}, headers=bearer(app)).status_code == 409


@pytest.mark.parametrize("change", [{"max_position_pct": 100}, {"always_on": {"daily_loss_pct": 50}}])
def test_settings_cannot_carry_limits(app, c, change):
    cap = c.get("/capabilities", headers=bearer(app)).json()
    doc = copy.deepcopy(cap["doc"])
    doc["all"]["volatility_sizing"].update(change)
    r = c.put("/capabilities", json={"doc": doc, "base_version": cap["version"]}, headers=bearer(app))
    assert r.json()["changes"] == [], "unknown keys are dropped"
    doc["all"]["always_on"] = change
    assert c.put("/capabilities", json={"doc": doc, "base_version": cap["version"]}, headers=bearer(app)).status_code == 409


# -- odd input from a signed-in page ---------------------------------------------------------------------------------


@pytest.mark.parametrize("stocks", [[1], {"AMD": [1]}, {"AMD": {"stop_loss": 5}}, {"AMD": {"stop_loss": [1]}}])
def test_malformed_settings_are_refused_politely(app, c, stocks):
    cap = c.get("/capabilities", headers=bearer(app)).json()
    r = c.put("/capabilities", json={"doc": {**cap["doc"], "stocks": stocks}, "base_version": cap["version"]}, headers=bearer(app))
    assert r.status_code in (409, 422)


@pytest.mark.parametrize(("method", "path", "body"), [
    ("POST", "/weights/99999999999999999999999/approve", None),
    ("DELETE", "/calendar/99999999999999999999999", None),
    ("PUT", "/stocks/NVDA/earnings", {"day": "9999-12-31"}),
    ("POST", "/calendar", {"kind": "fed", "day": "9999-12-31"}),
    ("PUT", "/fees", {"doc": "nested", "applies_from": "2027-01-04"}),
])
def test_extreme_values_are_refused_politely(app, c, method, path, body):
    if body and body.get("doc"):
        deep: list = []
        for _ in range(900):
            deep = [deep]
        body = {**body, "doc": {**app.state.repo.fees(), "x": deep}}
    assert c.request(method, path, json=body, headers=bearer(app)).status_code < 500


@pytest.mark.parametrize("change", [{"tax_pct": "25"}, {"hosting": {"server_hourly": "abc"}}, {"brokers": {"alpaca": {"label": None}}}])
def test_price_table_must_hold_numbers(app, c, change):
    """Stored text breaks the expenses page of every later test."""
    f = c.get("/fees", headers=bearer(app)).json()["doc"]
    if "brokers" in change:
        del f["brokers"]["alpaca"]["label"]
    elif "hosting" in change:
        f["hosting"].update(change["hosting"])
    else:
        f.update(change)
    assert c.put("/fees", json={"doc": f, "applies_from": "2027-01-04"}, headers=bearer(app)).status_code == 422


# -- secrets and test runs ---------------------------------------------------------------------------------------------


SECRETS = {"tasty_secret": "TSECRET-1f0c", "tasty_refresh": "TREFRESH-2e1d", "tasty_account": "5WX-ACCOUNT", "alpaca_key": "AKEY-3d2e",
           "alpaca_secret": "ASECRET-4c3f", "telegram_token": "TGTOKEN-5b40", "telegram_chat": "TGCHAT-6a51", "session_secret": "SESSION-7962" * 4,
           "setup_code": "SETUP-8873", "sec_user_agent": "SECAGENT-9784"}


@pytest.fixture(scope="module")
def runnable(tmp_path_factory):
    """An engine with every key set, stored prices, and no way out to the network."""
    root = tmp_path_factory.mktemp("secrets")
    made_up(root, trading_days(date(2026, 11, 20), date(2026, 12, 2)))
    app = make_app(root, **SECRETS)
    app.state.engine._feed_factory = None
    app.state.engine.alerts.transport = httpx.MockTransport(lambda r: httpx.Response(200))
    with TestClient(app, raise_server_exceptions=False) as c:
        yield app, c


def test_test_runs_get_no_keys(runnable, monkeypatch):
    app, c = runnable
    for k in ("TASTY_CLIENT_SECRET", "TASTY_REFRESH_TOKEN", "TASTY_ACCOUNT", "DATABASE_URL", "SESSION_SECRET", "SETUP_CODE", "ALPACA_SECRET_KEY",
              "R2_SECRET_ACCESS_KEY", "TELEGRAM_BOT_TOKEN"):
        monkeypatch.setenv(k, "must-not-travel")
    r = c.post("/tests", json={"kind": "replay", "from": DAY.isoformat(), "speed": 1}, headers=bearer(app))
    assert r.status_code == 200, r.text
    run = app.state.engine.runs.active[r.json()["id"]]
    try:
        env = Path(f"/proc/{run.proc.pid}/environ").read_bytes()
        assert b"must-not-travel" not in env and b"TASTY" not in env and b"DATABASE_URL" not in env
        sent = json.dumps(run.cfg)
        assert not [v for v in SECRETS.values() if v in sent]
    finally:
        c.post(f"/tests/{run.id}/command", json={"cmd": "stop"}, headers=bearer(app))
        while run.id in app.state.engine.runs.active:
            time.sleep(0.05)


def test_test_runs_do_not_even_load_the_real_broker():
    code = "import sys, yaniv.testlab.worker; print([m for m in sys.modules if 'tastytrade' in m or 'sqlalchemy' in m or m == 'yaniv.config'])"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         env={"PYTHONPATH": str(Path(__file__).parent.parent), "PATH": os.environ["PATH"]})
    assert out.stdout.strip() == "[]"


def test_at_most_two_tests_run_at_once(runnable):
    """Checked before the work starts, so requests that arrive together all pass."""
    app, c = runnable
    runs, h = app.state.engine.runs, bearer(app)
    go = threading.Barrier(6)

    def ask():
        go.wait()
        c.post("/tests", json={"kind": "replay", "from": DAY.isoformat(), "speed": 1}, headers=h)

    ts = [threading.Thread(target=ask) for _ in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    n = len(runs.active)
    for i in list(runs.active):
        c.post(f"/tests/{i}/command", json={"cmd": "stop"}, headers=h)
    end = time.monotonic() + 20
    while runs.active and time.monotonic() < end:
        time.sleep(0.05)
    assert n == 2


def test_no_answer_log_or_record_contains_a_key(runnable, caplog):
    app, c = runnable
    caplog.set_level(logging.DEBUG)
    h = bearer(app)
    seen = [repr(app.state.engine.cfg), str(app.state.engine.cfg)]
    for route in app.routes:
        if "GET" in (getattr(route, "methods", None) or ()):
            path = route.path.replace("{symbol}", "NVDA").replace("{run_id}", "x").replace("{day}", "2026-12-01")
            nothing_yet = path.startswith(("/plays/test", "/charts/test", "/live-model/test")) and "options" not in path  # it says that nothing was learned yet
            r = c.get(path + ("?day=2026-12-01&start=1&end=2" if "prices" in path else "?start=2026-01-01&end=2026-02-01" if nothing_yet else ""), headers=h)
            assert r.status_code in (200, 404, 409 if nothing_yet else 200), (path, r.text)
            seen.append(r.text)
    for path, body in (("/mode", {"mode": "live"}), ("/kill", {}), ("/rearm", {"confirm": "RESUME"}), ("/auth/register/options", {"code": "x"})):
        seen.append(c.post(path, json=body, headers=h).text)
    with app.state.repo.engine.connect() as con:
        for t in db.meta.sorted_tables:
            seen.append(str([tuple(r) for r in con.execute(t.select())]))
    seen.append(caplog.text)
    text = "\n".join(seen)
    assert not [k for k, v in SECRETS.items() if v in text]


async def test_a_refused_broker_sign_in_does_not_repeat_the_keys(caplog):
    caplog.set_level(logging.DEBUG)
    t = TastyClient("TSECRET-1f0c", "TREFRESH-2e1d", transport=httpx.MockTransport(lambda r: httpx.Response(401, content=r.content)))
    with pytest.raises(TastyError) as e:
        await t.call("GET", "/accounts")
    await t.close()
    assert "TSECRET" not in str(e.value) + caplog.text and "TREFRESH" not in str(e.value) + caplog.text


async def test_the_database_address_is_not_shown_or_sent_to_the_phone(tmp_path, store, bars):
    """The reason a session failed goes to the screen and to Telegram. A failed connection names host and user."""
    cfg, repo, files = build(tmp_path, store)
    e = engine(cfg, repo, files, bars, Clock(session(DAY).open_ts))
    asked = []

    async def fails(_s):
        asked.append(1)
        await asyncio.to_thread(db.connect, "postgresql://dbowner:hunter2@127.0.0.1:8149/prod")

    e._session = fails
    task = asyncio.create_task(e.run())
    while not e.problem:
        await asyncio.sleep(0.05)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    text = json.dumps(e.status(), default=str) + json.dumps(e.sent)
    await asyncio.to_thread(e.recorder.close)
    assert asked and "hunter2" not in text
    assert "8149" not in text and "127.0.0.1" not in text


# -- the change log --------------------------------------------------------------------------------------------------------


def test_the_change_log_names_every_control_action(app, c):
    h = bearer(app)
    c.post("/kill", headers=h)
    c.post("/rearm", json={"confirm": "RESUME"}, headers=h)
    c.post("/trial/end", json={"confirm": "END TRIAL"}, headers=h)
    enroll(c)
    got = [a["action"] for a in c.get("/audit", headers=h).json()]
    assert {"kill switch pressed", "kill switch released", "mock trial ended early", "passkey added"} <= set(got)
    for route in app.routes:
        assert not (route.path.startswith("/audit") and {"POST", "PUT", "DELETE", "PATCH"} & set(getattr(route, "methods", None) or ()))


def test_a_helper_sees_everything_and_changes_nothing(runnable):
    app, c = runnable
    h = bearer(app)
    assert c.get("/auth/look-key", headers=h).json() == {"on": False, "ends": None, "used": None}
    assert c.post("/auth/look-key", json={}, headers=h).status_code == 403, "making one needs the passkey"
    auth = app.state.auth
    key = auth.make_look_key()
    look = {"authorization": f"Bearer {key}"}
    assert key not in str(app.state.repo.get("look_key")) + str(app.state.repo.audit_rows())
    for route in app.routes:
        path = getattr(route, "path", "")
        for method in (getattr(route, "methods", None) or set()) - {"HEAD", "OPTIONS"}:
            if path in ("/health", "/auth/status", "/auth/login", "/auth/login/options", "/auth/register", "/auth/register/options"):
                continue
            for name, v in (("{symbol}", "NVDA"), ("{n}", "1"), ("{version}", "1"), ("{decision}", "approve"), ("{run_id}", "x"), ("{row_id}", "1"), ("{play}", "night"), ("{passkey_id}", "x")):
                path = path.replace(name, v)
            code = c.request(method, path, headers=look, json={}).status_code
            assert code == 403 if method != "GET" or path.startswith("/auth/") else code in (200, 404, 409, 422), (method, path, code)
    assert auth.look_key()["used"], "the owner sees that it was used"
    assert not app.state.engine.killed
    with pytest.raises(WebSocketDisconnect), c.websocket_connect("/ws", headers={"origin": ORIGIN}) as ws:
        ws.send_text(json.dumps({"token": key}))
        ws.receive_json()
    d = c.get("/diagnostics", headers=look).json()
    assert d["disk_mb"]["free"] > 0 and d["learning"]["prices_until"] is None and isinstance(d["log"], list)

    def works():
        return c.get("/status", headers=look).status_code

    assert Auth(app.state.engine.cfg, app.state.repo)._look_works(), "it goes on working after a restart"
    assert works() == 200 and c.get("/status", headers={"authorization": f"Bearer {key[:-1]}"}).status_code == 401
    newer = auth.make_look_key()
    assert works() == 401 and c.get("/status", headers={"authorization": f"Bearer {newer}"}).status_code == 200, "only the newest one works"
    look = {"authorization": f"Bearer {newer}"}
    auth._look["ends"] = 1
    assert works() == 401, "it ends by itself"
    look = {"authorization": f"Bearer {auth.make_look_key()}"}
    assert works() == 200 and c.delete("/auth/look-key", headers=h).json()["on"] is False and works() == 401
    look = {"authorization": f"Bearer {auth.make_look_key()}"}
    auth.end_all_sessions()
    assert works() == 401, "signing out everywhere ends it too"


def test_the_log_survives_a_restart(tmp_path):
    root = logging.getLogger()
    before = root.handlers[:], logging.getLogger("uvicorn").handlers[:], root.level
    try:
        root.setLevel(logging.INFO)
        for n in range(2):
            diagnose.keep_log(tmp_path)
            logging.getLogger("yaniv.test").warning("problem %d", n)
            logging.getLogger("uvicorn.error").info('%s - "WebSocket %s" [accepted]', "203.0.113.9:1", "/ws")
            for name, old in (("", before[0]), ("uvicorn", before[1])):
                for h in [h for h in logging.getLogger(name).handlers if h not in old]:
                    logging.getLogger(name).removeHandler(h)
                    h.close()
    finally:
        root.setLevel(before[2])
    lines = diagnose.last_lines(tmp_path)
    assert [x.split(": ")[-1] for x in lines if "problem" in x] == ["problem 0", "problem 1"]
    assert not [x for x in lines if "203.0.113.9" in x], "no addresses of visitors"
    assert sum("the engine starts" in x for x in lines) == 2 and diagnose.last_lines(tmp_path, 1) == lines[-1:]
