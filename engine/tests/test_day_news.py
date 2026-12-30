"""Counting news, and measuring honestly whether it helps."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta

import httpx
import numpy as np
import pytest

from yaniv import day_search
from yaniv.clock import NY, previous_trading_day, session, trading_days
from yaniv.config import Config
from yaniv.day_news import DayNews, in_words
from yaniv.day_search import DAY, NEWS, NOW, News, judge, study, table
from yaniv.feed.alpaca import AlpacaHistory
from yaniv.sources.sec import Sec
from yaniv.store import db
from yaniv.store.repo import Repo
from yaniv.universe import STOCKS, SYMBOLS

D = date(2026, 12, 1)
NVDA = SYMBOLS.index("NVDA")


def at(d: date, clock: str) -> int:
    return int(datetime.combine(d, datetime.strptime(clock, "%H:%M").time(), NY).timestamp())


def a_job(news=(), covered=None, **more):
    everything = [at(D - timedelta(days=90), "00:00"), at(D + timedelta(days=5), "00:00")]
    return {"covered": covered if covered is not None else {"article": everything, "filing": everything}, "news": list(news), **more}


# -- what is known at a moment -----------------------------------------------------------------------------


def test_nothing_that_came_out_later_is_counted():
    ts = at(D, "11:00")
    early = [[NVDA, at(D, "08:00"), "article", 1, ""], [NVDA, at(D, "10:30"), "article", 1, ""], [NVDA, at(previous_trading_day(D), "17:00"), "filing", 1, "1.01,9.01"]]
    late = [[NVDA, ts - 30, "article", 1, ""], [NVDA, at(D, "11:01"), "article", 1, ""], [NVDA, at(D, "12:00"), "filing", 1, "2.02"]]
    facts = [News(a_job(x)).facts(NVDA, D, 1.0, ts) for x in (early, early + late)]
    assert facts[0] == facts[1]
    named = dict(zip(NEWS, facts[0], strict=True))
    assert (named["night"], named["since_open_news"], named["last_hour"], named["deal"], named["results"]) == (1, 1, 1, 1.0, 0.0)
    assert named["hours_ago"] == pytest.approx(0.5, abs=0.02)


def test_news_from_before_the_last_close_and_lists_of_many_stocks_do_not_count_as_news_of_the_night():
    old, listed = [NVDA, at(previous_trading_day(D), "15:00"), "article", 1, ""], [NVDA, at(D, "08:00"), "article", 12, ""]
    named = dict(zip(NEWS, News(a_job([old, listed])).facts(NVDA, D, 1.0, at(D, "11:00")), strict=True))
    assert named["night"] == 0 and named["lists"] > 0


def test_days_without_collected_news_are_unknown_and_not_quiet():
    n = News(a_job(covered={"article": [at(D, "00:00"), at(D, "20:00")]}))
    assert n.usual_night(NVDA, D) is None
    assert all(np.isnan(n.facts(NVDA, D, None, at(D, "11:00"))))


# -- the judgement -----------------------------------------------------------------------------------------


def moments(days: int, seed: int, news_matters: float, day_matters: float = 0.0):
    r = np.random.default_rng(seed)
    n = days * len(SYMBOLS) * 20
    day = np.repeat(np.arange(days), len(SYMBOLS) * 20)
    stock = np.tile(np.repeat(np.arange(len(SYMBOLS)), 20), days)
    x = r.normal(size=(n, len(NOW) + len(DAY) + len(NEWS))).astype(np.float32)
    per = r.normal(size=(days, len(SYMBOLS)))  # news is the same all day long
    x[:, len(NOW) + len(DAY)] = per[day, stock]
    noise = r.normal(size=n)
    move = noise * np.exp(news_matters * per[day, stock] + day_matters * x[:, len(NOW) + 1]) * 20
    return {"day": day, "stock": stock, "move": move, "scale": np.full(n, 20.0), "news": np.ones(n, bool), "x": x}


def test_news_that_matters_is_found():
    v = judge(moments(60, 1, 0.35))["size"]["versions"]
    assert v["news"]["verdict"] == "helps" and v["news"]["picked_bps"] > v["news"]["without"]["picked_bps"]
    assert v["day"]["verdict"] == "no"


def test_the_kind_of_day_is_found_too():
    v = judge(moments(60, 2, 0.0, 0.35))["size"]["versions"]
    assert v["day"]["verdict"] == "helps" and v["news"]["verdict"] == "no"


def test_noise_does_not_help():
    said = [x["verdict"] for seed in range(5) for t in judge(moments(45, 10 + seed, 0.0)).values() for k, x in t["versions"].items() if k != "now"]
    assert len(said) == 20 and "helps" not in said


def test_a_few_days_never_give_a_verdict():
    v = judge(moments(12, 1, 0.5))["size"]["versions"]
    assert v["news"]["verdict"] == "early"


def test_what_happens_later_changes_no_fact_of_before(store, tmp_path, monkeypatch):
    monkeypatch.setattr(day_search, "FEWEST_DAYS", 2)
    days = store.days()
    job = a_job(root=str(store.root), days=[d.isoformat() for d in days], source="synthetic", filings_on=True)
    t, whole = table(job)
    assert set(np.unique(t["day"])) == set(range(5, len(days))) and len(whole) == (len(days) - 5) * len(SYMBOLS)
    fewer, _ = table({**job, "days": job["days"][:-1]})
    n = len(fewer["day"])
    np.testing.assert_array_equal(fewer["x"], t["x"][:n])
    assert np.isfinite(t["x"][:, :len(NOW) + len(DAY)]).mean() > 0.9
    out = study(job)
    json.dumps(out, allow_nan=False)
    assert out["targets"]["size"]["versions"]["news"]["verdict"] == "early"


# -- collecting ---------------------------------------------------------------------------------------------


class Files:
    """Stands in for stored prices."""

    def __init__(self, root, days, source="alpaca"):
        self.root, self._days, self._source = root, days, source

    def days(self):
        return self._days

    def source(self, d):
        return self._source


def servers(asked, plan=True, sec_ok=True):
    def alpaca(q: httpx.Request) -> httpx.Response:
        asked.append(q)
        if not plan:
            return httpx.Response(403, json={"message": "forbidden"})
        p = q.url.params
        a, b = (datetime.fromisoformat(p[k].replace("Z", "+00:00")) for k in ("start", "end"))
        if "page_token" in p:
            return httpx.Response(200, json={"news": [{"id": int(a.timestamp()) + 1, "headline": "Two", "created_at": p["start"], "symbols": ["NVDA", "AMD", "XYZ"]}], "next_page_token": None})
        assert a < b
        return httpx.Response(200, json={"news": [{"id": int(a.timestamp()), "headline": "One", "created_at": p["start"], "symbols": ["NVDA"]}], "next_page_token": "x"})

    def sec(q: httpx.Request) -> httpx.Response:
        if not sec_ok:
            return httpx.Response(500)
        recent = {"form": ["8-K", "10-Q", "8-K"], "accessionNumber": [f"{q.url.path[-9:-5]}-1", "2", f"{q.url.path[-9:-5]}-3"], "items": ["1.01,9.01", "", "2.02"],
                  "filingDate": ["2026-11-30", "2026-11-20", "2020-01-02"], "acceptanceDateTime": ["2026-11-30T21:05:00.000Z", "2026-11-20T21:05:00.000Z", "2020-01-02T21:05:00.000Z"]}
        return httpx.Response(200, json={"filings": {"recent": recent, "files": []}})
    return AlpacaHistory("k", "s", httpx.MockTransport(alpaca), per_minute=1_000_000), Sec("x", httpx.MockTransport(sec))


def collector(tmp_path, asked, days, source="alpaca", **how):
    repo = Repo(db.connect(f"sqlite:///{tmp_path}/t.db"))
    repo.seed()
    alpaca, sec = servers(asked, **how)
    return DayNews(repo, Files(tmp_path, days, source), Config(data_dir=tmp_path), lambda *_: None, alpaca=alpaca, sec=sec), repo


async def test_news_is_collected_once_and_goes_on_from_there(tmp_path, monkeypatch):
    monkeypatch.setattr("yaniv.day_news.asyncio.sleep", _no_wait)
    asked: list[httpx.Request] = []
    days = trading_days(date(2026, 11, 16), D)
    e, repo = collector(tmp_path, asked, days)
    now = at(D, "18:00")
    await e.collect(now)
    s = repo.get("news_state")
    assert s["article"]["from"] <= session(days[0]).open_ts - 45 * 86400 and s["article"]["to"] == now - 1000 and s["article"]["why"] is None
    first, counts = len(asked), repo.news_counts()
    assert counts["article"] == first and counts["filing"] == len(STOCKS) + 1, "Exxon has filings of two companies"
    assert {r["symbol"] for r in repo.news(0) if r["kind"] == "article"} == {"NVDA", "AMD"}, "only our stocks"
    assert all("include_content=false" in str(q.url) for q in asked)
    asked.clear()
    await e.collect(now + 86400)
    assert len(asked) == 2, "one stretch of two pages, not everything again"
    assert e.view()["sources"]["article"]["count"] == repo.news_counts()["article"]


async def test_a_plan_without_news_and_a_silent_sec_are_said_and_stop_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr("yaniv.day_news.asyncio.sleep", _no_wait)
    e, repo = collector(tmp_path, [], trading_days(date(2026, 11, 16), D), plan=False, sec_ok=False)
    await e.collect(at(D, "18:00"))
    v = e.view()["sources"]
    assert "Alpaca" in v["article"]["why"] and "SEC" in v["filing"]["why"] and repo.news(0) == []
    assert json.loads(json.dumps(e.job()))["covered"] == {}


async def test_made_up_prices_get_no_real_news(tmp_path):
    asked: list[httpx.Request] = []
    e, _ = collector(tmp_path, asked, trading_days(date(2026, 11, 16), D), source="synthetic")
    await e.collect(at(D, "18:00"))
    assert not asked


def test_it_runs_after_each_new_day_and_follows_the_checkbox(tmp_path):
    days = trading_days(date(2026, 11, 2), D)
    e, repo = collector(tmp_path, [], days)
    assert e.waits_for() is None
    e.save({"version": day_search.VERSION, "stored": len(days), "newest": days[-1].isoformat(), "filings_on": True, "targets": {}})
    assert e.waits_for() == {"next_day": True}
    e.store._days = [*days, date(2026, 12, 2)]
    assert e.waits_for() is None
    e.store._days = days[:4]
    assert e.waits_for() == {"stored": 4, "needs": 11}


def test_only_something_that_helps_is_worth_a_message():
    def r(v):
        return {"targets": {"size": {"versions": {"now": {}, "news": {"verdict": v}}}}}
    assert in_words(r("no")) is None and in_words(r("early")) is None
    assert "Nothing was changed" in in_words(r("helps"))


async def _no_wait(_s=0):
    return None
