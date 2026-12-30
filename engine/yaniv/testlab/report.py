"""The log of a test: what the engine saw, decided and did, and what the price did afterwards.

The worker writes one line per event. `text` turns them into a single file that a person or an assistant can read
to find out what to improve. It holds no keys and nothing about the account.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..clock import ny_datetime

AFTER_S = (60, 180, 300)  # how the price moved this long after a decision or an exit
KEPT = ("decision", "trade", "note", "drill", "order")

Mid = Callable[[str, int], float | None]

ABOUT = """Everything below comes from one test with pretend money. Times are New York time.
Moves are in bps (hundredths of a percent), before costs. They are positive when the price went the way of the signal,
or of the trade. "After" columns use later prices, which the engine did not know when it decided."""


def path(root: str | Path, run_id: str) -> Path:
    return Path(root) / "test_logs" / f"{run_id}.jsonl"


def with_hindsight(kind: str, r: dict[str, Any], mid: Mid) -> dict[str, Any]:
    """Add what the price did later, once the day is over."""
    if kind == "decision":
        ts, side = r["ts"], 1 if r["decision"]["side"] == "long" else -1
    elif kind == "trade":
        ts, side = r["exit_ts"], 1 if r["side"] == "long" else -1
    else:
        return r
    sym, base = r["symbol"], mid(r["symbol"], ts)

    def move(p: float | None, since: float | None) -> float | None:
        return round(side * (p / since - 1) * 1e4, 1) if p and since else None

    out = {**r, "after": [move(mid(sym, ts + s), base) for s in AFTER_S]}
    if kind == "trade":
        held = [m for t in range(r["entry_ts"], ts + 1) if (m := move(mid(sym, t), r["entry_price"])) is not None]
        out["best"], out["worst"] = (max(held), min(held)) if held else (None, None)
    return out


def _time(ts: float) -> str:
    return f"{ny_datetime(ts):%Y-%m-%d %H:%M:%S}"


def _csv(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "None.\n"
    out = io.StringIO()
    w = csv.DictWriter(out, list(dict.fromkeys(k for r in rows for k in r)), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return out.getvalue()


def _after(r: dict[str, Any]) -> dict[str, Any]:
    return {f"after_{s // 60}min": x for s, x in zip(AFTER_S, r.get("after") or [None] * len(AFTER_S), strict=True)}


def _decision(e: dict[str, Any]) -> dict[str, Any]:
    r, d = e["r"], e["r"]["decision"]
    return {"time": _time(r["ts"]), "stock": r["symbol"], "setup": d["setup"], "side": d["side"], "action": d["action"], "shares": d["shares"],
            "why": d["why"] if d["action"] == "SKIP" else "", "signal": d["signal"], "expected": d["expected_move_bps"], "cost": d["cost_bps"], **_after(r),
            "spread": r["quote"]["spread_bps"], "market": r["context"]["market_mode"], **r["signals"], "trade": r["trade_id"] or ""}


def _trade(t: dict[str, Any]) -> dict[str, Any]:
    return {"trade": t["id"], "stock": t["symbol"], "side": t["side"], "setup": t["setup"], "shares": t["qty"], "entry": _time(t["entry_ts"]),
            "exit": _time(t["exit_ts"]), "held_s": t["exit_ts"] - t["entry_ts"], "entry_price": t["entry_price"], "exit_price": t["exit_price"],
            "stop": t["stop"], "target": t["target"], "exit_reason": t["exit_reason"], "gross_usd": t["gross"], "cost_usd": t["cost"], "net_usd": t["net"],
            "expected": t["expected_bps"], "assumed_cost": t["cost_bps"], "only_for_the_number": t.get("pace", False), "best_while_held": t.get("best"), "worst_while_held": t.get("worst"),
            **_after(t), **t["signals"]}


def _part(part: dict[str, Any], events: list[dict[str, Any]], had_log: bool) -> str:
    seen = {e["r"]["id"]: e["r"] for e in events if e["kind"] == "trade"}
    trades = [seen.get(t["id"], t) for t in part.get("trades", [])]
    practice = [t for i, t in seen.items() if t["setup"] == "practice"]
    other = [{"time": _time(e["r"]["ts"]) if e["r"].get("ts") else "", "kind": e["kind"], "stock": e["r"].get("symbol", ""),
              "text": e["r"].get("text") or e["r"].get("status", "")} for e in events if e["kind"] in ("note", "drill", "order")]
    out = ["### Summary\n" + json.dumps(part.get("summary"), indent=1),
           "### Days\n" + _csv(part.get("days", [])),
           "### Trades\n" + _csv([_trade(t) for t in trades])]
    if practice:
        out.append("### Trades of practice emergencies, not counted above\n" + _csv([_trade(t) for t in practice]))
    out.append("### Skipped signals, counted by reason\n" + _csv(part.get("skipped", [])))
    if had_log:
        out += ["### Every decision, taken or skipped\n" + _csv([_decision(e) for e in events if e["kind"] == "decision"]),
                "### Other events\n" + _csv(other)]
    return "\n".join(out)


def text(run: dict[str, Any], root: str | Path) -> str:
    c, res = run["config"], run["result"] or {}
    f = path(root, run["id"])
    events = [json.loads(line) for line in f.read_text().splitlines()] if f.exists() else []
    facts = {"test": run["id"], "name": run["label"], "kind": run["kind"], "status": run["status"], "error": res.get("error"),
             "prices": {"synthetic": "MADE UP, they say nothing about real markets", "alpaca": "real, from Alpaca"}.get(run["source"], run["source"]),
             "days": c["days"], "stocks": c["symbols"], "start_money": c["start_money"], "cost_multiplier": c["stress"],
             "setup": {v.get("label", "used"): f"{v['risk_mode']} risk, training {v['training']}" if v.get("risk_mode") else "custom" for v in c.get("variants") or [c]},
             "weights": f"version {c['weights_version']}, {'set by hand' if c['weights_kind'] == 'starting' else c['weights_kind']}",
             "weights_saw_these_days": c["seen_in_tuning"]}
    out = ["# Test log", ABOUT, "## Test\n" + json.dumps(facts, indent=1)]
    if not f.exists():
        out.append("This test ran before logs were kept, so its single decisions are missing. Run it again to get them.")
    if variants := res.get("variants"):
        for i, v in enumerate(variants):
            out.append(f"## Setup: {v['label']}\n" + _part(v, [e for e in events if e.get("setup") == i], f.exists()))
    else:
        out.append("## Results\n" + _part(res, events, f.exists()))
    settings = [(v["label"], v["settings"]) for v in c.get("variants") or []] or [("used", c["settings"])]
    out += [f"## Settings: {label}\n" + json.dumps(s) for label, s in settings]
    out.append("## Fees and prices of services\n" + json.dumps(c["fees"]))
    return "\n\n".join(out) + "\n"
