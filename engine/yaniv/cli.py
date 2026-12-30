"""Command line: `yaniv serve`, data downloads, long tests and gates."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
import uuid
from datetime import date, timedelta
from pathlib import Path

from .clock import ny_today, previous_trading_day, trading_days
from .config import Config, load_dotenv
from .thresholds import GATE_UNSEEN_DAYS


def _open(cfg: Config):
    from .store import db
    from .store.files import R2, BarStore
    from .store.repo import Repo

    try:
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        sys.exit(f"DATA_DIR ({cfg.data_dir}) cannot be used: {e.strerror}.")
    repo = Repo(db.connect(cfg.db_url))
    repo.seed()
    remote = R2(cfg.r2_endpoint, cfg.r2_bucket, cfg.r2_key, cfg.r2_secret) if cfg.r2_endpoint and cfg.r2_bucket else None
    return repo, BarStore(cfg.data_dir, remote)


def _day(s: str) -> date:
    return date.fromisoformat(s)


def serve(a, cfg: Config) -> None:
    import uvicorn

    from .api.app import create_app
    from .api.auth import LOCAL
    from .diagnose import keep_log

    if cfg.no_login and a.host not in LOCAL:
        sys.exit("LOCAL_NO_LOGIN=1 works only on this computer. Remove it, or start without --host.")
    app = create_app(cfg)
    server = uvicorn.Server(uvicorn.Config(app, host=a.host, port=a.port, log_level="info", access_log=False, ws_ping_interval=20,
                                           ws_max_size=65536, limit_concurrency=1000))
    keep_log(cfg.data_dir)
    # Going to sleep must end with code 0. After a signal it would be 143, which the host takes for a crash and restarts.
    app.state.engine.on_idle = lambda: setattr(server, "should_exit", True)
    server.run()


def demo(a, cfg: Config) -> None:
    from .feed.synthetic import make_day
    from .jobs import refresh_profiles

    repo, store = _open(cfg)
    if a.days < 1:
        sys.exit("Ask for at least one day, for example --days 30.")
    end = previous_trading_day(ny_today())
    days = trading_days(end - timedelta(days=a.days * 2), end)[-a.days:]
    real = [d for d in store.days() if store.source(d) != "synthetic"]
    if real:
        sys.exit("This data folder already holds real prices. Use another DATA_DIR for made-up ones.")
    for n, d in enumerate(days, 1):
        if d not in store.days():
            for sym, rows in make_day(d).items():
                store.write(d, sym, rows, "synthetic")
        print(f"\rMaking up prices: day {n} of {len(days)}", end="", flush=True)
    refresh_profiles(repo, store)
    print("\nDone. These prices are invented: they show how the app works, not whether the strategy does.")


def download(a, cfg: Config) -> None:
    from .feed.alpaca import AlpacaHistory
    from .jobs import refresh_profiles

    if not cfg.has_alpaca:
        sys.exit("Set ALPACA_KEY_ID and ALPACA_SECRET_KEY first. A free practice account is enough.")
    repo, store = _open(cfg)
    if any(store.source(d) == "synthetic" for d in store.days()):
        sys.exit("This data folder holds made-up prices. Use another DATA_DIR for real ones.")
    end = a.end or previous_trading_day(ny_today())
    days = trading_days(a.start or end - timedelta(days=735), end)[::-1]  # newest first, so it is useful early
    t0 = time.time()

    def show(d, s, done, total, requests):
        per = (time.time() - t0) / done
        print(f"\r{d} {s:5} {done}/{total} stock-days, {requests:,} requests, about {per * (total - done) / 3600:.1f} hours left ", end="", flush=True)

    asyncio.run(AlpacaHistory(cfg.alpaca_key, cfg.alpaca_secret).download(store, days, today=ny_today(), extended=a.extended, on_done=show))
    print("\nRefreshing stock profiles")
    refresh_profiles(repo, store)


def refresh(a, cfg: Config) -> None:
    from . import jobs
    from .sources import fx

    repo, store = _open(cfg)

    async def go() -> None:
        day = previous_trading_day(ny_today())
        steps = (("calendar", lambda: jobs.refresh_calendar(repo, cfg.sec_user_agent, ny_today())),
                           ("companies", lambda: jobs.refresh_companies(repo, cfg, day)))
        if not cfg.sec_user_agent:
            print("calendar and companies: skipped, because SEC_USER_AGENT is not set")
            steps = ()
        for name, step in steps:
            try:
                await step()
                print(f"{name}: done")
            except Exception as e:
                print(f"{name}: {type(e).__name__}: {e}")
        try:
            repo.save_fx(await fx.usd_ils(day - timedelta(days=a.fx_days), day), "Bank of Israel")
            print("exchange rates: done")
        except Exception as e:
            print(f"exchange rates: {type(e).__name__}: {e}")

    asyncio.run(go())
    print("profiles:", jobs.refresh_profiles(repo, store) or "no prices stored yet")


def backtest(a, cfg: Config, gate: bool = False) -> None:
    """The phase 2 test. With `gate`, the result is recorded; the unseen days are used up a little each time."""
    from . import __version__, gates
    from .backtest import walkforward
    from .capabilities import settings_hash, trading_id
    from .store.db import weights as weights_table
    from .strategy.model import family

    repo, store = _open(cfg)
    days = [d for d in store.days() if (not a.start or d >= a.start) and (not a.end or d <= a.end)][5:]
    if not gate:
        # Leave the final unseen days alone while ideas are being tried
        days = days[:-GATE_UNSEEN_DAYS]
    if len(days) <= a.train:
        sys.exit(f"Not enough stored days: need more than {a.train + 5 + (0 if gate else GATE_UNSEEN_DAYS)}, have {len(store.days())}.")
    sv, settings = repo.settings()
    iv, ins = repo.instructions()
    unseen = days[-GATE_UNSEEN_DAYS:]
    if gate and (why := gates.look_refused(repo, unseen)):
        sys.exit(why)
    if not gate:
        repo.set("tuned_to", max(repo.get("tuned_to") or "", days[-1].isoformat()))
    tried = repo.get("combinations", [])
    # Another learning length, other days or other code is another try, just like another setting
    model = family(repo.active_weights()[0].table)
    key = settings_hash(trading_id(settings, ins), a.train, a.step, str(a.start), str(a.end), __version__, *([model] if model != "ridge" else []))
    if key not in tried:
        tried.append(key)
        repo.set("combinations", tried)
    fees = repo.fees()
    t0 = time.time()
    events = repo.events(days[0], days[-1])
    res = walkforward.walk_forward(store, days, settings, ins, fees, events, train=a.train, step=a.step, cash=a.money, model=model, progress=print)
    out = walkforward.evaluate_gate(res, fees, start_money=a.money, source=", ".join(sorted({store.source(d) for d in days})),
                                    combinations=len(tried), calendar=gates.calendar_gap(events, days[0], days[-1]))
    print(f"\n{len(res[1.0])} unseen days in {time.time() - t0:.0f} seconds. Weights were always fitted on earlier days only.")
    for label, s in (("All unseen days", out["all_unseen"]), ("Last 60 days", out["holdout"]), ("Last 60, double costs", out["holdout_doubled"])):
        print(f"  {label:22} {s['trades']:5} trades  net {s['net']:+10,.2f}  before costs {s['gross']:+10,.2f}  costs {s['cost']:9,.2f}")
    print()
    for c in out["checks"]:
        print(f"  {'PASS' if c['ok'] else 'FAIL'}  {c['name']}: {c['detail']}")
    if gate:
        setup = {"id": uuid.uuid4().hex[:12], "trading": trading_id(settings, ins), "settings_version": sv, "instructions_version": iv, "train_days": a.train, "model": model}
        if out["passed"]:
            print("\nFitting the final weights the same way, on the newest days")
            w, first, last = walkforward.final_weights(store, days, settings, ins, events, a.train, model)
        gates.record_past(repo, out, unseen, setup, "command line")
        repo.set("gate2_report", {k: v for k, v in out.items() if k != "checks"})
        if out["passed"]:
            v = repo.add_version(weights_table, w.table, "Made the way gate 2 tested, on the newest days", status="proposed", trained_from=first, trained_to=last,
                                 metrics={"kind": "fitted", "gate2": setup["id"], "train_days": a.train})
            repo.audit("command line", "weights proposed", {"version": v})
            print(f"\nGate 2 passed. Approve weights version {v} in the app before you start the mock trial.")
        else:
            print("\nGate 2 not passed. The design says to stop here rather than go live.")
    else:
        print("\nThis was a trial run on days before the final 60. Record the gate with: yaniv gate 2")
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1, default=str))


def gate(a, cfg: Config) -> None:
    from . import gates

    if a.number == 2:
        backtest(a, cfg, gate=True)
        return
    repo, store = _open(cfg)
    checks = {1: lambda: gates.check_data(store), 3: lambda: gates.check_drills(repo), 5: lambda: gates.check_small_live(repo)}
    if a.number not in checks:
        sys.exit("Gate 4 is checked in the app.")
    r = gates.record(repo, a.number, checks[a.number](), "command line")
    for c in r["checks"]:
        print(f"  {'PASS' if c['ok'] else 'FAIL'}  {c['name']}: {c['detail']}")


def retune_now(a, cfg: Config) -> None:
    from .retune import retune

    repo, store = _open(cfg)
    try:
        r = retune(repo, store, train_days=a.train, progress=print)
    except ValueError as e:
        sys.exit(str(e))
    print(r["note"], "Approve or reject it in the app." if r["better"] else "The current weights stay.")


def broker_check(a, cfg: Config) -> None:
    """Proves that sign-in and order messages work. In the practice system it places and cancels one order."""
    from .broker.tastytrade import TastyBroker, TastyClient
    from .model import EntryOrder

    if not cfg.has_broker:
        sys.exit("Set TASTY_CLIENT_SECRET, TASTY_REFRESH_TOKEN and TASTY_ACCOUNT first.")

    async def go() -> None:
        c = TastyClient(cfg.tasty_secret, cfg.tasty_refresh, sandbox=a.sandbox)
        b = TastyBroker(c, cfg.tasty_account, lambda s: (0.0, 0.0))
        await b.load()
        print(f"Signed in. Account value ${b.equity():,.2f}, {len(b.positions())} positions in the stocks.")
        d = await c.call("GET", "/api-quote-tokens")
        print(f"Price stream address received: {'yes' if d.get('dxlink-url') else 'no'}")
        order = EntryOrder(f"check{int(time.time())}", "AAPL", 1, 1, 1.00, 0.90, 1.50, int(time.time()))  # $1.00 cannot fill
        entry = b._order(b.trades.setdefault(order.trade_id, _probe(order)), "e", 1, True, limit=1.00)
        await c.call("POST", f"/accounts/{cfg.tasty_account}/orders/dry-run", json=entry)
        print("Order message accepted by the dry-run check. Nothing was sent to the market.")
        if a.sandbox:
            b.submit_entry(order)
            await b.settle()
            b.cancel_entry(order.trade_id)
            await b.settle()
            print("Practice order with a stop and a target:", [(e.kind, e.info) for e in b.drain()])
        await c.close()

    def _probe(o):
        from .broker.tastytrade import _Trade

        return _Trade(o.trade_id, o.symbol, o.side, o.qty, o.stop, o.target)

    asyncio.run(go())


def main() -> None:
    load_dotenv(Path(".env"))
    p = argparse.ArgumentParser(prog="yaniv", description="Trading engine for twenty large US stocks")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the engine and its API")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(fn=serve)

    s = sub.add_parser("demo", help="fill an empty data folder with made-up prices")
    s.add_argument("--days", type=int, default=30)
    s.set_defaults(fn=demo)

    s = sub.add_parser("download", help="download past prices from Alpaca's free plan")
    s.add_argument("--start", type=_day)
    s.add_argument("--end", type=_day)
    s.add_argument("--extended", action="store_true", help="include 8:00-9:30 and 16:00-18:00")
    s.set_defaults(fn=download)

    s = sub.add_parser("refresh", help="refresh the calendar, company results, exchange rates and profiles")
    s.add_argument("--fx-days", type=int, default=400)
    s.set_defaults(fn=refresh)

    def test_args(s) -> None:
        s.add_argument("--start", type=_day)
        s.add_argument("--end", type=_day)
        s.add_argument("--train", type=int, default=120, help="days to learn from before each stretch")
        s.add_argument("--step", type=int, default=20, help="days to trade before learning again")
        s.add_argument("--money", type=float, default=10_000)
        s.add_argument("--json", help="also write the full result to this file")

    s = sub.add_parser("backtest", help="walk-forward test, leaving the final 60 days untouched")
    test_args(s)
    s.set_defaults(fn=backtest)

    s = sub.add_parser("gate", help="check and record a gate (1, 2, 3 or 5)")
    s.add_argument("number", type=int, choices=[1, 2, 3, 5])
    test_args(s)
    s.set_defaults(fn=gate)

    s = sub.add_parser("retune", help="refit the signal weights and propose them if they win")
    s.add_argument("--train", type=int, default=120)
    s.set_defaults(fn=retune_now)

    s = sub.add_parser("broker-check", help="check the tastytrade connection and order format")
    s.add_argument("--sandbox", action="store_true", help="use the practice system")
    s.set_defaults(fn=broker_check)

    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    from sqlalchemy.exc import OperationalError

    try:
        a.fn(a, Config())
    except OperationalError:
        sys.exit("The database does not answer. Check DATABASE_URL, or leave it empty to use a file in DATA_DIR.")
    except OSError as e:
        sys.exit(f"{e.strerror or type(e).__name__}: {e.filename or 'check the network and DATA_DIR'}")


if __name__ == "__main__":
    main()
