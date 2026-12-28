"""The real-money adapter against a fake tastytrade that behaves like the documented one."""

import json
import re

import httpx
import pytest

from yaniv.broker.tastytrade import TERMINAL, TastyBroker, TastyClient
from yaniv.model import EntryOrder

A = "/accounts/5WT00000"


class FakeTasty:
    """Orders, contingent children, cancels and fills, kept in memory."""

    def __init__(self):
        self.orders, self.complex, self.next = {}, {}, 100
        self.log, self.silent = [], False
        self.positions = []

    def add(self, body, status, cid=None):
        self.next += 1
        o = {**body, "id": self.next, "status": status, "complex-order-id": cid}
        o["legs"] = [{**leg, "fills": []} for leg in body["legs"]]
        self.orders[self.next] = o
        return o

    def fill(self, tag, qty, price):
        o = next(o for o in reversed(self.orders.values()) if o["external-identifier"].endswith(tag))
        self.next += 1
        leg = o["legs"][0]
        leg["fills"].append({"fill-id": f"f{self.next}", "quantity": str(qty), "fill-price": str(price), "filled-at": "2027-01-11T15:04:22.000+00:00"})
        if sum(int(f["quantity"]) for f in leg["fills"]) >= leg["quantity"]:
            o["status"] = "Filled"
            if o["complex-order-id"]:
                for x in self.complex[o["complex-order-id"]]:
                    if x["status"] == "Contingent":
                        x["status"] = "Live"
                    elif x is not o and not tag.endswith("e") and x["status"] == "Live":
                        x["status"] = "Cancelled"  # one cancels the other
        return o

    def handle(self, req: httpx.Request) -> httpx.Response:
        path, m = req.url.path, req.method
        body = json.loads(req.content) if req.content else None
        self.log.append((m, path, body))
        if path == "/oauth/token":
            return httpx.Response(200, json={"access_token": "t", "expires_in": 900})
        assert req.headers["Authorization"] == "Bearer t"
        ok = lambda d: httpx.Response(200, json={"data": d})  # noqa: E731
        if m == "POST" and path == f"{A}/complex-orders":
            self.next += 1
            cid, trig = self.next, body.get("trigger-order")
            t = self.add(trig, "Live", cid) if trig else None
            kids = [self.add(o, "Contingent" if trig else "Live", cid) for o in body["orders"]]
            self.complex[cid] = ([t] if t else []) + kids
            if self.silent:
                raise httpx.ReadTimeout("lost")
            return ok({"complex-order": {"id": cid, "type": body["type"], "trigger-order": t, "orders": kids}})
        if m == "POST" and path == f"{A}/orders":
            return ok({"order": self.add(body, "Live")})
        if m == "GET" and path == f"{A}/orders/live":
            return ok({"items": list(self.orders.values())})
        if x := re.fullmatch(rf"{A}/orders/(\d+)", path):
            o = self.orders[int(x[1])]
            if m == "DELETE":
                if o["status"] in TERMINAL:
                    return httpx.Response(422, json={"error": {"message": "cannot cancel"}})
                o["status"] = "Cancelled"
            if m == "PUT":
                o["status"] = "Cancelled"
                o = self.add({**o, **body, "legs": [{k: v for k, v in o["legs"][0].items() if k != "fills"}]}, "Live", o["complex-order-id"])
                self.complex[o["complex-order-id"]].append(o)
            return ok(o)
        if x := re.fullmatch(rf"{A}/complex-orders/(\d+)", path):
            for o in self.complex[int(x[1])]:
                if o["status"] not in TERMINAL:
                    o["status"] = "Cancelled"
            return ok({})
        if path == f"{A}/balances":
            return ok({"net-liquidating-value": "10000.0"})
        if path == f"{A}/positions":
            return ok({"items": self.positions})
        raise AssertionError((m, path))

    def working(self):
        return {o["external-identifier"].rpartition("-")[2]: o["legs"][0]["quantity"] for o in self.orders.values() if o["status"] == "Live"}


@pytest.fixture
def fake():
    return FakeTasty()


def broker_for(fake):
    c = TastyClient("s", "r", transport=httpx.MockTransport(fake.handle))
    return TastyBroker(c, "5WT00000", lambda s: (141.82, 141.83), cancel_wait_s=0.5)


@pytest.fixture
def broker(fake):
    return broker_for(fake)


ORDER = EntryOrder("abc123", "NVDA", 1, 17, 141.85, 141.60, 142.20, 0)


async def push(fake, broker, o):
    broker.on_order(json.loads(json.dumps(o)))
    await broker.settle()


async def test_entry_carries_stop_and_target(fake, broker):
    broker.submit_entry(ORDER)
    await broker.settle()
    body = fake.log[-1][2]
    assert body["type"] == "OTOCO"
    e = body["trigger-order"]
    assert (e["order-type"], e["price"], e["price-effect"], e["external-identifier"]) == ("Limit", "141.85", "Debit", "abc123-e")
    assert e["legs"] == [{"instrument-type": "Equity", "symbol": "NVDA", "quantity": 17, "action": "Buy to Open"}]
    target, stop = body["orders"]
    assert (target["price"], target["price-effect"], target["legs"][0]["action"]) == ("142.20", "Credit", "Sell to Close")
    assert (stop["order-type"], stop["stop-trigger"]) == ("Stop", "141.60")
    assert stop["advanced-instructions"] == {"strict-position-effect-validation": True}
    assert [x.kind for x in broker.drain()] == ["ack"]


async def test_fills_are_counted_once(fake, broker):
    broker.submit_entry(ORDER)
    await broker.settle()
    o = fake.fill("-e", 17, 141.84)
    await push(fake, broker, o)
    await push(fake, broker, o)
    ev = broker.drain()
    assert [(e.kind, e.qty) for e in ev if e.kind == "fill"] == [("fill", 17)]
    assert broker.trades["abc123"].protected


async def test_partial_fill_gets_its_own_stop(fake, broker):
    """Attached orders never start working after a partial fill, so new ones must be placed."""
    broker.submit_entry(ORDER)
    await broker.settle()
    await push(fake, broker, fake.fill("-e", 5, 141.84))
    broker.cancel_entry("abc123")
    await broker.settle()
    assert fake.working() == {"t": 5, "s": 5}
    assert [e.info for e in broker.drain() if e.kind == "done"] == ["cancelled"]


async def test_exit_cancels_the_stop_before_selling(fake, broker):
    broker.submit_entry(ORDER)
    await broker.settle()
    await push(fake, broker, fake.fill("-e", 17, 141.84))
    broker.exit_market("abc123", 17)
    await broker.settle()
    assert fake.working() == {"x1": 17}
    last = fake.log[-1]
    assert last[0] == "POST" and last[2]["order-type"] == "Market" and last[2]["legs"][0]["action"] == "Sell to Close"


async def test_exit_after_the_stop_already_filled_sells_nothing(fake, broker):
    broker.submit_entry(ORDER)
    await broker.settle()
    await push(fake, broker, fake.fill("-e", 17, 141.84))
    fake.fill("-s", 17, 141.58)  # fills before we hear about it
    broker.exit_market("abc123", 17)
    await broker.settle()
    assert not fake.working()
    assert [(e.leg, e.qty) for e in broker.drain() if e.kind == "fill"] == [("entry", 17), ("stop", 17)]


async def test_partial_exit_keeps_the_rest_protected(fake, broker):
    broker.submit_entry(ORDER)
    await broker.settle()
    await push(fake, broker, fake.fill("-e", 17, 141.84))
    broker.exit_market("abc123", 8)
    await broker.settle()
    assert fake.working() == {"x1": 8, "t": 9, "s": 9}


async def test_lost_reply_is_looked_up_not_resent(fake, broker):
    fake.silent = True
    broker.submit_entry(ORDER)
    await broker.settle()
    assert [e.kind for e in broker.drain()] == ["error"]
    fake.fill("-e", 17, 141.84)
    broker.lookup("abc123")
    await broker.settle()
    ev = broker.drain()
    assert [(e.kind, e.info or e.leg) for e in ev] == [("fill", "entry"), ("done", "filled"), ("lookup", "found")]
    assert sum(1 for m, p, _ in fake.log if m == "POST" and "orders" in p) == 1


async def test_moving_the_stop(fake, broker):
    broker.submit_entry(ORDER)
    await broker.settle()
    await push(fake, broker, fake.fill("-e", 17, 141.84))
    broker.amend_stop("abc123", 141.90)
    await broker.settle()
    live = [o for o in fake.orders.values() if o["status"] == "Live" and o["external-identifier"].endswith("-s")]
    assert [o["stop-trigger"] for o in live] == ["141.90"]
    broker.exit_market("abc123", 17)
    await broker.settle()
    assert fake.working() == {"x1": 17}


async def test_restart_reads_the_broker_and_leaves_foreign_shares_alone(fake, broker):
    broker.submit_entry(ORDER)
    await broker.settle()
    fake.fill("-e", 17, 141.84)
    pos = {"instrument-type": "Equity", "quantity-direction": "Long", "average-open-price": "141.84"}
    fake.positions = [{**pos, "symbol": "NVDA", "quantity": "17"}, {**pos, "symbol": "AAPL", "quantity": "40"},
                      {**pos, "symbol": "VTI", "quantity": "9"}]
    fresh = broker_for(fake)
    await fresh.load()
    got = {p.symbol: (p.trade_id, p.qty, p.stop) for p in fresh.positions()}
    assert got == {"NVDA": ("abc123", 17, 141.60), "AAPL": (None, 40, None)}
    assert fresh.equity() == 10000.0


async def test_refusal_is_reported(fake, broker):
    fake.handle_orig = fake.handle

    def refuse(req):
        if req.url.path.endswith("complex-orders"):
            return httpx.Response(422, json={"error": {"message": "Order rejected", "errors": [{"message": "margin check failed"}]}})
        return fake.handle_orig(req)

    broker.c.http = httpx.AsyncClient(base_url="https://x", transport=httpx.MockTransport(refuse))
    broker.submit_entry(ORDER)
    await broker.settle()
    ev = broker.drain()
    assert ev[0].kind == "reject" and "margin check failed" in ev[0].info
