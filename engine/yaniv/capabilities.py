"""The 26 capabilities, their settings, validation, and the per-stock resolved rules.

A settings document looks like

    {"all": {"stop_loss": {"enabled": true, "vol_mult": 1.2}, ...},
     "stocks": {"AMD": {"stop_loss": {"vol_mult": 1.4}}, ...}}

`all` holds every capability; `stocks` holds only what differs for a single stock.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass
from statistics import median
from typing import TYPE_CHECKING, Any

from .clock import parse_hhmm
from .thresholds import MOST_TRADES_A_DAY, TRADES_A_DAY
from .universe import STOCKS, SYMBOLS

if TYPE_CHECKING:
    from .market.profiles import Profile


@dataclass(frozen=True)
class Param:
    key: str
    label: str
    kind: str  # number | time
    default: Any
    unit: str = ""
    min: float | None = None
    max: float | None = None
    step: float | None = None


@dataclass(frozen=True)
class Capability:
    key: str
    group: str
    label: str
    default_on: bool
    what: str
    params: tuple[Param, ...]  # the first one is the main setting
    warning: str = ""


PROTECT, ENTRY, SIZE = "Protection and exits", "Entries and filters", "Size and automation"
N, T = "number", "time"

CAPABILITIES: tuple[Capability, ...] = (
    # -- Protection and exits
    Capability("stop_loss", PROTECT, "Stop loss", True,
        "Sells automatically when a trade loses a set amount. The order sits at the broker, so it works even if our system is down.",
        (Param("vol_mult", "Distance", N, 1.2, "× 2-minute volatility", 0.5, 4, 0.1),),
        "In live trading, turning this off needs a typed confirmation and halves the position limit."),
    Capability("profit_target", PROTECT, "Profit target", True,
        "Sells automatically once a trade gains a set amount.",
        (Param("stop_mult", "Distance", N, 1.6, "× stop distance", 0.5, 6, 0.1),)),
    Capability("trailing_stop", PROTECT, "Trailing stop", False,
        "The stop follows the price up and locks in gains, but never moves down.",
        (Param("distance_bps", "Follows behind by", N, 15, "bps", 3, 100, 1),)),
    Capability("break_even_stop", PROTECT, "Break-even stop", True,
        "Once a trade is well ahead, moves the stop to the entry price plus costs.",
        (Param("trigger_mult", "After a gain of", N, 1.0, "× stop distance", 0.3, 3, 0.1),)),
    Capability("time_limit", PROTECT, "Time limit", True,
        "Closes trades that go nowhere.",
        (Param("seconds", "Longest hold", N, 300, "seconds", 30, 1800, 10),)),
    Capability("flow_exit", PROTECT, "Flow-reversal exit", True,
        "Leaves early when buying pressure turns into selling pressure.",
        (Param("seconds", "Strong reversal for", N, 5, "seconds", 1, 60, 1),
         Param("strength", "Counts as strong at", N, 2.0, "× normal flow", 0.5, 6, 0.1))),
    Capability("close_eod", PROTECT, "Close before end of day", True,
        "Holds nothing overnight, when prices can jump.",
        (Param("time", "Close everything at", T, "15:50", "New York"),),
        "Days that close early use the same distance from the close. The five-minute trades never hold overnight: with this off it still closes one minute before the close."),
    Capability("losing_streak", PROTECT, "Losing-streak pause", True,
        "Pauses a stock after several losses in a row.",
        (Param("losses", "Losses in a row", N, 4, "losses", 2, 10, 1),
         Param("minutes", "Pause for", N, 30, "minutes", 5, 390, 5))),
    # -- Entries and filters
    Capability("breakout", ENTRY, "Breakout setup", True,
        "Joins strong moves as they start.",
        (Param("window_minutes", "Passes the high of the last", N, 5, "minutes", 2, 30, 1),
         Param("min_volume", "Volume at least", N, 1.5, "× normal", 0.5, 5, 0.1),
         Param("min_flow", "Order flow at least", N, 1.5, "× normal", 0.5, 5, 0.1))),
    Capability("pullback", ENTRY, "Pullback setup", True,
        "Buys dips inside a rising trend.",
        (Param("vwap_bps", "Within", N, 5, "bps of VWAP", 1, 30, 1),
         Param("min_flow", "Order flow at least", N, 0.8, "× normal", 0.1, 5, 0.1))),
    Capability("snapback", ENTRY, "Snap-back setup", False,
        "Trades against overstretched moves. Riskier, because a strong trend can keep going.",
        (Param("stretch", "Stretched beyond", N, 2.5, "× normal distance", 1.5, 6, 0.1),)),
    Capability("short_selling", ENTRY, "Short selling", False,
        "Also profits from falling prices, by selling borrowed shares. Losses have no upper limit.",
        (Param("min_price", "Easy-to-borrow stocks only, above", N, 5, "dollars", 1, 1000, 1),)),
    Capability("market_filter", ENTRY, "Market filter", True,
        "Uses only setups that suit the whole market's current behavior.",
        (Param("trend_strength", "QQQ and SPY count as trending at", N, 0.8, "× normal move", 0.2, 3, 0.1),)),
    Capability("cost_filter", ENTRY, "Cost filter", True,
        "Takes a trade only when the model expects a move well above what the trade costs. Lower means more trades, and thinner ones.",
        (Param("multiple", "Expected move at least", N, 3.0, "× the cost", 0, 10, 0.5),),
        "Below 1×, the expected move does not even pay for the trade. Live trading refuses that."),
    Capability("trades_a_day", ENTRY, "Trades a day", True,
        "Keeps the number of trades in a range. When too long passes without one, the bar drops step by step until the best signal at that moment gets in.",
        (Param("at_least", "At least", N, TRADES_A_DAY, "trades", 0, 60, 1),
         Param("at_most", "At most", N, MOST_TRADES_A_DAY, "trades", 1, 100, 1)),
        "Trades that are only made to reach the lower number are not expected to pay for themselves. Live trading refuses them: there it has to be 0."),
    Capability("spread_filter", ENTRY, "Spread filter", True,
        "Skips a stock while the gap between bid and ask is too wide.",
        (Param("max_bps", "Widest spread", N, 2.0, "bps", 0.2, 20, 0.1),)),
    Capability("earnings_block", ENTRY, "Earnings block", True,
        "Stops trading a stock around its earnings report.",
        (Param("minutes_after_open", "Until, after the next open", N, 30, "minutes", 0, 390, 5),
         Param("hours_before", "Starts before the report", N, 2, "hours", 0, 24, 1))),
    Capability("news_block", ENTRY, "Economic news block", True,
        "Pauses all entries around Fed, inflation and jobs announcements.",
        (Param("minutes_before", "Before", N, 5, "minutes", 0, 120, 1),
         Param("minutes_after", "After", N, 15, "minutes", 0, 240, 1))),
    Capability("quiet_hours", ENTRY, "Quiet hours", True,
        "Skips the chaotic open and the slow lunch period.",
        (Param("open_until", "Wait after the open until", T, "09:35", "New York"),
         Param("lunch_from", "Lunch from", T, "12:00", "New York"),
         Param("lunch_to", "Lunch to", T, "13:30", "New York"))),
    # -- Size and automation
    Capability("volatility_sizing", SIZE, "Volatility sizing", True,
        "Buys less when a stock is jumpy, so each trade risks a similar amount.",
        (Param("risk_pct", "Risk per trade", N, 0.10, "% of account", 0.01, 0.10, 0.01),
         Param("size_pct", "Size of this stock", N, 100, "% of normal", 10, 100, 5))),
    Capability("similar_limit", SIZE, "Similar-stock limit", True,
        "Avoids holding several stocks that move together.",
        (Param("per_group", "At most", N, 2, "per group", 1, 3, 1),)),
    Capability("partial_profit", SIZE, "Partial profit taking", False,
        "Sells half at the target and lets the rest run.",
        (Param("pct", "Sell at the target", N, 50, "%", 10, 90, 5),)),
    Capability("extended_hours", SIZE, "Extended hours", False,
        "Trades outside 9:30 a.m.–4:00 p.m.",
        (Param("max_spread_mult", "Allow spreads up to", N, 1.0, "× the normal limit", 1, 5, 0.5),),
        "Works in Test only. Mock and live refuse it until it has been tested separately."),
    Capability("leverage", SIZE, "Borrowed money (leverage)", False,
        "Trades with more than the account holds. Multiplies gains and losses.",
        (Param("multiple", "Total exposure up to", N, 1.0, "× the account", 1, 2, 0.1),),
        "The always-on limits allow three positions of 25% each, so total exposure never passes 75% of the account and this has no effect today."),
    Capability("weekly_retune", SIZE, "Automatic coach", True,
        "Tests other settings, signal weights and models on past days every week, and asks for approval before using them.",
        (Param("train_days", "Learn from the last", N, 120, "trading days", 40, 500, 10),)),
    Capability("phone_alerts", SIZE, "Phone alerts", True,
        "Sends a message on trades, limits reached and failures.",
        (Param("trades", "Also send every trade", N, 0, "", 0, 1, 1),)),
)

BY_KEY = {c.key: c for c in CAPABILITIES}
assert len(CAPABILITIES) == 26


class SettingsError(ValueError):
    """The combination of settings is not valid. `args[0]` is a sentence for the user."""


LATER = ("cost_filter", "trades_a_day")  # added after settings had been saved without them
ACCOUNT = ("trades_a_day",)  # counted over all stocks together, so no stock can have its own

# Entry conditions that let many more moments through
LOOSE = {("breakout", "min_flow"): 0.5, ("breakout", "min_volume"): 0.5, ("pullback", "min_flow"): 0.1, ("pullback", "vwap_bps"): 10}


def _starting(key: str) -> dict:
    return {"enabled": BY_KEY[key].default_on, **{p.key: p.default for p in BY_KEY[key].params}}


def complete(doc: dict) -> dict:
    """Settings that were saved before a capability existed, with its starting value filled in."""
    if not isinstance(doc.get("all"), dict) or all(k in doc["all"] for k in LATER):
        return doc
    return {**doc, "all": {**{k: _starting(k) for k in LATER}, **doc["all"]}}


def default_settings() -> dict:
    doc: dict = {
        "all": {c.key: _starting(c.key) for c in CAPABILITIES},
        "stocks": {},
    }
    for s in STOCKS.values():
        o: dict = {
            "stop_loss": {"vol_mult": s.stop_mult},
            "time_limit": {"seconds": s.max_hold_s},
            "spread_filter": {"max_bps": s.max_spread_bps},
            "volatility_sizing": {"size_pct": s.size_pct},
        }
        for setup in ("breakout", "pullback", "snapback"):
            if setup not in s.setups:
                o[setup] = {"enabled": False}
        # A value equal to the one for all stocks is not a choice of its own, so the stock follows later changes
        own = {k: {p: v for p, v in c.items() if v != doc["all"][k][p]} for k, c in o.items()}
        doc["stocks"][s.symbol] = {k: c for k, c in own.items() if c}
    return validate(doc)


def settings_hash(*docs: Any) -> str:
    return hashlib.sha256(json.dumps(docs, sort_keys=True).encode()).hexdigest()[:16]


def trading_id(settings: dict, instructions: dict, symbols: tuple[str, ...] = SYMBOLS) -> str:
    """Two setups with the same ID make the same decisions. Notes, alerts and the coach do not count.

    The usual number of trades a day is left out, so that setups from before it could be set keep their ID."""
    rules = {s: Rules(s, settings, instructions) for s in symbols}
    same = {"phone_alerts": None, "weekly_retune": None, "trades_a_day": _starting("trades_a_day")}
    return settings_hash({s: {"active": r.active, "rules": r.extra, **{k: v for k, v in r.caps.items() if k not in same or same[k] not in (None, v)}}
                          for s, r in rules.items()})


def effective(doc: dict, symbol: str, key: str) -> dict:
    return {**doc["all"][key], **doc.get("stocks", {}).get(symbol, {}).get(key, {})}


def _check_param(cap: Capability, p: Param, value: Any, where: str) -> Any:
    name = f"{cap.label}{where}: {p.label.lower()}"
    if p.kind == "time":
        try:
            h, m = str(value).split(":")
            assert len(h) == 2 and len(m) == 2 and 0 <= int(h) < 24 and 0 <= int(m) < 60
        except (ValueError, AssertionError):
            raise SettingsError(f"{name} must be a time such as 15:50.") from None
        return str(value)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise SettingsError(f"{name} must be a number.")
    if value != value or (p.min is not None and value < p.min) or (p.max is not None and value > p.max):
        raise SettingsError(f"{name} must be between {p.min:g} and {p.max:g}.")
    return value


def validate(doc: dict, mode: str = "test") -> dict:
    """Return a clean copy of `doc`, or raise SettingsError. `mode` is test, paper or live."""
    if not isinstance(doc, dict) or not isinstance(doc.get("all"), dict):
        raise SettingsError("Settings are incomplete.")
    doc = complete(doc)
    if unknown := set(doc["all"]) - set(BY_KEY):
        raise SettingsError(f"Unknown capability: {min(unknown)}.")
    clean: dict = {"all": {}, "stocks": {}}
    for cap in CAPABILITIES:
        given = doc["all"].get(cap.key)
        if not isinstance(given, dict) or not isinstance(given.get("enabled"), bool):
            raise SettingsError(f"{cap.label} is missing its checkbox.")
        clean["all"][cap.key] = {
            "enabled": given["enabled"],
            **{p.key: _check_param(cap, p, given.get(p.key, p.default), "") for p in cap.params},
        }
    stocks = doc.get("stocks") or {}
    if not isinstance(stocks, dict):
        raise SettingsError("The settings for single stocks are not valid.")
    for sym, caps in stocks.items():
        if sym not in STOCKS:
            raise SettingsError(f"{sym} is not one of the stocks that are traded.")
        if not isinstance(caps, dict):
            raise SettingsError(f"The settings for {sym} are not valid.")
        out = {}
        for key, given in caps.items():
            cap = BY_KEY.get(key)
            if cap is None:
                raise SettingsError(f"Unknown capability: {key}.")
            if key in ACCOUNT:
                raise SettingsError(f"{cap.label} counts all stocks together, so {sym} cannot have its own.")
            if not isinstance(given, dict):
                raise SettingsError(f"{cap.label} for {sym} is not valid.")
            o: dict = {}
            if "enabled" in given:
                if not isinstance(given["enabled"], bool):
                    raise SettingsError(f"{cap.label} for {sym} has an invalid checkbox.")
                o["enabled"] = given["enabled"]
            for p in cap.params:
                if p.key in given:
                    o[p.key] = _check_param(cap, p, given[p.key], f" for {sym}")
            # Kept even when it equals the value for all stocks: that value may change, and this choice stays
            if o:
                out[key] = o
        if out:
            clean["stocks"][sym] = out

    day = clean["all"]["trades_a_day"]
    if day["at_least"] > day["at_most"]:
        raise SettingsError("Trades a day: the lower number cannot be above the higher one.")
    if mode == "live" and day["enabled"] and day["at_least"]:
        raise SettingsError("With real money, no trade is made only to reach a number. Set trades a day to at least 0.")
    for sym in SYMBOLS:
        e = {c.key: effective(clean, sym, c.key) for c in CAPABILITIES}
        q = e["quiet_hours"]
        if parse_hhmm(q["lunch_from"]) >= parse_hhmm(q["lunch_to"]):
            raise SettingsError(f"Quiet hours for {sym}: lunch must end after it starts.")
        if not parse_hhmm("09:30") <= parse_hhmm(q["open_until"]) <= parse_hhmm("16:00"):
            raise SettingsError(f"Quiet hours for {sym}: the opening wait must end between 09:30 and 16:00.")
        if not parse_hhmm("10:00") <= parse_hhmm(e["close_eod"]["time"]) <= parse_hhmm("15:59"):
            raise SettingsError(f"Close before end of day for {sym} must be between 10:00 and 15:59.")
        if not e["stop_loss"]["enabled"] and e["trailing_stop"]["enabled"]:
            raise SettingsError(f"{sym}: the trailing stop moves the stop loss, so the stop loss must be on.")
        if not e["stop_loss"]["enabled"] and e["break_even_stop"]["enabled"]:
            raise SettingsError(f"{sym}: the break-even stop moves the stop loss. Turn it off too, or keep the stop loss on.")
        if e["partial_profit"]["enabled"] and not e["profit_target"]["enabled"]:
            raise SettingsError(f"{sym}: partial profit taking sells at the profit target, so the target must be on.")
        if mode == "live" and (not e["cost_filter"]["enabled"] or e["cost_filter"]["multiple"] < 1):
            raise SettingsError(f"{sym}: with real money, the expected move must at least pay for the trade. Set the cost filter to 1× or more.")
        if mode != "test" and e["extended_hours"]["enabled"]:
            raise SettingsError("Extended hours can only be used in Test until they have been tested separately.")
    return clean


def stop_loss_off(doc: dict) -> list[str]:
    return [s for s in SYMBOLS if not effective(doc, s, "stop_loss")["enabled"]]


def diff_settings(old: dict, new: dict) -> list[dict]:
    """Human-readable list of changes between two settings documents."""
    out = []

    def show(p: Param | None, v: Any) -> str:
        if p is None:
            return "on" if v else "off"
        return f"{v:g} {p.unit}".strip() if isinstance(v, int | float) else f"{v} {p.unit}".strip()

    for cap in CAPABILITIES:
        fields: list[tuple[str, Param | None]] = [("enabled", None), *((p.key, p) for p in cap.params)]
        for key, p in fields:
            a, b = old["all"][cap.key].get(key), new["all"][cap.key].get(key)
            if a != b:
                out.append({"capability": cap.label, "stock": None, "setting": p.label if p else "Checkbox",
                            "from": show(p, a), "to": show(p, b)})
            for sym in SYMBOLS:
                sa, sb = effective(old, sym, cap.key).get(key), effective(new, sym, cap.key).get(key)
                if sa != sb and (sa, sb) != (a, b):
                    out.append({"capability": cap.label, "stock": sym, "setting": p.label if p else "Checkbox",
                                "from": show(p, sa), "to": show(p, sb)})
    return out


def describe() -> list[dict]:
    """Capability metadata for the interface."""
    return [
        {"key": c.key, "group": c.group, "label": c.label, "default_on": c.default_on, "what": c.what,
         "warning": c.warning,
         "params": [{"key": p.key, "label": p.label, "kind": p.kind, "default": p.default, "unit": p.unit,
                     "min": p.min, "max": p.max, "step": p.step} for p in c.params]}
        for c in CAPABILITIES
    ]


class Rules:
    """Every setting that applies to one stock, flattened to attributes for the per-second loop.

    A trade keeps the Rules object it was opened with, so a settings change never alters an open trade.
    """

    __slots__ = ("symbol", "group", "active", "caps", "extra", "guide")

    def __init__(self, symbol: str, settings: dict, instructions: dict):
        ins = instructions[symbol]
        self.symbol = symbol
        self.group = STOCKS[symbol].group
        self.active = bool(ins.get("active", True))
        self.caps = {c.key: copy.deepcopy(effective(settings, symbol, c.key)) for c in CAPABILITIES}
        self.extra = dict(ins.get("rules") or {})
        self.guide = self.extra.get("guide", "QQQ")
        q = self.caps["quiet_hours"]
        q["_open_until"], q["_from"], q["_to"] = (parse_hhmm(q[k]) for k in ("open_until", "lunch_from", "lunch_to"))
        self.caps["close_eod"]["_at"] = parse_hhmm(self.caps["close_eod"]["time"])

    def on(self, key: str) -> bool:
        return self.caps[key]["enabled"]

    def get(self, key: str, param: str) -> Any:
        return self.caps[key][param]

    def loose(self) -> Rules:
        """The same rules, but with entry conditions that let many more moments through, in any market."""
        r = Rules.restore({**self.state(), "caps": copy.deepcopy(self.caps)})
        for (cap, param), value in LOOSE.items():
            r.caps[cap][param] = (max if param == "vwap_bps" else min)(r.caps[cap][param], value)
        r.caps["market_filter"]["enabled"] = False
        return r

    def state(self) -> dict[str, Any]:
        """Plain data for the restart journal."""
        return {k: getattr(self, k) for k in self.__slots__}

    @classmethod
    def restore(cls, state: dict[str, Any]) -> Rules:
        r = cls.__new__(cls)
        for k in cls.__slots__:
            setattr(r, k, state[k])
        return r


def quiet(rules: Rules, ny: int) -> str:
    """Which quiet hour `ny` (seconds since midnight in New York) falls in, or an empty string."""
    q = rules.caps["quiet_hours"]
    if ny < q["_open_until"]:
        return "quiet hours: market open"
    return "quiet hours: lunch" if q["_from"] <= ny < q["_to"] else ""


# Distances and times that are set for a usual stock, and by what of its own each stock stretches them. All other distances
# are multiples of what is normal for the stock already
STRETCHED = {("trailing_stop", "distance_bps"): "vol_2min_bps", ("pullback", "vwap_bps"): "vwap_dist_bps", ("time_limit", "seconds"): "vol_2min_bps"}
FURTHEST = 3.0  # × the setting, or a third of it


def stretch(rules: dict[str, Rules], settings: dict, profiles: dict[str, Profile]) -> dict[str, Rules]:
    """Fit what was set for all stocks to each of them, from what its days before today were like. A jumpy stock gets more room
    and less time. What was set for a single stock stays as it is."""
    for (cap, param), of in STRETCHED.items():
        own = {s: x for s in rules if (p := profiles.get(s)) and p.usable and (x := median(getattr(p, of))) > 0}
        if not own:
            continue
        usual, limits = median(own.values()), next(p for p in BY_KEY[cap].params if p.key == param)
        for s, x in own.items():
            if param not in settings.get("stocks", {}).get(s, {}).get(cap, {}):
                share = usual / x if param == "seconds" else x / usual
                value = rules[s].caps[cap][param] * min(FURTHEST, max(1 / FURTHEST, share))
                rules[s].caps[cap][param] = round(min(limits.max or value, max(limits.min or 0, value)), 2)
    return rules


def resolve_all(settings: dict, instructions: dict, profiles: dict[str, Profile] | None = None) -> dict[str, Rules]:
    """`profiles` say what was normal for each stock on the days before."""
    rules = {s: Rules(s, settings, instructions) for s in SYMBOLS}
    return stretch(rules, settings, profiles) if profiles else rules


def each_day(settings: dict, instructions: dict, profiles: dict[str, Profile]) -> list[dict]:
    """What the settings come to for each stock today, in hundredths of a percent and in seconds."""
    out = []
    for s, r in resolve_all(settings, instructions, profiles).items():
        if (p := profiles.get(s)) and p.usable:
            move = median(p.vol_2min_bps)
            stop = r.get("stop_loss", "vol_mult") * move
            out.append({"symbol": s, "move": round(move, 1), "stop": round(stop, 1), "target": round(stop * r.get("profit_target", "stop_mult"), 1), "even": round(stop * r.get("break_even_stop", "trigger_mult"), 1),
                        "trail": round(r.get("trailing_stop", "distance_bps"), 1), "near": round(r.get("pullback", "vwap_bps"), 1), "hold_s": round(r.get("time_limit", "seconds")),
                        "spread": round(median(p.spread_bps), 2), "widest": r.get("spread_filter", "max_bps")})
    return out
