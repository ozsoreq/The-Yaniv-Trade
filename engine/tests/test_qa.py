"""General QA: whole flows seen from the interface, and numbers that must agree with each other.

Each test states the correct behaviour. The Q numbers refer to the QA report.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from conftest import DAY, made_up
from fastapi.testclient import TestClient
from test_api import ORIGIN, ok, wait
from test_live import Clock, Crash, build, day, engine

from yaniv.api.app import create_app
from yaniv.broker.sim import SimBroker
from yaniv.capabilities import default_settings, diff_settings, effective, resolve_all, validate
from yaniv.clock import ISRAEL, NY, ny_today, session, trading_days
from yaniv.config import Config
from yaniv.costs import FeeTable
from yaniv.jobs import refresh_profiles
from yaniv.market.events import session_blocks
from yaniv.store import db
from yaniv.store.repo import Repo
from yaniv.strategy.model import Weights
from yaniv.testlab.lab import LabEngine
from yaniv.testlab.manager import RunManager
from yaniv.testlab.worker import Stop, Worker
from yaniv.trader import Trader
from yaniv.universe import SYMBOLS

NEXT = date(2026, 12, 2)


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    root = tmp_path_factory.mktemp("qa")
    st = made_up(root, trading_days(date(2026, 11, 20), NEXT))
    cfg = Config(data_dir=root, database_url="", no_login=True, ui_origin=ORIGIN)
    repo = Repo(db.connect(cfg.db_url))
    repo.seed()
    refresh_profiles(repo, st)
    repo.set("jobs_after_close", date.today().isoformat())
    with TestClient(create_app(cfg)) as c:
        c.repo = repo
        yield c


@pytest.fixture(scope="module")
def finished(client):
    """Two days at full speed, finished before anyone opens the page."""
    r = ok(client.post("/tests", json={"kind": "replay", "from": DAY.isoformat(), "to": NEXT.isoformat(), "speed": 0}))
    return wait(client, r["id"])


@pytest.fixture
def worker(tmp_path, store):
    """The test process without the process, so a test can act at an exact second."""
    repo = Repo(db.connect(f"sqlite:///{tmp_path}/w.db"))
    repo.seed()

    def make(last: date = DAY) -> Worker:
        plan = RunManager(repo, store, lambda c, m: None).plan({"kind": "replay", "from": DAY.isoformat(), "to": last.isoformat(), "speed": 0})
        return Worker(json.loads(json.dumps(plan, default=str)))

    return make


# -- numbers agree with each other ---------------------------------------------------------------------


def test_totals_agree_between_trades_days_summary_and_expenses(client, finished):
    res, s = finished["result"], finished["result"]["summary"]
    trades = res["trades"]
    assert trades and s["trades"] == len(trades) == sum(d["trades"] for d in res["days"])
    for t in trades:
        side = 1 if t["side"] == "long" else -1
        fees = sum(t["costs"][k] for k in ("commission", "clearing", "regulatory"))
        assert t["net"] == pytest.approx(side * (t["exit_price"] - t["entry_price"]) * t["qty"] - fees, abs=0.02)
        assert t["net"] == pytest.approx(t["gross"] - t["cost"], abs=0.001)
        assert t["cost"] == pytest.approx(sum(t["costs"].values()), abs=0.001)
    assert s["net"] == pytest.approx(sum(t["net"] for t in trades), abs=0.01)
    assert s["net"] == pytest.approx(sum(d["net"] for d in res["days"]), abs=0.02)
    assert s["net"] == pytest.approx(s["gross"] - s["cost"], abs=0.011)
    assert s["end_money"] == pytest.approx(s["start_money"] + s["net"], abs=0.01)
    x = ok(client.get(f"/tests/{finished['id']}/expenses"))
    assert x["net"] == pytest.approx(s["net"], abs=0.01) and x["cost"] == pytest.approx(s["cost"], abs=0.01)
    assert sum(b["amount"] for b in x["by_type"]) == pytest.approx(x["cost"])
    assert sum(b["share"] for b in x["by_type"]) == pytest.approx(1)
    m = x["monthly"]
    assert m["trading"] == pytest.approx(x["cost"] * 21 / 2)
    assert m["total"] == pytest.approx(m["trading"] + m["server"] + m["data"] + m["storage"] + m["database"])
    own = next(b for b in x["brokers"] if b["key"] == "tastytrade")
    assert own["monthly_total"] == pytest.approx(m["total"], abs=0.02), "the same broker costs the same in both tables"


def test_what_if_sliders(client, finished):
    def x(**q):
        return ok(client.get(f"/tests/{finished['id']}/expenses", params=q))

    base = x()
    assert x(trade_share=0.5)["cost"] == pytest.approx(base["cost"] / 2)
    assert x(size_mult=2)["net"] == pytest.approx(base["net"] * 2)
    slip = next(b["amount"] for b in base["by_type"] if b["type"] == "slippage")
    assert x(slippage_mult=3)["cost"] == pytest.approx(base["cost"] + 2 * slip)


def test_doubled_costs_double_every_cost(client):
    cost = {}
    for doubled in (False, True):
        r = ok(client.post("/tests", json={"kind": "replay", "from": DAY.isoformat(), "speed": 0, "double_costs": doubled}))
        t = wait(client, r["id"])["result"]["trades"][0]
        cost[doubled] = t["costs"]["clearing"] / t["qty"]
    assert cost[True] == pytest.approx(2 * cost[False], rel=0.02)


@pytest.mark.parametrize("d,opens,closes", [(date(2026, 10, 23), "16:30", "23:00"), (date(2026, 10, 26), "15:30", "22:00"), (date(2026, 11, 2), "16:30", "23:00"),
                                            (date(2027, 3, 15), "15:30", "22:00"), (date(2027, 3, 29), "16:30", "23:00"), (date(2026, 12, 24), "16:30", "20:00")])
def test_session_hours_in_israel(d, opens, closes):
    s = session(d)
    assert [datetime.fromtimestamp(t, ISRAEL).strftime("%H:%M") for t in (s.open_ts, s.close_ts)] == [opens, closes]
    assert datetime.fromtimestamp(s.open_ts, NY).strftime("%H:%M") == "09:30"


# -- running tests ---------------------------------------------------------------------------------------


def test_a_third_test_is_refused_and_commands_work(client):
    ids = [ok(client.post("/tests", json={"kind": "replay", "from": DAY.isoformat(), "speed": 1}))["id"] for _ in range(2)]
    try:
        r = client.post("/tests", json={"kind": "replay", "from": DAY.isoformat()})
        assert r.status_code == 409 and "Two tests" in r.json()["detail"]
        assert client.delete(f"/tests/{ids[0]}").status_code == 409, "a running test cannot be deleted"
        for c in ({"cmd": "pause"}, {"cmd": "speed", "value": 60}, {"cmd": "resume"}, {"cmd": "kill"}, {"cmd": "rearm"}):
            ok(client.post(f"/tests/{ids[0]}/command", json=c))
    finally:
        for i in ids:
            client.post(f"/tests/{i}/command", json={"cmd": "stop"})
        done = [wait(client, i) for i in ids]
    assert [d["status"] for d in done] == ["stopped", "stopped"]
    assert client.post(f"/tests/{ids[0]}/command", json={"cmd": "pause"}).status_code == 409


def test_q3_ending_a_test_counts_the_open_position(worker, capsys):
    """Q3: the bar shows a loss on an open position; ending the test must not make it disappear."""
    w = worker()
    shown = 0.0

    def tick(force=False):
        nonlocal shown
        t = w.lab.trader
        if not force and any(x.open_qty for x in t.trades.values()) and abs(t.day_pnl()) >= 0.05:
            shown = t.day_pnl()
            raise Stop

    w.tick = tick
    w.run()
    done = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    s = done["result"]["summary"]
    assert shown and done["status"] == "stopped"
    assert s["trades"] == 1, "the open position is left out of the result"
    assert s["net"] == pytest.approx(shown, abs=0.5)


def test_q5_kill_switch_in_a_test_lasts_into_the_next_day(worker, capsys):
    """Q5: it 'stays stopped' until released. A second day must not start trading by itself."""
    w = worker(NEXT)
    pressed = False

    def tick(force=False):
        nonlocal pressed
        if not pressed:
            pressed = True
            w.lab.trader.kill()

    w.tick = tick
    w.run()
    done = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert len(done["result"]["days"]) == 2
    assert w.lab.trader.killed, "the second day started with the kill switch released"


def test_q12_no_reply_drill_ignores_other_orders(bars, profiles, rules):
    """Q12: a normal trade that happens to open during the drill must not make it fail."""
    fees = FeeTable()
    lab = LabEngine(lambda b, e: Trader(session=session(DAY), broker=b, rules=rules, profiles=profiles, weights=Weights.starting(SYMBOLS), fees=fees, emit=e),
                    SimBroker(fees), lambda k, r: None)
    start = session(DAY).open_ts + 2400
    for ts in range(session(DAY).open_ts, start + 60):
        lab.on_second(ts, {k: b[ts] for k, b in bars.items() if ts in b})
        if ts == start:
            assert lab.start_drill("no_reply") is None
        if ts == start + 4:
            assert lab.practice_entry(), "stands in for a trade of the strategy"
        if lab.drill_results:
            break
    assert lab.drill_results[0]["passed"], lab.drill_results[0]["text"]


# -- settings ------------------------------------------------------------------------------------------------


def test_q1_switching_a_setup_off_and_on_keeps_each_stocks_own_choice(client):
    """Q1: AAPL, MSFT, AMZN and JPM must not trade breakouts. Off and on again for all must not enable it for them."""
    c = ok(client.get("/capabilities"))
    v, doc = c["version"], c["doc"]
    assert not effective(doc, "AAPL", "breakout")["enabled"]
    try:
        for on in (False, True):
            d = copy.deepcopy(ok(client.get("/capabilities"))["doc"])
            d["all"]["breakout"]["enabled"] = on
            v = ok(client.put("/capabilities", json={"doc": d, "base_version": v}))["version"]
        after = ok(client.get("/capabilities"))["doc"]
        assert [s for s in SYMBOLS if effective(after, s, "breakout")["enabled"] != effective(doc, s, "breakout")["enabled"]] == []
    finally:
        client.put("/capabilities", json={"doc": doc, "base_version": ok(client.get("/capabilities"))["version"]})


def test_q1_a_stocks_own_number_survives_a_passing_match():
    """Q1: the same loss, for a number: 1.2 for all, 1.4 for AMD; all go to 1.4 and back."""
    doc = default_settings()
    for v in (1.4, 1.2):
        doc = copy.deepcopy(doc)
        doc["all"]["stop_loss"]["vol_mult"] = v
        doc = validate(doc)
    assert effective(doc, "AMD", "stop_loss")["vol_mult"] == 1.4


def test_changes_list_names_only_what_changed():
    old = default_settings()
    new = copy.deepcopy(old)
    new["stocks"]["AMD"]["stop_loss"]["vol_mult"] = 1.7
    assert [(c["capability"], c["stock"], c["to"]) for c in diff_settings(old, validate(new))] == [("Stop loss", "AMD", "1.7 × 2-minute volatility")]


# -- paper trial and gates ---------------------------------------------------------------------------------------


def test_q2_days_of_a_trial_that_was_ended_early_do_not_count(tmp_path):
    """Q2: the dialog promises 'the days so far will not count', and settings are free to change afterwards."""
    app = create_app(Config(data_dir=tmp_path, no_login=True, ui_origin=ORIGIN))
    repo, c = app.state.repo, TestClient(app)
    start = date(2026, 11, 2)
    repo.set("trial", {"start": start.isoformat(), "active": True})
    for d in trading_days(start, date(2026, 12, 2)):
        repo.save_day("paper", d, start_equity=10_000.0, end_equity=10_000.0, net=0.0, cost=0.0, largest_drop=0.0, trades=0, wins=0, settings_version=1)
    assert ok(c.get("/gates"))["trial"]["days"] >= 20
    ok(c.post("/trial/end", json={"confirm": "END TRIAL"}))
    assert ok(c.get("/gates"))["trial"]["days"] == 0
    checks = ok(c.post("/gates/4/check"))["checks"]
    assert not any(x["ok"] for x in checks if "trading days" in x["name"])


def test_paper_trial_needs_the_first_three_gates(client):
    r = client.post("/trial/start")
    assert r.status_code == 409 and "Gate 1" in r.json()["detail"]


# -- calendar and prices --------------------------------------------------------------------------------------------


def test_q4_an_event_added_for_all_stocks_pauses_all_stocks(client):
    """Q4: the list is called 'Events that pause trading'."""
    d = trading_days(ny_today() + timedelta(days=60), ny_today() + timedelta(days=80))[0]
    ok(client.post("/calendar", json={"kind": "other", "day": d.isoformat(), "time": "10:00", "title": "My event"}))
    repo = client.repo
    events = [e for e in repo.events(d, d) if e.title == "My event"]
    blocks = session_blocks(resolve_all(repo.settings()[1], repo.instructions()[1]), events, d)
    assert [s for s in SYMBOLS if not blocks[s]] == [], "these stocks trade straight through the event"


def test_q14_an_event_in_the_past_is_refused(client):
    r = client.post("/calendar", json={"kind": "fed", "day": "2020-01-02"})
    assert r.status_code == 422, "it is accepted and never shown"


def test_q6_prices_dated_before_the_current_ones_are_not_silently_ignored(client):
    """Q6: 'Saved' must mean that the new price is used, or the date must be refused."""
    f = ok(client.get("/fees"))["doc"]
    new = {**copy.deepcopy(f), "slippage_per_share": 0.04}
    r = client.put("/fees", json={"doc": new, "applies_from": (date.fromisoformat(f["applies_from"]) - timedelta(days=20)).isoformat()})
    assert r.status_code in (409, 422) or ok(client.get("/fees"))["doc"]["slippage_per_share"] == 0.04


def test_q6_prices_for_a_later_date_can_be_seen(client):
    f = ok(client.get("/fees"))["doc"]
    later = (ny_today() + timedelta(days=60)).isoformat()
    ok(client.put("/fees", json={"doc": {**copy.deepcopy(f), "slippage_per_share": 0.03}, "applies_from": later}))
    now = ok(client.get("/fees"))
    assert now["doc"]["slippage_per_share"] == f["slippage_per_share"], "not yet"
    assert later in [v.get("applies_from") for v in now["versions"]], "nothing shows that a later price table is waiting"


# -- the live session ----------------------------------------------------------------------------------------------------


async def test_q8_after_a_restart_the_live_screen_still_shows_today(tmp_path, store, bars):
    """Q8: the graph, the trade markers and 'What happened' must survive an engine restart."""
    from yaniv.backtest.runner import run_day
    from yaniv.universe import default_instructions

    ref = run_day(DAY, bars, store.profiles_before(DAY), default_settings(), default_instructions(), Weights.starting(SYMBOLS), FeeTable())
    at = ref.trades[0]["exit_ts"] + 60
    cfg, repo, files = build(tmp_path, store)
    s = session(DAY)
    seen = {}

    def first(e, ts):
        if ts == at:
            e._checkpoint(s)
            raise Crash

    def second(e, ts):
        if ts == at + 5:
            seen.update(e.snapshot())
            raise Crash

    clock = Clock(s.open_ts)
    with pytest.raises(Crash):
        await day(engine(cfg, repo, files, bars, clock, first))
    with pytest.raises(Crash):
        await day(engine(cfg, repo, files, bars, clock, second))
    assert seen["view"]["trades_today"] >= 1
    assert "trade" in [m["t"] for m in seen["log"]], "today's trades are gone from the page"
    assert seen["px"]["NVDA"][0][0] < at - 60, "the graph starts again from nothing"


def test_q9_releasing_the_kill_switch_does_not_lift_the_daily_loss_limit(bars, profiles, rules):
    """Q9: trading is over until tomorrow, even if closing the positions ended just above the limit."""
    s = session(DAY)
    t = Trader(session=s, broker=SimBroker(FeeTable()), rules=rules, profiles=profiles, weights=Weights.starting(SYMBOLS), fees=FeeTable())
    first = {k: b[s.open_ts] for k, b in bars.items()}
    t.on_second(s.open_ts, first)
    t.realized = -100.5
    t.on_second(s.open_ts + 1, first)
    assert t.halted == "daily loss limit reached"
    t.realized = -99.0  # the last position closed a little better than its last price
    t.kill()
    t.rearm()
    t.on_second(s.open_ts + 2, first)
    assert t.halted


# -- command line -----------------------------------------------------------------------------------------------------------


def yaniv(tmp_path: Path, *args: str) -> subprocess.CompletedProcess:
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG")}
    root = str(Path(__file__).parent.parent)
    return subprocess.run([sys.executable, "-m", "yaniv.cli", *args], capture_output=True, text=True, timeout=90, cwd=tmp_path,
                          env={**keep, "PYTHONPATH": root, "DATA_DIR": str(tmp_path / "data")})


@pytest.mark.parametrize("args,says", [(("--help",), "download"), (("download",), "ALPACA_KEY_ID"), (("backtest",), "Not enough stored days"),
                                       (("gate", "1"), "no days stored"), (("broker-check",), "TASTY_CLIENT_SECRET"), (("retune",), "at least 60 stored days")])
def test_q13_command_line_explains_itself(tmp_path, args, says):
    r = yaniv(tmp_path, *args)
    assert says in r.stdout + r.stderr
    assert "Traceback" not in r.stderr


def test_q13_refresh_says_what_it_skipped(tmp_path, monkeypatch, capsys):
    """Q13: without SEC_USER_AGENT nothing is refreshed, yet it prints 'done'."""
    import argparse

    from yaniv import cli
    from yaniv.sources import fx

    async def none(*_):
        return {}

    monkeypatch.setattr(fx, "usd_ils", none)
    cli.refresh(argparse.Namespace(fx_days=1), replace(Config(), data_dir=tmp_path, database_url="", sec_user_agent=""))
    assert "companies: done" not in capsys.readouterr().out


async def test_a_page_opened_late_gets_every_trade_of_a_running_test():
    """The performance panel adds up all trades, also those that the log no longer holds."""
    from types import SimpleNamespace

    from yaniv.testlab.manager import Run

    async def lines():
        for i in range(500):
            yield json.dumps({"t": "trade", "r": {"id": i, "net": 1.0}})
            yield json.dumps({"t": "decision", "r": {"id": i}})

    class Proc(SimpleNamespace):
        async def wait(self):
            seen.update(run.snapshot())

    seen: dict = {}
    run = Run("r", {"kind": "replay"}, Proc(stdout=lines()))
    repo = SimpleNamespace(finish_run=lambda *a: None)
    m = RunManager(repo, None, lambda c, msg: None)
    m.active["r"] = run
    await m._relay(run)
    assert [t["id"] for t in seen["trades"]] == list(range(500))
    assert len(seen["log"]) == 400
