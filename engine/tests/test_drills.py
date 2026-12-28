"""Every safety limit and every failure in the design's Architecture table, triggered on purpose."""

import pytest
from conftest import DAY

from yaniv.broker.sim import SimBroker
from yaniv.clock import session
from yaniv.costs import FeeTable
from yaniv.strategy.model import Weights
from yaniv.testlab.lab import DRILLS, LabEngine
from yaniv.trader import Trader
from yaniv.universe import SYMBOLS


def make_lab(rules, profiles, events):
    fees = FeeTable()

    def make(broker, emit):
        return Trader(session=session(DAY), broker=broker, rules=rules, profiles=profiles,
                      weights=Weights.starting(SYMBOLS), fees=fees, emit=emit)

    return LabEngine(make, SimBroker(fees), lambda k, r: events.append((k, r)))


@pytest.mark.parametrize("key", list(DRILLS))
def test_drill_passes(key, bars, profiles, rules):
    events = []
    lab = make_lab(rules, profiles, events)
    s = session(DAY)
    start = s.open_ts + 2400
    for ts in range(s.open_ts, start + 200):
        lab.on_second(ts, {k: b[ts] for k, b in bars.items() if ts in b})
        if ts == start:
            assert lab.start_drill(key) is None
        if lab.drill_results:
            break
    assert lab.drill_results, "the drill never finished"
    r = lab.drill_results[0]
    assert r["ran"] and r["passed"], r["text"]
