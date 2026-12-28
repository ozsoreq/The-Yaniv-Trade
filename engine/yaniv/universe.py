"""The ten stocks: groups, starting settings, written instructions and company record.

These are the design document's starting values. Once the engine has run, the live copies are
versioned in Postgres (`stock_instructions`, `capabilities`, `stock_fundamentals`).
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Index and sector funds that are read but never traded.
GUIDES = ("QQQ", "SPY", "KBE")


@dataclass(frozen=True)
class Stock:
    symbol: str
    name: str
    group: str
    cik: int
    # Starting settings
    setups: tuple[str, ...]
    max_spread_bps: float
    stop_mult: float
    max_hold_s: int
    size_pct: float
    # Written instructions
    moves_it: str
    how: str
    stay_out: str
    # Structured form of the same instructions, see `strategy.rules`
    rules: dict = field(default_factory=dict)
    # Company record
    year_ends: str = ""
    revenue_bn: tuple[float, ...] = ()
    eps: float = 0.0
    earnings_move: str = ""
    earnings_source: str = "https://proea.app/en/tools/earnings-move-tracker"
    # Estimated window for the next report as (start, end), ISO dates. Unconfirmed.
    next_report: tuple[str, str] = ("", "")


STOCKS: dict[str, Stock] = {
    s.symbol: s
    for s in [
        Stock(
            "NVDA", "NVIDIA", "Chips", 1045810, ("breakout", "pullback"), 1.5, 1.2, 300, 100,
            "AI chip demand. Data centers were about 93% of revenue last quarter.",
            "Our main breakout stock. Require QQQ to agree with the direction.",
            "News on chip export limits, or a big customer is reporting.",
            {"guide": "QQQ", "require_guide_agree": True,
             "avoid_reports_of": ["MSFT", "GOOGL", "AMZN", "META"], "avoid_events": ["export_limits"]},
            "Jan 2026", (26.9, 27.0, 60.9, 130.5, 215.9), 4.90, "4.4%", next_report=("2027-02-22", "2027-02-28"),
        ),
        Stock(
            "AMD", "Advanced Micro Devices", "Chips", 2488, ("breakout", "pullback"), 2.5, 1.4, 180, 75,
            "Its own AI chip sales, plus whatever NVDA does.",
            "Breakout only if NVDA moves the same way within 30 seconds.",
            "NVDA is about to report.",
            {"guide": "QQQ", "breakout_needs_peer": "NVDA", "avoid_reports_of": ["NVDA"]},
            "Dec 2025", (16.4, 23.6, 22.7, 25.8, 34.6), 2.65, "6.7%",
            "https://www.benzinga.com/markets/tech/26/08/60872788/amd-options-price-9-percent-earnings-move-history",
            ("2027-02-01", "2027-02-10"),
        ),
        Stock(
            "TSLA", "Tesla", "High volatility", 1318605, ("breakout",), 2.0, 1.5, 180, 50,
            "News, Elon Musk's statements, delivery counts.",
            "Breakout only, half size, wide stop. Never bet against a strong move.",
            "Quarterly deliveries, due in the first days of January.",
            {"guide": "QQQ", "avoid_events": ["deliveries"]},
            "Dec 2025", (53.8, 81.5, 96.8, 97.7, 94.8), 1.08, "4.8%", next_report=("2027-01-20", "2027-01-31"),
        ),
        Stock(
            "PLTR", "Palantir", "High volatility", 1321655, ("breakout",), 3.0, 1.6, 180, 50,
            "Investor mood and government contracts.",
            "Breakout in the first two hours, half size.",
            "The spread widens, or volume is below normal.",
            {"guide": "QQQ", "entry_window_minutes": 120, "min_volume_vs_normal": 1.0},
            "Dec 2025", (1.5, 1.9, 2.2, 2.9, 4.5), 0.63, "11.2%", next_report=("2027-02-01", "2027-02-10"),
        ),
        Stock(
            "AAPL", "Apple", "Large platforms", 320193, ("pullback", "snapback"), 1.0, 1.1, 300, 100,
            "Slow and steady; follows the index.",
            "Pullback and snap-back with tight stops. Skip breakouts.",
            "Product launch events.",
            {"guide": "QQQ", "avoid_events": ["product_launch"]},
            "Sep 2026", (394.3, 383.3, 391.0, 416.2, 478.8), 8.98, "1.6%", next_report=("2027-01-25", "2027-01-31"),
        ),
        Stock(
            "MSFT", "Microsoft", "Large platforms", 789019, ("pullback", "snapback"), 1.5, 1.1, 300, 100,
            "Azure cloud growth; follows the index.",
            "Pullback toward VWAP on trending days.",
            "AMZN or GOOGL has just reported cloud results.",
            {"guide": "QQQ", "avoid_reports_of": ["AMZN", "GOOGL"]},
            "Jun 2026", (198.3, 211.9, 245.1, 281.7, 331.8), 17.95, "3.9%", next_report=("2027-01-25", "2027-01-31"),
        ),
        Stock(
            "GOOGL", "Alphabet", "Large platforms", 1652044, ("pullback", "breakout"), 1.5, 1.2, 300, 100,
            "Advertising, cloud growth, court rulings on competition.",
            "Pullback first, breakout on heavy volume. Trade GOOGL only, never GOOG.",
            "A court ruling is expected.",
            {"guide": "QQQ", "breakout_min_volume": 2.0, "avoid_events": ["court_ruling"]},
            "Dec 2025", (257.6, 282.8, 307.4, 350.0, 402.8), 10.80, "6.1%", next_report=("2027-02-01", "2027-02-10"),
        ),
        Stock(
            "AMZN", "Amazon", "Large platforms", 1018724, ("pullback",), 1.5, 1.2, 300, 100,
            "AWS cloud growth and consumer spending.",
            "Pullback on trending days.",
            "Retail sales data, or MSFT has just reported.",
            {"guide": "QQQ", "avoid_reports_of": ["MSFT"], "avoid_events": ["retail_sales"]},
            "Dec 2025", (469.8, 514.0, 574.8, 638.0, 716.9), 7.17, "5.9%", next_report=("2027-02-01", "2027-02-10"),
        ),
        Stock(
            "META", "Meta Platforms", "Large platforms", 1326801, ("breakout", "pullback"), 2.5, 1.3, 300, 75,
            "Advertising sales and AI spending.",
            "Breakout and pullback at 75% size. Its spread is wider in dollars.",
            "A stock split or share-class change takes effect.",
            {"guide": "QQQ", "avoid_events": ["split"]},
            "Dec 2025", (117.9, 116.6, 134.9, 164.5, 201.0), 23.49, "10.9%",
            "https://proflexfinance.com/insights/mag-7-earnings-moves", ("2027-01-25", "2027-01-31"),
        ),
        Stock(
            "JPM", "JPMorgan Chase", "Banks", 19617, ("pullback", "snapback"), 2.0, 1.1, 300, 75,
            "Interest rates and the Fed.",
            "Pullback and snap-back. Compare with bank stocks, not QQQ.",
            "Fed days, and other large banks' reports.",
            {"guide": "KBE", "avoid_events": ["fed", "bank_earnings"], "avoid_event_days": ["fed", "bank_earnings"]},
            "Dec 2025", (130.9, 122.3, 145.7, 166.8, 168.2), 20.02, "2.4–3.1%", next_report=("2027-01-11", "2027-01-20"),
        ),
    ]
}

SYMBOLS: tuple[str, ...] = tuple(STOCKS)
ALL_SYMBOLS: tuple[str, ...] = SYMBOLS + GUIDES
SETUPS = ("breakout", "pullback", "snapback")
SETUP_LABELS = {"breakout": "Breakout", "pullback": "Pullback", "snapback": "Snap-back"}


def default_instructions() -> dict:
    """The first version of `stock_instructions`."""
    return {
        s.symbol: {
            "active": True,
            "moves_it": s.moves_it,
            "how": s.how,
            "stay_out": s.stay_out,
            "notes": "",
            "rules": dict(s.rules),
        }
        for s in STOCKS.values()
    }
