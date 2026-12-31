"""Stops on held positions, in LOG-ONLY mode: watch the bid and record what would have been sold.

Nothing here places an order, and there is no code path that could: a fired stop only writes a record.

A stop is set on one held position at a price of the held side. It fires when that side's best bid has stayed
at or under the price for `hold` seconds. The quantity is worked out at that moment: everything held except one
contract. Watching does not depend on a page being open: a small markets-stream connection of its own carries
just the watched markets, and the public REST book (cached upstream for up to 30 s) covers what it has not delivered.

Records are private (they name markets and sizes): they go to one JSON file on the service's volume, never to the log.
"""

import asyncio
import json
import logging
import os
import time

log = logging.getLogger("relay")

KEEP = 1.0             # contracts a stop never sells
MAX_STOPS = 50
TICK = 1.0             # seconds between looks at the watched books
REST_EVERY = 5.0       # least spacing of REST book reads for a market the stream has not delivered
SEEN_STALE = 60.0      # a book not confirmed for this long is not trusted: the stop shows as not watching
CHECK_EVERY = 60.0     # how often the positions are read, to drop stops on positions that are gone
MISSES = 3             # successive reads without the position before its stop is dropped


def best_first(md, side):
    """The held side's bids as [(price, contracts)], best first. NO is sold into the YES offers at 1 - price."""
    out = []
    for x in (md.get("bids") if side == "YES" else md.get("offers")) or []:
        try:
            px = x.get("px")
            px = float(px.get("value") if isinstance(px, dict) else px)
            qty = float(x.get("qty"))
        except (AttributeError, TypeError, ValueError):
            continue
        if 0 < px < 1 and qty > 0:
            out.append((px if side == "YES" else round(1 - px, 4), qty))
    return sorted(out, reverse=True)


def is_open(md):
    return md.get("state") in (None, "", "MARKET_STATE_OPEN")


def walk(levels, qty, fee):
    """What selling `qty` into these bids would bring after fees: (contracts the book takes, dollars, average price)."""
    left, got, gross = qty, 0.0, 0.0
    for price, size in levels:
        take = min(size, left)
        got += take * (price - fee * price * (1 - price))
        gross += take * price
        left -= take
        if left <= 1e-9:
            break
    sold = qty - max(left, 0.0)
    return sold, got, (gross / sold if sold else 0.0)


class Stops:
    def __init__(self, path=None, hold=20.0):
        self.path = path          # None: memory only, so a restart loses the stops
        self.hold = hold
        self.items = {}           # slug -> record, as saved
        self.durable = False      # the last save reached the file
        self.below = {}           # slug -> (monotonic, epoch) since when the bid has been at or under the stop
        self.books = {}           # slug -> marketData
        self.seen = {}            # slug -> monotonic time the book was last known current
        self.rest_at = {}
        self.streamed = set()     # delivered by the stream on the current connection
        self.misses = {}
        self.checked = 0.0
        self.wake = None
        self.stream = None        # (frozenset of slugs, task)
        self.stream_retry = 0.0
        self.alive_at = None      # monotonic time the watch loop last went round
        self.fails = None         # last problem, to log only on change

    # ---- storage ----

    def load(self):
        if not self.path:
            log.warning("stops: no volume, so stops are kept in memory only and a restart loses them")
            return
        try:
            with open(self.path) as f:
                items = json.load(f)["stops"]
            self.items = {k: v for k, v in items.items() if isinstance(v, dict) and "price" in v}
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("stops: the saved file could not be read: %s", type(e).__name__)
            try:
                os.replace(self.path, self.path + ".bad")
            except OSError:
                pass
        self.save()
        log.info("stops: loaded=%d armed=%d durable=%s", len(self.items), len(self.armed()), self.durable)

    def save(self):
        if not self.path:
            return
        try:
            with open(self.path + ".tmp", "w") as f:
                json.dump({"stops": self.items}, f)
            os.replace(self.path + ".tmp", self.path)
            self.durable = True
        except OSError as e:
            self.durable = False
            log.warning("stops: could not be saved: %s", type(e).__name__)

    # ---- changes ----

    def armed(self):
        return [k for k, v in self.items.items() if v.get("state") == "armed"]

    def set(self, slug, side, price, fee):
        self.items[slug] = {"side": side, "price": round(float(price), 4), "fee": float(fee), "set": int(time.time()), "state": "armed"}
        self.below.pop(slug, None)
        self.misses.pop(slug, None)
        self.save()
        log.info("stops: set armed=%d", len(self.armed()))
        self.poke()

    def remove(self, slug, why="removed"):
        if self.items.pop(slug, None) is None:
            return False
        for d in (self.below, self.books, self.seen, self.rest_at, self.misses):
            d.pop(slug, None)
        self.save()
        log.info("stops: %s armed=%d", why, len(self.armed()))
        self.poke()
        return True

    def poke(self):
        if self.wake is not None:
            self.wake.set()

    def watching(self, slug):
        now = time.monotonic()
        return (self.alive_at is not None and now - self.alive_at <= 30
                and slug in self.seen and now - self.seen[slug] <= SEEN_STALE)

    def public(self):
        """What the owner's page is told."""
        out = {}
        for slug, r in self.items.items():
            q = {k: r[k] for k in ("side", "price", "set", "state") if k in r}
            if "fired" in r:
                q["fired"] = r["fired"]
            if r.get("state") == "armed":
                q["watching"] = self.watching(slug)
            out[slug] = q
        return out

    # ---- watching ----

    def take(self, slug, md, streamed=False):
        self.books[slug] = md
        self.seen[slug] = time.monotonic()
        if streamed:
            self.streamed.add(slug)

    async def judge(self, slug, positions):
        """One look at one armed stop; fires it when the bid has been low long enough."""
        r = self.items.get(slug)
        if not r or r.get("state") != "armed":
            return
        md, seen = self.books.get(slug), self.seen.get(slug)
        if md is None or time.monotonic() - seen > SEEN_STALE or not is_open(md):
            self.below.pop(slug, None)
            return
        levels = best_first(md, r["side"])
        bid = levels[0][0] if levels else 0.0       # an open market with nobody bidding is as far down as it gets
        if bid > r["price"] + 1e-9:
            self.below.pop(slug, None)
            return
        since = self.below.setdefault(slug, (time.monotonic(), time.time()))
        if time.monotonic() - since[0] < self.hold:
            return
        held_all = await positions()
        if held_all is None:
            return                                   # couldn't confirm the position: look again on the next tick
        if self.items.get(slug) is not r:
            return                                   # moved or removed while we were asking
        held = held_all.get(slug)
        if not held or held.get("side") != r["side"]:
            self.remove(slug, "dropped (position gone)")
            return
        qty = round(max(float(held["qty"]) - KEEP, 0.0), 4)
        sold, got, avg = walk(levels, qty, r.get("fee", 0.11))
        cost = held.get("cost")
        paid = None if cost is None or not held["qty"] else cost * qty / float(held["qty"])
        r["state"] = "fired"
        r["fired"] = {"at": int(time.time()), "crossed": int(since[1]), "bid": bid, "qty": qty, "sold": round(sold, 4),
                      "avg": round(avg, 4), "get": round(got, 2), "paid": None if paid is None else round(paid, 2),
                      "kept": round(float(held["qty"]) - qty, 4), "test": True}
        self.below.pop(slug, None)
        self.save()
        log.info("stops: fired (log only, nothing sent) armed=%d full_fill=%s", len(self.armed()), sold >= qty - 1e-9)

    async def prune(self, positions):
        if not self.items or time.monotonic() - self.checked < CHECK_EVERY:
            return
        self.checked = time.monotonic()
        held = await positions()
        if held is None:
            return
        for slug, r in list(self.items.items()):
            p = held.get(slug)
            if p and p.get("side") == r.get("side"):
                self.misses.pop(slug, None)
                continue
            self.misses[slug] = self.misses.get(slug, 0) + 1
            if self.misses[slug] >= MISSES:
                self.remove(slug, "dropped (position gone)")

    def note(self, problem):
        if problem != self.fails:
            self.fails = problem
            if problem:
                log.warning("stops: %s", problem)

    async def stop_stream(self):
        if self.stream:
            task = self.stream[1]
            self.stream = None
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self.streamed = set()

    async def run(self, book, positions, stream=None):
        """book(slug) -> marketData or None; positions() -> {slug: position} or None; stream(slugs, on_book) runs until it breaks."""
        self.wake = self.wake or asyncio.Event()
        while True:
            try:
                self.alive_at = time.monotonic()
                armed = frozenset(self.armed())
                if self.stream and (self.stream[0] != armed or self.stream[1].done()):
                    if self.stream[1].done():
                        self.stream_retry = time.monotonic() + 15
                    await self.stop_stream()
                if stream and armed and not self.stream and time.monotonic() >= self.stream_retry:
                    self.stream = (armed, asyncio.create_task(stream(sorted(armed), lambda s, md: self.take(s, md, True))))
                for slug in armed:
                    now = time.monotonic()
                    if self.stream and not self.stream[1].done() and slug in self.streamed:
                        self.seen[slug] = now        # the stream sends a book only when it changes: while connected, the last one is current
                    elif now - self.rest_at.get(slug, 0.0) >= REST_EVERY:
                        self.rest_at[slug] = now
                        try:
                            md = await book(slug)
                        except asyncio.CancelledError:
                            raise
                        except Exception as e:
                            md = None
                            self.note("book read failed: %s" % type(e).__name__)
                        if md is not None:
                            self.take(slug, md)
                            self.note(None)
                    await self.judge(slug, positions)
                await self.prune(positions)
            except asyncio.CancelledError:
                await self.stop_stream()
                raise
            except Exception as e:
                self.note("watch pass failed: %s" % type(e).__name__)
            self.wake.clear()
            try:     # with nothing armed only the slow position check is left to do
                await asyncio.wait_for(self.wake.wait(), TICK if self.armed() else CHECK_EVERY)
            except asyncio.TimeoutError:
                pass
