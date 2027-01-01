"""The engine on a made-up market whose clock can be moved, to try the screens of the day and the night strategy.

    python tests/plays_server.py <port> [<port of the web app> [<pretend money>]]

GET /_to?day=2026-12-14&clock=15:51 moves the clock to a time in New York. The week starts on Monday, December 14.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import time
from datetime import date, datetime
from pathlib import Path

import uvicorn
from plays_market import LEARNED, read_charts, ready, small

from yaniv.api import plays as screens
from yaniv.api.app import create_app
from yaniv.clock import NY
from yaniv.config import Config
from yaniv.feed.delayed import DELAY_S
from yaniv.plays import chart_mock, runner


def main() -> None:
    port, web = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "3000"
    for x in (screens, chart_mock, runner):
        x.MONEY = float(sys.argv[3]) if len(sys.argv) > 3 else 10_000.0  # more than usual, so that the small market has many trades
    root = Path(tempfile.mkdtemp())
    m = small()
    shutil.copytree(ready(m, LEARNED), root / "plays")
    read_charts(m, root / "charts", date(2026, 9, 1), LEARNED)
    clock = [0.0, 0.0]  # a moment, and when it was set

    def to(day: str, hour: str) -> None:
        clock[:] = datetime.strptime(f"{day} {hour}", "%Y-%m-%d %H:%M").replace(tzinfo=NY).timestamp() + DELAY_S, time.time()

    to("2026-12-14", "11:20")
    cfg = Config(data_dir=root, no_login=True, alpaca_key="k", alpaca_secret="s", tasty_secret="", tasty_refresh="", tasty_account="", auto_stop=False, ui_origin=f"http://localhost:{web}")
    app = create_app(cfg, now=lambda: clock[0] + time.time() - clock[1])
    e = app.state.engine
    e.plays.alpaca = m.alpaca(e.now)
    e.nightly.alpaca = e.chart_study.alpaca = None  # they learned before
    e.charts.alpaca = e.charts.bars.alpaca = m.alpaca(e.now)
    e.charts.bars.markets = m.markets
    app.state.repo.set("jobs_after_close", "2999-01-01")

    @app.get("/_to")
    def move(day: str, clock: str) -> dict:
        to(day, clock)  # the engine trades on prices of this moment, which is some minutes ago
        e.plays._read_at = -1e9
        return {"ok": True}

    uvicorn.run(app, port=int(port), log_level="warning")


if __name__ == "__main__":
    main()
