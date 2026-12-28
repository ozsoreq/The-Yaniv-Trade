from __future__ import annotations

from datetime import date

import pytest

from yaniv.capabilities import default_settings, resolve_all
from yaniv.clock import session, trading_days
from yaniv.feed.synthetic import make_day
from yaniv.market.profiles import build_profile, summarize_day
from yaniv.store.files import BarStore
from yaniv.universe import default_instructions

DAY = date(2026, 12, 1)


@pytest.fixture(scope="session")
def store(tmp_path_factory) -> BarStore:
    """Eight made-up days: six for profiles, two to trade."""
    st = BarStore(tmp_path_factory.mktemp("data"))
    for d in trading_days(date(2026, 11, 20), date(2026, 12, 2)):
        for sym, rows in make_day(d).items():
            st.write(d, sym, rows, "synthetic")
    return st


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
