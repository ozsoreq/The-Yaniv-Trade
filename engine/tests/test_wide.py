"""Prices of many stocks: collected once, measured honestly, and never traded."""

from __future__ import annotations

import json
import sys
from datetime import UTC, date, datetime, timedelta

import httpx
import numpy as np
import pytest
from test_day_news import Files, at

from yaniv import micro_search as ms
from yaniv import wide_search as ws
from yaniv.clock import session, trading_days
from yaniv.config import Config
from yaniv.feed.alpaca import AlpacaHistory
from yaniv.store import db
from yaniv.store.repo import Repo
from yaniv.universe import SYMBOLS
from yaniv.wide import GUIDES, MANY, OTHERS, Wide, in_words

D = date(2026, 12, 1)
NAMES = (*SYMBOLS, *(f"X{i}" for i in range(38)), *GUIDES)


def made(folder, n: int, edge: float = 0.0, seed: int = 1) -> dict:
    """Five-minute prices. With `edge`, a stock that jumped overnight goes on the same way all day."""
    r = np.random.default_rng(seed)
    days = trading_days(date(2026, 1, 2), date(2026, 12, 18))[-n:]
    (folder / "p").mkdir(parents=True, exist_ok=True)
    px, vol = np.full(len(NAMES), 100.0), r.uniform(120, 300, len(NAMES))
    for d in days:
        jump = r.normal(0, 1, len(px))
        first = px * np.exp(jump * vol / 2e4)
        step = r.normal(0, 1, (len(px), ws.BARS)) * vol[:, None] / 1e4 / ws.BARS**0.5 + edge * (jump * vol)[:, None] / 1e4 / ws.BARS
        c = first[:, None] * np.exp(np.cumsum(step, 1))
        o = np.concatenate([first[:, None], c[:, :-1]], 1)
        x = np.stack([o, np.maximum(o, c) * 1.0003, np.minimum(o, c) * 0.9997, c, r.lognormal(9, 0.3, c.shape), (o + c) / 2], 2).astype(np.float32)
        px = c[:, -1]
        np.savez_compressed(folder / "p" / f"{d}.npz", x=x, symbols=np.array(NAMES))
    return {"prices": str(folder / "p"), "days": [str(d) for d in days], "symbols": list(NAMES), "traded": list(SYMBOLS), "guides": list(GUIDES), "costs": dict.fromkeys(NAMES, 3.0), "fees": dict.fromkeys(NAMES, 0.3), "source": "alpaca"}


@pytest.fixture(scope="module")
def noise(tmp_path_factory):
    return made(tmp_path_factory.mktemp("noise"), 100)


def test_what_is_known_does_not_depend_on_what_comes_later(noise, tmp_path):
    """Change everything after 12:00 on the last day. Nothing that was known until then may change."""
    job = {**noise, "days": noise["days"][:14]}
    t = ws.table(job)
    x = ws.read_day(ws.Path(job["prices"]), job["days"][-1])
    for d in job["days"]:
        (tmp_path / f"{d}.npz").write_bytes((ws.Path(job["prices"]) / f"{d}.npz").read_bytes())
    k = ws.SLOTS[4]
    x[:, k + 1:] *= 1.07
    np.savez_compressed(tmp_path / f"{job['days'][-1]}.npz", x=x)
    u = ws.table({**job, "prices": str(tmp_path)})
    known = (t["day"] < 13) | (t["slot"] <= 4)
    np.testing.assert_array_equal(t["x"][known], u["x"][known])
    assert not np.array_equal(t["x"][~known], u["x"][~known]) and np.isfinite(t["x"][:, :5]).all()
    assert set(np.unique(t["stock"])) == set(range(len(NAMES) - len(GUIDES))), "index funds are only looked at"


def test_a_trade_starts_at_the_next_price_and_ends_when_it_should(noise):
    job = {**noise, "days": noise["days"][:12]}
    t = ws.table(job)
    x = ws.read_day(ws.Path(job["prices"]), job["days"][-1])
    i = np.flatnonzero((t["day"] == 11) & (t["slot"] == 2) & (t["stock"] == 3))[0]
    k = ws.SLOTS[2]
    into = x[3, k + 1, 0]
    want = [x[3, k + 7, 0], x[3, k + 13, 0], x[3, k + 25, 0], x[3, ws.OUT, 3]]
    np.testing.assert_allclose(t["move"][i], np.log(np.array(want) / into) * 1e4, rtol=1e-3, atol=0.02)
    late = t["slot"] == len(ws.SLOTS) - 1
    assert np.isnan(t["move"][late, 2]).all() and np.isfinite(t["move"][late, 3]).all(), "two hours do not fit before the close"


def test_luck_is_not_called_a_gain(noise):
    r = ws.study(noise)
    json.dumps(r, allow_nan=False)
    ways = [w for h in r["holds"].values() for w in h["ways"].values()]
    assert r["days"] >= ws.SURE_DAYS and len(ways) == 12 and {w["verdict"] for w in ways} == {"no"} and in_words(r) is None
    micro = r["micro"]["ways"]
    assert set(micro) == {*ms.WAYS, "learned_60", "learned_close"} and "pays" not in {w["verdict"] for w in micro.values()}, micro
    assert all(w["trades"] > 20 for k, w in micro.items() if k not in ("jump", "weak_morning")), "every way must have had something to trade"
    assert all(abs(h["way_match"]) < 0.05 for h in r["holds"].values()) and r["holds"]["30"]["any_bps"] == pytest.approx(-3, abs=3)


def test_a_real_effect_is_found_and_more_stocks_help(tmp_path):
    r = ws.study(made(tmp_path, 100, edge=1.0))
    w = r["holds"]["close"]["ways"]
    assert w["many"]["verdict"] == "pays" and w["two"]["net_bps"] > 20 and w["many"]["over_any"] > 3 and r["holds"]["close"]["way_match"] > 0.1
    assert w["many"]["net_bps"] > r["holds"]["30"]["ways"]["many"]["net_bps"], "this effect takes all day"
    assert "Nothing was changed" in in_words(r)


def test_models_learn_only_from_earlier_days(noise, monkeypatch):
    seen = []
    monkeypatch.setattr(ws, "guess", lambda t, ours, rest, test: seen.append((t["day"][rest].max(), t["day"][test].min(), set(t["stock"][test]))) or
                        {k: np.zeros((len(test), len(ws.HOLDS))) for k in (*ws.WAYS, "size", "way")})
    ws.study({**noise, "days": noise["days"][:40]})
    assert len(seen) == ws.BLOCKS and all(a < b and s == set(range(len(NAMES) - len(GUIDES))) for a, b, s in seen)


# -- collecting --------------------------------------------------------------------------------------------


def server(asked, unknown=()):
    def answer(q: httpx.Request) -> httpx.Response:
        asked.append(q)
        syms = q.url.params["symbols"].split(",")
        if any(s in unknown for s in syms):
            return httpx.Response(400, json={"message": "invalid symbol"})
        t0 = datetime.fromisoformat(q.url.params["start"].replace("Z", "+00:00"))
        bars = {s: [{"t": (t0 + timedelta(minutes=5 * k)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "o": 100, "h": 101, "l": 99, "c": 100.5, "v": 10, "vw": 100.2, "n": 1} for k in (0, 77)] for s in syms}
        return httpx.Response(200, json={"bars": bars, "next_page_token": None})
    return AlpacaHistory("k", "s", httpx.MockTransport(answer), per_minute=1_000_000)


def study_of(tmp_path, asked, source="alpaca", command=None, **kw):
    repo = Repo(db.connect(f"sqlite:///{tmp_path}/w.db"))
    repo.seed()
    return Wide(repo, Files(tmp_path, [D], source), Config(data_dir=tmp_path), lambda *_: None, command, alpaca=server(asked, **kw), now=lambda: at(D, "20:00"))


async def test_days_are_collected_once_and_a_name_that_is_gone_stops_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr("yaniv.wide.DAYS", 3)
    asked: list[httpx.Request] = []
    w = study_of(tmp_path, asked, unknown=("BA",))
    await w.collect()
    assert w.stored() == ["2026-11-25", "2026-11-27", "2026-11-30"], "the day itself may still be running"
    with np.load(w.prices / "2026-11-30.npz") as z:
        x, names = z["x"], z["symbols"].tolist()
    assert names == list(MANY) and x.shape == (len(MANY), 78, 6)
    np.testing.assert_allclose(x[0, 77], [100, 101, 99, 100.5, 10, 100.2], rtol=1e-6)
    assert np.isnan(x[0, 1:77]).all() and np.isnan(x[names.index("BA")]).all()
    asked.clear()
    await w.collect()
    assert not asked
    monkeypatch.setattr("yaniv.wide.MANY", MANY[:-3] + GUIDES)
    await w.collect()
    assert asked and np.load(w.prices / "2026-11-30.npz")["x"].shape[0] == len(MANY) - 1, "another list starts anew"


async def test_it_runs_by_itself_and_keeps_the_result(tmp_path, monkeypatch):
    monkeypatch.setattr("yaniv.wide.DAYS", 3)
    monkeypatch.setattr("yaniv.wide.FEWEST_DAYS", 3)
    result = {"version": ws.VERSION, "newest": "2026-11-30", "traded": len(SYMBOLS), "holds": {}, "micro": {"ways": {}}}
    told = []
    w = study_of(tmp_path, [], command=[sys.executable, "-c", f"import json; print(json.dumps({{'result': {result!r}}}), flush=True)"])
    w.tell = lambda r, n: told.append((r, n))
    assert w.waits_for() is None and await w.due()
    w.start()
    await w._task
    assert w.view()["result"]["runs"] == 1 and w.view()["stored"] == 3 and w.error is None
    assert w.waits_for() == {"new_days": 0, "needs_new": 5}
    w.now = lambda: at(date(2026, 12, 9), "20:00")
    assert w.waits_for() is None, "after a week of new days"


async def test_too_little_data_is_said_and_tried_again(tmp_path, monkeypatch):
    monkeypatch.setattr("yaniv.wide.DAYS", 3)
    w = study_of(tmp_path, [])
    w.start()
    await w._task
    assert "half an hour" in w.error and not await w.due() and w.view()["result"] is None


def test_made_up_prices_and_the_checkbox_keep_it_off(tmp_path):
    assert study_of(tmp_path, [], source="synthetic").waits_for() == {"keys": True}
    w = study_of(tmp_path, [])
    doc = w.repo.settings()[1]
    doc["all"]["weekly_retune"]["enabled"] = False
    w.repo.add_version(db.capabilities, doc, "off")
    assert w.waits_for() == {"off": True}


def test_costs_come_from_the_prices_of_each_stock(tmp_path):
    w = study_of(tmp_path, [])
    w.prices.mkdir(parents=True)
    w._save(D, session(D).open_ts, {s: [{"t": "2026-12-01T14:30:00Z", **dict.fromkeys(("o", "h", "l", "c", "vw"), p), "v": 1}] for s, p in (("NFLX", 50), ("SPY", 600))})
    c, fees = w._costs(D.isoformat())
    assert set(c) == set(MANY) and all(0.5 < x < 15 for s, x in c.items() if s not in GUIDES) and c["NFLX"] > c["NVDA"], "a cheap stock pays more for each dollar"
    assert c["SPY"] < 1 < c["NVDA"] and all(0 < fees[s] < c[s] for s in MANY), "an index fund costs least"


def test_the_list_of_stocks():
    assert len(set(OTHERS)) == len(OTHERS) and len(set(MANY)) == len(MANY) > 280 and MANY[:20] == SYMBOLS


