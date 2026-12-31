"""Stops (log-only): firing, the keep-one quantity, saving, the endpoints, and that no order is ever sent."""

import asyncio
import base64
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import relay
import stops

SECRET = base64.b64encode(bytes(range(32))).decode()
TOKEN = "t" * 32
HELD = {"m1": {"side": "YES", "qty": 200.0, "cost": 168.0}}


def md(bid, offer=0.99, qty=500, state="MARKET_STATE_OPEN"):
    return {"marketSlug": "m1", "state": state, "bids": [{"px": {"value": str(bid)}, "qty": str(qty)}] if bid else [],
            "offers": [{"px": {"value": str(offer)}, "qty": str(qty)}]}


class BookTests(unittest.TestCase):
    def test_no_side_sells_into_the_yes_offers(self):
        self.assertEqual(stops.best_first(md(0.30, 0.40), "NO")[0][0], 0.6)
        self.assertEqual(stops.best_first(md(0.30, 0.40), "YES")[0][0], 0.3)

    def test_walk_reports_what_the_book_takes(self):
        sold, got, avg = stops.walk([(0.5, 10), (0.4, 5)], 20, 0.0)
        self.assertEqual((sold, round(got, 2), round(avg, 4)), (15, 7.0, round(7 / 15, 4)))


class JudgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.held = dict(HELD)

    async def positions(self):
        return self.held

    def make(self, hold=0.0, path=None):
        s = stops.Stops(path, hold)
        s.set("m1", "YES", 0.45, 0.0)
        return s

    async def test_above_the_stop_nothing_happens(self):
        s = self.make(); s.take("m1", md(0.46)); await s.judge("m1", self.positions)
        self.assertEqual(s.items["m1"]["state"], "armed")

    async def test_fires_and_keeps_one(self):
        s = self.make(); s.take("m1", md(0.41)); await s.judge("m1", self.positions)
        f = s.items["m1"]["fired"]
        self.assertEqual((s.items["m1"]["state"], f["qty"], f["kept"], f["avg"], f["test"]), ("fired", 199.0, 1.0, 0.41, True))
        self.assertAlmostEqual(f["paid"], 168 * 199 / 200, places=2)

    async def test_must_stay_low_for_the_hold(self):
        s = self.make(hold=0.05)
        s.take("m1", md(0.41)); await s.judge("m1", self.positions)
        s.take("m1", md(0.50)); await s.judge("m1", self.positions)   # came back: the count starts over
        s.take("m1", md(0.41)); await s.judge("m1", self.positions)
        self.assertEqual(s.items["m1"]["state"], "armed")
        await asyncio.sleep(0.06); await s.judge("m1", self.positions)
        self.assertEqual(s.items["m1"]["state"], "fired")

    async def test_closed_market_does_not_fire_and_no_bids_does(self):
        s = self.make(); s.take("m1", md(0.01, state="MARKET_STATE_SUSPENDED")); await s.judge("m1", self.positions)
        self.assertEqual(s.items["m1"]["state"], "armed")
        s.take("m1", md(0)); await s.judge("m1", self.positions)
        self.assertEqual((s.items["m1"]["state"], s.items["m1"]["fired"]["sold"]), ("fired", 0))

    async def test_unconfirmed_position_waits_and_gone_position_drops(self):
        s = self.make(); s.take("m1", md(0.41))
        async def fail():
            return None
        await s.judge("m1", fail)
        self.assertEqual(s.items["m1"]["state"], "armed")
        self.held = {}
        await s.judge("m1", self.positions)
        self.assertEqual(s.items, {})

    async def test_saved_and_read_back(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "stops.json")
            self.make(path=path)
            s = stops.Stops(path); s.load()
            self.assertEqual((s.armed(), s.durable), (["m1"], True))
            s.remove("m1")
            t = stops.Stops(path); t.load()
            self.assertEqual(t.items, {})


class EndpointTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bid, self.sent, self.held = 0.57, [], {"m1": {"netPositionDecimal": "200", "cost": {"value": "168"}}}

        async def positions(request):
            return web.json_response({"positions": self.held, "balances": []})

        async def book(request):
            return web.json_response({"marketData": md(self.bid)})

        async def orders(request):
            self.sent.append(1)
            return web.json_response({})

        up = web.Application()
        up.router.add_post("/v1/orders", orders)
        up.router.add_get("/gw/markets/{slug}/book", book)
        up.router.add_route("GET", "/{t:.*}", positions)
        self.up = TestServer(up); await self.up.start_server()
        base = str(self.up.make_url("")).rstrip("/")
        env = {"PM_KEY_ID": "kid", "PM_SECRET": SECRET, "RELAY_TOKEN": TOKEN, "PUBLIC_TOKEN": "p" * 32, "PM_API_BASE": base,
               "GATEWAY_BASE": base + "/gw", "CANDIDATES_URL": base + "/none", "MAX_TRADE": "3000", "WS_BOOKS": "0", "STOP_HOLD_SECONDS": "0"}
        self.c = TestClient(TestServer(relay.make_app(relay.Config(env)))); await self.c.start_server()

    async def asyncTearDown(self):
        await self.c.close(); await self.up.close()

    def post(self, path, token=TOKEN, **body):
        return self.c.post(path, json=body, headers={"Authorization": "Bearer " + token})

    async def body(self):
        for _ in range(100):
            r = await self.c.get("/positions", headers={"Authorization": "Bearer " + TOKEN})
            if r.status == 200:
                return await r.json()
            await asyncio.sleep(0.02)

    async def test_owner_only(self):
        for t in ("p" * 32, "x" * 32):
            self.assertEqual((await self.post("/stop", t, slug="m1", side="YES", price=0.45)).status, 401)
            self.assertEqual((await self.post("/stop/remove", t, slug="m1")).status, 401)

    async def test_set_listed_fires_with_no_page_and_sends_no_order(self):
        r = await (await self.post("/stop", slug="m1", side="YES", price=0.45)).json()
        self.assertEqual((r["result"], r["stop"]["state"], r["stop"]["watching"]), ("set", "armed", True))
        j = await self.body()
        self.assertEqual((j["stops"]["m1"]["price"], j["stopInfo"]["test"], j["stopInfo"]["durable"]), (0.45, True, False))
        self.bid = 0.40
        st = self.c.app["state"].stops
        st.rest_at.clear(); st.poke()
        for _ in range(200):
            if st.items["m1"]["state"] == "fired":
                break
            await asyncio.sleep(0.02)
        self.assertEqual((st.items["m1"]["state"], st.items["m1"]["fired"]["qty"]), ("fired", 199.0))
        self.assertEqual(self.sent, [])
        self.assertEqual((await (await self.post("/stop/remove", slug="m1")).json())["result"], "removed")
        self.assertEqual((await self.body())["stops"], {})

    async def test_refusals(self):
        for kw, status in (({"price": 0.6}, 409), ({"side": "NO"}, 409), ({"price": 2}, 400), ({"slug": "other"}, 409)):
            r = await self.post("/stop", **dict({"slug": "m1", "side": "YES", "price": 0.45}, **kw))
            self.assertEqual(r.status, status, kw)
        self.held = {"m1": {"netPositionDecimal": "1"}}
        self.assertEqual((await self.post("/stop", slug="m1", side="YES", price=0.45)).status, 409)


class NoOrderCodeTests(unittest.TestCase):
    def test_the_watcher_has_no_way_to_order(self):
        with open(stops.__file__) as f:
            src = f.read()
        for word in ("v1/orders", ".post(", "close-position", "ORDER_"):
            self.assertNotIn(word, src)


if __name__ == "__main__":
    unittest.main()
