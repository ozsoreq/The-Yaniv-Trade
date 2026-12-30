"""Low risk and high risk: what the training may choose, when it runs, and that nothing changes without a click."""

import json
import random
import sys
from datetime import date

import numpy as np
import pytest
from conftest import DAY, made_up
from fastapi.testclient import TestClient
from test_coach import DAYS, Days
from test_security import bearer, make_app

from yaniv import modes as modes_mod
from yaniv import modes_search as ms
from yaniv.backtest.runner import DayResult, run_day
from yaniv.capabilities import SettingsError, default_settings, effective, validate
from yaniv.clock import trading_days
from yaniv.coach_search import Lab
from yaniv.costs import DEFAULT_FEES
from yaniv.modes import Modes
from yaniv.risk import ALWAYS_ON
from yaniv.store import db
from yaniv.store.repo import Repo
from yaniv.strategy.fit import HOLDS_S, KEYS, MOMENT, collect_day, collect_rows
from yaniv.strategy.model import FEATURES, INPUTS, Weights, family
from yaniv.strategy.trees import fit_rows
from yaniv.universe import SYMBOLS, default_instructions


def level_of(doc):
    a = doc["all"]
    return (a["market_filter"]["enabled"], a["breakout"]["min_flow"] > 1, a["cost_filter"]["multiple"])


def study(tmp_path, monkeypatch, trades, pays, per_day=100):
    """`trades(settings)` is how many a day, `pays(day, settings, rng)` what each makes."""
    j = {"root": "/nowhere", "all_days": [d.isoformat() for d in DAYS[:30]], "learn": [d.isoformat() for d in DAYS[5:23]], "check": [d.isoformat() for d in DAYS[23:30]],
         "instructions": default_instructions(), "fees": DEFAULT_FEES, "events": [], "source": "alpaca"}
    seen = []

    def run_day(day, bars, profiles, settings, instructions, weights, fees, events, cash):
        seen.append((day, settings, weights.table))
        rng = random.Random(day.isoformat())
        out = [{"symbol": SYMBOLS[i % 10], "net": (n := pays(day, settings, rng)), "gross": n + 1, "cost": 1.0} for i in range(trades(settings))]
        return DayResult(day, cash, cash, out, {})

    def collect_rows(day, *a):
        rng = random.Random(day.isoformat())
        # setup, stock, second, volatility, cost, three moves, inputs
        return np.array([[0, i % 10, i * 200, 10.0, 2.0, *(rng.gauss(0, 1) for _ in HOLDS_S), *(rng.gauss(0, 1) for _ in INPUTS)] for i in range(per_day)], dtype=np.float32)

    from yaniv import coach_search as cs
    from yaniv.store.files import BarStore
    monkeypatch.setattr(cs, "run_day", run_day)
    monkeypatch.setattr(ms, "collect_rows", collect_rows)
    monkeypatch.setattr(BarStore, "load", lambda *_: {})
    monkeypatch.setattr(BarStore, "profiles_before", lambda *_: {})
    return ms.study(j, Lab(tmp_path, j, lambda **m: None)), seen


def eager(doc):
    return ms.LEVELS.index(level_of(doc)) * 10


def test_both_modes_trade_often_enough_when_something_does(tmp_path, monkeypatch):
    r, _ = study(tmp_path, monkeypatch, eager, lambda d, s, rng: rng.gauss(0.1, 1) - 0.1 * eager(s) / 10)
    for m in ms.MODES:
        assert r["modes"][m]["learned"]["per_day"] >= ms.GOAL == 30
        assert level_of(r["modes"][m]["settings"]) == ms.LEVELS[3], "the best paid one of those that reach the goal"


def test_low_risk_never_takes_a_trade_that_should_lose(tmp_path, monkeypatch):
    r, seen = study(tmp_path, monkeypatch, eager, lambda d, s, rng: rng.gauss(0, 1))
    assert r["modes"]["low"]["settings"]["all"]["cost_filter"]["multiple"] >= 1
    half = [s for _, s, _t in seen if effective(s, "NVDA", "volatility_sizing")["size_pct"] == 50]
    assert half and all(s["all"]["cost_filter"]["enabled"] and s["all"]["cost_filter"]["multiple"] >= 1 for s in half)


def test_without_enough_trades_the_most_active_setting_is_taken(tmp_path, monkeypatch):
    r, _ = study(tmp_path, monkeypatch, lambda s: eager(s) // 10, lambda d, s, rng: rng.gauss(-1, 1))
    assert level_of(r["modes"]["low"]["settings"]) == ms.LEVELS[-2]
    assert level_of(r["modes"]["high"]["settings"]) == ms.LEVELS[-1] and r["modes"]["high"]["learned"]["per_day"] == 7.0


def test_low_risk_avoids_bad_days_and_high_risk_takes_the_most_profit(tmp_path, monkeypatch):
    """The eager levels earn more on average, but with days that lose a lot."""
    def pays(d, s, rng):
        wild = level_of(s)[2] < 3
        return (6.5 if d.toordinal() % 2 else -4) if wild else 0.5
    r, _ = study(tmp_path, monkeypatch, lambda s: 40, pays)
    low, high = (r["modes"][m] for m in ("low", "high"))
    assert level_of(high["settings"])[2] < 3 <= level_of(low["settings"])[2]
    assert low["learned"]["worst_day"] > high["learned"]["worst_day"] and high["learned"]["net"] > low["learned"]["net"]


def test_modes_never_go_where_they_must_not(tmp_path, monkeypatch):
    r, seen = study(tmp_path, monkeypatch, eager, lambda d, s, rng: rng.gauss(0, 1))
    for _, s, _t in seen:
        a = s["all"]
        assert a["stop_loss"]["enabled"] and a["close_eod"]["enabled"] and a["earnings_block"]["enabled"] and a["news_block"]["enabled"]
        assert not a["short_selling"]["enabled"] and not a["leverage"]["enabled"] and not a["extended_hours"]["enabled"]
        assert a["volatility_sizing"]["risk_pct"] <= ALWAYS_ON.max_risk_pct
    low, high = (r["modes"][m]["settings"] for m in ("low", "high"))
    for s in SYMBOLS:
        a, b = (effective(x, s, "volatility_sizing")["size_pct"] for x in (low, high))
        assert 0.4 * b <= a <= 0.55 * b


def test_newest_days_come_last_and_never_with_a_model_that_saw_them(tmp_path, monkeypatch):
    r, seen = study(tmp_path, monkeypatch, eager, lambda d, s, rng: rng.gauss(0, 1))
    late = [i for i, (d, _, _) in enumerate(seen) if d >= DAYS[23]]
    assert late == list(range(len(seen) - 14, len(seen)))
    finals = [r["table"], *(r["modes"][m].get("table") for m in ms.MODES)]
    assert all(t in finals for d, _, t in seen if d >= DAYS[23]) and all(t not in finals for d, _, t in seen if d < DAYS[23])


def test_too_few_examples_make_no_modes(tmp_path, monkeypatch):
    r, seen = study(tmp_path, monkeypatch, eager, lambda *a: 1.0, per_day=5)
    assert r["modes"] == {} and "too few" in r["why"] and not seen


def test_the_model_learns_from_many_more_moments_than_the_rules_let_through(bars, profiles, settings, instructions):
    """With the usual entry rules, both setups in use had too few examples, so no model could trade them."""
    got = collect_day(DAY, bars, profiles, settings, instructions)
    assert sum(s.setup == "breakout" for s in got) > 150 and sum(s.setup == "pullback" for s in got) > 20


# -- the two rules that decide how often it trades -------------------------------------------------------------------


def test_the_cost_filter_is_a_setting_and_a_loss_is_only_bought_to_reach_the_number(bars, profiles, settings, instructions):
    from yaniv.costs import FeeTable
    s = ms.at_level(settings, (False, False, 0.5))
    s["all"]["trades_a_day"]["at_least"] = 0
    trades = {n: len(run_day(DAY, bars, profiles, s, instructions, Weights({"trees": {"breakout": [x], "pullback": [x]}, "symbols": list(SYMBOLS)}), FeeTable(), [], 10_000.0).trades)
              for n, x in (("gain", 5.0), ("loss", -0.1))}
    assert trades["gain"] > 20 and trades["loss"] == 0
    assert trades["gain"] <= 50


def test_settings_from_before_the_cost_filter_still_work(tmp_path):
    old = default_settings()
    del old["all"]["cost_filter"]
    assert validate(old)["all"]["cost_filter"] == {"enabled": True, "multiple": 3.0}
    repo = Repo(db.connect(f"sqlite:///{tmp_path}/o.db"))
    repo.seed()
    v = repo.add_version(db.capabilities, old)
    assert repo.settings()[1]["all"]["cost_filter"]["multiple"] == 3.0 == repo.version(db.capabilities, v)["all"]["cost_filter"]["multiple"]


def test_real_money_needs_a_move_that_pays_for_the_trade():
    s = default_settings()
    assert validate(s, "paper")
    with pytest.raises(SettingsError, match="only to reach a number"):
        validate(s, "live")
    s["all"]["trades_a_day"]["at_least"] = 0
    assert validate(s, "live")
    s["all"]["cost_filter"]["multiple"] = 0.5
    assert validate(s, "paper")
    with pytest.raises(SettingsError, match="pay for the trade"):
        validate(s, "live")


# -- choosing a mode -------------------------------------------------------------------------------------------------


@pytest.fixture
def app(tmp_path):
    return make_app(tmp_path)


@pytest.fixture
def web(app):
    c = TestClient(app, raise_server_exceptions=False)
    c.headers.update(bearer(app))
    return c


def trained(m: Modes, why=None) -> int:
    r = {"trades": 200, "net": 12.5, "gross": 20.0, "cost": 7.5, "win_rate": 0.5, "days": 5, "per_day": 40.0, "worst_day": -8.0, "winning_days": 3}
    return m.save({"learn": {"from": "2026-12-01", "to": "2026-12-07", "days": 5}, "check": {"from": "2026-12-08", "to": "2026-12-09", "days": 2}, "source": "alpaca", "goal": 35, "examples": 4000,
                   "table": {"trees": {"breakout": [0.5]}, "symbols": list(SYMBOLS)}, "why": why, "quality": {"samples": 9, "correlation": 0.0},
                   "modes": {} if why else {x: {"settings": ms.at_level(ms.shape(x), ms.LEVELS[4]), "learned": r, "checked": r} for x in ms.MODES}})


def test_a_mode_uses_its_settings_and_the_model_together(app, web):
    e = app.state.engine
    before = e.repo.settings(), e.repo.active_weights()[0].version
    v = trained(e.modes)
    assert (e.repo.settings(), e.repo.active_weights()[0].version) == before, "training alone changes nothing"
    m = web.get("/modes").json()
    assert m["current"] == "custom" and m["set"]["version"] == v and "settings" not in m["set"]["modes"]["low"]
    assert {f["label"]: f["value"] for f in m["set"]["modes"]["low"]["facts"]}["Most money in one trade"] == "6.25–12.5% of the account"

    assert web.post("/modes/low", json={"version": v}).status_code == 200
    w, info = e.repo.active_weights()
    assert family(w.table) == "trees" and info["metrics"]["modes"] == v and info["trained_to"] == date(2026, 12, 7)
    assert effective(e.repo.settings()[1], "NVDA", "volatility_sizing")["size_pct"] == 50 and web.get("/modes").json()["current"] == "low"
    assert e.repo.get("tuned_to") == "2026-12-09"
    assert web.post("/modes/high", json={"version": v}).status_code == 200
    assert e.repo.active_weights()[0].version == w.version, "both modes share one model"
    assert web.get("/modes").json()["current"] == "high"


def test_changing_a_value_makes_it_custom(app, web):
    v = trained(app.state.engine.modes)
    web.post("/modes/high", json={"version": v})
    c = web.get("/capabilities").json()
    c["doc"]["all"]["phone_alerts"]["trades"] = 1
    web.put("/capabilities", json={"doc": c["doc"], "base_version": c["version"]})
    assert web.get("/modes").json()["current"] == "high", "an alert is not a trading rule"
    c = web.get("/capabilities").json()
    c["doc"]["all"]["cost_filter"]["multiple"] = 1.5
    assert web.put("/capabilities", json={"doc": c["doc"], "base_version": c["version"]}).status_code == 200
    assert web.get("/modes").json()["current"] == "custom"


def test_a_newer_training_waits_for_a_click(app, web):
    e = app.state.engine
    first = trained(e.modes)
    web.post("/modes/low", json={"version": first})
    settings = e.repo.settings()
    second = trained(e.modes)
    m = web.get("/modes").json()
    assert (m["current"], m["used_set"], m["set"]["version"]) == ("low", first, second) and e.repo.settings() == settings
    assert web.post("/modes/low", json={"version": first}).status_code == 409, "only what is on the screen can be chosen"
    trained(e.modes, why="Only 3 examples were found.")
    assert web.get("/modes").json()["set"]["version"] == second, "a failed training does not hide the last good one"


def test_a_mode_is_refused_in_live_and_in_a_trial(app, web):
    e = app.state.engine
    v = trained(e.modes)
    e.mode = "live"
    assert "Switch to mock first" in web.post("/modes/high", json={"version": v}).json()["detail"]
    e.mode = "paper"
    e.repo.set("trial", {"active": True})
    assert web.post("/modes/high", json={"version": v}).status_code == 409 and e.repo.settings()[0] == 1
    assert TestClient(app).post("/modes/low", json={"version": v}).status_code == 401 and TestClient(app).get("/modes").status_code == 401


def test_a_mode_chosen_during_the_training_is_kept_and_starts_after_it(app, web):
    e = app.state.engine
    assert web.post("/modes/high", json={"version": None}).json() == {"in_use": False}
    m = web.get("/modes").json()
    assert m["next"] == "high" and m["current"] == "custom" and e.repo.settings()[0] == 1
    assert Modes(e.repo, e.store, lambda *a: None).next == "high", "it survives a restart"
    assert e._start_chosen() is None, "not before the training"
    trained(e.modes)
    e.repo.set("trial", {"active": True})
    assert e._start_chosen() is None and e.modes.next == "high", "a trial keeps its settings"
    e.repo.set("trial", None)
    e.mode = "live"
    assert e._start_chosen() is None and e.modes.next == "high", "never by itself with real money"
    e.mode = "paper"
    assert "High risk is now in use" in e._start_chosen()
    m = web.get("/modes").json()
    assert (m["current"], m["next"]) == ("high", None) and family(e.repo.active_weights()[0].table) == "trees"


def test_the_choice_can_be_taken_back(app, web):
    e = app.state.engine
    web.post("/modes/low", json={"version": None})
    assert web.delete("/modes/next").status_code == 200 and web.get("/modes").json()["next"] is None
    web.post("/modes/low", json={"version": None})
    c = web.get("/capabilities").json()
    c["doc"]["all"]["cost_filter"]["multiple"] = 2
    assert web.put("/capabilities", json={"doc": c["doc"], "base_version": c["version"]}).status_code == 200
    trained(e.modes)
    assert e._start_chosen() is None and web.get("/modes").json()["current"] == "custom", "settings that were saved later count"


def test_a_test_can_use_a_mode_without_changing_mock(app, web, monkeypatch):
    e = app.state.engine
    monkeypatch.setattr(e.runs, "store", Days(e.store.root, 30))
    ask = {"kind": "replay", "from": DAYS[10].isoformat(), "to": DAYS[12].isoformat(), "speed": 0}
    with pytest.raises(ValueError, match="first training"):
        e.runs.plan({**ask, "risk_mode": "high"})
    v = trained(e.modes)
    cfg = e.runs.plan({**ask, "risk_mode": "high"})
    assert cfg["settings"]["all"]["breakout"]["min_flow"] == 0.5 and cfg["weights"]["table"]["trees"] and cfg["training"] == v
    plain = e.runs.plan(ask)
    assert plain["weights"]["kind"] == "starting" and plain["settings"] == e.repo.settings()[1] and plain["risk_mode"] is None
    both = e.runs.plan({**ask, "kind": "compare", "variants": [{"label": "Low risk", "risk_mode": "low"}, {"label": "Custom", "settings": default_settings()}]})
    assert "trees" in both["variants"][0]["weights"]["table"] and both["variants"][1]["weights"]["kind"] == "starting"
    assert e.repo.settings()[0] == 1 and web.get("/modes").json()["current"] == "custom"


def test_copying_a_test_of_a_mode_brings_its_model(app, web):
    e = app.state.engine
    v = trained(e.modes)
    e.repo.create_run(id="r1", kind="replay", status="finished", label="x", source="alpaca",
                      config={"days": ["2026-12-01"], "settings": e.modes.latest()["doc"]["modes"]["low"]["settings"], "risk_mode": "low", "training": v})
    assert web.get("/tests/r1/copy").json()["changes"]
    assert web.post("/tests/r1/copy", json={}).status_code == 200 and web.get("/modes").json()["current"] == "low"
    trained(e.modes)
    assert "trained again" in web.post("/tests/r1/copy", json={}).json()["detail"]


# -- when it trains --------------------------------------------------------------------------------------------------


def test_it_starts_with_few_days_and_again_when_there_are_twice_as_many(tmp_path):
    repo = Repo(db.connect(f"sqlite:///{tmp_path}/m.db"))
    repo.seed()
    m = Modes(repo, Days(tmp_path, 10), lambda *a: None)
    assert m.waits_for() == {"stored": 10, "needs": 11}
    m.store.n = 11
    assert m.waits_for() is None
    j = m.job()
    assert len(j["learn"]) == 4 and len(j["check"]) == 2 and max(j["learn"]) < min(j["check"])
    m.folder.joinpath("done.jsonl").write_text("kept")
    m.job()
    assert m.folder.joinpath("done.jsonl").exists()
    old = json.loads((m.folder / "job.json").read_text())
    (m.folder / "job.json").write_text(json.dumps({**old, "code": "older"}))
    m.job()
    assert not m.folder.joinpath("done.jsonl").exists(), "results of older code are not mixed in"

    def ran(n, to):
        repo.set("modes_run", {"code": modes_mod.CODE, "days": n, "to": DAYS[to].isoformat()})
    ran(6, 10)
    m.store.n = 11
    assert m.waits_for() == {"stored": 11, "needs": 17}
    # older days arrive before the ones it had
    repo.set("modes_run", {"code": modes_mod.CODE, "days": 6, "to": DAYS[-1].isoformat()})
    m.store.n = 17
    assert m.waits_for() is None
    ran(60, 80)
    m.store.n = 84
    assert m.waits_for() == {"new_days": 3, "needs_new": 5}
    m.store.n = 85
    ran(60, 79)
    assert m.waits_for() is None and len(m.job()["learn"]) == 45


@pytest.fixture(scope="module")
def few(tmp_path_factory):
    return made_up(tmp_path_factory.mktemp("few"), trading_days(date(2026, 11, 20), date(2026, 12, 2)))


async def test_the_real_process_trains_from_start_to_finish(tmp_path, few, monkeypatch):
    """Real bars and a process of its own, with two levels so that it stays short."""
    monkeypatch.setattr(modes_mod, "NEEDS", 8)
    repo = Repo(db.connect(f"sqlite:///{tmp_path}/m.db"))
    repo.seed()
    told: list = []
    code = "from yaniv import modes_search as m, coach_search as c; c.FOLDS = 2; m.LEVELS = m.LEVELS[-2:]; m.TUNED = (); m.main()"
    m = Modes(repo, few, lambda r, v: told.append(r), [sys.executable, "-c", code])
    few_job = m.job()
    few_job["learn"], few_job["check"] = [d.isoformat() for d in few.days()[5:7]], [few.days()[7].isoformat()]
    (m.folder / "job.json").write_text(json.dumps(few_job, default=str))
    m.start()
    await m._task
    assert m.error is None and told and told[0]["source"] == "synthetic" and told[0]["examples"] > 300
    assert set(told[0]["modes"]) == {"low", "high"} and told[0]["modes"]["high"]["learned"]["trades"] > 20
    m.use("low", 1, "test", lambda doc: validate(doc, "paper"))
    assert m.current() == ("low", 1) and repo.active_weights()[0].has("NVDA", "breakout")


def test_an_update_of_other_parts_does_not_throw_a_training_away():
    """What counts as unused must really not be loaded by the search."""
    import subprocess

    from yaniv import study as st
    code = "import sys, yaniv.modes_search, yaniv.strategy.trees, yaniv.market.bars; print(*(m.__file__ for n, m in sys.modules.items() if n.startswith('yaniv')))"
    used = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.split()
    assert len(used) > 20 and not [f for f in used for u in st.UNUSED if st.Path(f).is_relative_to(st.HERE / u)]
    assert all((st.HERE / u).exists() for u in st.UNUSED)


async def test_learning_stops_for_a_test_and_waits_until_it_is_over(app, monkeypatch):
    """A test next to the training filled the memory of the server and stopped the engine."""
    e = app.state.engine
    monkeypatch.setattr(e.modes, "waits_for", lambda: None)
    began: list = []
    monkeypatch.setattr(e.modes, "start", lambda: began.append(1))
    slept: list = []

    async def pause():
        slept.append(e.runs.busy())
    monkeypatch.setattr(e.modes, "pause", pause)

    async def start(*a):
        assert slept == [True], "it stops before the test takes memory"
        await e._background(DAY)
        assert not began
        return "x"
    monkeypatch.setattr(e.runs, "_start", start)
    await e.runs.start({"kind": "replay"})
    assert not e.runs.busy()
    await e._background(DAY)
    assert began == [1]


async def test_helpers_go_before_the_engine_when_memory_runs_out():
    import asyncio
    from pathlib import Path

    from yaniv.testlab.manager import give_way
    p = await asyncio.create_subprocess_exec("sleep", "5")
    give_way(p.pid)
    assert Path(f"/proc/{p.pid}/oom_score_adj").read_text().strip() == "800" and Path("/proc/self/oom_score_adj").read_text().strip() != "800"
    p.kill()
    await p.wait()
    give_way(p.pid)  # already gone


def test_it_trains_again_when_the_rules_for_a_trade_changed(app, web):
    e = app.state.engine
    trained(e.modes)
    assert web.get("/modes").json()["set"]["outdated"] is False
    e.repo.set("modes_run", {k: v for k, v in e.repo.get("modes_run").items() if k != "code"})  # as an older version wrote it
    assert web.get("/modes").json()["set"]["outdated"] is True
    m = Modes(e.repo, Days(e.store.root, 30), lambda *a: None)
    assert m.waits_for() is None


# -- the versions of the model ---------------------------------------------------------------------------------------


def invented(days, per, seed, hold=2, strength=0.5):
    """Moments in which a wide input (the first after the features) says what the price does over one of the holds."""
    rng = np.random.default_rng(seed)
    out = {}
    for d in days:
        x = rng.normal(size=(per, len(INPUTS)))
        ys = rng.normal(size=(per, len(HOLDS_S)))
        ys[:, hold] += strength * x[:, len(FEATURES)]
        setup = np.where(np.arange(per) % 5 == 0, 0, MOMENT)
        out[d] = np.column_stack([setup, np.arange(per) % 10, np.arange(per) * 20, np.full(per, 10.0), np.full(per, 2.0), ys, x]).astype(np.float32)
    return out


def test_the_version_that_sees_the_signal_wins():
    got = ms.compare(invented(DAYS[:9], 1000, 1, hold=1), default_settings())
    assert len(got) == 2 * len(HOLDS_S)
    assert (got[0]["hold"], got[0]["wide"]) == (1, True) and got[0]["bps"] > 0
    assert all(v["score"] < got[0]["score"] / 2 for v in got[1:])


def test_a_version_that_holds_too_long_for_the_number_of_trades_is_out():
    """Three places for half an hour each are not enough for 30 trades in these 5.5 hours, however good the trades are."""
    got = ms.compare(invented(DAYS[:9], 1000, 1, hold=2), default_settings())
    long = [v for v in got if v["hold"] == 2]
    assert max(long, key=lambda v: v["score"])["score"] > got[0]["score"] and got[-2:] == long
    assert all(v["trades"] < 27 * 9 for v in long) and all(v["trades"] == 30 * 9 for v in got if v["hold"] == 0)


def test_paper_trades_never_hold_more_than_the_account_may():
    seconds = [600] * 10
    assert ms.most_at_once(1000, 600, [(1, 500), (2, 995), (3, 1500), (4, 1590)], seconds) == 3
    assert ms.most_at_once(1000, 600, [(1, 400), (2, 1600)], seconds) == 0


def test_no_version_looks_good_on_noise():
    got = ms.compare(invented(DAYS[:9], 1000, 2, strength=0.0), default_settings())
    assert all(v["bps"] < 2 for v in got), "each trade costs 2 bps and nothing here can be known"


def test_a_long_hold_gets_a_wider_stop_and_keeps_the_rest():
    s = default_settings()
    h = ms.held(s, 1800)
    for x in SYMBOLS:
        assert effective(h, x, "time_limit")["seconds"] == 1800
        assert effective(s, x, "stop_loss")["vol_mult"] < effective(h, x, "stop_loss")["vol_mult"] <= 4
        assert effective(h, x, "volatility_sizing") == effective(s, x, "volatility_sizing")
    assert ms.held(s, 0) == s


def test_a_quicker_version_is_used_when_long_holds_trade_too_little(tmp_path, monkeypatch):
    def trades(doc):
        return 40 if effective(doc, "NVDA", "time_limit")["seconds"] <= 420 else 8
    monkeypatch.setattr(ms, "compare", lambda older, plain, real=ms.compare: sorted(real(older, plain), key=lambda v: (-v["hold"], -v["wide"])))
    r, _ = study(tmp_path, monkeypatch, trades, lambda d, s, rng: rng.gauss(0.1, 1))
    for m in (r["modes"][m] for m in ("low", "high")):
        assert effective(m["settings"], "NVDA", "time_limit")["seconds"] <= 420 and m["table"] != r["table"] and m["learned"]["per_day"] == 40


def test_rows_hold_what_really_followed(bars, profiles, settings, instructions):
    from yaniv.clock import session
    from yaniv.costs import FeeTable
    rows = collect_rows(DAY, bars, profiles, settings, instructions, [], FeeTable())
    setups = rows[rows[:, 0] >= 0]
    same = collect_day(DAY, bars, profiles, settings, instructions)
    assert len(setups) == len(same) and (rows[:, 0] == MOMENT).sum() > 2000
    n = len(KEYS) + len(HOLDS_S)
    for a, b in zip(setups, same, strict=True):
        assert a[n:].tolist() == pytest.approx(b.x, abs=1e-5) and (np.isnan(a[len(KEYS)]) or a[len(KEYS)] == pytest.approx(b.y, abs=1e-4))
    assert (rows[:, 4] > 0).all() and np.isfinite(rows[:, n:]).all()
    o = session(DAY).open_ts
    r = next(x for x in rows if x[0] == MOMENT and x[1] == 0 and np.isfinite(x[len(KEYS) + 1]))
    now, then = (bars[SYMBOLS[0]][o + int(r[2]) + k] for k in (0, 900))
    move = ((then.bid + then.ask) / (now.bid + now.ask) - 1) * 1e4 / r[3]
    assert abs(r[len(KEYS) + 1]) == pytest.approx(min(abs(move), 4 * 3 ** 0.5), abs=1e-3)


def test_the_stored_trees_say_what_xgboost_says_and_old_ones_still_work():
    import xgboost as xgb

    from yaniv.strategy import trees
    rows = np.concatenate(list(invented(DAYS[:3], 2000, 3).values()))
    w = fit_rows(rows, 2, True)
    assert w.table["inputs"] == len(INPUTS) and len(w.table["trees"]["breakout"]) == trees.BASE_ROUNDS + trees.EXTRA_ROUNDS
    n = len(KEYS) + len(HOLDS_S)
    x = np.hstack([rows[:, n:], np.eye(10, dtype=np.float32)[rows[:, 1].astype(int)]])
    base = trees._grow(x[rows[:, 0] == MOMENT], rows[rows[:, 0] == MOMENT, len(KEYS) + 2], trees.BASE_SHAPE, trees.BASE_ROUNDS)
    at = rows[:, 0] == 0
    before = base.predict(xgb.DMatrix(x))[at]
    top = trees._grow(x[at], rows[at, len(KEYS) + 2], trees.SHAPE, trees.EXTRA_ROUNDS, before)
    theirs = top.predict(xgb.DMatrix(x[at], base_margin=before))
    ours = [w.expected_bps(SYMBOLS[int(r[1])], "breakout", tuple(r[n:].tolist()), 1.0) for r in rows[at]]
    assert ours == pytest.approx(theirs.tolist(), abs=1e-4)
    old = Weights({"trees": {"breakout": [[len(FEATURES), 0.5, 1.0, 2.0]]}, "symbols": list(SYMBOLS)})  # asks whether it is the first stock
    assert old.expected_bps(SYMBOLS[0], "breakout", (0.0,) * len(INPUTS), 1.0) == 2.0 and old.expected_bps(SYMBOLS[1], "breakout", (9.0,) * len(INPUTS), 1.0) == 1.0


def test_the_inputs_have_no_favorite_direction(bars, profiles, settings, instructions):
    from yaniv.clock import session
    from yaniv.market.signals import SymbolState
    from yaniv.strategy.model import MORE, inputs
    from yaniv.universe import GUIDES
    states = {s: SymbolState(s, profiles[s]) for s in (*SYMBOLS, *GUIDES)}
    for i in range(700):
        for s, st in states.items():
            if (b := bars[s].get(session(DAY).open_ts + i)):
                st.update(i, b)
                st.compute()
    plain = {"volume", "stretch", "volatility", "spread"}
    for s in SYMBOLS:
        a, b = (inputs(states, s, "QQQ", side, 0.0) for side in (1, -1))
        assert len(a) == len(INPUTS) == len(FEATURES) + len(MORE)
        for name, x, y in zip(INPUTS, a, b, strict=True):
            assert y == pytest.approx(x if name in plain else -x), name
