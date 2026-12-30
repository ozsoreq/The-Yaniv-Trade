"""The engine's web interface: who may do what, and that every screen gets its data."""

from __future__ import annotations

import copy
import csv
import io
import json
import time
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from conftest import DAY, made_up
from fastapi.testclient import TestClient

from yaniv.api.app import create_app
from yaniv.api.auth import Auth
from yaniv.clock import trading_days
from yaniv.config import Config
from yaniv.jobs import refresh_profiles
from yaniv.store import db
from yaniv.store.repo import Repo

ORIGIN = "http://localhost:3000"


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    from datetime import date

    root = tmp_path_factory.mktemp("api")
    st = made_up(root, trading_days(date(2026, 11, 20), date(2026, 12, 2)))
    cfg = Config(data_dir=root, database_url="", no_login=True, ui_origin=ORIGIN)
    repo = Repo(db.connect(cfg.db_url))
    repo.seed()
    refresh_profiles(repo, st)
    repo.set("jobs_after_close", date.today().isoformat())
    app = create_app(cfg)

    async def nothing(*_):
        """The daily jobs ask outside services, which a test must never do."""

    app.state.engine._jobs = nothing
    with TestClient(app) as c:
        yield c


def ok(r, code=200):
    assert r.status_code == code, r.text
    return r.json()


def test_everything_needs_a_sign_in(tmp_path):
    app = create_app(Config(data_dir=tmp_path, no_login=False, session_secret="s" * 40, setup_code="open-sesame"))
    c = TestClient(app)
    public = {"/health", "/auth/status", "/auth/register/options", "/auth/register", "/auth/login/options", "/auth/login"}
    checked = 0
    for route in app.routes:
        for method in getattr(route, "methods", None) or ():
            if route.path in public or method in ("HEAD", "OPTIONS"):
                continue
            path = route.path
            for name, v in (("{symbol}", "NVDA"), ("{n}", "1"), ("{version}", "1"), ("{decision}", "approve"), ("{run_id}", "x"), ("{row_id}", "1"), ("{play}", "night")):
                path = path.replace(name, v)
            assert c.request(method, path, json={}).status_code == 401, (method, path)
            checked += 1
    assert checked > 30
    assert c.get("/status", headers={"authorization": f"Bearer {app.state.auth.issue()}"}).status_code == 200
    assert c.get("/status", headers={"authorization": "Bearer a.b"}).status_code == 401
    with c.websocket_connect("/ws", headers={"origin": ORIGIN}) as ws:
        ws.send_text(json.dumps({"token": "wrong"}))
        assert ws.receive()["code"] == 4401


def test_setup_code_guards_the_first_passkey(tmp_path):
    app = create_app(Config(data_dir=tmp_path, no_login=False, session_secret="s" * 40, setup_code="open-sesame"))
    c = TestClient(app)
    assert c.post("/auth/register/options", json={"code": "guess"}).status_code == 403
    o = ok(c.post("/auth/register/options", json={"code": "open-sesame"}))
    assert o["rp"]["id"] == "localhost" and o["authenticatorSelection"]["userVerification"] == "required"
    app.state.repo.add_passkey(credential_id=b"k", public_key=b"p", sign_count=0, name="Phone")
    assert c.post("/auth/register/options", json={"code": "open-sesame"}).status_code == 403, "the code works only once"
    for _ in range(12):
        r = c.post("/auth/login", json={"credential": {"id": "x", "response": {}}})
    assert r.status_code in (400, 429)


def test_no_login_is_refused_away_from_localhost(tmp_path):
    base = Config(data_dir=tmp_path, no_login=True, ui_origin=ORIGIN)
    with pytest.raises(RuntimeError):
        Auth(replace(base, ui_origin="https://example.com"), None)
    with pytest.raises(RuntimeError):
        Auth(replace(base, tasty_secret="a", tasty_refresh="b", tasty_account="c"), None)
    with pytest.raises(RuntimeError):
        Auth(replace(base, no_login=False, session_secret="short"), None)


@pytest.mark.parametrize("path", ["/status", "/gates", "/capabilities", "/stocks", "/stocks/NVDA", "/stocks/JPM", "/calendar", "/results?mode=paper",
                                  "/results?mode=live", "/decisions", "/fees", "/weights", "/tests/options", "/tests", "/audit", "/feed-checks"])
def test_every_screen_loads(client, path):
    ok(client.get(path))


def test_changing_a_capability(client):
    c = ok(client.get("/capabilities"))
    doc = copy.deepcopy(c["doc"])
    doc["all"]["trailing_stop"]["enabled"] = True
    r = ok(client.put("/capabilities", json={"doc": doc, "base_version": c["version"]}))
    assert r["version"] == c["version"] + 1 and r["changes"][0]["capability"] == "Trailing stop"
    assert client.put("/capabilities", json={"doc": doc, "base_version": c["version"]}).status_code == 409, "stale page"
    doc["all"]["extended_hours"]["enabled"] = True
    assert client.put("/capabilities", json={"doc": doc, "base_version": r["version"]}).status_code == 409
    assert "capabilities changed" in [a["action"] for a in ok(client.get("/audit"))]


def test_live_mode_is_locked(client):
    r = client.post("/mode", json={"mode": "live", "confirm": "TRADE REAL MONEY"})
    assert r.status_code == 409 and "Gate 1" in r.json()["detail"]


def test_kill_and_release(client):
    ok(client.post("/kill"))
    assert ok(client.get("/status"))["killed"]
    assert client.post("/rearm", json={"confirm": "please"}).status_code == 409
    ok(client.post("/rearm", json={"confirm": "resume"}))
    assert not ok(client.get("/status"))["killed"]


def test_stock_page_edits(client):
    s = ok(client.get("/stocks/TSLA"))
    i = s["instructions"]
    body = {"base_version": s["instructions_version"], "active": False, "moves_it": i["moves_it"], "how": i["how"], "stay_out": i["stay_out"], "notes": "hello"}
    ok(client.put("/stocks/TSLA", json=body))
    assert ok(client.get("/stocks/TSLA"))["instructions"]["notes"] == "hello"
    assert client.put("/stocks/TSLA/earnings", json={"day": "2020-01-02"}).status_code == 422
    assert client.post("/calendar", json={"kind": "nonsense", "day": "2027-01-05"}).status_code == 422


def test_fee_table_is_checked(client):
    f = ok(client.get("/fees"))["doc"]
    bad = copy.deepcopy(f)
    bad["slippage_per_share"] = -1
    assert client.put("/fees", json={"doc": bad, "applies_from": "2027-01-04"}).status_code == 422
    ok(client.put("/fees", json={"doc": f, "applies_from": "2027-01-04"}))


def wait(client, run_id, s=90):
    for _ in range(s * 4):
        r = ok(client.get(f"/tests/{run_id}"))
        if not r["running"] and r["status"] != "running":
            return r
        time.sleep(0.25)
    raise AssertionError("the test did not finish")


def section(text, title):
    """The table under a heading of a test log."""
    return text.split(title, 1)[1].split("\n", 1)[1].split("\n###")[0].split("\n\n")[0]


def test_replay_end_to_end(client):
    options = ok(client.get("/tests/options"))
    assert DAY.isoformat() in options["days"] and len(options["drills"]) == 9
    bad = client.post("/tests", json={"kind": "replay", "from": "2020-01-02"})
    assert bad.status_code == 409 and "no stored prices" in bad.json()["detail"]
    assert client.post("/tests", json={"kind": "follow"}).status_code == 409
    doc = ok(client.get("/capabilities"))["doc"]
    doc["all"]["break_even_stop"]["enabled"] = not doc["all"]["break_even_stop"]["enabled"]
    with client.websocket_connect("/ws", headers={"origin": ORIGIN}) as ws:
        ws.send_text(json.dumps({"token": ""}))
        run_id = ok(client.post("/tests", json={"kind": "replay", "from": DAY.isoformat(), "speed": 0, "settings": doc}))["id"]
        ws.send_text(json.dumps({"sub": [f"test:{run_id}"]}))
        kinds = set()
        while "done" not in kinds:
            m = json.loads(ws.receive_text())
            assert m["ch"] == f"test:{run_id}"
            kinds.add(m["t"])
        assert "snapshot" in kinds
    r = wait(client, run_id)
    assert r["status"] == "finished" and r["source"] == "synthetic" and r["result"]["summary"]["trades"] > 0
    t = r["result"]["trades"][0]
    px = ok(client.get(f"/prices/{t['symbol']}?day={DAY}&start={t['entry_ts'] - 60}&end={t['exit_ts'] + 60}"))
    assert len(px["t"]) == len(px["p"]) == t["exit_ts"] - t["entry_ts"] + 121
    x = ok(client.get(f"/tests/{run_id}/expenses"))
    assert x["short_run"] and x["cost"] == pytest.approx(r["result"]["summary"]["cost"], abs=0.02)
    assert ok(client.get(f"/tests/{run_id}/expenses?slippage_mult=2"))["cost"] > x["cost"]
    assert ok(client.get("/results?mode=paper"))["count"] == 0, "tests never appear in Results"

    log = client.get(f"/tests/{run_id}/log")
    assert log.status_code == 200 and "MADE UP" in log.text
    rows = list(csv.DictReader(io.StringIO(section(log.text, "### Trades"))))
    assert [x["trade"] for x in rows] == [x["id"] for x in r["result"]["trades"]]
    assert all(float(x["best_while_held"]) >= float(x["worst_while_held"]) for x in rows)
    taken = [x for x in csv.DictReader(io.StringIO(section(log.text, "### Every decision"))) if x["action"] != "SKIP"]
    assert {x["trade"] for x in rows} <= {x["trade"] for x in taken}
    side = 1 if taken[0]["side"] == "long" else -1
    ts = int(datetime.strptime(taken[0]["time"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZoneInfo("America/New_York")).timestamp())
    p = ok(client.get(f"/prices/{taken[0]['stock']}?day={DAY}&start={ts}&end={ts + 60}"))["p"]
    assert float(taken[0]["after_1min"]) == pytest.approx(side * (p[-1] / p[0] - 1) * 1e4, abs=1.5)

    before = ok(client.get("/capabilities"))["version"]
    preview = ok(client.get(f"/tests/{run_id}/copy"))
    assert [c["capability"] for c in preview["changes"]] == ["Break-even stop"]
    assert ok(client.get("/capabilities"))["version"] == before, "a preview changes nothing"
    assert ok(client.post(f"/tests/{run_id}/copy", json={}))["version"] == before + 1
    ok(client.delete(f"/tests/{run_id}"))
    assert client.get(f"/tests/{run_id}").status_code == 404
    assert client.get(f"/tests/{run_id}/log").status_code == 404


def test_export(client):
    r = client.get("/results/export.csv?mode=paper")
    assert r.status_code == 200 and r.text.startswith("trade_id,")
