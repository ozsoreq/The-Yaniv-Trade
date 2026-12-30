"""The twenty stocks: groups, starting settings, written instructions and company record.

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
    report_time: str = ""  # given with `next_report` when the company itself announced the day
    report_source: str = ""
    old_ciks: tuple[int, ...] = ()  # earlier companies under the same symbol, whose filings still count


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
            {"guide": "QQQ", "avoid_events": ["deliveries"], "never_fade": True},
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
            {"guide": "KBE", "avoid_events": ["fed", "bank_earnings"]},
            "Dec 2025", (130.9, 122.3, 145.7, 166.8, 168.2), 20.02, "2.4–3.1%", next_report=("2027-01-11", "2027-01-20"),
        ),
        # The second ten, chosen for how far they move against what a trade costs, and to spread over more industries.
        # Results come from the SEC (data.sec.gov), read on December 30, 2026.
        Stock(
            "AVGO", "Broadcom", "Chips", 1730168, ("breakout", "pullback"), 2.5, 1.3, 300, 75,
            "Orders for custom AI chips from a few large cloud companies, then its software business.",
            "Breakout and pullback when QQQ agrees. It often follows NVDA, and falls hard when a big customer cuts spending.",
            "NVDA is about to report, or news on chip export limits.",
            {"guide": "QQQ", "require_guide_agree": True, "avoid_reports_of": ["NVDA"], "avoid_events": ["export_limits"]},
            "Oct 2026", (33.2, 35.8, 51.6, 63.9, 106.5), 9.31, "9.0%", next_report=("2027-03-03", "2027-03-11"),
        ),
        Stock(
            "MU", "Micron", "Chips", 723125, ("breakout", "pullback"), 2.5, 1.5, 300, 50,
            "Memory chip prices. They rise and fall in long cycles, now driven by AI data centers.",
            "Breakout on heavy volume, half size, wide stop. It moves more than the other chip stocks.",
            "NVDA is about to report, or news on chip export limits.",
            {"guide": "QQQ", "breakout_min_volume": 1.5, "avoid_reports_of": ["NVDA"], "avoid_events": ["export_limits"]},
            "Aug 2026", (30.8, 15.5, 25.1, 37.4, 133.2), 74.33, "8.3%", next_report=("2027-03-17", "2027-03-31"),
        ),
        Stock(
            "ORCL", "Oracle", "Large platforms", 1341439, ("breakout", "pullback"), 2.5, 1.3, 300, 75,
            "Contracts for AI computing power, and how much it borrows to build data centers.",
            "Pullback on trending days, breakout when QQQ agrees. News on a single contract can move it a lot.",
            "MSFT or AMZN has just reported cloud results.",
            {"guide": "QQQ", "require_guide_agree": True, "avoid_reports_of": ["MSFT", "AMZN"]},
            "May 2026", (42.4, 50.0, 53.0, 57.4, 67.4), 5.83, "11.1%", next_report=("2027-03-08", "2027-03-16"),
        ),
        Stock(
            "NFLX", "Netflix", "Media", 1065280, ("pullback", "breakout"), 2.5, 1.2, 300, 75,
            "Subscriber demand, price increases, advertising sales and what it pays for content.",
            "Pullback first, breakout on heavy volume. After the 10-for-1 split of 2025 a cent weighs more, so small moves do not pay.",
            "News about buying another company.",
            {"guide": "QQQ", "breakout_min_volume": 1.5},
            "Dec 2025", (29.7, 31.6, 33.7, 39.0, 45.2), 2.53, "8.2%",
            next_report=("2027-01-21", "2027-01-21"), report_time="16:01", report_source="announced by the company",
        ),
        Stock(
            "COIN", "Coinbase", "Crypto and trading", 1679788, ("breakout",), 4.0, 1.6, 180, 50,
            "The price of bitcoin and how much crypto is traded. It also moves on new rules for crypto.",
            "Breakout only, half size, wide stop. Never bet against a strong move: bitcoin trades day and night and sets the pace.",
            "The spread widens, or volume is below normal.",
            {"guide": "QQQ", "min_volume_vs_normal": 1.0, "never_fade": True},
            "Dec 2025", (7.8, 3.2, 3.1, 6.6, 7.2), 4.45, "8.4%", next_report=("2027-02-10", "2027-02-18"),
        ),
        Stock(
            "HOOD", "Robinhood", "Crypto and trading", 1783879, ("breakout",), 3.0, 1.6, 180, 50,
            "How much small investors trade: stocks, options and crypto. It follows COIN and the market's mood.",
            "Breakout only, half size, wide stop. Best in the first two hours.",
            "COIN has just reported, or volume is below normal.",
            {"guide": "QQQ", "entry_window_minutes": 120, "min_volume_vs_normal": 1.0, "never_fade": True, "avoid_reports_of": ["COIN"]},
            "Dec 2025", (1.8, 1.4, 1.9, 3.0, 4.5), 2.05, "7.4%", "https://stocktools.ai/earnings", ("2027-01-26", "2027-02-16"),
        ),
        Stock(
            "LLY", "Eli Lilly", "Health", 59478, ("pullback", "breakout"), 4.0, 1.3, 300, 75,
            "Sales of its weight-loss and diabetes drugs, trial results and drug prices set by governments.",
            "Pullback toward VWAP, breakout only on heavy volume. Compare with SPY, not QQQ. Its spread is wide in dollars.",
            "Results of a large drug trial are expected.",
            {"guide": "SPY", "breakout_min_volume": 2.0},
            "Dec 2025", (28.3, 28.5, 34.1, 45.0, 65.2), 22.95, "8.7%", "https://stocktools.ai/earnings", ("2027-02-03", "2027-02-10"),
        ),
        Stock(
            "XOM", "Exxon Mobil", "Energy", 2115436, ("pullback", "breakout"), 2.0, 1.1, 300, 100,
            "The price of oil and gas. It can rise while technology stocks fall.",
            "Pullback on trending days, breakout on heavy volume. Compare with SPY, not QQQ.",
            "A meeting of the oil-producing countries. Enter it as an event.",
            {"guide": "SPY", "breakout_min_volume": 1.5},
            "Dec 2025", (276.7, 413.7, 344.6, 349.6, 332.2), 6.70, "", next_report=("2027-01-29", "2027-02-05"),
            old_ciks=(34088,),  # a new parent company took over the listing on July 1, 2026
        ),
        Stock(
            "WMT", "Walmart", "Retail", 104169, ("pullback", "snapback"), 2.0, 1.1, 300, 100,
            "How much Americans spend, tariffs and its online sales. A calm stock.",
            "Pullback and snap-back with tight stops. It moves little, so most signals will not cover their cost.",
            "Retail sales data, or AMZN has just reported.",
            {"guide": "SPY", "avoid_reports_of": ["AMZN"], "avoid_events": ["retail_sales"]},
            "Jan 2026", (572.8, 611.3, 648.1, 681.0, 713.2), 2.73, "5.3%", "https://stocktools.ai/earnings", ("2027-02-18", "2027-02-25"),
        ),
        Stock(
            "C", "Citigroup", "Banks", 831001, ("pullback", "snapback"), 2.0, 1.2, 300, 75,
            "Interest rates and the Fed, and how far its long reorganization has come.",
            "Pullback and snap-back. Compare with bank stocks, not QQQ. It often follows JPM.",
            "Fed days, and other large banks' reports.",
            {"guide": "KBE", "avoid_reports_of": ["JPM"], "avoid_events": ["fed", "bank_earnings"]},
            "Dec 2025", (71.9, 75.3, 78.1, 80.7, 85.2), 6.99, "", next_report=("2027-01-14", "2027-01-15"),
        ),
    ]
}

SYMBOLS: tuple[str, ...] = tuple(STOCKS)
ALL_SYMBOLS: tuple[str, ...] = SYMBOLS + GUIDES
# A day of prices counts once these are there. The others were added later, and join on the days that have them.
FIRST_SYMBOLS: tuple[str, ...] = SYMBOLS[:10]
NEEDED: frozenset[str] = frozenset(FIRST_SYMBOLS + GUIDES)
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
