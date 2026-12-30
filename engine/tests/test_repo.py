"""The database layer. Set TEST_DATABASE_URL to run the same tests on Postgres."""

from __future__ import annotations

import os
import time
from datetime import date

import pytest
from sqlalchemy import delete, text
from sqlalchemy.exc import OperationalError

from yaniv import results
from yaniv.capabilities import default_settings
from yaniv.store import db
from yaniv.store.repo import Repo


@pytest.fixture
def repo(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL")
    e = db.connect(url or f"sqlite:///{tmp_path}/r.db")
    if url:
        with e.begin() as c:
            c.exec_driver_sql("DROP SCHEMA public CASCADE")
            c.exec_driver_sql("CREATE SCHEMA public")
        e = db.connect(url)
    r = Repo(e)
    r.seed()
    return r


def trade(i, net=1.5, **kw):
    base = {"id": f"t{i}", "symbol": "NVDA", "setup": "breakout", "side": "long", "qty": 10, "entry_ts": 1796135400 + i * 100,
            "exit_ts": 1796135460 + i * 100, "entry_price": 100.0, "exit_price": 100.2, "gross": 2.0, "cost": 0.5, "net": net,
            "settings_version": 1, "instructions_version": 1, "weights_version": 1, "fills": [], "exit_text": "",
            "costs": {"spread": .1, "slippage": .1, "commission": 0.0, "clearing": .1, "regulatory": .2}}
    return {**base, **kw}


def test_seed_is_repeatable(repo):
    v = repo.settings()[0]
    repo.seed()
    assert repo.settings() == (v, default_settings())
    assert repo.active_weights()[1]["status"] == "active"
    assert repo.calendar_rows(date(2027, 1, 1), date(2027, 1, 31))
    assert len({e["symbol"] for e in repo.earnings()}) == 20


def test_versions_are_kept(repo):
    v, doc = repo.settings()
    assert repo.add_version(db.capabilities, doc, "again") == v + 1
    assert [r["version"] for r in repo.versions(db.capabilities)][:2] == [v + 1, v]


def test_audit_log_cannot_be_changed(repo):
    repo.audit("me", "did something", {"x": 1})
    with pytest.raises(Exception, match=r"(?i)audit|append|not allowed|denied"):
        with repo.engine.begin() as c:
            c.execute(delete(db.audit_log))
    assert repo.audit_rows()[0]["action"] == "did something"


def test_trades_can_be_saved_twice(repo):
    batch = [("trade", trade(1)), ("trade", trade(2, -3.0)), ("journal", {"day": "2026-12-01", "x": 1})]
    repo.save_batch("paper", batch)
    repo.save_batch("paper", batch)
    ts = repo.trades("paper")
    assert [t["id"] for t in ts] == ["t1", "t2"] and repo.trades("live") == []
    assert repo.get("journal:paper")["x"] == 1
    assert results.breakdown(ts)["stock"] == [{"key": "NVDA", "trades": 2, "net": -1.5, "cost": 1.0, "win_rate": 0.5}]


def test_weights_need_approval(repo):
    old = repo.active_weights()[0].version
    v = repo.add_version(db.weights, repo.active_weights()[0].table, "new", status="proposed")
    assert repo.active_weights()[0].version == old
    assert repo.decide_weights(v, True)
    assert repo.active_weights()[0].version == v
    assert not repo.decide_weights(v, True)


def test_shekel_export_uses_the_last_published_rate(repo):
    repo.save_fx({date(2026, 11, 30): 3.5}, "Bank of Israel")
    text = results.export_csv(repo, [trade(1)], "live").splitlines()
    row = dict(zip(text[0].split(","), text[1].split(","), strict=True))
    assert row["rate_date"] == "2026-11-30" and row["profit_ils"] == "5.25" and row["open_value_ils"] == "3500.00"


def test_a_release_that_was_no_report_is_removed(repo):
    row = lambda *d: {"day": date(*d), "time": "16:10", "confirmed": True, "source": "SEC 8-K"}  # noqa: E731
    repo.save_past_earnings("TSLA", [row(2025, 4, 22), row(2025, 7, 2), row(2025, 7, 23)], "SEC 8-K")
    repo.save_past_earnings("AAPL", [row(2025, 7, 2)], "SEC 8-K")
    future = [e["day"] for e in repo.earnings("TSLA") if e["source"] != "SEC 8-K"]
    repo.save_past_earnings("TSLA", [row(2025, 4, 22), row(2025, 7, 23)], "SEC 8-K")
    repo.save_past_earnings("TSLA", [], "SEC 8-K")
    assert [e["day"] for e in repo.earnings("TSLA")] == [date(2025, 4, 22), date(2025, 7, 23), *future]
    assert date(2025, 7, 2) in [e["day"] for e in repo.earnings("AAPL")]


def test_earnings_confirmation_replaces_the_estimate(repo):
    repo.confirm_earnings("NVDA", date(2027, 2, 24), "16:20", "entered by you")
    e = [r for r in repo.earnings("NVDA") if r["day"] == date(2027, 2, 24)]
    assert e[0]["confirmed"] and e[0]["time"] == "16:20"
    assert not [r for r in repo.earnings("NVDA") if not r["confirmed"] and r["day"] <= date(2027, 3, 15) and r["day"] >= date(2027, 2, 1)]


def test_only_one_engine_holds_the_live_account(repo):
    a, b = db.OneEngine(repo.engine), db.OneEngine(repo.engine)
    assert a.take() and a.take() and a.held()
    assert not b.take()
    a.release()
    assert b.take() and not a.take()
    if repo.engine.dialect.name == "postgresql":
        # The server ends the connection: the lock is gone, and that must be noticed
        with repo.engine.begin() as c:
            c.execute(text("SELECT pg_terminate_backend(pid) FROM pg_locks WHERE locktype = 'advisory'"))
        assert not b.held()
        assert a.take() and not b.take()
    a.release()
    b.release()


def test_a_slow_database_gives_up(repo):
    if repo.engine.dialect.name != "postgresql":
        return
    t = time.monotonic()
    with pytest.raises(OperationalError), repo.engine.connect() as c:
        c.execute(text("SELECT pg_sleep(20)"))
    assert time.monotonic() - t < db.ANSWER_S + 2
