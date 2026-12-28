"""The three setups. Each check returns a Candidate when its entry conditions are met this second."""

from __future__ import annotations

from dataclasses import dataclass

from ..capabilities import Rules
from ..market.regime import DOWN, SIDEWAYS, UNKNOWN, UP, WILD
from ..market.signals import SymbolState
from ..model import LONG, SHORT

WARMUP_S = 300
AGREE_BPS = 0.0


@dataclass(slots=True)
class Candidate:
    symbol: str
    setup: str
    side: int
    stretch_bps: float
    why: str


def allowed_sides(setup: str, mode: str, rules: Rules) -> tuple[int, ...]:
    """Which directions this market allows for a setup. With the market filter off, any market is fine."""
    sides = (LONG, SHORT) if rules.on("short_selling") else (LONG,)
    if not rules.on("market_filter"):
        return sides
    if mode in (WILD, UNKNOWN):
        return ()
    if setup == "snapback":
        return sides if mode == SIDEWAYS else ()
    want = LONG if mode == UP else SHORT if mode == DOWN else 0
    return tuple(s for s in sides if s == want)


def breakout(st: SymbolState, rules: Rules, side: int) -> Candidate | None:
    """Join a strong move as it starts."""
    g, c = st.sig, rules.caps["breakout"]
    if side * g.flow_10s < c["min_flow"] or g.volume_vs_normal < c["min_volume"]:
        return None
    if not st.warm(int(c["window_minutes"] * 60)):
        return None  # a 30-minute high needs 30 minutes of prices
    if side == LONG and not g.price > st.hi_prev or side == SHORT and not g.price < st.lo_prev:
        return None
    heavy = rules.extra.get("breakout_min_volume")
    if heavy and g.volume_vs_normal < heavy:
        return None
    edge = "high" if side == LONG else "low"
    pressure = "buying" if side == LONG else "selling"
    return Candidate(
        st.symbol, "breakout", side, 0.0,
        f"price passed its {c['window_minutes']:g}-minute {edge} on {g.volume_vs_normal:.1f}× normal volume with strong {pressure}",
    )


def pullback(st: SymbolState, rules: Rules, side: int) -> Candidate | None:
    """Buy a dip inside a rising trend."""
    g, c = st.sig, rules.caps["pullback"]
    dist = side * g.vwap_bps
    if not 0 <= dist <= c["vwap_bps"]:
        return None
    # Flow must have just turned: against us over the last half minute, with us now
    if side * g.flow_10s < c["min_flow"] or side * g.flow_prev_30s > 0:
        return None
    ext = st.dist_hi[0][1] if side == LONG else -st.dist_lo[0][1]
    if ext < max(2 * c["vwap_bps"], 0.5 * g.vol_2min_bps):
        return None  # it was never far enough above VWAP for this to be a dip
    where, turn = ("above", "buying") if side == LONG else ("below", "selling")
    return Candidate(
        st.symbol, "pullback", side, ext - dist,
        f"price came back to within {abs(g.vwap_bps):.0f} bps of VWAP after trading {ext:.0f} bps {where} it, and {turn} resumed",
    )


def snapback(st: SymbolState, rules: Rules, side: int) -> Candidate | None:
    """Bet that an overstretched price returns."""
    g, c = st.sig, rules.caps["snapback"]
    z = -side * g.vwap_z
    if z < c["stretch"]:
        return None
    # The push must be fading: strong before, weaker now, and price no longer extending
    before, now = -side * g.flow_prev_30s, -side * g.flow_10s
    if not (before > 0.5 and now < 0.25 * before) or side * g.momentum_10s_bps < 0:
        return None
    where = "below" if side == LONG else "above"
    return Candidate(
        st.symbol, "snapback", side, abs(g.vwap_bps),
        f"price was {z:.1f}× its normal distance {where} VWAP and the push was fading",
    )


CHECKS = {"breakout": breakout, "pullback": pullback, "snapback": snapback}


def find(st: SymbolState, rules: Rules, mode: str, every: bool = False) -> list[Candidate]:
    """`every` also looks for setups that are switched off, so that weights exist when one is switched on."""
    if not st.warm(WARMUP_S):
        return []
    out = []
    for setup, check in CHECKS.items():
        if not (every or rules.on(setup)):
            continue
        for side in allowed_sides(setup, mode, rules):
            c = check(st, rules, side)
            if c:
                out.append(c)
    return out


def instruction_veto(c: Candidate, states: dict[str, SymbolState], rules: Rules, minutes_since_open: float) -> str | None:
    """Apply the written per-stock instructions. Returns why the trade is refused, or None."""
    x = rules.extra
    if x.get("require_guide_agree"):
        guide = states.get(rules.guide)
        if guide is None or guide.i < 0 or c.side * guide.move_bps(60) <= AGREE_BPS:
            return f"{rules.guide} does not agree with the direction"
    peer = x.get("breakout_needs_peer")
    if peer and c.setup == "breakout":
        p = states.get(peer)
        if p is None or not p.usable or p.i < 0:
            return f"no {peer} price to compare with"
        # "Moves the same way": more than a quarter of its normal move over 30 seconds
        if c.side * p.move_bps(30) < 0.25 * p.sig.vol_2min_bps * 0.5:
            return f"{peer} did not move the same way within 30 seconds"
    window = x.get("entry_window_minutes")
    if window and minutes_since_open > window:
        return f"only trades in the first {window / 60:g} hours"
    floor = x.get("min_volume_vs_normal")
    if floor and states[c.symbol].sig.volume_vs_normal < floor:
        return "volume is below normal"
    if c.setup == "snapback" and x.get("never_fade"):
        return "never bets against a strong move"
    return None
