"""The coach: what it may see, when it speaks up, and that nothing changes without an approval."""

import asyncio
import json
import random
import subprocess
import sys
from datetime import date

import pytest
from conftest import made_up
from fastapi.testclient import TestClient
from test_security import bearer, make_app

from yaniv import coach as coach_mod
from yaniv import coach_search as cs
from yaniv.backtest.runner import DayResult
from yaniv.capabilities import BY_KEY, default_settings, diff_settings, effective
from yaniv.clock import trading_days
from yaniv.coach import Coach
from yaniv.costs import DEFAULT_FEES
from yaniv.history import KEEP_DAYS, OLDER_DAYS
from yaniv.store import db
from yaniv.store.files import BarStore
from yaniv.store.repo import Repo
from yaniv.strategy.fit import Sample
from yaniv.strategy.model import FEATURES, Weights, family
from yaniv.strategy.trees import fit_trees
from yaniv.universe import SYMBOLS, default_instructions

DAYS = trading_days(date(2026, 8, 3), date(2026, 12, 4))[:85]
TURNS = {("stop_loss", "vol_mult"), ("profit_target", "stop_mult"), ("time_limit", "seconds"), ("breakout", "min_flow"), ("breakout", "min_volume"), ("pullback", "min_flow")}


def job(**kw):
    days = [d.isoformat() for d in DAYS]
    return {"base": {"trading": "x", "weights": 1, "train_days": 120}, "root": "/nowhere", "all_days": days, "learn": days[5:-20], "check": days[-20:],
            "settings": default_settings(), "instructions": default_instructions(), "fees": DEFAULT_FEES, "weights": {"table": Weights.starting(SYMBOLS).table, "kind": "starting"},
            "events": [], "source": "alpaca", **kw}


def study(tmp_path, monkeypatch, pays, j=None, seen=None):
    """A search over a pretend market: `pays(day, symbol, settings, model, rng)` is what one trade makes. The model is
    "start" (what was in use), "ridge" or "trees"."""
    j = j or job()
    start = j["weights"]["table"]

    def run_day(day, bars, profiles, settings, instructions, weights, fees, events, cash):
        if seen is not None:
            seen.append((day, cs.settings_hash(settings, weights.table)))
        out = []
        for s in SYMBOLS:
            for i in range(2):
                net = pays(day, s, settings, "start" if weights.table == start else family(weights.table), random.Random(f"{day}{s}{i}"))
                out.append({"symbol": s, "net": net, "gross": net + 1, "cost": 1.0})
        return DayResult(day, cash, cash, out, {})

    def collect_day(day, bars, profiles, settings, instructions, events=()):
        rng = random.Random(day.isoformat())
        return [Sample(day, s, "breakout", tuple(rng.gauss(0, 1) for _ in range(len(FEATURES))), rng.gauss(0, 1)) for s in SYMBOLS]

    monkeypatch.setattr(cs, "run_day", run_day)
    monkeypatch.setattr(cs, "collect_day", collect_day)
    monkeypatch.setattr(BarStore, "load", lambda *_: {})
    monkeypatch.setattr(BarStore, "profiles_before", lambda *_: {})
    return cs.study(j, cs.Lab(tmp_path, j, lambda **m: None))


def stop(settings, s):
    return effective(settings, s, "stop_loss")["vol_mult"]


# -- the search ------------------------------------------------------------------------------------------


def test_a_real_advantage_is_found_and_only_allowed_settings_move(tmp_path, monkeypatch):
    base = default_settings()
    r = study(tmp_path, monkeypatch, lambda d, s, x, m, rng: rng.gauss(0, 3) + 6 * (stop(x, s) / stop(base, s) - 1) + 1)
    assert r["better"] and r["why"] is None and r["score"] >= 2
    assert all(stop(r["settings"], s) > stop(base, s) for s in SYMBOLS)
    changed = {(c.key, p) for c in BY_KEY.values() for s in SYMBOLS for p, v in effective(r["settings"], s, c.key).items() if v != effective(base, s, c.key)[p]}
    assert ("stop_loss", "vol_mult") in changed and changed <= TURNS
    assert r["changes"] == diff_settings(base, r["settings"]) and set(r["stocks"]) == set(SYMBOLS)


def test_luck_alone_is_almost_never_enough(tmp_path, monkeypatch):
    """Every setup makes the same on average. The best of the old days must not hold on the new ones. A score of 2 comes
    up by luck in 2 or 3 of 100 runs: it was 6 in 144 runs of this test. So one run says little, and several are counted."""
    lucky = 0
    for seed in range(12):
        (tmp_path / str(seed)).mkdir()
        r = study(tmp_path / str(seed), monkeypatch, lambda d, s, x, m, rng, seed=seed: random.Random(f"{seed}{rng.random()}{cs.settings_hash(x, m)}").gauss(0, 5))
        assert r["better"] is (r["why"] is None)
        lucky += r["better"]
    assert lucky <= 2


def test_what_only_worked_on_the_old_days_is_refused(tmp_path, monkeypatch):
    base, first = default_settings(), DAYS[-20]
    r = study(tmp_path, monkeypatch, lambda d, s, x, m, rng: rng.gauss(9, 1) + (4 if d < first else -4) * (stop(x, s) / stop(base, s) - 1))
    assert r["changes"] and not r["better"] and "luck" in r["why"]


def test_losing_less_is_not_enough(tmp_path, monkeypatch):
    base = default_settings()
    r = study(tmp_path, monkeypatch, lambda d, s, x, m, rng: rng.gauss(-9, 1) + 4 * (stop(x, s) / stop(base, s) - 1))
    assert not r["better"] and "lost money" in r["why"]


def test_the_newest_days_are_replayed_once_with_one_candidate(tmp_path, monkeypatch):
    seen: list = []
    base = default_settings()
    study(tmp_path, monkeypatch, lambda d, s, x, m, rng: rng.gauss(1, 1) + 4 * (stop(x, s) / stop(base, s) - 1), seen=seen)
    late = [i for i, (d, _) in enumerate(seen) if d >= DAYS[-20]]
    assert late == list(range(len(seen) - 40, len(seen))), "the check comes last, after all choices"
    assert len({k for d, k in seen if d >= DAYS[-20]}) == 2 and len({k for _, k in seen}) > 8


def test_one_stock_gets_its_own_setting_only_on_strong_evidence(tmp_path, monkeypatch):
    base = default_settings()

    def pays(d, s, x, m, rng):
        turn = stop(x, s) / stop(base, s) - 1
        return rng.gauss(2, 1) + (-5 if s == "NVDA" else 2) * turn * (1 + rng.gauss(0, 0.5))
    r = study(tmp_path, monkeypatch, pays)
    assert r["own"] == {"NVDA": ["stop loss"]} and stop(r["settings"], "NVDA") < stop(base, "NVDA")
    assert all(stop(r["settings"], s) >= stop(base, s) for s in SYMBOLS if s != "NVDA")


def test_weights_never_judge_a_day_they_were_fitted_on():
    days = DAYS[:10]
    per = {d: [Sample(d, s, "breakout", (0.1 * i,) * len(FEATURES), float(i)) for s in SYMBOLS for i in range(6)] for d in days}
    whole = cs.cross_fit(per)
    for d in days:
        other = cs.cross_fit({**per, d: [Sample(x.day, x.symbol, x.setup, x.x, -9.0) for x in per[d]]})
        assert other[d] == whole[d] and any(other[x] != whole[x] for x in days)


def test_a_stopped_search_goes_on_and_ends_the_same(tmp_path, monkeypatch):
    base = default_settings()

    def pays(d, s, x, m, rng):
        return rng.gauss(1, 1) + 4 * (stop(x, s) / stop(base, s) - 1)
    calls: list = []
    (tmp_path / "a").mkdir()
    whole = study(tmp_path / "a", monkeypatch, pays, seen=calls)
    (tmp_path / "b").mkdir()
    n = [0]

    def breaks(*a):
        n[0] += 1
        if n[0] > 900 * len(SYMBOLS):
            raise KeyboardInterrupt
        return pays(*a)
    with pytest.raises(KeyboardInterrupt):
        study(tmp_path / "b", monkeypatch, breaks)
    with open(tmp_path / "b" / "done.jsonl", "a") as f:
        f.write('\n{"k": "half a li')
    rest: list = []
    assert study(tmp_path / "b", monkeypatch, pays, seen=rest) == whole
    assert 0 < len(rest) <= len(calls) - 440


# -- the two kinds of models ---------------------------------------------------------------------------------


def table_of(kind):
    return {"trees": {"breakout": [0.01]}, "symbols": list(SYMBOLS)} if kind == "trees" else Weights.starting(SYMBOLS).table


@pytest.mark.parametrize("used,better,chosen", [("ridge", "trees", "trees"), ("trees", "ridge", "ridge"), ("ridge", "ridge", "ridge"), ("trees", "trees", "trees")])
def test_the_other_model_takes_over_only_when_it_is_better(tmp_path, monkeypatch, used, better, chosen):
    r = study(tmp_path, monkeypatch, lambda d, s, x, m, rng: rng.gauss(1, 2) + rng.gauss(3, 1) * (m == better), job(weights={"table": table_of(used), "kind": "fitted"}))
    assert (r["models"]["used"], r["models"]["chosen"]) == (used, chosen)
    assert set(r["models"]["results"]) == {"ridge", "trees"} and r["better"] and family(r["table"]) == chosen


def test_a_small_lead_does_not_change_the_model(tmp_path, monkeypatch):
    r = study(tmp_path, monkeypatch, lambda d, s, x, m, rng: rng.gauss(2, 2) + (0.05 + 4 * (-1) ** DAYS.index(d) if m == "trees" else 0))
    assert 0 < r["models"]["score"] < r["models"]["needed"] and r["models"]["chosen"] == "ridge"


def noisy(n=6000, together=True, seed=1):
    rng = random.Random(seed)
    out = []
    for i in range(n):
        x = tuple(round(rng.gauss(0, 1), 5) for _ in FEATURES)
        y = 0.5 * (1 if (x[0] > 0) == (x[2] > 0) else -1) if together else 0.0
        out.append(Sample(DAYS[i % 60], SYMBOLS[i % 10], ("breakout", "pullback")[i % 2], x, max(-4, min(4, y + rng.gauss(0, 1)))))
    return out


def test_trees_find_what_a_weighted_sum_cannot():
    train, fresh = noisy(), noisy(seed=2)
    assert cs.quality(fresh, fit_trees(train))["correlation"] > 0.3
    assert abs(cs.quality(fresh, cs.fit_like("ridge", train))["correlation"]) < 0.1


def test_the_stored_trees_say_exactly_what_xgboost_says():
    """Also after a trip through the database, and right at the limits where a tree splits."""
    import numpy as np
    import xgboost as xgb

    from yaniv.strategy import trees
    from yaniv.strategy.model import tree_input

    rows = [s for s in noisy() if s.setup == "breakout"]
    b = xgb.train(trees.SHAPE, xgb.DMatrix(np.array([tree_input(s.symbol, s.x, SYMBOLS) for s in rows]), label=np.array([s.y for s in rows])), trees.ROUNDS)
    w = Weights(json.loads(json.dumps(fit_trees(rows).table)))
    limits = [t[1] for t in w.table["trees"]["breakout"] if type(t) is list and t[0] < len(FEATURES)]
    probe = [(s.symbol, s.x) for s in noisy(500, seed=3)] + [(SYMBOLS[i % 10], (v,) * len(FEATURES)) for i, x in enumerate(limits) for v in (float(np.float32(x)), float(np.nextafter(np.float32(x), np.float32(9))), float(np.nextafter(np.float32(x), np.float32(-9))), x - 1e-9, x + 1e-9)]
    theirs = b.predict(xgb.DMatrix(np.array([tree_input(s, x, SYMBOLS) for s, x in probe])))
    ours = [w.expected_bps(s, "breakout", x, 1.0) for s, x in probe]
    assert max(abs(a - c) for a, c in zip(ours, theirs, strict=True)) < 1e-5
    assert w.expected_bps("NVDA", "breakout", probe[0][1], 10.0) == pytest.approx(10 * w.expected_bps("NVDA", "breakout", probe[0][1], 1.0))
    assert w.has("NVDA", "breakout") and not w.has("NVDA", "snapback") and not w.has("XYZ", "breakout")
    assert fit_trees(rows).table == fit_trees(rows).table, "a stopped search must find the same trees again"


def test_too_few_signals_make_no_trees():
    w = fit_trees(noisy(200))
    assert not w.has("NVDA", "breakout") and family(w.table) == "trees"


def test_trading_does_not_load_the_library():
    code = "import sys, yaniv.live, yaniv.api.app, yaniv.testlab.worker, yaniv.coach; sys.exit('xgboost' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


# -- the engine's side -----------------------------------------------------------------------------------


def result(better=True, settings=None, base=None, **kw):
    t = {"trades": 40, "net": 50.0, "gross": 90.0, "cost": 40.0, "win_rate": 0.5}
    return {"learn": {"from": "2026-08-10", "to": "2026-11-04", "days": 60}, "check": {"from": "2026-11-05", "to": "2026-12-03", "days": 20}, "tried": 18, "source": "alpaca",
            "base": base, "own": {}, "new_weights": True, "changes": [], "settings": settings, "learned": {"current": t, "new": t}, "table": Weights.starting(SYMBOLS).table,
            "checked": {"current": t, "new": t}, "score": 2.4, "better": better, "stocks": {}, "why": None if better else "Nothing.", "fit_quality": {"samples": 0, "correlation": 0.0}, **kw}


def wider(doc):
    return cs.turned(doc, cs.KNOBS[0], 1.4)


@pytest.fixture
def app(tmp_path):
    return make_app(tmp_path)


@pytest.fixture
def web(app):
    c = TestClient(app, raise_server_exceptions=False)
    c.headers.update(bearer(app))
    return c


def propose(coach: Coach, **kw) -> int:
    _, s = coach.repo.settings()
    base = {"trading": coach_mod.trading_id(s, coach.repo.instructions()[1]), "weights": coach.repo.active_weights()[0].version, "train_days": 120}
    return coach.save(result(settings=wider(s), base=base, **kw))


def test_nothing_changes_until_it_is_approved(app, web):
    e = app.state.engine
    (v0, old), w0 = e.repo.settings(), e.repo.active_weights()[0].version
    n = propose(e.coach)
    assert e.repo.settings()[0] == v0 and e.repo.active_weights()[0].version == w0
    assert web.get("/status").json()["coach_waiting"] is True
    r = web.get("/coach").json()
    assert r["reports"][0]["status"] == "proposed" and not {"settings", "table", "base"} & set(r["reports"][0])
    assert web.post(f"/coach/{n}/approve").status_code == 200
    v1, new = e.repo.settings()
    assert v1 == v0 + 1 and new == wider(old)
    weights, info = e.repo.active_weights()
    assert weights.version > w0 and info["metrics"]["coach"] == n and info["metrics"]["gate2"] is None
    assert e.repo.get("tuned_to") == "2026-12-03", "gate 2 must not call these days unseen"
    assert web.get("/status").json()["coach_waiting"] is False
    assert web.post(f"/coach/{n}/approve").status_code == 409


def test_approved_trees_are_what_trades(app, web):
    e = app.state.engine
    table = fit_trees(noisy()).table
    n = propose(e.coach, table=table)
    assert web.post(f"/coach/{n}/approve").status_code == 200
    w, info = e.repo.active_weights()
    assert w.table == table and family(w.table) == "trees" and w.has("NVDA", "breakout") and "XGBoost" in info["note"]


def test_a_rejected_proposal_changes_nothing(app, web):
    e = app.state.engine
    before = e.repo.settings(), e.repo.active_weights()[0].version
    assert web.post(f"/coach/{propose(e.coach)}/reject").status_code == 200
    assert (e.repo.settings(), e.repo.active_weights()[0].version) == before and e.repo.get("tuned_to") is None


def test_approval_needs_the_setup_it_was_tested_against(app, web):
    e = app.state.engine
    n = propose(e.coach)
    e.repo.add_version(db.capabilities, cs.turned(e.repo.settings()[1], cs.KNOBS[1], 1.4))
    r = web.post(f"/coach/{n}/approve")
    assert r.status_code == 409 and "changed after the coach" in r.json()["detail"]
    assert e.repo.active_weights()[0].version == 1


def test_never_straight_into_live_and_never_during_a_trial(app, web):
    e = app.state.engine
    n = propose(e.coach)
    e.mode = "live"
    assert "Switch to mock first" in web.post(f"/coach/{n}/approve").json()["detail"]
    e.mode = "paper"
    e.repo.set("trial", {"active": True})
    assert web.post(f"/coach/{n}/approve").status_code == 409
    assert e.repo.settings()[0] == 1


def test_only_the_owner_reads_or_decides(app):
    c = TestClient(app, raise_server_exceptions=False)
    assert c.get("/coach").status_code == 401 and c.post("/coach/1/approve").status_code == 401


def test_a_newer_run_replaces_a_waiting_proposal(app):
    c = app.state.engine.coach
    propose(c)
    propose(c, better=False)
    assert [r["status"] for r in c.reports()] == ["nothing", "replaced"] and not c.waiting


# -- when it runs ----------------------------------------------------------------------------------------


class Days(BarStore):
    def __init__(self, root, n):
        super().__init__(root)
        self.n, self.behind = n, 0  # days that lack the stocks which were added later

    def days(self, whole=False):
        return DAYS[:self.n - self.behind if whole else self.n]

    def source(self, day):
        return "alpaca"


def stand_in(tmp_path, n=70, lines=(), wait=False, told=None):
    repo = Repo(db.connect(f"sqlite:///{tmp_path}/c.db"))
    repo.seed()
    code = "".join(f"print({json.dumps(json.dumps(x))}, flush=True);" for x in lines)
    return Coach(repo, Days(tmp_path, n), lambda r, v: told.append((r, v)) if told is not None else None,
                 [sys.executable, "-c", code + ("import time; time.sleep(60)" if wait else "")])


async def test_it_waits_for_enough_days_and_for_new_ones(tmp_path):
    c = stand_in(tmp_path, 64)
    assert c.waits_for() == {"stored": 64, "needs": 65} and not await c.due()
    c.store.n = 65
    assert c.waits_for() is None
    c.repo.set("coach_looked_to", DAYS[64].isoformat())
    c.store.n = 69
    assert c.waits_for() == {"new_days": 4, "needs_new": 5}
    c.store.n = 70
    assert c.waits_for() is None
    _, s = c.repo.settings()
    s["all"]["weekly_retune"]["enabled"] = False
    c.repo.add_version(db.capabilities, s)
    assert c.waits_for() == {"off": True}


async def test_a_run_ends_in_a_report_and_a_pause_keeps_the_work(tmp_path):
    told: list = []
    c = stand_in(tmp_path, lines=[{"step": "Trying", "done": 1, "total": 4, "left": 180}], wait=True, told=told)
    c.start()
    while not c.progress:
        await asyncio.sleep(0.02)
    assert c.view()["running"] and c.view()["minutes_left"] == 3
    j = json.loads((c.folder / "job.json").read_text())
    assert j["check"] == [d.isoformat() for d in DAYS[50:70]] and max(j["learn"]) < min(j["check"]) and len(j["learn"]) == 45
    (c.folder / "done.jsonl").write_text("kept")
    await c.pause()
    assert not c.active and c._proc is None
    c.job()
    assert (c.folder / "done.jsonl").read_text() == "kept", "the same job goes on"
    assert not c.outdated()
    c.repo.add_version(db.capabilities, wider(c.repo.settings()[1]))
    assert c.outdated()
    c.job()
    assert not (c.folder / "done.jsonl").exists(), "other settings make it another job"

    base = json.loads((c.folder / "job.json").read_text())["base"]
    c.command = [sys.executable, "-c", f"print({json.dumps(json.dumps({'result': result(better=False, settings=None, base=base)}))})"]
    c.start()
    await c._task
    assert told and told[0][1] == 1 and c.error is None and not c.folder.exists()
    assert c.waits_for() is not None


async def test_a_crash_is_shown_and_tried_again_later(tmp_path):
    c = stand_in(tmp_path)
    c.start()
    await c._task
    assert c.error and not await c.due() and c.reports() == []


async def test_recent_prices_first_then_the_coach_then_older_days(app):
    e, did = app.state.engine, []

    class History:
        active = older = False

        async def keep_up(self, today, older=False):
            did.append("older" if older else "recent")
            if self.todo == did[-1]:
                self.active, self.older = True, older

        async def pause(self):
            did.append("pause")
            self.active = False

    class Pupil:
        active = old = False

        def outdated(self):
            return self.old

        async def pause(self):
            did.append("stop")
            self.active = False
        ready = True

        async def due(self):
            return self.ready

        def start(self):
            did.append("coach")
            self.active = True

    h, p = History(), Pupil()
    e.history, e.coach = h, p
    h.todo = "recent"
    await e._background(DAYS[-1])
    assert did == ["recent"]
    await e._background(DAYS[-1])
    assert did == ["recent"], "one thing at a time"
    h.active, h.todo = False, "older"
    await e._background(DAYS[-1])
    assert did[1:] == ["recent", "pause", "coach"]
    await e._background(DAYS[-1])
    assert len(did) == 4
    p.old = True
    await e._background(DAYS[-1])
    assert did[-1] == "stop" and not p.active, "a changed setup ends the run"
    p.old = p.ready = False
    await e._background(DAYS[-1])
    assert did[-1] == "older" and h.active
    p.ready = True
    await e._background(DAYS[-1])
    assert did[-1] == "coach", "older days make room for the coach"
    assert OLDER_DAYS > KEEP_DAYS


@pytest.fixture(scope="module")
def few(tmp_path_factory):
    return made_up(tmp_path_factory.mktemp("few"), trading_days(date(2026, 11, 23), date(2026, 12, 2)))


async def test_the_real_process_runs_from_start_to_report(tmp_path, few, monkeypatch):
    """Real bars, the real search and a process of its own, on as few days as it can work with."""
    monkeypatch.setattr(coach_mod, "CHECK_DAYS", 1)
    monkeypatch.setattr(coach_mod, "NEEDS", 7)
    repo = Repo(db.connect(f"sqlite:///{tmp_path}/c.db"))
    repo.seed()
    told: list = []
    c = Coach(repo, few, lambda r, v: told.append(r),
              [sys.executable, "-c", "from yaniv import coach_search as c; c.ROUNDS = ((1.4,),); c.main()"])  # fewer tries, to save time
    c.start()
    await c._task
    assert c.error is None and told and told[0]["source"] == "synthetic" and told[0]["tried"] >= 2
    assert not (few.root / "coach").exists() and repo.settings()[0] == 1
