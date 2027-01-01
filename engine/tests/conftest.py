from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
from datetime import date
from pathlib import Path

import pytest

from yaniv.capabilities import default_settings, resolve_all
from yaniv.clock import session, trading_days
from yaniv.feed import synthetic
from yaniv.market.profiles import build_profile, summarize_day
from yaniv.store.files import BarStore
from yaniv.universe import default_instructions

DAY = date(2026, 12, 1)


def made_up(root: Path, days: list[date]) -> BarStore:
    """A store of made-up days. Finished days are kept in the test cache, so later runs start fast."""
    version = hashlib.sha256(Path(synthetic.__file__).read_bytes()).hexdigest()[:12]
    cache = Path(__file__).parent.parent / ".pytest_cache" / "made-up" / version
    st = BarStore(root)
    for d in days:
        keep = cache / d.isoformat()
        if not keep.exists():
            part = cache / f"{d}.{os.getpid()}"
            made = BarStore(part)
            for sym, rows in synthetic.make_day(d).items():
                made.write(d, sym, rows, "synthetic")
            with contextlib.suppress(OSError):  # another test process finished it first
                part.rename(keep)
            shutil.rmtree(part, ignore_errors=True)
        shutil.copytree(keep, root, dirs_exist_ok=True)
    return st


@pytest.fixture(scope="session")
def store(tmp_path_factory) -> BarStore:
    """Eight made-up days: six for profiles, two to trade."""
    return made_up(tmp_path_factory.mktemp("data"), trading_days(date(2026, 11, 20), date(2026, 12, 2)))


@pytest.fixture(scope="session")
def bars(store):
    return store.load(DAY)


@pytest.fixture(scope="session")
def profiles(store):
    return store.profiles_before(DAY)


@pytest.fixture
def settings():
    return default_settings()


@pytest.fixture
def instructions():
    return default_instructions()


@pytest.fixture
def rules(settings, instructions):
    return resolve_all(settings, instructions)


__all__ = ["DAY", "build_profile", "session", "summarize_day"]


def pass_gates(repo, upto: int = 4) -> str:
    """Gates passed with a real chain: the tested setup, weights made the same way, and a paper trial of both."""
    from yaniv import gates
    from yaniv.capabilities import trading_id
    from yaniv.store import db
    from yaniv.strategy.model import Weights
    from yaniv.universe import SYMBOLS

    _, settings = repo.settings()
    settings["all"]["trades_a_day"]["at_least"] = 0  # real money refuses trades that are only made to reach a number
    repo.add_version(db.capabilities, settings)
    (sv, settings), (iv, ins) = repo.settings(), repo.instructions()
    setup = {"id": "tested", "trading": trading_id(settings, ins), "settings_version": sv, "instructions_version": iv, "train_days": 120}
    v = repo.add_version(db.weights, Weights.starting(SYMBOLS).table, status="proposed", metrics={"kind": "fitted", "gate2": "tested"})
    repo.decide_weights(v, True)
    for n in range(1, upto + 1):
        extra = {2: {"setup": setup}, 4: {"setup": {"gate2": "tested", "trading": setup["trading"]}}}.get(n, {})
        gates.record(repo, n, {"passed": True, "checks": [], **extra})
    return "tested"


@pytest.fixture(scope="session", autouse=True)
def more_money():
    """Mock starts with $1,000. The tests use more, so that a day on the small made-up market has many trades."""
    from yaniv.api import plays as screens
    from yaniv.plays import chart_mock, runner

    with pytest.MonkeyPatch.context() as p:
        for m in (screens, chart_mock, runner):
            p.setattr(m, "MONEY", 10_000.0)
        yield
