"""Numbers for the Results screen, and the trade export with shekel values."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable
from typing import Any

from .clock import ny_datetime
from .store.repo import Repo


def breakdown(trades: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Profit after costs by stock, setup and hour of day."""
    out: dict[str, dict[str, list[dict]]] = {"stock": {}, "setup": {}, "hour": {}}
    for t in trades:
        for dim, key in (("stock", t["symbol"]), ("setup", t["setup"]), ("hour", ny_datetime(t["entry_ts"]).strftime("%H:00"))):
            out[dim].setdefault(key, []).append(t)
    return {dim: [{"key": k, "trades": len(v), "net": round(sum(t["net"] for t in v), 2), "cost": round(sum(t["cost"] for t in v), 2),
                   "win_rate": sum(t["net"] > 0 for t in v) / len(v)} for k, v in sorted(m.items())] for dim, m in out.items()}


def by_version(trades: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Results per settings version, to see whether a change helped."""
    m: dict[int, list[dict]] = {}
    for t in trades:
        m.setdefault(t["settings_version"], []).append(t)
    return [{"version": v, "trades": len(ts), "net": round(sum(t["net"] for t in ts), 2),
             "per_trade": round(sum(t["net"] for t in ts) / len(ts), 3)} for v, ts in sorted(m.items())]


def export_csv(repo: Repo, trades: list[dict[str, Any]], mode: str) -> str:
    """Every trade with dollar and shekel values. A sale and a purchase use the rate of their own date."""
    f = io.StringIO()
    w = csv.writer(f)
    w.writerow(["trade_id", "mode", "stock", "side", "shares", "opened_new_york", "closed_new_york", "open_price_usd", "close_price_usd",
                "open_value_usd", "close_value_usd", "fees_usd", "profit_usd", "rate_date", "ils_per_usd", "open_value_ils",
                "close_value_ils", "fees_ils", "profit_ils"])
    for t in trades:
        opened, closed = ny_datetime(t["entry_ts"]), ny_datetime(t["exit_ts"])
        open_usd, close_usd = t["entry_price"] * t["qty"], t["exit_price"] * t["qty"]
        fees = sum(t["costs"][k] for k in ("commission", "clearing", "regulatory"))
        rate = repo.fx(closed.date())
        ils = [""] * 6
        if rate:
            day, x = rate
            ils = [day.isoformat(), f"{x:.4f}", *(f"{v * x:.2f}" for v in (open_usd, close_usd, fees, t["net"]))]
        w.writerow([t["id"], "mock" if mode == "paper" else mode, t["symbol"], t["side"], t["qty"], opened.strftime("%Y-%m-%d %H:%M:%S"), closed.strftime("%Y-%m-%d %H:%M:%S"),
                    f"{t['entry_price']:.4f}", f"{t['exit_price']:.4f}", f"{open_usd:.2f}", f"{close_usd:.2f}", f"{fees:.4f}", f"{t['net']:.2f}", *ils])
    return f.getvalue()
