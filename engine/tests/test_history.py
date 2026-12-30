"""Past prices that load by themselves."""

import asyncio
import json
import shutil
import sys
from datetime import date

import httpx
import pytest
from test_sources import fake_alpaca

from yaniv.clock import trading_days
from yaniv.config import Config
from yaniv.feed.alpaca import AlpacaHistory
from yaniv.history import KEEP_DAYS, History, disk_full, fetch
from yaniv.store.files import BarStore
from yaniv.universe import ALL_SYMBOLS

TODAY = date(2026, 12, 28)


def keys(tmp_path) -> Config:
    return Config(data_dir=tmp_path, alpaca_key="k", alpaca_secret="s")


def says(*lines: dict, wait: bool = False) -> list[str]:
    """A stand-in for the download process."""
    code = "".join(f"print({json.dumps(json.dumps(x))}, flush=True);" for x in lines)
    return [sys.executable, "-c", code + ("import time; time.sleep(60)" if wait else "")]


def filled(tmp_path, store, days, source="alpaca") -> BarStore:
    """Made-up bars under other dates."""
    out = BarStore(tmp_path / "real")
    first = store.path(store.days()[0], "SPY").parent
    for d in days:
        shutil.copytree(first, out.path(d, "SPY").parent)
        if source == "alpaca":
            out.write(d, "SPY", list(store.load(store.days()[0], ("SPY",))["SPY"].items())[:10], source)
    return out


async def test_an_empty_engine_starts_loading_by_itself(tmp_path):
    done = []
    h = History(keys(tmp_path), BarStore(tmp_path), lambda: done.append(1), says({"left": 5400}, {"done": True}))
    assert len(h.missing(TODAY)) == KEEP_DAYS and h.missing(TODAY)[0] == date(2026, 12, 24)
    await h.keep_up(TODAY)
    assert h.active and h.view()["loading"]
    await h._task
    assert done == [1] and h.error is None and h.minutes_left == 90
    await h.keep_up(TODAY)
    assert not h.active, "days that Alpaca does not have are asked for once a day only"
    await h.keep_up(date(2026, 12, 29))
    assert h.active
    await h.pause()


async def test_without_keys_or_with_made_up_prices_nothing_is_loaded(tmp_path, store):
    for h in (History(Config(data_dir=tmp_path), BarStore(tmp_path), lambda: None), History(keys(tmp_path), store, lambda: None)):
        await h.keep_up(TODAY)
        assert not h.active and not h.view()["on"]


async def test_only_missing_days_are_loaded(tmp_path, store):
    real = filled(tmp_path, store, trading_days(date(2026, 12, 21), date(2026, 12, 24)))
    h = History(keys(tmp_path), real, lambda: None)
    assert h.missing(TODAY)[0] == date(2026, 12, 18) and len(h.missing(TODAY)) == KEEP_DAYS - 4
    assert h.view()["on"] and h.view()["stored"] == 4


async def test_a_pause_ends_the_process_and_it_can_start_again(tmp_path):
    h = History(keys(tmp_path), BarStore(tmp_path), lambda: None, says({"left": 60}, wait=True))
    await h.keep_up(TODAY)
    while h.minutes_left is None:
        await asyncio.sleep(0.01)
    proc = h._proc
    await h.pause()
    assert proc.returncode is not None and not h.active
    await h.keep_up(TODAY)
    assert h.active
    await h.pause()


@pytest.mark.parametrize("lines", [[{"error": "No."}], []])
async def test_a_failure_is_shown_and_not_repeated_at_once(tmp_path, lines):
    h = History(keys(tmp_path), BarStore(tmp_path), lambda: None, says(*lines))
    await h.keep_up(TODAY)
    await h._task
    assert h.view()["error"] == (lines[0]["error"] if lines else "The download stopped unexpectedly.")
    await h.keep_up(TODAY)
    assert not h.active


async def test_the_download_reports_refused_keys_and_keeps_no_raw_events(tmp_path):
    out: list[dict] = []
    say = lambda **m: out.append(m)  # noqa: E731
    refused = AlpacaHistory("k", "s", httpx.MockTransport(lambda r: httpx.Response(403, text="no")), per_minute=100_000)
    await fetch(refused, BarStore(tmp_path), TODAY, [date(2026, 12, 24)], say)
    assert "did not accept the keys" in out[-1]["error"]

    good = fake_alpaca()
    pages = good.pages
    good.pages = lambda kind, symbol, start, end: pages(kind, "NVDA", start, end)
    await fetch(good, BarStore(tmp_path), date(2027, 1, 12), [date(2027, 1, 11)], say)
    assert out[-1] == {"done": True} and BarStore(tmp_path).days() == [date(2027, 1, 11)]
    assert sum("left" in m for m in out) == len(ALL_SYMBOLS)
    assert not (tmp_path / "raw").exists()


async def test_the_real_process_starts(tmp_path, monkeypatch):
    """`python -m yaniv.history` reads its days and says when it is done."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    h = History(keys(tmp_path), BarStore(tmp_path), lambda: None)
    await h._run(TODAY, [])
    assert h.error is None and h._finished == {KEEP_DAYS: TODAY}


async def test_the_download_frees_used_pages_and_stops_before_memory_runs_out():
    """Python's own clean-up counts objects, so a few large ones that point at each other stayed. That froze the server."""
    import gc

    from yaniv import history as h
    if not h.used_mb():
        pytest.skip("only Linux says how much memory is used")

    async def work(keep):
        for _ in range(12):
            page = {"rows": bytearray(20 * 1024**2)}
            page["self"] = page
            kept.extend([page] * keep)
            await asyncio.sleep(0.25)

    before, gc_was = h.used_mb(), gc.get_threshold()
    gc.set_threshold(100_000, 20, 100)
    kept: list = []
    try:
        await h.tidily(work(0), before + 180)
        with pytest.raises(MemoryError):
            await h.tidily(work(1), before + 180)
    finally:
        gc.set_threshold(*gc_was)


GB = 1024**3


@pytest.mark.parametrize("total,used,full", [(1, 0.7, False), (1, 0.9, True), (4, 3.3, False), (4, 3.5, True), (10, 9.3, False), (10, 9.5, True)])
def test_a_small_disk_is_used_and_not_kept_half_empty(monkeypatch, tmp_path, total, used, full):
    """A fixed reserve of 600 MB stopped everything on a disk of 1 GB that was 42% full."""
    monkeypatch.setattr("yaniv.history.shutil.disk_usage", lambda _: shutil._ntuple_diskusage(int(total * GB), int(used * GB), int((total - used) * GB)))
    said = disk_full(tmp_path)
    assert bool(said) is full and (not full or f"{used:.1f} of {total:.1f} GB" in said)


async def test_a_full_disk_is_looked_at_again_the_same_day(tmp_path, monkeypatch):
    monkeypatch.setattr("yaniv.history.FULL_RETRY_S", 0)
    done = []
    h = History(keys(tmp_path), BarStore(tmp_path), lambda: done.append(1), [sys.executable, "-c", "print('{\"done\": true, \"full\": true}')"])
    for n in (1, 2):
        await h.keep_up(TODAY)
        await h._task
        assert len(done) == n and h.error is None


async def test_a_full_disk_says_so_instead_of_loading(tmp_path, monkeypatch):
    monkeypatch.setattr("yaniv.history.disk_full", lambda *_: "Full.")
    said = []
    for stored in (0, 30):
        monkeypatch.setattr(BarStore, "days", lambda *_, n=stored, **__: [TODAY] * n)
        await fetch(AlpacaHistory("k", "s"), BarStore(tmp_path), TODAY, [TODAY], lambda **m: said.append(m))
    assert said == [{"error": "Full. No more days were loaded."}, {"done": True, "full": True}]
