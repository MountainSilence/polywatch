"""Offline tests: signing round-trip, auth, CORS, staleness, parsing.

Run from the relay/ folder:  python3 -m unittest discover -s tests
The fake upstream only checks that our signature verifies under the matching
public key; it cannot prove the real API accepts it (that is the live shape check).
"""

import asyncio
import base64
from datetime import datetime, timezone
import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import rowmath
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import relay
from signer import load_private_key, sign_headers

SEED = bytes(range(32))
SECRET_32 = base64.b64encode(SEED).decode()
PUB = Ed25519PrivateKey.from_private_bytes(SEED).public_key()
TOKEN = "t" * 32
ORIGIN = "https://mountainsilence.github.io"


class SignerTests(unittest.TestCase):
    def test_32_and_64_byte_secrets_give_same_key(self):
        k32 = load_private_key(SECRET_32)
        k64 = load_private_key(base64.b64encode(SEED + bytes(32)).decode())
        self.assertEqual(k32.sign(b"x"), k64.sign(b"x"))

    def test_bad_length_rejected_without_leaking(self):
        secret = base64.b64encode(b"short-secret-value").decode()
        with self.assertRaises(ValueError) as cm:
            load_private_key(secret)
        self.assertNotIn("short-secret", str(cm.exception))

    def test_signature_verifies_over_ts_method_path(self):
        key = load_private_key(SECRET_32)
        h = sign_headers("kid", key, "get", "/v1/portfolio/positions", now_ms=1700000000000)
        PUB.verify(base64.b64decode(h["X-PM-Signature"]), b"1700000000000GET/v1/portfolio/positions")
        self.assertEqual(h["X-PM-Access-Key"], "kid")


class ParseTests(unittest.TestCase):
    def test_map_shape_signs_and_zero(self):
        payload = {"positions": {
            "a-market": {"netPositionDecimal": "12.5"},
            "b-market": {"netPositionDecimal": "-3"},
            "c-market": {"netPositionDecimal": "0"},
            "d-market": {"netPositionDecimal": "oops"},
            "e-market": {"netPositionDecimal": "9", "expired": True},
            "f-market": {"netPositionDecimal": "2", "expired": False},
        }, "nextCursor": ""}
        out, stats, top, pos = relay.parse_positions(payload)
        self.assertEqual({k: v["side"] for k, v in out.items()},
                         {"a-market": "YES", "b-market": "NO", "f-market": "YES"})
        self.assertEqual(out["a-market"]["qty"], 12.5)
        self.assertEqual(out["b-market"]["qty"], 3.0)
        self.assertIsNone(out["a-market"]["cost"])
        self.assertEqual(stats, {"unparsed": 1, "expired": 1})
        self.assertEqual(top, ["nextCursor", "positions"])

    def test_money_and_name(self):
        payload = {"positions": {
            "x": {"netPositionDecimal": "-20.0000", "cost": {"currency": "USD", "value": "6.5000"},
                  "cashValue": {"currency": "USD", "value": "18.2000"},
                  "marketMetadata": {"title": "Top Movie", "outcome": "Movie A"}},
            "y": {"netPositionDecimal": "5", "cost": {"currency": "USD", "value": "4.1"},
                  "marketMetadata": {"title": "Fed holds rates in January", "outcome": "Yes"}},
        }}
        out = relay.parse_positions(payload)[0]
        self.assertEqual(out["x"], {"side": "NO", "qty": 20.0, "cost": 6.5, "value": 18.2, "title": "Top Movie", "outcome": "Movie A"})
        self.assertEqual((out["y"]["title"], out["y"]["outcome"]), ("Fed holds rates in January", ""))
        self.assertEqual(out["y"]["cost"], 4.1)
        self.assertIsNone(out["y"]["value"])   # no cashValue -> null, the page falls back to contracts x odds

    def test_missing_positions_raises(self):
        with self.assertRaises(ValueError):
            relay.parse_positions({"nope": 1})


class BalanceTests(unittest.TestCase):
    def test_shapes_and_no_leak_in_description(self):
        self.assertEqual(relay.parse_balances({"buyingPower": {"value": "5.5", "currency": "USD"}}), {"buyingPower": 5.5})
        self.assertEqual(relay.parse_balances({"balances": {"currency": "USD", "x": "2"}}), {"x": 2.0})
        self.assertIsNone(relay.parse_balances({"balances": []}))
        self.assertNotIn("123.45", relay._describe({"balances": [{"buyingPower": "123.4500"}]}))


class OutcomeTests(unittest.TestCase):
    def test_market_end_takes_the_earlier_of_enddate_and_the_deadline_in_the_slug_or_title(self):
        ep = lambda *a: int(datetime(*a, tzinfo=timezone.utc).timestamp())
        self.assertEqual(relay.market_end({"endDate": "2026-12-21T05:00:00Z"}), ep(2026, 12, 21, 5))
        self.assertEqual(relay.market_end({"endDate": "2027-01-05T04:00:00Z", "slug": "rotc-t-dune3-2026-12-21-gte78"}), ep(2026, 12, 22, 4, 59))   # padded endDate loses to the slug's date, 11:59 PM Eastern
        self.assertEqual(relay.market_end({"endDate": "2027-09-01T00:00:00Z", "title": "Done by June 30, 2027?"}), ep(2027, 7, 1, 3, 59))        # summer: UTC-4
        self.assertEqual(relay.market_end({"endDate": "2026-12-21", "slug": "x-2026-12-31"}), ep(2026, 12, 21, 23, 59, 59))                    # endDate earlier than the slug's date wins
        self.assertIsNone(relay.market_end({"slug": "plain-market"}))
        self.assertIsNone(relay.market_end({"endDate": "garbage"}))

    def test_parse_positions_keeps_the_event_slug_for_the_end_lookup(self):
        out = relay.parse_positions({"positions": {"x": {"netPositionDecimal": "3", "marketMetadata": {"title": "T", "outcome": "Yes", "eventSlug": "ev-x"}},
                                                    "y": {"netPositionDecimal": "2", "marketMetadata": {"title": "T"}}}})[0]
        self.assertEqual(out["x"]["eventSlug"], "ev-x")
        self.assertNotIn("eventSlug", out["y"])

    def test_pick_outcome_matches_scan_rule(self):
        q = "UFC Lightweight Champion on Dec 31, 2026"
        self.assertEqual(relay.pick_outcome({"title": "Justin Gaethje"}, q), "Justin Gaethje")
        self.assertEqual(relay.pick_outcome({"title": q}, q), "")                     # plain yes/no market
        self.assertEqual(relay.pick_outcome({"title": "Yes"}, q), "")
        self.assertEqual(relay.pick_outcome({"title": q, "subtitle": "Above 80"}, q), "Above 80")
        self.assertEqual(relay.pick_outcome({"title": q, "marketSides": [{"long": True, "description": "Over"}]}, q), "Over")


class SportsNameTests(unittest.TestCase):
    def test_a_held_game_is_named_like_its_row(self):
        game = {"slug": "g", "marketType": "moneyline", "question": "UTSA vs Air Force", "marketSides": [
            {"long": True, "description": "UTSA", "team": {"name": "UTSA"}}, {"long": False, "description": "Force", "team": {"name": "Air Force"}}]}
        total = {"slug": "t", "marketType": "totals", "title": "Over 50.5 points"}
        got = relay.sports_names({"title": "UTSA vs. Air Force", "category": "sports", "markets": [game, total]})
        self.assertEqual(got["g"], {"YES": ("UTSA vs. Air Force", "UTSA"), "NO": ("UTSA vs. Air Force", "Air Force")})
        self.assertEqual(got["t"]["YES"], ("UTSA vs. Air Force", "Over 50.5 points"))
        self.assertEqual(relay.sports_names({"title": "Oscars", "category": "culture", "markets": [{"slug": "c", "title": "Movie A"}]}), {})


def upstream_app(calls):
    async def handler(request):
        h = request.headers
        PUB.verify(base64.b64decode(h["X-PM-Signature"]),
                   f'{h["X-PM-Timestamp"]}GET{request.path}'.encode())
        calls.append(request.query.get("cursor"))
        if request.query.get("cursor") == "p2":
            return web.json_response({"positions": {"two": {"netPositionDecimal": "-1"}}})
        return web.json_response({"positions": {"one": {"netPositionDecimal": "5", "marketMetadata": {"eventSlug": "ev-one"}}}, "nextCursor": "p2"})
    async def market(request):
        if request.match_info["slug"] == "one":
            return web.json_response({"market": {"title": "Connor Closs", "question": "The Voice Winner", "endDate": "2026-12-21T05:00:00Z"}})
        return web.json_response({"error": "nope"}, status=404)
    async def events(request):
        # the event's own endDate is the real one; the market record's endDate (above) is padded later
        if request.query.get("slug") == "ev-one":
            return web.json_response([{"slug": "ev-one", "endDate": "2026-12-20T04:59:00Z"}])
        return web.json_response([])
    async def balances(request):
        return web.json_response({"balances": [{"currency": "USD", "buyingPower": "123.4500", "currentBalance": "150.0000",
                                                "lastUpdated": "2026-12-20T00:00:00Z"}]})
    app = web.Application()
    app.router.add_get(relay.BALANCES_PATH, balances)
    app.router.add_get(relay.POSITIONS_PATH, handler)
    async def activities(request):
        return web.json_response({"activities": [{"type": "ACTIVITY_TYPE_TRADE", "trade": {"id": "s1", "marketSlug": "gone",
            "updateTime": datetime.now(timezone.utc).isoformat(), "realizedPnl": {"value": "1.5"}, "costBasis": {"value": "10"}}}]})
    app.router.add_get(relay.ACTIVITIES_PATH, activities)
    app.router.add_get("/gw/market/slug/{slug}", market)
    app.router.add_get("/gw/events", events)
    return app


class RelayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.up = TestServer(upstream_app(self.calls))
        await self.up.start_server()
        env = {"PM_KEY_ID": "kid", "PM_SECRET": SECRET_32, "RELAY_TOKEN": TOKEN,
               "PM_API_BASE": str(self.up.make_url("")).rstrip("/"), "POLL_SECONDS": "0.05",
               "GATEWAY_BASE": str(self.up.make_url("")).rstrip("/") + "/gw",
               "CANDIDATES_URL": str(self.up.make_url("")).rstrip("/") + "/none"}
        self.client = TestClient(TestServer(relay.make_app(relay.Config(env))))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        await self.up.close()

    async def wait_fresh(self):
        for _ in range(100):
            r = await self.client.get("/positions", headers={"Authorization": f"Bearer {TOKEN}"})
            if r.status == 200:
                return r
            await asyncio.sleep(0.02)
        self.fail("never became fresh")

    async def test_positions_paginated_signed_and_authed(self):
        r = await self.wait_fresh()
        body = await r.json()
        self.assertEqual({k: v["side"] for k, v in body["positions"].items()}, {"one": "YES", "two": "NO"})
        self.assertIn("p2", self.calls)
        self.assertEqual(r.headers["Cache-Control"], "no-store")

    async def test_end_from_the_scans_candidate_list_beats_the_market_record_lookup(self):
        body = await (await self.wait_fresh()).json()
        for _ in range(100):
            body = await (await self.client.get("/positions", headers={"Authorization": f"Bearer {TOKEN}"})).json()
            if body["positions"]["one"].get("end"):
                break
            await asyncio.sleep(0.02)
        self.assertEqual(body["positions"]["one"]["end"], int(datetime(2026, 12, 20, 4, 59, tzinfo=timezone.utc).timestamp()))   # the event's own end beats the market record's padded one
        self.assertNotIn("eventSlug", body["positions"]["one"])                          # internal, never served
        self.assertEqual(body["positions"]["one"]["event"], "ev-one")                    # the event's slug is served so the page can link the position to its market
        self.assertNotIn("event", body["positions"]["two"])                              # no event slug known: no link
        self.client.app["state"].cand_ends = {"one": 1797000000}
        body = await (await self.client.get("/positions", headers={"Authorization": f"Bearer {TOKEN}"})).json()
        self.assertEqual(body["positions"]["one"]["end"], 1797000000)                    # the scan's published time wins
        self.assertNotIn("end", body["positions"]["two"])

    async def test_outcome_comes_from_public_market_record(self):
        body = await (await self.wait_fresh()).json()
        for _ in range(100):
            body = await (await self.client.get("/positions", headers={"Authorization": f"Bearer {TOKEN}"})).json()
            if body["positions"]["one"].get("outcome"):
                break
            await asyncio.sleep(0.02)
        self.assertEqual((body["positions"]["one"]["title"], body["positions"]["one"]["outcome"]),
                         ("The Voice Winner", "Connor Closs"))
        self.assertEqual(body["positions"]["two"]["outcome"], "")   # lookup failed: keeps the metadata fallback
        self.assertEqual(body["positions"]["one"]["end"], int(datetime(2026, 12, 20, 4, 59, tzinfo=timezone.utc).timestamp()))
        self.assertNotIn("end", body["positions"]["two"])           # no market record, no end time

    async def test_closed_positions_served_with_positions(self):
        body = await (await self.wait_fresh()).json()
        self.assertEqual([(c["slug"], c["result"], c["cost"], c["pnl"]) for c in body["closed"]], [("gone", "sold", 10.0, 1.5)])

    async def test_balance_served_with_positions(self):
        body = await (await self.wait_fresh()).json()
        self.assertEqual(body["balance"], {"buyingPower": 123.45, "currentBalance": 150.0})

    async def test_page_stats_counts_only(self):
        await self.wait_fresh()
        st = self.client.app["state"]
        self.assertEqual(st.summary, (2, 0, 0, 2, None, False))

    async def test_requires_bearer(self):
        await self.wait_fresh()
        for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": TOKEN}):
            r = await self.client.get("/positions", headers=headers)
            self.assertEqual(r.status, 401)

    async def test_cors_only_for_allowed_origin(self):
        r = await self.client.get("/health", headers={"Origin": ORIGIN})
        self.assertEqual(r.headers.get("Access-Control-Allow-Origin"), ORIGIN)
        r = await self.client.get("/health", headers={"Origin": "https://evil.example"})
        self.assertNotIn("Access-Control-Allow-Origin", r.headers)
        r = await self.client.options("/positions", headers={
            "Origin": ORIGIN, "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization"})
        self.assertEqual(r.status, 204)
        self.assertEqual(r.headers.get("Access-Control-Allow-Headers"), "Authorization, Content-Type")

    async def test_health_has_no_position_data(self):
        await self.wait_fresh()
        text = await (await self.client.get("/health")).text()
        self.assertNotIn("one", text.replace("lastSuccessAgeSec", ""))
        self.assertNotIn("YES", text)

    async def test_account_is_polled_only_while_positions_is_requested(self):
        await asyncio.sleep(0.2)
        self.assertEqual(self.calls, [])                                    # nobody has asked: the account is not read
        app = self.client.app; app["cfg"].demand_seconds = 0.2
        r = await self.client.get("/positions", headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(r.status, 200)                                     # the very first request waits for a fresh poll
        await asyncio.sleep(0.6)
        n = len(self.calls); await asyncio.sleep(0.3)
        self.assertEqual(len(self.calls), n)                                # demand expired: polling stopped
        app["state"].ok_at -= 10_000                                        # a long idle spell
        r = await self.client.get("/positions", headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(r.status, 200)
        self.assertGreater(len(self.calls), n)

    async def test_unauthorized_request_does_not_start_polling(self):
        await self.client.get("/positions", headers={"Authorization": "Bearer nope"})
        await asyncio.sleep(0.2)
        self.assertEqual(self.calls, [])

    async def test_stale_returns_503(self):
        await self.wait_fresh()
        self.client.app["state"].ok_at -= 10_000
        self.client.app["poller"].cancel()
        r = await self.client.get("/positions", headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(r.status, 503)



class ClosedTests(unittest.TestCase):
    NOW = datetime(2026, 12, 30, 18, 0, tzinfo=timezone.utc).timestamp()

    def res(self, slug, q, cost, side, realized=("0", None), at="2026-12-30T17:00:00Z"):
        pos = lambda r, n: dict({"netPositionDecimal": n, "cost": {"value": cost}}, **({} if r is None else {"realized": {"value": r}}))
        return {"type": "ACTIVITY_TYPE_POSITION_RESOLUTION", "positionResolution": {
            "marketSlug": slug, "side": side, "updateTime": at, "tradeId": "t-" + slug,
            "beforePosition": pos(realized[0], q), "afterPosition": pos(realized[1], "0")}}

    def trade(self, slug, pnl, cost, at="2026-12-30T16:00:00Z", **extra):
        return {"type": "ACTIVITY_TYPE_TRADE", "trade": dict({"id": "x" + slug, "marketSlug": slug, "updateTime": at,
                "realizedPnl": None if pnl is None else {"value": pnl}, "costBasis": None if cost is None else {"value": cost}}, **extra)}

    def test_settled_sold_and_what_is_left_out(self):
        got = relay.parse_closed([
            self.res("won", "10", "8", "POSITION_RESOLUTION_SIDE_LONG", ("0", "2")),
            self.res("lost-no-figure", "-10", "9", "POSITION_RESOLUTION_SIDE_LONG"),
            self.res("won-no-side", "-10", "9", "SHORT"),
            self.trade("sold", "0.5", "5"), self.trade("sold", "0.25", "2"),
            self.trade("bought", None, "5"), self.trade("still-held", "1", "3"),
            self.trade("busted", "1", "3", state="TRADE_STATE_BUSTED"),
            self.trade("old", "1", "3", at="2026-12-30T09:59:00Z"),
        ], {"still-held": "YES"}, self.NOW)
        self.assertEqual({k: (v["result"], v["cost"], v["pnl"]) for k, v in got.items()},
                         {"won": ("won", 8.0, 2.0), "lost-no-figure": ("lost", 9.0, -9.0),
                          "won-no-side": ("won", 9.0, 1.0), "sold": ("sold", 7.0, 0.75)})

    def test_sale_stays_listed_after_buying_the_other_side(self):
        order = lambda i: {"intent": "ORDER_INTENT_" + i}
        got = relay.parse_closed([
            self.trade("flip-yes", "1", "3", isAggressor=True, aggressor=order("SELL_LONG"), passive=order("BUY_LONG")),
            self.trade("flip-no", "-1", "3", isAggressor=False, aggressor=order("SELL_LONG"), passive=order("SELL_SHORT")),
            self.trade("partial", "1", "3", isAggressor=True, aggressor=order("SELL_LONG")),
        ], {"flip-yes": "NO", "flip-no": "YES", "partial": "YES"}, self.NOW)
        self.assertEqual({k: v["side"] for k, v in got.items()}, {"flip-yes": "YES", "flip-no": "NO"})
        state = relay.State()
        state.closed, state.positions = got, {"flip-yes": {"side": "NO"}, "flip-no": {"side": "YES"}}
        self.assertEqual(len(relay.closed_rows(state, state, now=self.NOW)), 2)


class LossTests(unittest.TestCase):
    def buy(self, slug, qty, price, at, intent="BUY_LONG"):
        return {"type": "ACTIVITY_TYPE_TRADE", "trade": {"id": "b%s%s" % (slug, at), "marketSlug": slug, "createTime": at, "updateTime": at, "qtyDecimal": qty,
                "price": {"value": price}, "isAggressor": True, "aggressor": {"intent": "ORDER_INTENT_" + intent}}}

    def sale(self, slug, qty, pnl, cost, at):
        return {"type": "ACTIVITY_TYPE_TRADE", "trade": {"id": "s%s%s" % (slug, at), "marketSlug": slug, "createTime": at, "updateTime": at, "qtyDecimal": qty,
                "realizedPnl": {"value": pnl}, "costBasis": {"value": cost}, "isAggressor": True, "aggressor": {"intent": "ORDER_INTENT_SELL_LONG"}}}

    def test_settled_losses_and_losing_sales_only(self):
        res = ClosedTests().res
        got = relay.parse_losses([   # given newest first, as the API does
            res("lost", "10", "9", "SHORT", at="2026-12-05T00:00:00Z"),
            res("won", "10", "9", "LONG", at="2026-12-05T00:00:00Z"),
            self.sale("down", "10", "-3", "8", "2026-12-04T00:00:00Z"),
            self.sale("up", "10", "1", "8", "2026-12-04T00:00:00Z"),
            self.sale("mixed", "5", "-1", "4", "2026-12-03T00:00:00Z"),
            self.sale("mixed", "5", "2", "4", "2026-12-02T00:00:00Z"),
            self.buy("lost", "10", "0.9", "2026-12-01T00:00:00Z"), self.buy("down", "10", "0.8", "2026-12-01T00:00:00Z"),
            self.buy("mixed", "10", "0.8", "2026-11-30T00:00:00Z"), self.buy("open", "10", "0.9", "2026-12-01T00:00:00Z"),
        ])
        by = {r["slug"]: r for r in got}
        self.assertEqual(sorted(by), ["down", "lost", "mixed"])
        self.assertEqual((by["lost"]["how"], by["lost"]["loss"], by["lost"]["cost"], by["lost"]["odds"], by["lost"]["side"]), ("lost", 9.0, 9.0, 0.9, "YES"))
        self.assertEqual((by["down"]["how"], by["down"]["loss"], by["down"]["odds"], by["down"]["exit"]), ("sold", 3.0, 0.8, 0.5))
        self.assertEqual((by["mixed"]["loss"], by["mixed"]["cost"]), (1.0, 4.0))   # the gain on the other half is not netted in
        self.assertEqual(by["down"]["bought"], int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp()))
        self.assertEqual(got[0]["slug"], "lost")

    def test_two_stays_in_one_market_are_two_rows_and_missing_cost_uses_the_buys(self):
        first = [self.buy("m", "10", "0.9", "2026-12-01T00:00:00Z", "BUY_SHORT"), self.sale("m", "10", "-2", "3", "2026-12-02T00:00:00Z")]
        first[1]["trade"]["costBasis"] = None
        first[1]["trade"]["aggressor"]["intent"] = "ORDER_INTENT_SELL_SHORT"
        got = relay.parse_losses(first + [self.buy("m", "10", "0.7", "2026-12-03T00:00:00Z"), self.sale("m", "10", "-1", "7", "2026-12-04T00:00:00Z")])
        self.assertEqual([(r["side"], round(r["odds"], 2), r["cost"]) for r in got], [("YES", 0.7, 7.0), ("NO", 0.1, None)])


class ClosedServedTests(unittest.TestCase):
    def test_closed_rows_are_newest_first_and_expire(self):
        state = relay.State()
        state.closed = {s: {"result": "sold", "cost": None, "pnl": 1.0, "at": t, "side": None, "meta": None}
                        for s, t in (("a", 1000), ("b", 2000), ("c", 1))}
        rows = relay.closed_rows(state, state, now=1000 + relay.CLOSED_WINDOW)
        self.assertEqual([r["slug"] for r in rows], ["b", "a"])
        state.closed["a"]["side"], state.seen_side["b"] = "NO", "YES"
        self.assertEqual({r["slug"]: r["side"] for r in relay.closed_rows(state, state, now=1000 + relay.CLOSED_WINDOW)}, {"a": "NO", "b": "YES"})


class BooksTests(unittest.IsolatedAsyncioTestCase):
    """The book mirror: public books for the scan's candidates plus held markets, polled only while the page is asking."""

    async def asyncSetUp(self):
        self.calls, self.bookcalls, self.candcalls = [], [], []
        self.cand_ok = True
        up = upstream_app(self.calls)

        async def book(request):
            slug = request.match_info["slug"]
            self.bookcalls.append(slug)
            if slug == "bad":
                return web.json_response({"error": "x"}, status=500)
            if slug == "limited":
                return web.json_response({"error": "slow down"}, status=429)
            return web.json_response({"marketData": {"state": "MARKET_STATE_OPEN", "slug": slug,
                                                     "bids": [{"px": {"value": "0.90"}, "qty": "10"}] * 20, "offers": []}})

        async def cand(request):
            self.candcalls.append(1)
            if not self.cand_ok:
                return web.json_response({"error": "gone"}, status=500)
            return web.json_response({"generated": 1, "slugs": ["c1", "c2", "bad", "one"]})

        up.router.add_get("/gw/markets/{slug}/book", book)
        up.router.add_get("/cand.json", cand)
        self.up = TestServer(up)
        await self.up.start_server()
        base = str(self.up.make_url("")).rstrip("/")
        env = {"PM_KEY_ID": "kid", "PM_SECRET": SECRET_32, "RELAY_TOKEN": TOKEN, "PM_API_BASE": base, "POLL_SECONDS": "0.05",
               "GATEWAY_BASE": base + "/gw", "CANDIDATES_URL": base + "/cand.json", "BOOK_SECONDS": "0.05", "REST_GAP_SECONDS": "0",
               "DEMAND_SECONDS": "0.5", "CANDIDATE_SECONDS": "0.05", "WS_BOOKS": "0"}
        self.client = TestClient(TestServer(relay.make_app(relay.Config(env))))
        await self.client.start_server()
        self.auth = {"Authorization": f"Bearer {TOKEN}"}

    async def asyncTearDown(self):
        await self.client.close()
        await self.up.close()

    async def get_books(self, want=None):
        for _ in range(150):
            r = await self.client.get("/books", headers=self.auth)
            body = await r.json()
            if want is None or set(want) <= set(body["books"]):
                return r, body
            await asyncio.sleep(0.02)
        self.fail("books never arrived: %s" % sorted(body["books"]))

    async def test_idle_means_no_polling(self):
        await asyncio.sleep(0.3)
        self.assertEqual((self.bookcalls, self.candcalls), ([], []))

    async def test_books_require_bearer(self):
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            self.assertEqual((await self.client.get("/books", headers=headers)).status, 401)
        await asyncio.sleep(0.2)
        self.assertEqual(self.bookcalls, [])          # an unauthorized request does not wake the loop

    async def test_serves_candidates_and_held_books(self):
        r, body = await self.get_books(["c1", "c2", "one", "two"])
        self.assertNotIn("bad", body["books"])         # a failing book is simply absent
        self.assertIn("two", body["books"])            # held market that is not a candidate
        b = body["books"]["c1"]
        self.assertEqual(b["d"]["marketData"]["slug"], "c1")
        self.assertAlmostEqual(b["at"], body["asOf"], delta=5)
        self.assertEqual(body["staleAfter"], 90)
        self.assertEqual(r.headers["Cache-Control"], "no-store")

    async def test_compressed_when_client_accepts(self):
        await self.get_books(["c1"])
        async with self.client.session.get(self.client.make_url("/books"), headers=dict(self.auth, **{"Accept-Encoding": "gzip"}),
                                           auto_decompress=False) as r:
            self.assertEqual(r.headers.get("Content-Encoding"), "gzip")

    async def test_stops_polling_after_demand_ends(self):
        await self.get_books(["c1"])
        await asyncio.sleep(0.9)                       # demand window is 0.5 s
        n = len(self.bookcalls)
        await asyncio.sleep(0.4)
        self.assertEqual(len(self.bookcalls), n)
        await self.get_books(["c1"])                   # a new request wakes it again
        await asyncio.sleep(0.3)
        self.assertGreater(len(self.bookcalls), n)

    async def test_candidate_list_failure_keeps_last_list(self):
        await self.get_books(["c1"])
        self.cand_ok = False
        await asyncio.sleep(0.3)
        _, body = await self.get_books(["c1", "c2"])
        self.assertIn("c1", body["books"])

    async def test_throttle_stops_the_pass_and_backs_off(self):
        st = self.client.app["state"]
        st.cand = ["limited", "c1", "c2", "c3", "c4"]
        wanted, stats = await relay.refresh_books(self.client.app)
        self.assertEqual(stats["throttled"], 1)
        self.assertLess(stats["ok"] + stats["bad"], len(wanted) + 1)

    async def test_dropped_candidates_are_forgotten(self):
        _, body = await self.get_books(["c1"])
        st = self.client.app["state"]
        st.cand = ["c2"]
        st.cand_at = time.monotonic() + 3600           # do not re-read the list in this test
        for _ in range(100):
            if "c1" not in st.books:
                break
            await asyncio.sleep(0.02)
        self.assertNotIn("c1", st.books)

    async def test_logs_carry_no_slugs(self):
        with self.assertLogs("relay", level="INFO") as cm:
            await self.get_books(["c1"])
            await asyncio.sleep(0.2)
        lines = [x for x in cm.output if "relay:books:" in x]
        self.assertTrue(lines)
        for line in lines:
            for slug in ("c1", "c2", "bad", "one", "two"):
                self.assertNotIn("'%s'" % slug, line)
                self.assertNotIn(slug + "'", line)
            self.assertRegex(line, r"books: wanted=\d+ ok=\d+ failed=\d+ bytes=\d+ took=[\d.]+s codes=\{[^a-z]*\}")


class WsProbeTests(unittest.IsolatedAsyncioTestCase):
    """The markets-stream probe against a fake stream: signed handshake, three subscriptions, counts-only logging."""

    async def run_probe(self, refuse=False):
        self.seen = {}
        up = upstream_app([])

        async def ws_markets(request):
            h = request.headers
            PUB.verify(base64.b64decode(h["X-PM-Signature"]), f'{h["X-PM-Timestamp"]}GET{request.path}'.encode())
            self.seen["key"] = h["X-PM-Access-Key"]
            if refuse:
                return web.Response(status=401)
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            self.seen["subs"] = [await ws.receive_json() for _ in range(3)]
            px = lambda v: {"value": v, "currency": "USD"}
            book = lambda n: {"marketData": {"marketSlug": "c1", "state": "MARKET_STATE_OPEN",
                                             "bids": [{"px": px("0.90"), "qty": "10"}, {"px": px("0.89"), "qty": "5"}][:n],
                                             "offers": [{"px": px("0.92"), "qty": "7"}],
                                             "stats": {"lastTradePx": px("0.91"), "sharesTraded": "100", "openInterest": "50"},
                                             "transactTime": "2026-12-19T00:00:00Z"}}
            await ws.send_json({"heartbeat": {}})
            for n in (2, 2, 1):
                await ws.send_json(book(n))
            await ws.send_json({"marketDataLite": {"marketSlug": "c1", "currentPx": px("0.91"), "bestBid": px("0.90")}})
            async for _ in ws:
                pass
            return ws

        async def cand(request):
            return web.json_response({"slugs": ["c1", "c2", "bad", "one"]})

        async def rest_book(request):   # same as the last stream message
            px = lambda v: {"value": v, "currency": "USD"}
            return web.json_response({"marketData": {"bids": [{"px": px("0.90"), "qty": "10"}], "offers": [{"px": px("0.92"), "qty": "7"}]}})

        up.router.add_get("/v1/ws/markets", ws_markets)
        up.router.add_get("/cand.json", cand)
        up.router.add_get("/gw/markets/{slug}/book", rest_book)
        server = TestServer(up)
        await server.start_server()
        base = str(server.make_url("")).rstrip("/")
        env = {"PM_KEY_ID": "kid", "PM_SECRET": SECRET_32, "RELAY_TOKEN": TOKEN, "PM_API_BASE": base, "POLL_SECONDS": "5",
               "GATEWAY_BASE": base + "/gw", "CANDIDATES_URL": base + "/cand.json", "WS_PROBE": "1", "WS_BOOKS": "0", "WS_PROBE_DELAY": "0", "WS_PROBE_SECONDS": "0.6"}
        try:
            with self.assertLogs("relay", level="INFO") as cm:
                client = TestClient(TestServer(relay.make_app(relay.Config(env))))
                await client.start_server()
                await asyncio.wait_for(client.app["wsprobe"], timeout=10)
                await client.close()
        finally:
            await server.close()
        return "\n".join(x for x in cm.output if "ws probe" in x)

    async def test_probe_learns_shapes_and_logs_counts_only(self):
        text = await self.run_probe()
        self.assertEqual(self.seen["key"], "kid")
        subs = [m["subscribe"] for m in self.seen["subs"]]
        self.assertEqual([s["subscriptionType"] for s in subs], list(relay.WS_TYPES))
        self.assertEqual(len({s["requestId"] for s in subs}), 3)
        self.assertEqual(subs[0]["marketSlugs"], ["c1", "c2", "bad"])
        self.assertIn("connected, subscribed to 3 markets x 3 types", text)
        self.assertIn("ws probe message marketData: count=3", text)
        self.assertIn("ws probe message heartbeat: count=1", text)
        self.assertIn("ws probe message marketDataLite: count=1", text)
        self.assertIn("bids:list[2]", text)                    # shape: field names with types
        self.assertIn("MARKET_STATE_OPEN", text)               # protocol constants are fine to log
        self.assertIn("markets=1 first_message_levels bids=2..2 offers=1..1 | later_messages=2 levels bids=1..2 offers=1..1 | same_as_previous=1 different=1 | best_first_order=True", text)
        self.assertIn("ws probe vs REST book: compared=1 identical=1 | rest_levels bids=[1] offers=[1] | last_ws_levels bids=[1] offers=[1]", text)
        self.assertIn("lastTradePx:dict{", text)               # stats field names are visible
        self.assertIn("nested=bestBid:dict{", text)            # lite message: nested objects described
        for slug in ("c1", "c2", "bad", "one"):
            self.assertNotRegex(text, r"\b%s\b" % slug)       # no market names
        for value in ("0.90", "0.92", "0.91", "2026-12-19"):
            self.assertNotIn(value, text)                      # no prices, quantities or times

    async def test_refused_handshake_is_reported_with_its_status(self):
        text = await self.run_probe(refuse=True)
        self.assertIn("handshake refused with status 401", text)


class PrivateProbeTests(unittest.IsolatedAsyncioTestCase):
    """The private-stream listener against a fake stream: signed handshake, a position and a balance subscription, and logs that hold counts, timings, field names and types but never a value."""
    SECRET_BITS = ("secret-market-slug", "12.3456", "987.65", "Rob-Title")

    async def run_probe(self, refuse=False):
        self.seen = {"subs": [], "connections": 0}
        up = upstream_app([])

        async def ws_private(request):
            h = request.headers
            PUB.verify(base64.b64decode(h["X-PM-Signature"]), f'{h["X-PM-Timestamp"]}GET{request.path}'.encode())
            self.seen["key"] = h["X-PM-Access-Key"]
            self.seen["connections"] += 1
            if refuse:
                return web.Response(status=401)
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            self.seen["subs"] += [await ws.receive_json() for _ in range(2)]
            px = lambda v: {"value": v, "currency": "USD"}
            await ws.send_json({"heartbeat": {}})
            await ws.send_json({"accountBalancesSnapshot": {"balances": [{"currentBalance": 987.65, "currency": "USD", "buyingPower": 900.0}]},
                                "requestId": "priv-1-1", "subscriptionType": "SUBSCRIPTION_TYPE_ACCOUNT_BALANCE"})
            await ws.send_json({"positionSubscription": {"marketSlug": "secret-market-slug", "beforePosition": {"netPositionDecimal": "10.0", "cost": px("12.3456")},
                                                         "afterPosition": {"netPositionDecimal": "12.0", "cost": px("14.0000")}, "updateTime": "2026-12-20T00:00:00Z",
                                                         "entryType": "ENTRY_TYPE_TRADE", "title": "Rob-Title"},
                                "requestId": "priv-1-0", "subscriptionType": "SUBSCRIPTION_TYPE_POSITION"})
            await ws.send_json({"error": "bad subscription", "requestId": "x"})
            async for _ in ws:
                pass
            return ws

        up.router.add_get("/v1/ws/private", ws_private)
        server = TestServer(up)
        await server.start_server()
        base = str(server.make_url("")).rstrip("/")
        env = {"PM_KEY_ID": "kid", "PM_SECRET": SECRET_32, "RELAY_TOKEN": TOKEN, "PM_API_BASE": base, "POLL_SECONDS": "5", "WS_BOOKS": "0",
               "WS_PRIVATE_PROBE": "1", "WS_PRIVATE_SECONDS": "0.8", "WS_BACKOFF_SECONDS": "0.05"}
        try:
            with self.assertLogs("relay", level="INFO") as cm:
                client = TestClient(TestServer(relay.make_app(relay.Config(env))))
                await client.start_server()
                await asyncio.wait_for(client.app["privprobe"], timeout=10)
                await client.close()
        finally:
            await server.close()
        return "\n".join(x for x in cm.output if "private probe" in x)

    async def test_it_subscribes_to_positions_and_balances_and_logs_shapes_only(self):
        text = await self.run_probe()
        self.assertEqual(self.seen["key"], "kid")
        subs = [m["subscribe"] for m in self.seen["subs"]][:2]
        self.assertEqual([s["subscriptionType"] for s in subs], list(relay.PRIVATE_TYPES))
        self.assertEqual(subs[0]["marketSlugs"], [])                    # every market
        self.assertNotIn("marketSlugs", subs[1])
        self.assertIn("private probe first accountBalancesSnapshot+requestId+subscriptionType message", text)
        self.assertIn("private probe first positionSubscription+requestId+subscriptionType message", text)
        self.assertIn("beforePosition:dict{", text)                     # the nested field names with their types
        self.assertIn("ENTRY_TYPE_TRADE", text)                         # protocol constants only
        self.assertIn("private probe error message: bad subscription", text)
        self.assertIn("private probe counts:", text)
        self.assertIn("private probe: finished", text)
        for bit in self.SECRET_BITS:
            self.assertNotIn(bit, text)                                 # no slug, title, amount or balance ever reaches the log

    async def test_a_refused_handshake_is_logged_and_retried_until_the_time_is_up(self):
        text = await self.run_probe(refuse=True)
        self.assertIn("handshake refused with status 401", text)
        self.assertGreater(self.seen["connections"], 1)
        self.assertIn("private probe: finished", text)

    async def test_it_is_off_by_default(self):
        env = {"PM_KEY_ID": "kid", "PM_SECRET": SECRET_32, "RELAY_TOKEN": TOKEN, "POLL_SECONDS": "5"}
        client = TestClient(TestServer(relay.make_app(relay.Config(env))))
        await client.start_server()
        try:
            self.assertNotIn("privprobe", client.app)
        finally:
            await client.close()


class HeldTotalTests(unittest.IsolatedAsyncioTestCase):
    """The whole-market open interest of held markets: the scan's total, a lone outcome's own, or the outcomes added up; never a partial sum."""
    async def asyncSetUp(self):
        self.asked, self.codes = [], {}
        self.stats = {"a": ("100", "1000"), "b": ("300", "3000"), "solo": ("50", "500")}
        async def book(request):
            slug = request.match_info["slug"]
            self.asked.append(slug)
            if slug in self.codes:
                return web.json_response({}, status=self.codes[slug])
            oi, sh = self.stats[slug]
            return web.json_response({"marketData": {"stats": {"openInterest": oi, "sharesTraded": sh}}})
        async def events(request):
            return web.json_response({"events": [{"slug": request.query["slug"], "endDate": "2026-12-28T05:00:00Z", "markets": [
                {"slug": "a"}, {"slug": "b"}, {"slug": "gone", "closed": True}, {"slug": "hid", "hidden": True}, {"slug": "off", "active": False}]}]})
        up = web.Application()
        up.router.add_get("/gw/markets/{slug}/book", book)
        up.router.add_get("/gw/events", events)
        self.up = TestServer(up)
        await self.up.start_server()
        base = str(self.up.make_url("")).rstrip("/") + "/gw"
        self.session = relay.ClientSession()
        self.state = relay.State()
        self.app = {"cfg": relay.Config({"GATEWAY_BASE": base, "REST_GAP_SECONDS": "0"}), "state": self.state, "session": self.session}
        self.state.positions = {"a": {}}
        self.state.event_of = {"a": "ev"}
        self.state.event_sibs = {"ev": ["a", "b"]}

    async def asyncTearDown(self):
        await self.session.close()
        await self.up.close()

    async def test_the_event_record_gives_the_live_outcomes(self):
        self.state.event_sibs = {}
        await relay.resolve_event_ends(self.app, ["a"])
        self.assertEqual(self.state.event_sibs, {"ev": ["a", "b"]})
        self.assertIn("ev", self.state.event_end)

    async def test_outcomes_are_added_up_and_cached(self):
        self.assertIsNone(relay.held_market(self.state, "a"))
        await relay.refresh_held_totals(self.app)
        self.assertEqual(relay.held_market(self.state, "a"), [400.0, 10.0])
        await relay.refresh_held_totals(self.app)
        self.assertEqual(sorted(self.asked), ["a", "b"])

    async def test_the_scans_total_wins_and_costs_no_request(self):
        self.state.cand_mkts = {"ev": (9000.0, 4.0)}
        await relay.refresh_held_totals(self.app)
        self.assertEqual((relay.held_market(self.state, "a"), self.asked), ([9000.0, 4.0], []))

    async def test_a_lone_outcome_uses_its_own_book(self):
        self.state.event_sibs = {"ev": ["a"]}
        self.state.books["a"] = (time.time(), '{"marketData":{"stats":{"openInterest":"200","sharesTraded":"500"}}}')
        await relay.refresh_held_totals(self.app)
        self.assertEqual((relay.held_market(self.state, "a"), self.asked), ([200.0, 2.5], []))

    async def test_a_missing_outcome_means_unknown_and_a_429_resumes(self):
        self.codes["b"] = 500
        await relay.refresh_held_totals(self.app)
        self.assertIsNone(relay.held_market(self.state, "a"))
        self.codes["b"] = 429
        await relay.refresh_held_totals(self.app)
        self.assertGreater(self.state.rest_cool_until, time.monotonic())
        n = len(self.asked)
        await relay.refresh_held_totals(self.app)
        self.assertEqual(len(self.asked), n)                 # cooling down: nothing asked
        self.codes.clear()
        self.state.rest_cool_until = 0.0
        await relay.refresh_held_totals(self.app)
        self.assertEqual(relay.held_market(self.state, "a"), [400.0, 10.0])
        self.assertEqual(self.asked.count("a"), 1)           # what was read before the stop is kept


class SecondAccountTests(unittest.IsolatedAsyncioTestCase):
    """Each account's token sees its own positions and held markets, never the other's."""
    RYAN, PUB = "r" * 30, "p" * 30

    async def asyncSetUp(self):
        self.calls = []
        self.up = TestServer(upstream_app(self.calls))
        await self.up.start_server()
        self.base = str(self.up.make_url("")).rstrip("/")

    async def asyncTearDown(self):
        await self.client.close()
        await self.up.close()

    async def start(self, **extra):
        env = {"PM_KEY_ID": "kid", "PM_SECRET": SECRET_32, "RELAY_TOKEN": TOKEN, "PUBLIC_TOKEN": self.PUB,
               "PM_KEY_ID_RYAN": "kid2", "PM_SECRET_RYAN": SECRET_32, "RYAN_TOKEN": self.RYAN,
               "PM_API_BASE": self.base, "POLL_SECONDS": "0.05", "GATEWAY_BASE": self.base + "/gw",
               "CANDIDATES_URL": self.base + "/none", "WS_BOOKS": "0"}
        env.update(extra)
        self.client = TestClient(TestServer(relay.make_app(relay.Config(env))))
        await self.client.start_server()
        self.state = self.client.app["state"]

    async def get(self, path, token):
        return await self.client.get(path, headers={"Authorization": "Bearer " + token})

    async def wait_for(self, token):
        for _ in range(100):
            r = await self.get("/positions", token)
            if r.status == 200:
                return await r.json()
            await asyncio.sleep(0.02)
        self.fail("never became fresh")

    async def test_second_token_is_polled_with_the_second_key_and_is_full_scope(self):
        ids, real = [], relay.sign_headers
        relay.sign_headers = lambda key_id, *a: (ids.append(key_id), real(key_id, *a))[1]
        self.addCleanup(setattr, relay, "sign_headers", real)
        await self.start()
        await self.wait_for(self.RYAN)
        self.assertEqual(set(ids), {"kid2"})
        self.assertIsNone(self.state.pos_demand_at)          # the first account was not touched
        self.assertEqual((await (await self.get("/rows", self.RYAN)).json())["scope"], "full")
        self.assertEqual((await self.get("/books", self.RYAN)).status, 401)
        self.assertEqual((await self.get("/positions", self.PUB)).status, 401)

    async def test_neither_token_sees_the_others_holdings(self):
        await self.start(POLL_SECONDS="1000")
        await self.wait_for(TOKEN)
        await self.wait_for(self.RYAN)
        self.client.app["booker"].cancel()                   # its first pass may still be running on a busy machine and would throw out the books set below
        self.state.positions = {"mine": {"side": "YES", "qty": 1, "cost": 1}}
        self.state.ryan.positions = {"hers": {"side": "NO", "qty": 2, "cost": 1}}
        self.state.cand = ["listed"]
        book = '{"marketData":{"state":"MARKET_STATE_OPEN","bids":[{"px":{"value":"0.88"},"qty":"500"}],"offers":[{"px":{"value":"0.90"},"qty":"500"}]}}'
        for slug in ("mine", "hers", "listed"):
            self.state.books[slug] = (time.time(), book)
        for token, held, rows in ((TOKEN, ["mine"], {"mine", "listed"}), (self.RYAN, ["hers"], {"hers", "listed"})):
            self.assertEqual(list((await (await self.get("/positions", token)).json())["positions"]), held)
            self.assertEqual(set((await (await self.get("/rows", token)).json())["rows"]), rows)
        self.assertEqual(set((await (await self.get("/rows", self.PUB)).json())["rows"]), {"listed"})
        self.assertEqual(set((await (await self.get("/books", TOKEN)).json())["books"]), {"mine", "listed"})

    async def test_a_second_token_equal_to_the_public_one_is_refused(self):
        await self.start(RYAN_TOKEN=self.PUB)
        self.assertEqual((await self.get("/positions", self.PUB)).status, 401)


class LossesEndpointTests(unittest.IsolatedAsyncioTestCase):
    RYAN, PUB = "r" * 30, "p" * 30
    async def test_losses_are_served_to_a_full_token_only_and_kept(self):
        await self.start()
        real, reads = relay.read_history, []
        async def history(*a):
            reads.append(1)
            return [ClosedTests().res("gone", "10", "9", "SHORT")], True
        relay.read_history = history
        self.addCleanup(setattr, relay, "read_history", real)
        self.assertEqual((await self.get("/losses", self.PUB)).status, 401)
        for _ in range(2):
            j = await (await self.get("/losses", TOKEN)).json()
        self.assertEqual((len(reads), j["complete"], [(r["slug"], r["loss"]) for r in j["losses"]]), (1, True, [("gone", 9.0)]))
        self.assertTrue((await self.wait_for(TOKEN))["history"])


for _n in ("asyncSetUp", "asyncTearDown", "start", "get", "wait_for"):
    setattr(LossesEndpointTests, _n, getattr(SecondAccountTests, _n))


class OrderTests(unittest.IsolatedAsyncioTestCase):
    """POST /order: who may, the MAX_TRADE cap, what is sent upstream, and that nothing is ever sent twice."""
    async def asyncSetUp(self):
        self.sent = []; self.reply = (200, {"id": "x", "executions": [{"type": "EXECUTION_TYPE_FILL", "lastShares": "100"}]})
        async def orders(request):
            PUB.verify(base64.b64decode(request.headers["X-PM-Signature"]), (request.headers["X-PM-Timestamp"] + "POST/v1/orders").encode())
            self.sent.append(await request.json())
            return web.json_response(self.reply[1], status=self.reply[0])
        self.held = {}
        async def nothing(request):
            return web.json_response({"positions": self.held, "balances": []})
        up = web.Application(); up.router.add_post("/v1/orders", orders); up.router.add_route("GET", "/{t:.*}", nothing)
        self.up = TestServer(up); await self.up.start_server(); self.clients = []

    async def asyncTearDown(self):
        for c in self.clients:
            await c.close()
        await self.up.close()

    async def make(self, **extra):
        base = str(self.up.make_url("")).rstrip("/")
        env = {"PM_KEY_ID": "kid", "PM_SECRET": SECRET_32, "RELAY_TOKEN": TOKEN, "PUBLIC_TOKEN": "p" * 32, "RYAN_TOKEN": "r" * 32,
               "PM_KEY_ID_RYAN": "kid2", "PM_SECRET_RYAN": SECRET_32, "PM_API_BASE": base, "GATEWAY_BASE": base + "/gw", "CANDIDATES_URL": base + "/none", "MAX_TRADE": "3000"}
        env.update(extra)
        c = TestClient(TestServer(relay.make_app(relay.Config(env)))); await c.start_server(); self.clients.append(c); return c

    def order(self, c, token=TOKEN, **kw):
        body = dict({"id": "a" * 36, "slug": "m1", "side": "YES", "qty": 100, "limit": 0.89}, **kw)
        return c.post("/order", json=body, headers={"Authorization": "Bearer " + token, "Origin": ORIGIN})

    async def test_only_the_owners_token(self):
        c = await self.make()
        for t in ("p" * 32, "r" * 32, "x" * 32, ""):
            self.assertEqual((await self.order(c, t)).status, 401)
        self.assertEqual(self.sent, [])
        for t, has in ((TOKEN, True), ("r" * 32, False)):
            body = None
            for _ in range(100):
                r = await c.get("/positions", headers={"Authorization": "Bearer " + t})
                if r.status == 200:
                    body = await r.json(); break
                await asyncio.sleep(0.02)
            self.assertEqual("trade" in body, has)
        r = await c.options("/order", headers={"Origin": ORIGIN})
        self.assertIn("POST", r.headers["Access-Control-Allow-Methods"]); self.assertIn("Content-Type", r.headers["Access-Control-Allow-Headers"])

    async def test_off_unless_switched_on(self):
        for value in ("0", "", "-5", "inf", "nan", "yes"):
            c = await self.make(MAX_TRADE=value)
            r = await self.order(c)
            self.assertEqual((r.status, (await r.json())["why"]), (403, "trading is off"), value)
        self.assertEqual([relay.dollars(v) for v in ("3000", "$3,000", None)], [3000.0, 3000.0, 0.0])
        self.assertEqual(self.sent, [])

    async def test_fill_or_kill_body_and_the_no_price(self):
        c = await self.make()
        self.assertEqual((await (await self.order(c)).json())["result"], "filled")
        await self.order(c, id="b" * 36, side="NO")
        yes, no = self.sent
        self.assertEqual((yes["intent"], yes["price"]["value"], yes["quantity"], yes["tif"], yes["type"]),
                         ("ORDER_INTENT_BUY_LONG", "0.8900", 100, "TIME_IN_FORCE_FILL_OR_KILL", "ORDER_TYPE_LIMIT"))
        self.assertEqual((no["intent"], no["price"]["value"]), ("ORDER_INTENT_BUY_SHORT", "0.1100"))   # price.value is the YES price

    async def test_the_cap_counts_the_fee_and_bad_requests_are_refused(self):
        c = await self.make()
        for kw in ({"qty": 3400}, {"qty": 3331}, {"qty": 10 ** 9, "limit": 0.01}):
            r = await self.order(c, **kw)
            self.assertEqual((r.status, (await r.json())["why"]), (400, "over the $3,000 limit"), kw)
        for kw in ({"qty": 1.5}, {"qty": 0}, {"qty": True}, {"qty": -5}, {"limit": 0}, {"limit": 1}, {"limit": "0.5"}, {"side": "yes"}, {"slug": "../x"}, {"id": "short"}):
            self.assertEqual((await self.order(c, **kw)).status, 400, kw)
        self.assertEqual(self.sent, [])
        self.assertEqual((await self.order(c, qty=3330)).status, 200)   # just under $3,000 with its fee: allowed

    async def test_never_twice_and_one_at_a_time(self):
        c = await self.make()
        await self.order(c)
        r = await self.order(c)
        self.assertEqual((await r.json())["why"], "already sent"); self.assertEqual(len(self.sent), 1)
        c.app["state"].ordering = True
        self.assertEqual((await (await self.order(c, id="c" * 36)).json())["why"], "another order is in progress")
        self.assertEqual(len(self.sent), 1)

    async def test_the_other_side_is_refused(self):
        c = await self.make()
        c.app["state"].positions = {"m1": {"side": "NO", "qty": 5}}
        self.assertEqual((await (await self.order(c)).json())["why"], "you hold the other side")
        self.assertEqual(self.sent, [])

    def sell(self, c, token=TOKEN, **kw):
        body = dict({"id": "s" * 36, "slug": "m1", "side": "NO", "qty": 5000, "limit": 0.88}, **kw)
        return c.post("/sell", json=body, headers={"Authorization": "Bearer " + token, "Origin": ORIGIN})

    async def test_selling_what_is_held(self):
        c = await self.make()
        self.held = {"m1": {"netPositionDecimal": "-5000"}, "m2": {"netPositionDecimal": "7.5"}}
        for t in ("p" * 32, "r" * 32, ""):
            self.assertEqual((await self.sell(c, t)).status, 401)
        for kw in (dict(qty=5001), dict(side="YES"), dict(slug="m3")):
            self.assertEqual((await (await self.sell(c, id="t" * 36 + str(len(kw)) + list(kw)[0], **kw)).json())["why"], "you don't hold that many", kw)
        self.assertEqual(self.sent, [])
        self.assertEqual((await self.sell(c)).status, 200)   # over MAX_TRADE: sales are not capped
        await self.sell(c, id="u" * 36, slug="m2", side="YES", qty=7.5, limit=0.6)
        self.assertEqual([(s["intent"], s["quantity"], s["price"]["value"], s["tif"]) for s in self.sent],
                         [("ORDER_INTENT_SELL_SHORT", 5000, "0.1200", "TIME_IN_FORCE_FILL_OR_KILL"), ("ORDER_INTENT_SELL_LONG", 7.5, "0.6000", "TIME_IN_FORCE_FILL_OR_KILL")])
        self.assertEqual((await (await self.sell(c)).json())["why"], "already sent")
        self.assertEqual((await self.sell(c, id="v" * 36, qty=0)).status, 400)
        off = await self.make(MAX_TRADE="0")
        self.assertEqual((await self.sell(off)).status, 403)
        self.assertEqual(len(self.sent), 2)

    async def test_outcomes(self):
        c = await self.make()
        cases = [((409, {"message": "FOK_NOT_FILLED"}), "none"), ((200, {"executions": [{"type": "EXECUTION_TYPE_CANCELED"}]}), "none"),
                 ((200, {"executions": [{"type": "EXECUTION_TYPE_PARTIAL_FILL", "lastShares": "4"}]}), "partial"), ((200, {"id": "x"}), "unknown"),
                 ((500, {}), "unknown"), ((400, {"message": "bad tick"}), "rejected"), ((403, {}), "rejected")]
        for i, (reply, want) in enumerate(cases):
            self.reply = reply
            body = await (await self.order(c, id=str(i) * 36)).json()
            self.assertEqual(body["result"], want, reply)
        self.assertEqual(len(self.sent), len(cases))   # one upstream call each: no retries


class FirstAnswerTests(unittest.IsolatedAsyncioTestCase):
    """The first /positions after a start already names every position: many held markets, slow lookups, a gateway that throttles."""
    N = 24

    async def asyncSetUp(self):
        self.now = self.peak = self.throttled = 0
        self.asked = []

        async def slow(request, body):
            self.now += 1
            self.peak = max(self.peak, self.now)
            await asyncio.sleep(0.03)
            self.now -= 1
            return web.json_response(body)

        async def positions(request):
            return web.json_response({"eof": True, "positions": {"m%d" % i: {"netPositionDecimal": "5", "cost": {"value": "4"},
                "marketMetadata": {"title": "Question %d" % i, "outcome": "Yes", **({"eventSlug": "ev%d" % (i // 2)} if i < 20 else {})}} for i in range(self.N)}})

        async def events(request):
            slug = request.query["slug"]
            self.asked.append(slug)
            if slug == "ev3" and not self.throttled:
                self.throttled = 1
                return web.json_response({}, status=429)
            n = int(slug[2:])
            return await slow(request, [{"slug": slug, "endDate": "2027-01-20T04:59:00Z", "markets": [
                {"slug": "m%d" % i, "question": "Question %d" % i, "title": "Outcome %d" % i, "endDate": "2027-02-20T00:00:00Z"} for i in (2 * n, 2 * n + 1)]}])

        async def market(request):
            slug = request.match_info["slug"]
            self.asked.append(slug)
            return await slow(request, {"market": {"question": "Question " + slug[1:], "title": "Outcome " + slug[1:]}})

        async def balances(request):
            return web.json_response({"balances": [{"currency": "USD", "buyingPower": "10"}]})

        async def activities(request):
            return web.json_response({"activities": []})
        up = web.Application()
        for path, h in ((relay.POSITIONS_PATH, positions), (relay.BALANCES_PATH, balances), (relay.ACTIVITIES_PATH, activities),
                        ("/gw/events", events), ("/gw/market/slug/{slug}", market)):
            up.router.add_get(path, h)
        self.up = TestServer(up)
        await self.up.start_server()
        base = str(self.up.make_url("")).rstrip("/")
        self.client = TestClient(TestServer(relay.make_app(relay.Config({"PM_KEY_ID": "kid", "PM_SECRET": SECRET_32, "RELAY_TOKEN": TOKEN,
            "PM_API_BASE": base, "GATEWAY_BASE": base + "/gw", "CANDIDATES_URL": base + "/none", "WS_BOOKS": "0", "POLL_SECONDS": "1000"}))))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        await self.up.close()

    async def test_every_outcome_is_there_the_first_time(self):
        r = await (await self.client.get("/positions", headers={"Authorization": "Bearer " + TOKEN})).json()
        self.assertEqual({k: p["outcome"] for k, p in r["positions"].items()}, {"m%d" % i: "Outcome %d" % i for i in range(self.N)})
        self.assertEqual(r["balance"], {"buyingPower": 10.0})
        self.assertTrue(all("end" in r["positions"]["m%d" % i] for i in range(20)))
        self.assertEqual(sorted(x for x in self.asked if x[0] == "m"), ["m20", "m21", "m22", "m23"])   # the event record named the rest
        self.assertEqual(self.asked.count("ev3"), 2)                                                   # throttled once, asked again
        self.assertTrue(1 < self.peak <= relay.LOOKUPS_AT_ONCE)


class StreamRoomTests(unittest.TestCase):
    def test_siblings_stop_at_the_cap_and_candidates_at_the_connections_limit(self):
        class Sc:
            candidates = [{"slug": "c%d" % i} for i in range(5)]
            need = {"s%d" % i for i in range(10)}
            def subscribe_set(self): return [c["slug"] for c in self.candidates] + sorted(self.need)
        state = relay.State()
        state.screener = Sc()
        app = {"cfg": relay.Config({"SCREEN_MAX": "8"}), "state": state}
        relay._shadow_sets(app)
        self.assertEqual(state.shadow_wanted, {"c0", "c1", "c2", "c3", "c4", "s0", "s1", "s2"})
        self.assertEqual(state.shadow_over, {"s%d" % i for i in range(3, 10)})
        state.subscribed = set(state.shadow_wanted) | {"old"}            # full, one of them no longer used
        Sc.candidates = Sc.candidates + [{"slug": "new"}]
        relay._shadow_sets(app)
        self.assertIn("new", state.shadow_wanted)                        # a new candidate still gets in
        self.assertNotIn("s3", state.shadow_wanted)
        self.assertTrue(state.shadow_dirty)


class RowMathFixtureTests(unittest.TestCase):
    """rowmath.summarize must reproduce dev/fixtures/rows.json (generated from the scan's own Python, screen.py)."""

    def close(self, a, b):
        if isinstance(a, dict):
            return isinstance(b, dict) and set(a) == set(b) and all(self.close(a[k], b[k]) for k in a)
        if isinstance(a, list):
            return isinstance(b, list) and len(a) == len(b) and all(self.close(x, y) for x, y in zip(a, b))
        if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
            return abs(a - b) <= 2e-6
        return a == b

    def test_every_fixture_case(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "dev", "fixtures", "rows.json"), encoding="utf-8") as f:  # the one shared copy, generated by dev/make_fixtures.py
            fx = json.load(f)
        self.assertGreaterEqual(len(fx["cases"]), 80)
        self.assertEqual(rowmath.CAP, fx["cap"])
        bad = []
        for c in fx["cases"]:
            got = rowmath.summarize(c["md"], c["side"], c["fee"], fx["tiers"])
            if not self.close(json.loads(json.dumps(got)), c["expected"]):
                bad.append(c["name"])
        self.assertEqual(bad, [])


class StreamBooksTests(unittest.IsolatedAsyncioTestCase):
    """Books fed by the markets stream: the book each subscription answers with, live updates, REST fallback, reconnects, reconcile."""

    PX = staticmethod(lambda v: {"value": v, "currency": "USD"})

    def book(self, bid="0.90", ask="0.92", slug=None):
        px = self.PX
        md = {"state": "MARKET_STATE_OPEN", "bids": [{"px": px(bid), "qty": "10"}], "offers": [{"px": px(ask), "qty": "7"}],
              "stats": {"sharesTraded": "5", "openInterest": "9"}}
        if slug:
            md["marketSlug"] = slug
        return md

    async def start(self, cands=("c1", "c2", "c3"), refuse=False, close_after_subscribe=False, throttle_after=None, **extra):
        self.throttle_after = throttle_after
        self.rest = {}              # slug -> (bid, ask) served by the REST book route
        self.rest_calls, self.handshakes, self.subs, self.sockets = [], 0, [], []
        self.cands = list(cands)
        up = upstream_app([])

        async def ws_markets(request):
            h = request.headers
            PUB.verify(base64.b64decode(h["X-PM-Signature"]), f'{h["X-PM-Timestamp"]}GET{request.path}'.encode())
            self.handshakes += 1
            if refuse:
                return web.Response(status=404)
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            self.sockets.append(ws)
            async for m in ws:
                if m.type == web.WSMsgType.TEXT:
                    sub = json.loads(m.data)["subscribe"]
                    self.subs.append(sub)
                    for slug in sub["marketSlugs"]:                # like the real stream: subscribing answers with a full book per market
                        bid, ask = self.rest.get(slug, ("0.90", "0.92"))
                        await ws.send_json({"marketData": self.book(bid, ask, slug), "requestId": sub["requestId"],
                                            "subscriptionType": "SUBSCRIPTION_TYPE_MARKET_DATA"})
                    if close_after_subscribe and self.handshakes == 1:
                        await ws.close()
            return ws

        async def rest_book(request):
            slug = request.match_info["slug"]
            self.rest_calls.append(slug)
            if self.throttle_after is not None and len(self.rest_calls) > self.throttle_after:
                return web.Response(status=429)
            bid, ask = self.rest.get(slug, ("0.90", "0.92"))
            return web.json_response({"marketData": self.book(bid, ask)})

        async def cand(request):
            return web.json_response({"slugs": self.cands, "ends": {"c1": 1797915600, "c2": "soon", "c3": -5},
                                      "meta": {"c1": ["YES", 0.10], "c2": ["NO", 0.11], "c3": ["MAYBE", 0.1], "late": ["YES", 5], "zz": "junk"},
                                      "mkts": {"ev": [1234.5, 7.25], "flat": [10, None], "neg": [-1, 2], "bad": "junk", "short": [5]}})

        up.router.add_get("/v1/ws/markets", ws_markets)
        up.router.add_get("/gw/markets/{slug}/book", rest_book)
        up.router.add_get("/cand.json", cand)
        self.up = TestServer(up)
        await self.up.start_server()
        base = str(self.up.make_url("")).rstrip("/")
        env = {"PM_KEY_ID": "kid", "PM_SECRET": SECRET_32, "RELAY_TOKEN": TOKEN, "PM_API_BASE": base, "POLL_SECONDS": "5",
               "GATEWAY_BASE": base + "/gw", "CANDIDATES_URL": base + "/cand.json", "BOOK_SECONDS": "0.1",
               "DEMAND_SECONDS": "1.5", "CANDIDATE_SECONDS": "0.05", "WS_BACKOFF_SECONDS": "0.05", "RECONCILE_SECONDS": "3600", "REST_GAP_SECONDS": "0", "STREAM_STATS_SECONDS": "0.2"}
        env.update(extra)
        self.client = TestClient(TestServer(relay.make_app(relay.Config(env))))
        await self.client.start_server()
        self.auth = {"Authorization": f"Bearer {TOKEN}"}
        self.state = self.client.app["state"]
        for _ in range(200):                                       # the held markets (one, two) are known before anything asks for books
            if {"one", "two"} <= set(self.state.positions):
                break
            await asyncio.sleep(0.01)

    async def asyncTearDown(self):
        await self.client.close()
        await self.up.close()

    async def books(self, want=(), until=lambda b: True, tries=200):
        for _ in range(tries):
            body = await (await self.client.get("/books", headers=self.auth)).json()
            if set(want) <= set(body["books"]) and until(body):
                return body
            await asyncio.sleep(0.02)
        self.fail("books never matched: %s" % sorted(body["books"]))

    async def push(self, slug, bid, ask="0.92"):
        for ws in self.sockets:
            await ws.send_json({"marketData": self.book(bid, ask, slug), "requestId": "x", "subscriptionType": "SUBSCRIPTION_TYPE_MARKET_DATA"})

    def bid_of(self, body, slug):
        return body["books"][slug]["d"]["marketData"]["bids"][0]["px"]["value"]

    async def test_connects_on_demand_subscribes_and_stops_polling(self):
        await self.start()
        await asyncio.sleep(0.3)
        self.assertEqual(self.handshakes, 0)                       # nobody asked: no connection
        await self.books(["c1", "c2", "c3", "one", "two"])
        self.assertEqual(self.handshakes, 1)
        wanted = {s for sub in self.subs for s in sub["marketSlugs"]}
        self.assertEqual(wanted, {"c1", "c2", "c3", "one", "two"})
        self.assertTrue(all(s["subscriptionType"] == "SUBSCRIPTION_TYPE_MARKET_DATA" for s in self.subs))
        n = len(self.rest_calls)
        await self.books(["c1"])
        await asyncio.sleep(0.5)
        self.assertEqual(len(self.rest_calls), n)                  # the stream feeds the books: no REST polling now
        self.assertEqual(self.state.stream_state, "ok")

    async def test_candidate_end_times_are_read_and_junk_is_dropped(self):
        await self.start()
        await self.books(["c1"])
        self.assertEqual(self.state.cand_ends, {"c1": 1797915600})

    async def test_subscriptions_are_chunked_at_100(self):
        await self.start(cands=["m%d" % i for i in range(150)])
        await self.books(["m0", "m149"])
        sizes = sorted(len(s["marketSlugs"]) for s in self.subs)
        self.assertEqual(sizes, [52, 100])                         # 150 candidates + 2 held markets
        self.assertEqual(len({s["requestId"] for s in self.subs}), 2)

    async def test_stream_message_replaces_book_and_quiet_books_stay_current(self):
        await self.start()
        body = await self.books(["c1", "c2"])
        self.assertEqual(self.bid_of(body, "c1"), "0.90")
        await self.push("c1", "0.85")
        body = await self.books(["c1"], until=lambda b: self.bid_of(b, "c1") == "0.85")
        self.assertEqual(self.bid_of(body, "c1"), "0.85")
        await asyncio.sleep(1.1)                                   # c2 has had no message for a while
        body = await self.books(["c2"])
        self.assertLess(self.state.books["c2"][0], time.time() - 1.0)
        self.assertGreaterEqual(body["books"]["c2"]["at"], body["asOf"] - 1)   # but its book is current while the stream is up

    async def test_message_for_unsubscribed_market_is_ignored(self):
        await self.start()
        await self.books(["c1"])
        await self.push("zzz", "0.50")
        await asyncio.sleep(0.2)
        self.assertNotIn("zzz", self.state.books)

    async def test_refused_stream_falls_back_to_rest_polling(self):
        await self.start(refuse=True)
        await self.books(["c1", "c2"])
        n = len(self.rest_calls)
        await asyncio.sleep(0.5)
        self.assertGreater(len(self.rest_calls), n)                # polling continues
        self.assertGreaterEqual(self.handshakes, 2)                # and the stream is retried with backoff
        self.assertNotEqual(self.state.stream_state, "ok")

    async def test_reconnects_after_the_server_closes(self):
        await self.start(close_after_subscribe=True)
        await self.books(["c1"])
        for _ in range(200):
            if self.handshakes >= 2 and self.state.stream_state == "ok":
                break
            await asyncio.sleep(0.02)
        self.assertGreaterEqual(self.handshakes, 2)
        self.assertEqual(self.state.stream_state, "ok")

    async def test_stream_closes_when_demand_ends(self):
        await self.start(DEMAND_SECONDS="0.4")
        await self.books(["c1"])
        await asyncio.sleep(1.0)
        self.assertEqual(self.state.stream_state, "off")
        self.assertTrue(all(ws.closed for ws in self.sockets))
        await self.books(["c1"])                                   # a new request brings it back
        for _ in range(100):
            if self.handshakes == 2:
                break
            await asyncio.sleep(0.02)
        self.assertEqual(self.handshakes, 2)

    async def test_new_candidates_are_subscribed_while_connected(self):
        await self.start()
        await self.books(["c1"])
        self.cands.append("late")
        self.state.cand_at = None                                  # let the next pass re-read the list
        await self.books(["late"])
        self.assertIn("late", [s for sub in self.subs for s in sub["marketSlugs"]])
        self.assertEqual(self.handshakes, 1)                       # same connection

    async def test_rest_refresh_never_overwrites_a_newer_stream_book(self):
        await self.start()
        await self.books(["c1"])
        self.state.books["c1"] = (time.time() + 60, json.dumps({"marketData": self.book("0.11")}))
        await relay.refresh_books(self.client.app)
        self.assertEqual(json.loads(self.state.books["c1"][1])["marketData"]["bids"][0]["px"]["value"], "0.11")

    async def test_recheck_confirms_quiet_books_and_replaces_missed_ones(self):
        await self.start()
        await self.books(["c1", "c2", "c3"])
        old = json.dumps({"marketData": self.book("0.50")})
        same = self.state.books["c3"][1]
        self.state.books["c1"] = (time.time() - 120, old)          # silent for 2 min and different from REST: missed updates
        self.state.books["c2"] = (time.time() - 5, old)            # heard 5 s ago: not re-read
        self.state.books["c3"] = (time.time() - 120, same)         # silent but right: confirmed
        self.rest_calls.clear()
        with self.assertLogs("relay", level="INFO") as cm:
            await relay.recheck(self.client.app)
        self.assertEqual(sorted(self.rest_calls), ["c1", "c3"])
        body = await self.books(["c1", "c2", "c3"])
        self.assertEqual(self.bid_of(body, "c1"), "0.90")
        self.assertEqual(self.bid_of(body, "c2"), "0.50")
        self.assertIs(self.state.books["c3"][1], same)
        self.assertGreater(self.state.books["c3"][0], time.time() - 5)
        self.assertIn("due=2 same=1 replaced=1 failed=0 throttled=0", "\n".join(cm.output))

    async def test_a_quiet_book_is_not_served_as_current(self):
        await self.start()
        await self.rows(want=["c1"])
        self.state.books["c1"] = (time.time() - 300, self.state.books["c1"][1])
        status, body = await self.rows(want=["c1"])
        self.assertGreater(body["asOf"] - body["rows"]["c1"]["at"], body["staleAfter"])
        self.assertGreater((await self.books(["c1"]))["asOf"] - (await self.books(["c1"]))["books"]["c1"]["at"], 200)

    async def test_dropped_candidates_leave_memory_and_responses(self):
        await self.start()
        await self.books(["c1", "c3"])
        self.cands.remove("c3")
        self.state.cand_at = None
        for _ in range(100):
            if "c3" not in self.state.books:
                break
            await asyncio.sleep(0.03)
        self.assertNotIn("c3", self.state.books)
        await self.push("c3", "0.40")                              # still subscribed on the wire, but ignored
        await asyncio.sleep(0.2)
        self.assertNotIn("c3", (await self.books(["c1"]))["books"])

    async def test_stream_fills_every_book_with_no_rest_requests_even_when_rest_is_throttled(self):
        await self.start(throttle_after=0)                                     # every REST book request would get a 429
        body = await self.books(["c1", "c2", "c3", "one", "two"])
        self.assertEqual(self.rest_calls, [])                                  # the stream alone filled them
        self.assertEqual(self.state.stream_state, "ok")
        await self.push("c1", "0.77")
        body = await self.books(["c1"], until=lambda b: self.bid_of(b, "c1") == "0.77")
        self.assertEqual(self.rest_calls, [])

    async def rows(self, tok=None, want=(), until=lambda b: True, tries=200):
        hdr = self.auth if tok is None else {"Authorization": f"Bearer {tok}"}
        for _ in range(tries):
            r = await self.client.get("/rows", headers=hdr)
            if r.status != 200:
                return r.status, None
            body = await r.json()
            if set(want) <= set(body["rows"]) and until(body):
                return 200, body
            await asyncio.sleep(0.02)
        self.fail("rows never matched")

    async def test_rows_carry_summaries_for_every_tier_and_only_for_candidates_with_meta(self):
        await self.start()
        status, body = await self.rows(want=["c1", "c2", "c3", "one", "two"])
        self.assertEqual(body["scope"], "full")
        self.assertEqual(body["tiers"], [5, 10, 20, 50, 100, 200, 500, 1000])
        c1, c2, c3, one = (body["rows"][k]["s"] for k in ("c1", "c2", "c3", "one"))
        self.assertEqual(c1["o"], 1)
        self.assertAlmostEqual(c1["p"], 0.91)
        self.assertEqual(body["rows"]["c1"]["m"], ["YES", 0.10])     # the side and fee the lines were computed for: the page checks them against its own row
        self.assertNotIn("m", body["rows"]["c3"])
        self.assertNotIn("m", body["rows"]["one"])
        self.assertEqual(c1["L"]["p0"], 0.92)                        # YES buys the offers
        self.assertEqual(c1["L"]["w"], {})                           # a 7-contract offer pays nothing near $10
        self.assertEqual(c2["L"]["p0"], 0.10)                        # NO buys against the bids at 1 - bid
        self.assertIsNone(c3["L"])                                   # meta with an unknown side is dropped: no lines, the probability still comes
        self.assertAlmostEqual(c3["p"], 0.91)
        self.assertIsNone(one["L"])                                  # held market that is not a candidate: probability only
        self.assertAlmostEqual(one["p"], 0.91)
        self.assertEqual(c1["st"]["oi"], 9.0)
        self.assertNotIn("late", self.state.cand_meta)               # fee out of range
        self.assertNotIn("zz", self.state.cand_meta)
        self.assertEqual(self.state.cand_mkts, {"ev": (1234.5, 7.25), "flat": (10.0, None)})   # the scan's market totals; unusable entries are dropped

    async def test_rows_follow_the_stream_and_deep_books_pay_each_tier(self):
        await self.start()
        await self.rows(want=["c1"])
        deep = {"state": "MARKET_STATE_OPEN", "marketSlug": "c1", "bids": [{"px": self.PX("0.90"), "qty": "500"}],
                "offers": [{"px": self.PX("0.92"), "qty": "4000"}], "stats": {"openInterest": "7", "sharesTraded": "99"}}
        for ws in self.sockets:
            await ws.send_json({"marketData": deep, "requestId": "x", "subscriptionType": "SUBSCRIPTION_TYPE_MARKET_DATA"})
        status, body = await self.rows(want=["c1"], until=lambda b: len(b["rows"]["c1"]["s"]["L"]["w"]) == 6)
        w = body["rows"]["c1"]["s"]["L"]["w"]
        self.assertEqual(sorted(w, key=int), ["5", "10", "20", "50", "100", "200"])
        self.assertAlmostEqual(w["10"][0], rowmath.walk([(0.92, 4000.0, 0.10)], 10)[0], places=4)   # stake to win $10 at the 92c offer with a 10% fee
        self.assertEqual(body["rows"]["c1"]["s"]["st"]["oi"], 7.0)

    async def test_rows_tokens_public_token_reads_rows_only(self):
        pub = "P" * 30
        await self.start(PUBLIC_TOKEN=pub)
        status, _ = await self.rows(tok="nope")
        self.assertEqual(status, 401)
        r = await self.client.get("/rows")
        self.assertEqual(r.status, 401)
        status, body = await self.rows(tok=pub, want=["c1"])
        self.assertEqual((status, body["scope"]), (200, "public"))
        for path in ("/positions", "/books"):
            r = await self.client.get(path, headers={"Authorization": f"Bearer {pub}"})
            self.assertEqual(r.status, 401, path)
        r = await self.client.get("/rows", headers={"Authorization": "Bearer " + "x" * 30})
        self.assertEqual(r.status, 401)

    async def test_public_token_is_off_unless_configured(self):
        await self.start()
        r = await self.client.get("/rows", headers={"Authorization": "Bearer "})
        self.assertEqual(r.status, 401)

    async def test_tiers_can_be_configured_and_junk_is_dropped(self):
        await self.start(TIERS="5, 25,x,-3,25")
        status, body = await self.rows(want=["c1"])
        self.assertEqual(body["tiers"], [5, 25])

    async def test_rows_log_counts_only(self):
        with self.assertLogs("relay", level="INFO") as cm:
            await self.start()
            await self.rows(want=["c1", "c2", "c3", "one", "two"])
        lines = [x for x in cm.output if "rows: served=" in x]
        self.assertTrue(lines)
        self.assertRegex(lines[-1], r"rows: served=5 unreadable=0 with_meta=2")
        for line in lines:
            for slug in ("c1", "c2", "c3", "one", "two"):
                self.assertNotRegex(line, r"\b%s\b" % slug)

    async def test_stats_line_counts_messages_without_slugs(self):
        with self.assertLogs("relay", level="INFO") as cm:
            await self.start()
            await self.books(["c1", "c2", "c3"])
            await self.push("c1", "0.80")
            await self.push("c2", "0.81")
            await self.books(["c1"], until=lambda b: self.bid_of(b, "c2") == "0.81")
            await asyncio.sleep(0.6)
        lines = [x for x in cm.output if "stream stats:" in x]
        self.assertTrue(lines)
        self.assertRegex(lines[-1], r"msgs=7 \(\+\d+\) distinct=5 subscribed=5 books=5 wanted=5 cap=600")
        for line in lines:
            for slug in ("c1", "c2", "c3", "one", "two"):
                self.assertNotRegex(line, r"\b%s\b" % slug)

    async def test_recheck_takes_the_oldest_first_up_to_the_cap(self):
        await self.start(RECHECK_MAX="2")
        await self.books(["c1", "c2", "c3", "one", "two"])
        for i, k in enumerate(["c1", "c2", "c3", "one", "two"]):
            self.state.books[k] = (time.time() - 500 + i * 60, self.state.books[k][1])
        seen = []
        for _ in range(3):
            self.rest_calls.clear()
            await relay.recheck(self.client.app)
            seen.append(sorted(self.rest_calls))
        self.assertEqual(seen, [["c1", "c2"], ["c3", "one"], ["two"]])

    async def test_throttled_recheck_is_not_counted_as_failure(self):
        await self.start()
        await self.books(["c1", "c2", "c3", "one", "two"])
        for k, (_, text) in list(self.state.books.items()):
            self.state.books[k] = (time.time() - 120, text)
        self.throttle_after = 0
        with self.assertLogs("relay", level="INFO") as cm:
            await relay.recheck(self.client.app)
        self.assertIn("failed=0 throttled=1", "\n".join(cm.output))
        self.assertGreater(self.state.rest_cool_until, time.monotonic())

    async def test_logs_carry_no_slugs(self):
        with self.assertLogs("relay", level="INFO") as cm:
            await self.start(close_after_subscribe=True)
            await self.books(["c1"])
            await asyncio.sleep(0.4)
        lines = [x for x in cm.output if "relay:stream" in x]
        self.assertTrue(lines)
        for line in lines:
            for slug in ("c1", "c2", "c3", "one", "two"):
                self.assertNotRegex(line, r"\b%s\b" % slug)


class ShadowStreamTests(unittest.IsolatedAsyncioTestCase):
    """The shadow screening's hooks in the stream: its markets are subscribed and their books kept apart from the served books."""
    start = StreamBooksTests.start
    asyncTearDown = StreamBooksTests.asyncTearDown
    book = StreamBooksTests.book
    PX = staticmethod(StreamBooksTests.PX)
    books = StreamBooksTests.books
    push = StreamBooksTests.push

    async def test_shadow_markets_are_subscribed_and_kept_apart_from_the_served_books(self):
        await self.start()
        await self.books(["c1", "c2", "c3", "one", "two"])
        self.assertIsNone(self.state.screener)                     # RELAY_SCREEN is off by default
        self.state.shadow_keep = self.state.shadow_wanted = {"s1", "s2"}
        self.state.shadow_dirty = True
        await self.push("c1", "0.88")                              # any stream message lets the loop notice
        for _ in range(200):
            if {"s1", "s2"} <= set(self.state.shadow_books):
                break
            await asyncio.sleep(0.02)
        self.assertEqual({"s1", "s2"} & {s for sub in self.subs for s in sub["marketSlugs"]}, {"s1", "s2"})
        self.assertEqual(self.state.shadow_books["s1"]["bids"][0]["px"]["value"], "0.90")
        self.assertNotIn("s1", self.state.books)                   # served books are untouched
        body = await self.books(["c1"])
        self.assertNotIn("s1", body["books"])
        self.assertFalse(self.state.shadow_dirty)

    async def test_every_new_connection_starts_the_screening_waits_over(self):
        await self.start()
        calls = []

        class Sc:
            def restart_waits(self):
                calls.append(1)
        self.state.screener = Sc()
        await relay.stop_stream(self.client.app)
        await self.books(["c1"])                                   # demand: a new connection
        self.assertEqual(calls, [1])

    async def test_a_market_already_streamed_for_the_served_books_is_copied_to_the_shadow(self):
        # live 2026-12-20: such a market is not subscribed again and a quiet one never sends another book, so the shadow never had it
        await self.start()
        await self.books(["c1", "c2"])
        self.assertIn("c1", self.state.books)
        self.assertNotIn("c1", self.state.shadow_books)
        self.state.shadow_keep = {"c1", "zz"}
        relay._seed_shadow_from_served(self.state)
        self.assertEqual(set(self.state.shadow_books), {"c1"})
        self.assertEqual(self.state.shadow_books["c1"]["marketSlug"], "c1")

    async def test_shadow_books_are_dropped_when_the_stream_stops(self):
        await self.start()
        await self.books(["c1"])
        self.state.shadow_keep = self.state.shadow_wanted = {"s1"}
        self.state.shadow_dirty = True
        await self.push("c1", "0.88")
        for _ in range(200):
            if "s1" in self.state.shadow_books:
                break
            await asyncio.sleep(0.02)
        self.assertIn("s1", self.state.shadow_books)
        await stop_demand(self)
        self.assertEqual(self.state.shadow_books, {})


class ScreenSwitchTests(unittest.TestCase):
    """RELAY_SCREEN turns the relay's own screening and /rowlist on; the old name SCREEN_SHADOW still works until RELAY_SCREEN is set."""
    BASE = {"PM_KEY_ID": "kid", "PM_SECRET": SECRET_32, "RELAY_TOKEN": TOKEN}

    def on(self, **extra):
        return relay.Config(dict(self.BASE, **extra)).screen_on

    def test_the_switch(self):
        self.assertFalse(self.on())
        self.assertTrue(self.on(RELAY_SCREEN="1"))
        self.assertTrue(self.on(SCREEN_SHADOW="1"))                       # the old name
        self.assertFalse(self.on(RELAY_SCREEN="0", SCREEN_SHADOW="1"))   # the new name wins when both are set
        self.assertTrue(self.on(RELAY_SCREEN=" 1 ", SCREEN_SHADOW="0"))
        self.assertFalse(self.on(RELAY_SCREEN="yes"))


class RowsServeTheRelaysOwnListTests(unittest.IsolatedAsyncioTestCase):
    """Cutover: while the relay's own list is fresh it decides what /rows serves (its rows with its side and fee, plus held markets); when it is missing or stale the scan's candidates.json does (the fallback)."""
    start = StreamBooksTests.start
    asyncTearDown = StreamBooksTests.asyncTearDown
    book = StreamBooksTests.book
    PX = staticmethod(StreamBooksTests.PX)
    books = StreamBooksTests.books
    rows = StreamBooksTests.rows
    push = StreamBooksTests.push

    def own_list(self, *rows, end=None, fresh=True):
        self.state.rowlist_doc = {"v": 1, "rows": [dict(slug=s, side=side, fee=fee, **({"end": end} if end else {})) for s, side, fee in rows]}
        self.state.rowlist_at = time.monotonic() - (0 if fresh else 10_000)
        relay._adopt_screen_rows(self.client.app)

    async def test_a_row_only_the_relays_list_has_is_served_with_its_side_and_fee(self):
        await self.start()
        await self.books(["c1"])
        self.state.shadow_keep = self.state.shadow_wanted = {"s1"}      # the screening streams it (it is not a scan candidate)
        self.state.shadow_dirty = True
        await self.push("c1", "0.88")
        for _ in range(200):
            if "s1" in self.state.shadow_books:
                break
            await asyncio.sleep(0.02)
        self.assertNotIn("s1", self.state.books)
        _, body = await self.rows(want=["c1"])
        self.assertNotIn("s1", body["rows"])                            # before: no live numbers for it
        self.own_list(("s1", "NO", 0.07))
        self.assertIn("s1", self.state.books)                           # its book is there at once: a quiet market sends no second snapshot
        _, body = await self.rows(want=["s1"])
        self.assertEqual(body["rows"]["s1"]["m"], ["NO", 0.07])
        self.assertEqual(body["rows"]["s1"]["s"]["L"]["p0"], 0.10)      # NO buys against the bids at 1 - bid
        await self.push("s1", "0.80")                                   # and it follows the stream from then on
        await self.rows(want=["s1"], until=lambda b: b["rows"]["s1"]["s"]["L"]["p0"] == 0.20)

    async def test_a_row_of_the_relays_list_that_is_not_streamed_yet_gets_subscribed(self):
        await self.start()
        await self.books(["c1"])
        self.own_list(("fresh", "YES", 0.1))
        _, body = await self.rows(want=["fresh"])
        self.assertEqual(body["rows"]["fresh"]["m"], ["YES", 0.1])
        self.assertIn("fresh", {x for sub in self.subs for x in sub["marketSlugs"]})

    async def test_the_relays_side_and_fee_come_before_the_scans(self):
        await self.start()
        _, body = await self.rows(want=["c1"])
        self.assertEqual(body["rows"]["c1"]["m"], ["YES", 0.10])        # the scan's
        self.own_list(("c1", "NO", 0.2))
        _, body = await self.rows(want=["c1"], until=lambda b: b["rows"]["c1"].get("m") == ["NO", 0.2])
        self.assertEqual(body["rows"]["c1"]["s"]["L"]["p0"], 0.10)

    async def test_a_row_that_leaves_the_relays_list_stops_being_served(self):
        await self.start()
        await self.books(["c1"])
        self.own_list(("fresh", "YES", 0.1))
        await self.rows(want=["fresh"], until=lambda b: "c1" not in b["rows"])      # c1 (a scan candidate) is not in the relay's list: not served
        self.state.shadow_books["c1"] = self.book(slug="c1")                         # the screening streams its own candidates, so a row that comes back gets its book at once
        self.own_list(("c1", "YES", 0.1))
        await self.rows(want=["c1"], until=lambda b: "fresh" not in b["rows"])

    async def test_while_the_relays_list_is_fresh_it_decides_and_the_scans_candidates_wait_as_the_fallback(self):
        await self.start()
        _, body = await self.rows(want=["c1", "c2", "c3", "one", "two"])        # no relay list yet: the scan's candidates and the held markets
        self.assertEqual(body["rows"]["c1"]["m"], ["YES", 0.10])
        self.own_list(("c1", "NO", 0.2), ("fresh", "YES", 0.1))                  # the relay's list: c1 and a market the scan lacks; c2 and c3 are not in it
        _, body = await self.rows(want=["fresh"], until=lambda b: "c2" not in b["rows"] and "c3" not in b["rows"])
        self.assertEqual(set(body["rows"]), {"c1", "fresh", "one", "two"})       # held markets stay
        self.assertEqual(body["rows"]["c1"]["m"], ["NO", 0.2])                   # its side and fee, not the scan's
        self.state.shadow_books["c2"] = self.book(slug="c2")                     # the screening holds c2's book too (it is subscribed)
        self.own_list(("c1", "NO", 0.2), ("fresh", "YES", 0.1), fresh=False)     # the relay's list goes stale: back to the scan's
        _, body = await self.rows(want=["c2"], until=lambda b: b["rows"]["c1"].get("m") == ["YES", 0.10] and "fresh" not in b["rows"])
        self.assertEqual(body["rows"]["c2"]["m"], ["NO", 0.11])
        self.assertIn("c2", self.state.books)                                    # seeded from the screening's copy: a quiet market sends no second snapshot

    async def test_no_relay_list_means_the_scans_candidates_decide(self):
        await self.start()
        self.assertIsNone(self.state.rowlist_doc)
        _, body = await self.rows(want=["c1", "c2", "c3", "one", "two"])
        self.assertEqual(set(body["rows"]), {"c1", "c2", "c3", "one", "two"})

    async def test_a_held_market_takes_its_end_time_from_the_relays_list_while_fresh(self):
        await self.start()
        self.own_list(("one", "YES", 0.1), end=1800000000)
        r = await self.client.get("/positions", headers=self.auth)
        self.assertEqual(r.status, 200)
        self.assertEqual((await r.json())["positions"]["one"]["end"], 1800000000)
        self.own_list(("one", "YES", 0.1), end=1800000000, fresh=False)
        body = await (await self.client.get("/positions", headers=self.auth)).json()
        self.assertNotEqual(body["positions"]["one"].get("end"), 1800000000)

    async def test_unreadable_rows_in_the_list_are_ignored(self):
        await self.start()
        self.state.rowlist_doc = {"rows": [{"slug": "a"}, {"slug": "b", "side": "MAYBE", "fee": 0.1}, {"slug": "c", "side": "YES", "fee": 7}, "junk", {"slug": "ok", "side": "YES", "fee": 0.1}]}
        relay._adopt_screen_rows(self.client.app)
        self.assertEqual(self.state.screen_slugs, ["ok"])
        self.assertEqual(self.state.screen_meta, {"ok": ("YES", 0.1)})


class ShadowLoopTests(unittest.IsolatedAsyncioTestCase):
    """The whole shadow loop with RELAY_SCREEN=1: events from a fake gateway, books from the fake stream, a row list comes out and is compared with the scan's."""
    start = StreamBooksTests.start
    asyncTearDown = StreamBooksTests.asyncTearDown
    book = StreamBooksTests.book
    PX = staticmethod(StreamBooksTests.PX)
    books = StreamBooksTests.books

    async def test_screens_stream_books_and_compares_with_the_scans_list(self):
        from unittest import mock
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import test_rowlist as trl
        real_config = relay.rowlist.screen.Config
        with mock.patch.object(relay.rowlist.screen, "get_json", trl.fake_get_json), \
                mock.patch.object(relay.rowlist.screen, "Config", lambda **kw: real_config(now=trl.NOW)):
            await self.start(cands=["c1"], RELAY_SCREEN="1", SCREEN_SECONDS="0.05", EVENTS_SECONDS="1000", COMPARE_SECONDS="0.1", SCREEN_TTL_SECONDS="1000")
            with self.assertLogs("relay", level="INFO") as logs:
                await self.books(["c1"])
                for _ in range(300):
                    if any("shadow screen:" in m for m in logs.output) and any("shadow compare" in m for m in logs.output):
                        break
                    await asyncio.sleep(0.05)
            text = "\n".join(logs.output)
            self.assertIn("shadow events:", text)
            self.assertIn("shadow screen:", text)
            self.assertIn("shadow compare", text)                  # (the fake rows url answers with something that is not a row list: counted, not fatal)
            self.assertIsNotNone(self.state.shadow_doc)
            self.assertTrue(self.state.screener.candidates)
            cands = {it["slug"] for it in self.state.screener.candidates}
            for _ in range(100):                                   # the subscribe message goes out a moment after the first pass
                if cands & {s for sub in self.subs for s in sub["marketSlugs"]}:
                    break
                await asyncio.sleep(0.05)
            self.assertTrue(cands & {s for sub in self.subs for s in sub["marketSlugs"]})


class RowlistEndpointTests(unittest.IsolatedAsyncioTestCase):
    """/rowlist serves the relay's own screened list (the scan's rows.json format) when it is complete and fresh; otherwise 503 and the page uses the scan's file."""
    start = StreamBooksTests.start
    asyncTearDown = StreamBooksTests.asyncTearDown
    book = StreamBooksTests.book
    PX = staticmethod(StreamBooksTests.PX)
    books = StreamBooksTests.books
    PUB = "pub-" + "p" * 28

    def _patched(self):
        from unittest import mock
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import test_rowlist as trl
        real_config = relay.rowlist.screen.Config
        return trl, (mock.patch.object(relay.rowlist.screen, "get_json", trl.fake_get_json),
                     mock.patch.object(relay.rowlist.screen, "Config", lambda **kw: real_config(now=trl.NOW)))

    async def test_serves_the_complete_list_with_either_token_and_refuses_the_rest(self):
        trl, (p1, p2) = self._patched()
        with p1, p2:
            await self.start(cands=["c1"], RELAY_SCREEN="1", SCREEN_SECONDS="0.05", EVENTS_SECONDS="1000", COMPARE_SECONDS="1000", SCREEN_TTL_SECONDS="1000", PUBLIC_TOKEN=self.PUB)
            self.assertEqual((await self.client.get("/rowlist")).status, 401)
            self.assertEqual((await self.client.get("/rowlist", headers={"Authorization": "Bearer nope"})).status, 401)
            seen = set()
            body = None
            for _ in range(400):                      # the first asks are 503 "starting" (and wake the stream and the screening)
                r = await self.client.get("/rowlist", headers=self.auth)
                if r.status == 200:
                    body = await r.json()
                    break
                seen.add((r.status, (await r.json())["error"]))
                await asyncio.sleep(0.05)
            self.assertIsNotNone(body, "never became ready")
            self.assertTrue(seen <= {(503, "starting")}, seen)
            self.assertEqual((body["src"], body["scope"], body["v"]), ("relay", "full", 1))
            self.assertIsInstance(body["age"], int)
            self.assertEqual(body["rows"], self.state.rowlist_doc["rows"])
            self.assertTrue(all({"slug", "event", "title", "side", "fee", "end", "grp", "s"} <= set(r) for r in body["rows"]))   # (the fake stream's flat books may qualify nothing; the format is tested in test_rowlist)
            pub = await (await self.client.get("/rowlist", headers={"Authorization": "Bearer " + self.PUB})).json()
            self.assertEqual((pub["scope"], pub["rows"]), ("public", body["rows"]))
            self.state.rowlist_at -= 10_000            # an old list is never served
            r = await self.client.get("/rowlist", headers=self.auth)
            self.assertEqual((r.status, (await r.json())["error"]), (503, "starting"))

    async def test_screening_off_answers_off(self):
        await self.start(cands=["c1"])
        r = await self.client.get("/rowlist", headers=self.auth)
        self.assertEqual((r.status, (await r.json())["error"]), (503, "off"))


async def stop_demand(test):
    for _ in range(300):
        if test.state.stream_state == "off":
            return
        await asyncio.sleep(0.02)
    test.fail("the stream never stopped")


class DockerfileTests(unittest.TestCase):
    def test_every_module_the_relay_imports_is_copied_into_the_image(self):
        import re
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        root = os.path.dirname(here)
        docker = open(os.path.join(here, "Dockerfile"), encoding="utf-8").read()
        copied = {os.path.basename(x) for line in docker.splitlines() if line.startswith("COPY ") for x in line.split()[1:-1]}
        local = lambda mod: os.path.exists(os.path.join(here, mod + ".py")) or os.path.exists(os.path.join(root, mod + ".py"))
        for name in ("relay.py", "rowlist.py"):
            src = open(os.path.join(here, name), encoding="utf-8").read()
            for mod in re.findall(r"^\s*(?:import|from)\s+(\w+)", src, re.M):
                if local(mod):
                    self.assertIn(mod + ".py", copied, f"{name} imports {mod}, which the Dockerfile does not COPY")
        self.assertIn("relay.py", copied)


class ProbeTests(unittest.TestCase):
    def test_probe_reports_types_not_values(self):
        payload = {"positions": {"secret-slug": {
            "netPositionDecimal": "-12.5", "avgPx": "0.2731", "cost": {"value": "3.41", "currency": "USD"},
            "marketMetadata": {"title": "Private Title"}}}}
        out = repr(relay.probe_payload(payload))
        for leaked in ("secret-slug", "12.5", "0.2731", "3.41", "Private Title", "USD"):
            self.assertNotIn(leaked, out)
        self.assertIn("title:str(text)", out)
        self.assertIn("decimals=4", out)

if __name__ == "__main__":
    unittest.main()
