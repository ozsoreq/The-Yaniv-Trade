"""Weekly re-tuning and the gates."""

from __future__ import annotations

from datetime import date

from conftest import made_up

from yaniv import gates, retune
from yaniv.clock import trading_days
from yaniv.store import db
from yaniv.store.repo import Repo


def test_retune_only_proposes(tmp_path, monkeypatch):
    days = trading_days(date(2026, 11, 2), date(2026, 11, 18))
    st = made_up(tmp_path, days)
    repo = Repo(db.connect(f"sqlite:///{tmp_path}/x.db"))
    repo.seed()
    before = repo.active_weights()[0].version
    monkeypatch.setattr(retune, "UNSEEN_DAYS", 3)
    monkeypatch.setattr(retune, "MIN_TRAIN_DAYS", 5)
    r = retune.retune(repo, st, parallel=2)
    assert repo.active_weights()[0].version == before, "new weights never switch on by themselves"
    row = next(w for w in repo.weight_versions() if w["version"] == r["version"])
    assert row["status"] == ("proposed" if r["better"] else "rejected")
    assert r["metrics"]["unseen_from"] > row["trained_to"].isoformat()

    g = gates.check_data(st)
    names = {c["name"]: c["ok"] for c in g["checks"]}
    assert not g["passed"] and not names["Real market data"] and names["No missing trading days"]


def test_gates_lock_live_and_drills_unlock_gate_3(tmp_path):
    repo = Repo(db.connect(f"sqlite:///{tmp_path}/x.db"))
    repo.seed()
    assert "Gate 1" in gates.live_allowed(repo)
    assert not gates.check_drills(repo)["passed"]
    repo.set("drills", {k: {"passed": True, "text": "ok"} for k in gates.DRILLS})
    assert gates.record(repo, 3, gates.check_drills(repo))["passed"]
    assert "Gate 1" in gates.live_allowed(repo)
    assert "Gate 5" in gates.scale_up_blocked(repo, date(2027, 1, 4))


def test_paper_gate_compares_with_the_replay(tmp_path):
    repo = Repo(db.connect(f"sqlite:///{tmp_path}/x.db"))
    repo.seed()
    days = trading_days(date(2026, 11, 2), date(2026, 12, 1))[-20:]
    repo.set("trial", {"start": days[0].isoformat(), "active": True, "settings_version": 1, "instructions_version": 1, "weights_version": 1})
    for d in days:
        repo.save_day("paper", d, start_equity=10_000, end_equity=10_001, net=1.0, cost=0.5, largest_drop=0, trades=1, wins=1, settings_version=1)
    from test_repo import trade

    paper = [trade(i, 1.0) for i in range(20)]
    repo.save_batch("paper", [("trade", t) for t in paper])
    replay = lambda net, extra=0, **change: {"trades": [{**t, "net": net, **change} for t in paper] + [trade(100 + i, 1.0) for i in range(extra)]}  # noqa: E731
    assert gates.check_paper(repo, replay(1.25, extra=1))["passed"]
    assert not gates.check_paper(repo, replay(4.5, extra=1))["passed"], "the same trades, but another profit"
    assert not gates.check_paper(repo, replay(1.25, extra=40))["passed"], "most of the replay's trades did not happen"
    assert not gates.check_paper(repo, replay(1.0, symbol="AMZN"))["passed"], "the same total from other trades"
    assert gates.check_paper(repo, {"trades": [{**t, "entry_ts": t["entry_ts"] + 4} for t in paper]})["passed"]
    assert not gates.check_paper(repo, {"trades": [{**t, "entry_ts": t["entry_ts"] + 60} for t in paper]})["passed"]
    assert not gates.check_paper(repo, None)["passed"]
