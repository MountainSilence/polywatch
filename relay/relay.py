"""Polywatch relay: holds the Polymarket US key server-side and serves a minimal,
token-protected view of the account's positions to the Polywatch page.

Today it polls REST. The structure (one long-lived asyncio process owning the
credentials and the cache) is what a WebSocket book relay would later extend.

Privacy rules: never log position contents (slugs, sizes); log only counts,
status codes and field names. Secrets come only from environment variables.
"""

import asyncio
import hmac
import json
import logging
import os
import re
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
from collections import Counter
from decimal import Decimal, InvalidOperation

from aiohttp import ClientSession, ClientTimeout, WSMsgType, WSServerHandshakeError, web

from signer import load_private_key, sign_headers
import rowmath
import stops
try:                      # the relay's own screening (shadow stage); the relay runs without it if the import fails
    import rowlist
except Exception as _e:   # noqa
    rowlist, _ROWLIST_ERROR = None, type(_e).__name__

log = logging.getLogger("relay")

POSITIONS_PATH = "/v1/portfolio/positions"
BALANCES_PATH = "/v1/account/balances"
ACTIVITIES_PATH = "/v1/portfolio/activities"
CLOSED_WINDOW = 8 * 3600      # how long a closed position stays in the list (Rob, 2026-12-30)
CLOSED_POLL_SECONDS = 60      # activity is read at most this often, and at once when the set of held markets changes
CLOSED_MAX_PAGES = 5
LOSSES_SECONDS = 300             # the all-time losses are worked out again at most this often, and when the held set changes
LOSSES_MAX_PAGES = 200           # pages of 100 activities; more than this and the history is reported as cut off
MAX_PAGES = 20

MONEY_FIELDS = ("cost", "avgPx", "costPerShare", "baseCost", "cashValue", "realized", "fees")


def _describe(v, depth=0):
    """Type description only, never a value: str(numeric, decimals=N), dict{key:type}, ..."""
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "int" if isinstance(v, int) else "float"
    if isinstance(v, str):
        try:
            d = Decimal(v)
        except (InvalidOperation, ValueError):
            return "str(text)"
        return "str(numeric,decimals=%d)" % max(0, -d.as_tuple().exponent)
    if isinstance(v, list):
        return "list[%d]" % len(v)
    if isinstance(v, dict):
        if depth >= 2:
            return "dict{...}"
        return "dict{" + ",".join(f"{k}:{_describe(x, depth + 1)}" for k, x in sorted(v.items())) + "}"
    return type(v).__name__


def _num(v):
    """Pull a Decimal out of a number, numeric string or {value: ...} object, else None."""
    if isinstance(v, dict):
        v = v.get("value", v.get("amount"))
    try:
        return Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None


def probe_payload(payload):
    """Diagnostic for learning units: field TYPES and unit-scale flags, never values."""
    raw = payload.get("positions") if isinstance(payload, dict) else None
    items = list(raw.values()) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    items = [p for p in items if isinstance(p, dict) and p.get("expired") is not True]
    types = {}
    for f in MONEY_FIELDS + ("marketMetadata", "netPositionDecimal", "qtyBoughtDecimal"):
        seen = sorted({_describe(p.get(f)) for p in items if f in p})
        if seen:
            types[f] = seen
    ratios = set()
    for p in items:
        q, c, a = _num(p.get("netPositionDecimal")), _num(p.get("cost")), _num(p.get("avgPx"))
        if q and c is not None and a:
            ratios.add(str(round(abs(c / (q * a)), 2)))
    meta = {"outcome_empty": 0, "outcome_yes_no": 0, "outcome_in_title": 0, "outcome_other": 0,
            "subject_name": 0, "subject_name_in_title": 0, "subject_name_in_outcome": 0, "slug_is_event_slug": 0}
    for p in items:
        m = p.get("marketMetadata") if isinstance(p.get("marketMetadata"), dict) else {}
        title, outcome = str(m.get("title") or "").lower(), str(m.get("outcome") or "").strip().lower()
        sj = m.get("subject") if isinstance(m.get("subject"), dict) else {}
        sname = str(sj.get("name") or "").strip().lower()
        meta["outcome_empty" if not outcome else "outcome_yes_no" if outcome in ("yes", "no")
             else "outcome_in_title" if outcome in title else "outcome_other"] += 1
        if sname:
            meta["subject_name"] += 1
            meta["subject_name_in_title"] += sname in title
            meta["subject_name_in_outcome"] += bool(outcome) and sname in outcome
        meta["slug_is_event_slug"] += bool(m.get("slug")) and m.get("slug") == m.get("eventSlug")
    in_unit = [_num(p.get("avgPx")) for p in items if _num(p.get("avgPx")) is not None]
    flags = {
        "n": len(items),
        "avgPx_all_in_0_1": all(Decimal(0) <= x <= 1 for x in in_unit) if in_unit else None,
        "avgPx_all_in_0_100": all(Decimal(0) <= x <= 100 for x in in_unit) if in_unit else None,
        "cost_over_qty_avgPx": sorted(ratios)[:5],
        "meta_counts": meta,
    }
    return types, flags


class UpstreamError(Exception):
    def __init__(self, status, retry_after=None):
        super().__init__(f"upstream status {status}")
        self.status = status
        self.retry_after = retry_after


def _parse_tiers(text):
    out = set()
    for x in (text or "").split(","):
        try:
            v = int(x.strip())
        except ValueError:
            continue
        if v > 0:
            out.add(v)
    return sorted(out) or [5, 10, 20, 50, 100, 200, 500, 1000]


def dollars(text):
    """A dollar amount from a variable ('3000', '$3,000'); anything unreadable, negative or infinite is 0."""
    try:
        v = float(str(text or "").strip().replace("$", "").replace(",", ""))
    except ValueError:
        return 0.0
    return v if 0 < v < float("inf") else 0.0


class Config:
    def __init__(self, env=None):
        env = os.environ if env is None else env
        self.key_id = env.get("PM_KEY_ID", "").strip()
        self.secret = env.get("PM_SECRET", "").strip()
        self.token = env.get("RELAY_TOKEN", "").strip()
        self.public_token = env.get("PUBLIC_TOKEN", "").strip()            # optional second token: may read /rows (public market data) but never /positions or /books
        # optional second account: its own token sees only its own positions and cash, never the first account's
        self.ryan_key_id = env.get("PM_KEY_ID_RYAN", "").strip()
        self.ryan_secret = env.get("PM_SECRET_RYAN", "").strip()
        self.ryan_token = env.get("RYAN_TOKEN", "").strip()
        self.tiers = _parse_tiers(env.get("TIERS", "5,10,20,50,100,200,500,1000"))      # win sizes every row summary carries ($)
        self.max_trade = dollars(env.get("MAX_TRADE"))   # most one real order from the page may cost; 0 or unset = no real orders (paper). RELAY_TOKEN only
        self.api_base = env.get("PM_API_BASE", "https://api.polymarket.us").rstrip("/")
        self.allowed_origin = env.get("ALLOWED_ORIGIN", "https://mountainsilence.github.io").strip()
        self.poll_seconds = float(env.get("POLL_SECONDS", "20"))
        self.stale_seconds = float(env.get("STALE_SECONDS", "300"))
        self.gateway_base = env.get("GATEWAY_BASE", "https://gateway.polymarket.us/v1").rstrip("/")
        self.candidates_url = env.get("CANDIDATES_URL", "https://mountainsilence.github.io/polywatch/candidates.json").strip()
        self.book_seconds = float(env.get("BOOK_SECONDS", "30"))          # book refresh interval while the page is asking
        self.demand_seconds = float(env.get("DEMAND_SECONDS", "120"))     # keep refreshing this long after the last request
        self.cand_seconds = float(env.get("CANDIDATE_SECONDS", "60"))     # re-read the candidate list at most this often
        self.book_stale_seconds = float(env.get("BOOK_STALE_SECONDS", "90"))  # a book older than this is not trusted by the page
        self.book_workers = int(env.get("BOOK_WORKERS", "6"))
        self.books_max = int(env.get("BOOKS_MAX", "600"))
        self.ws_probe = env.get("WS_PROBE", "0").strip() == "1"            # one read-only look at the markets stream per start (it has done its job; off by default)
        self.ws_books = env.get("WS_BOOKS", "1").strip() != "0"            # keep books from the markets stream (REST polling is the fallback)
        self.ws_backoff = float(env.get("WS_BACKOFF_SECONDS", "2"))        # first reconnect delay; doubles to 60 s
        self.recheck_seconds = float(env.get("RECHECK_SECONDS", "45"))       # a stream book not confirmed for this long is read again over REST (above the gateway's 30 s cache)
        self.recheck_max = int(env.get("RECHECK_MAX", "110"))                # most books re-read per pass, oldest first
        self.rest_gap = float(env.get("REST_GAP_SECONDS", "0.25"))           # minimum spacing between our REST book requests (the gateway throttles bursts)
        self.stats_seconds = float(env.get("STREAM_STATS_SECONDS", "60"))    # how often the stream's counts are logged
        self.ws_private_probe = env.get("WS_PRIVATE_PROBE", "0").strip() == "1"   # a read-only listener on the PRIVATE stream (positions, balances) to learn its messages; logs counts, timings, field names and types only; off by default
        self.ws_private_seconds = float(env.get("WS_PRIVATE_SECONDS", "86400"))   # how long that listener runs after a start
        self.ws_probe_delay = float(env.get("WS_PROBE_DELAY", "30"))
        self.ws_probe_seconds = float(env.get("WS_PROBE_SECONDS", "90"))
        screen = env.get("RELAY_SCREEN")                                   # the relay's own screening and its /rowlist (off by default); RELAY_SCREEN wins when set, else the old name SCREEN_SHADOW still works
        self.screen_on = (screen if screen is not None else env.get("SCREEN_SHADOW", "0")).strip() == "1"
        self.rows_url = env.get("ROWS_URL", "https://mountainsilence.github.io/polywatch/rows.json").strip()   # the scan's row list, to compare with
        self.events_seconds = float(env.get("EVENTS_SECONDS", "300"))      # shadow: how often the events pages are fetched (while a page is asking)
        self.rowlist_stale = float(env.get("ROWLIST_STALE_SECONDS", "120"))  # /rowlist refuses a list older than this (the page then uses the scan's)
        self.screen_seconds = float(env.get("SCREEN_SECONDS", "20"))       # shadow: how often the stream books are screened
        self.compare_seconds = float(env.get("COMPARE_SECONDS", "60"))     # shadow: how often the scan's row list is fetched and compared
        self.screen_max = int(env.get("SCREEN_MAX", "900"))                # shadow: most extra markets subscribed (candidates not remembered as hopeless, plus siblings)
        self.screen_ttl = float(env.get("SCREEN_TTL_SECONDS", "1200"))     # shadow: how long a hard drop (done, never traded, one-sided) is remembered
        # stops (log-only): saved on the service's volume when it has one (Railway names its mount path), else memory only
        volume = env.get("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
        self.stops_file = env.get("STOPS_FILE", "").strip() or (os.path.join(volume, "stops.json") if volume else "")
        self.stop_hold = float(env.get("STOP_HOLD_SECONDS", "20"))   # how long the bid must stay at or under a stop before it fires
        self.port = int(env.get("PORT", "8080"))


class Account:
    """What is private to one Polymarket account. State is itself the first account's; State.ryan is the second's."""
    def __init__(self, label="", task="poller"):
        self.label = label           # prefix for this account's log lines
        self.task = task             # app key of its poll loop
        self.positions = {}          # slug -> {side, qty, cost, value, title, outcome}
        self.ok_at = None            # monotonic time of last successful poll
        self.ok_epoch = None         # wall-clock time of last successful poll
        self.last_error = None       # short class/status string, no payloads
        self.shape = None            # field names seen, to log only on change
        self.summary = None          # count summary, to log only on change
        self.probe = None            # type diagnostic, to log only on change
        self.event_log = None
        self.names_log = None        # name-lookup counts, to log only on change
        self.balance = None          # {field: dollars} for the USD entry of /v1/account/balances
        self.balance_at = None       # monotonic time of the last successful balance fetch
        self.balance_log = None      # balance types / errors, to log only on change
        self.pos_demand_at = None    # monotonic time of the last full-token request: the account is polled only while one is recent
        self.pos_wake = None         # asyncio.Event set by such a request so the idle poll loop starts at once
        self.pos_fresh = None        # asyncio.Event: clear while the poll loop is idle or has not finished its first poll since waking
        self.closed = {}             # slug -> closed position (parse_closed), from the account's recent activity
        self.closed_read = None      # monotonic time of the last activity read
        self.closed_held = None      # the held markets at that read
        self.closed_shapes = set()   # activity kinds whose field types have been logged
        self.closed_log = None       # closed count / errors, to log only on change
        self.losses = None           # the last /losses answer: {"rows", "since", "complete"}
        self.losses_at = None        # monotonic time it was worked out
        self.losses_held = None      # the held markets then
        self.losses_lock = None      # one history read at a time


class State(Account):
    def __init__(self):
        super().__init__()
        self.order_ids = set()       # ids of orders already sent since start: a repeat is refused
        self.ordering = False        # one order at a time
        self.stops = None            # stops.Stops once the relay has a key to watch with
        self.ryan = Account("second account: ", "poller_ryan")
        self.seen_side = {}          # slug -> side last held, to name a sold sports position
        self.event_of = {}           # held market slug -> its event slug (from the position's metadata)
        self.event_end = {}          # event slug -> (end epoch, fetched at monotonic): the event's own endDate is the real one; markets' are padded
        self.event_sibs = {}         # event slug -> slugs of its live outcomes, from the same event record; absent when the record did not list them
        self.sib_stats = {}          # slug -> (open interest, shares traded|None, monotonic time) of an outcome of a held event, for its market total
        self.held_mkts = {}          # event slug -> (open interest, turnover|None, monotonic time): totals worked out here for held markets the scan has none for
        self.held_log = None         # held-total counts, to log only on change
        self.event_miss = {}         # event slug -> monotonic time of the last failed lookup
        self.names = {}              # slug -> (title, outcome, end epoch|None), from the public market record; never changes, cached
        self.sport_names = {}        # slug -> {side: (title, outcome)} for a sports market, from its event record: named as the page's rows are
        self.name_miss = {}          # slug -> monotonic time of a failed lookup (retried after NAME_RETRY_SECONDS)
        self.cand = []               # candidate slugs from the scan's public candidates.json
        self.cand_ends = {}          # slug -> epoch end time the scan published for each candidate (accurate; beats a market-record lookup)
        self.cand_at = None          # monotonic time of the last successful candidate read
        self.cand_mkts = {}          # event slug -> (open interest, turnover) of the whole market, from the scan: the screening's fallback when a sibling's book is missing
        self.cand_meta = {}          # slug -> (side, fee) the scan chose for each candidate: what the row summaries need to read a book
        self.screen_slugs = []       # slugs of the relay's own row list (the last complete pass): /rows serves these too, so a row only the relay's list has still gets live numbers
        self.screen_meta = {}        # slug -> (side, fee) from that list; read before the scan's meta
        self.screen_ends = {}        # slug -> epoch end time of the rows of that list
        self.rows_cache = {}         # slug -> (book text it was computed from, meta, summary): a summary is recomputed only when its book changes
        self.rows_log = None         # row-summary counts, to log only on change
        self.books = {}              # slug -> (epoch fetched, JSON text of the public book); public data
        self.demand_at = None        # monotonic time of the last /positions or /books request
        self.wake = None             # asyncio.Event set by a request so the book loop starts at once
        self.book_log = None         # last candidate-read problem, to log only on change
        self.stream_state = "off"    # off | starting | ok | backoff  (the markets WebSocket that feeds the books)
        self.stream_task = None
        self.stream_failures = 0
        self.stream_backoff_until = 0.0
        self.wanted = set()          # candidates + held markets right now; stream messages for others are dropped
        self.subscribed = set()      # slugs subscribed on the current connection (a book here is current while the stream is ok)
        self.sub_counter = 0
        self.recheck_tried = {}      # slug -> when its book was last re-read, so one that keeps failing doesn't hold the front of the queue
        self.recheck_log_at = 0.0
        self.rest_next = 0.0         # pacer: earliest time (monotonic) the next REST book request may start
        self.rest_cool_until = 0.0   # after a 429: no REST book requests until then
        self.stream_msgs = 0
        self.stream_msgs_prev = 0
        self.stream_seen = set()     # slugs the stream has delivered a book for since connecting
        self.stats_next = 0.0
        self.stream_kinds = set()    # non-book message kinds seen (field names only), to log each once
        self.screener = None         # rowlist.Screener while the shadow run is on
        self.shadow_books = {}       # slug -> marketData dict from the stream, for the shadow screening only (the served books above are untouched)
        self.shadow_at = {}      # shadow: slug -> when that book was last heard or confirmed
        self.shadow_wanted = set()   # shadow: slugs to subscribe
        self.shadow_keep = set()     # shadow: slugs whose stream books are kept (candidates + needed siblings)
        self.shadow_over = set()     # shadow: siblings left unsubscribed because the connection is full: their books never come, so nothing waits for them
        self.shadow_dirty = False    # shadow: new slugs to subscribe soon
        self.shadow_doc = None       # the relay's own row list (rows.json format), latest pass
        self.rowlist_doc = None      # the last pass that was `ready` (every book in): what /rowlist serves
        self.rowlist_at = None       # monotonic time of that pass
        self.shadow_log = None       # last shadow summary, to log only on change
        self.shadow_log_at = 0.0
        self.shadow_cmp_at = 0.0


def _title_outcome(meta):
    """(title, outcome): the outcome is left empty for plain Yes/No markets or when the title already says it."""
    if not isinstance(meta, dict):
        return "", ""
    title = str(meta.get("title") or "").strip()
    outcome = str(meta.get("outcome") or "").strip()
    if outcome.lower() in ("yes", "no") or outcome.lower() in title.lower():
        outcome = ""
    return title, outcome


def parse_positions(payload):
    """Return ({slug: {side, qty, cost, title, outcome}}, {"unparsed": n, "expired": n}, top_keys, position_keys).

    Expired positions (settled markets) are left out: HELD means a live position.
    """
    if not isinstance(payload, dict):
        raise ValueError("response is not an object")
    raw = payload.get("positions")
    if isinstance(raw, dict):
        items = list(raw.items())
    elif isinstance(raw, list):
        items = [(p.get("marketSlug") or p.get("slug"), p) for p in raw if isinstance(p, dict)]
    else:
        raise ValueError("no positions field")
    out, unparsed, expired = {}, 0, 0
    pos_keys = set()
    for slug, p in items:
        if not isinstance(p, dict):
            unparsed += 1
            continue
        pos_keys.update(p.keys())
        if p.get("expired") is True:
            expired += 1
            continue
        qty = p.get("netPositionDecimal", p.get("netPosition"))
        try:
            q = Decimal(str(qty))
        except (InvalidOperation, ValueError):
            unparsed += 1
            continue
        if not slug or q == 0:
            continue
        cost = _num(p.get("cost"))
        value = _num(p.get("cashValue"))   # current value of the position, dollars
        out[slug] = {
            "side": "YES" if q > 0 else "NO",
            "qty": float(abs(q)),                      # contracts; each pays $1 if it wins
            "cost": None if cost is None else float(cost),  # dollars paid (cost basis)
            "value": None if value is None else float(value),  # dollars it is worth now (API cashValue)
        }
        out[slug]["title"], out[slug]["outcome"] = _title_outcome(p.get("marketMetadata"))
        ev = (p.get("marketMetadata") or {}).get("eventSlug") if isinstance(p.get("marketMetadata"), dict) else None
        if isinstance(ev, str) and ev:
            out[slug]["eventSlug"] = ev                 # internal: used to look up the event's end date, then dropped before serving
    return out, {"unparsed": unparsed, "expired": expired}, sorted(payload.keys()), sorted(pos_keys)


async def fetch_positions(cfg, key, session, key_id=None):
    """Return (positions, stats, top_keys, pos_keys); stats are counts/flags only."""
    merged = {}
    stats = {"unparsed": 0, "expired": 0, "pages": 0, "eof": None, "truncated": False, "probe": None}
    top_keys, pos_keys = [], []
    cursor, seen = None, set()
    for _ in range(MAX_PAGES):
        headers = sign_headers(key_id or cfg.key_id, key, "GET", POSITIONS_PATH)
        params = {"cursor": cursor} if cursor else None
        async with session.get(cfg.api_base + POSITIONS_PATH, headers=headers, params=params) as r:
            if r.status != 200:
                ra = r.headers.get("Retry-After")
                raise UpstreamError(r.status, float(ra) if ra and ra.replace(".", "", 1).isdigit() else None)
            payload = await r.json(content_type=None)
        page, page_stats, top_keys, pos_keys = parse_positions(payload)
        if stats["probe"] is None:
            stats["probe"] = probe_payload(payload)
        merged.update(page)
        stats["unparsed"] += page_stats["unparsed"]
        stats["expired"] += page_stats["expired"]
        stats["pages"] += 1
        stats["eof"] = payload.get("eof")
        cursor = payload.get("nextCursor")
        if not cursor or cursor in seen:
            break
        seen.add(cursor)
    else:
        stats["truncated"] = True  # hit MAX_PAGES with a cursor still pending
    return merged, stats, top_keys, pos_keys


def _when(a):
    """(body, epoch) of one activity: the nested trade or positionResolution object and its update time."""
    if not isinstance(a, dict):
        return None, None
    kind = str(a.get("type", ""))
    body = a.get("trade") if kind == "ACTIVITY_TYPE_TRADE" else a.get("positionResolution") if kind == "ACTIVITY_TYPE_POSITION_RESOLUTION" else None
    if not isinstance(body, dict):
        return None, None
    dt = _parse_dt(body.get("updateTime") or body.get("createTime"))
    return body, (dt.timestamp() if dt else None)


def _sold_side(trade):
    """YES or NO: the side of the position this trade of ours reduced, from our own order's intent; None if it doesn't say."""
    order = trade.get("aggressor" if trade.get("isAggressor") else "passive")
    intent = str(order.get("intent", "")) if isinstance(order, dict) else ""
    for ending, side in (("SELL_LONG", "YES"), ("BUY_SHORT", "YES"), ("SELL_SHORT", "NO"), ("BUY_LONG", "NO")):
        if intent.endswith(ending):
            return side
    return None


def _settlement(body):
    """{qty, cost|None, pnl, side, meta} of a position resolution, or None when nothing was held or the result can't be told."""
    before = body.get("beforePosition") if isinstance(body.get("beforePosition"), dict) else {}
    after = body.get("afterPosition") if isinstance(body.get("afterPosition"), dict) else {}
    q = _num(before.get("netPositionDecimal", before.get("netPosition")))
    if not q:
        return None                       # nothing was held at settlement (sold earlier: the trades cover it)
    cost = _num(before.get("cost"))
    cost = None if cost is None else float(abs(cost))
    r0, r1 = _num(before.get("realized")), _num(after.get("realized"))
    pnl = None if r1 is None else float(r1 - (r0 or 0))
    winner = str(body.get("side", "")).upper()
    won = None if ("LONG" in winner) == ("SHORT" in winner) else ("LONG" in winner) == (q > 0)
    if not pnl and won is not None and cost is not None:
        pnl = float(abs(q)) - cost if won else -cost     # no realized figure: each winning contract pays $1
    if pnl is None:
        return None
    meta = before.get("marketMetadata") or after.get("marketMetadata")
    return {"qty": float(abs(q)), "cost": cost, "pnl": pnl, "side": "YES" if q > 0 else "NO", "meta": meta if isinstance(meta, dict) else None}


def parse_closed(activities, held, now):
    """{slug: {result, cost, pnl, at, side, meta}} for positions closed within CLOSED_WINDOW.
    held is {slug: side}. A held market is listed only for the other side (sold, then bought the opposite side).
    A settlement is a position resolution; an early sale is a trade that carries a non-zero realized P&L (trades carry no buy/sell field)."""
    res, sales, settled_by = [], [], set()
    for a in activities:
        body, at = _when(a)
        if body is None or at is None or at < now - CLOSED_WINDOW:
            continue
        slug = body.get("marketSlug")
        if not slug:
            continue
        if a["type"] == "ACTIVITY_TYPE_POSITION_RESOLUTION":
            res.append((slug, body, at))
            if body.get("tradeId"):
                settled_by.add(body["tradeId"])
        else:
            sales.append((slug, body, at))
    out = {}

    def add(slug, result, cost, pnl, at, side=None, meta=None):
        if slug in held and side in (None, held[slug]):
            return                        # still held (a partial sale), or the side can't be told
        e = out.get(slug)
        if e is None:
            out[slug] = {"result": result, "cost": cost, "pnl": pnl, "at": int(at), "side": side, "meta": meta}
            return
        e["cost"] = None if e["cost"] is None or cost is None else e["cost"] + cost
        e["pnl"] += pnl
        e["at"] = max(e["at"], int(at))
        if result != "sold":
            e["result"] = result
        e["side"], e["meta"] = e["side"] or side, e["meta"] or meta

    for slug, body, at in res:
        got = _settlement(body)
        if got is None:
            continue
        result = "won" if got["pnl"] > 0.005 else "lost" if got["pnl"] < -0.005 else "settled"
        add(slug, result, got["cost"], got["pnl"], at, got["side"], got["meta"])
    for slug, body, at in sales:
        if body.get("id") in settled_by or any(w in str(body.get("state", "")) for w in ("BUSTED", "REJECTED")):
            continue
        pnl = _num(body.get("realizedPnl"))
        if not pnl:
            continue                      # a buy
        cost = _num(body.get("costBasis"))
        add(slug, "sold", None if cost is None else float(abs(cost)), float(pnl), at, _sold_side(body))
    return out


def _price(total, qty):
    """total dollars over contracts as a price, or None when it can't be one."""
    if total is None or not qty or qty <= 0:
        return None
    p = total / qty
    return p if 0 < p <= 1.0001 else None


def parse_losses(activities):
    """[{slug, side|None, how: "lost"|"sold", bought|None, at, odds|None, exit|None, loss, cost|None, meta}], newest close first.
    One row per stay in a market (opened, then closed out) that lost money: a losing settlement and/or sales at a loss, added up. Sales at a gain
    are left out, not netted against them. odds = the average price paid for the side held (0-1); exit = the average price of the losing sales."""
    events, settled_by = [], set()
    for a in activities:
        body, at = _when(a)
        if body is None or at is None or not body.get("marketSlug"):
            continue
        settle = a["type"] == "ACTIVITY_TYPE_POSITION_RESOLUTION"
        if settle and body.get("tradeId"):
            settled_by.add(body["tradeId"])
        if not settle:
            made = _parse_dt(body.get("createTime"))
            at = made.timestamp() if made else at
        events.append((at, settle, body))
    events.sort(key=lambda e: (e[0], e[1]))
    stays, rows = {}, []

    def new():
        return {"open": 0.0, "bought": None, "paid": 0.0, "got": 0.0, "side": None, "meta": None,
                "loss": 0.0, "cost": 0.0, "no_cost": False, "lqty": 0.0, "sold_qty": 0.0, "sold_for": 0.0, "at": None, "how": None}

    def lose(st, at, how, qty, cost, pnl):
        st["loss"] -= pnl
        st["at"], st["how"] = int(at), how
        if cost is None:
            st["no_cost"] = True
        else:
            st["cost"] += cost
            st["lqty"] += qty or 0

    def close(slug):
        st = stays.pop(slug, None)
        if not st or st["loss"] <= 0.005:
            return
        cost = None if st["no_cost"] else st["cost"]
        odds = _price(cost, st["lqty"])            # what the exchange says the lost contracts cost
        if odds is None and st["got"] and st["side"]:      # else from the buys seen (trade prices are the YES price)
            p = st["paid"] / st["got"]
            odds = p if st["side"] == "YES" else 1 - p
        rows.append({"slug": slug, "side": st["side"], "how": st["how"], "bought": None if st["bought"] is None else int(st["bought"]), "at": st["at"],
                     "odds": odds, "exit": _price(st["sold_for"], st["sold_qty"]) if st["how"] == "sold" else None,
                     "loss": st["loss"], "cost": cost, "meta": st["meta"]})

    for at, settle, body in events:
        slug = body["marketSlug"]
        if settle:
            got = _settlement(body)
            if got is not None:
                st = stays.setdefault(slug, new())
                st["side"], st["meta"] = got["side"], got["meta"] or st["meta"]
                if got["pnl"] < -0.005:
                    lose(st, at, "lost", got["qty"], got["cost"], got["pnl"])
            close(slug)
            continue
        if body.get("id") in settled_by or any(w in str(body.get("state", "")) for w in ("BUSTED", "REJECTED")):
            continue
        qty, price, pnl = _num(body.get("qtyDecimal", body.get("qty"))), _num(body.get("price")), _num(body.get("realizedPnl"))
        qty = None if qty is None else float(abs(qty))
        price = None if price is None else float(price)
        order = body.get("aggressor" if body.get("isAggressor") else "passive")
        intent = str(order.get("intent", "")) if isinstance(order, dict) else ""
        st = stays.get(slug)
        if not pnl and not intent.endswith(("SELL_LONG", "SELL_SHORT")):   # a buy
            st = stays.setdefault(slug, new())
            if st["bought"] is None:
                st["bought"] = at
            if intent.endswith("BUY_LONG"):
                st["side"] = "YES"
            elif intent.endswith("BUY_SHORT"):
                st["side"] = "NO"
            if qty:
                st["open"] += qty
                if price is not None:
                    st["paid"] += price * qty
                    st["got"] += qty
            continue
        st = stays.setdefault(slug, new())      # a sale (or anything that reduced the position)
        st["side"] = _sold_side(body) or st["side"]
        if pnl and pnl < -0.005:
            cost = _num(body.get("costBasis"))
            cost = None if cost is None else float(abs(cost))
            lose(st, at, "sold", qty, cost, float(pnl))
            if cost is not None and qty:
                st["sold_qty"] += qty
                st["sold_for"] += cost + float(pnl)
        if qty and st["open"] > 0:
            st["open"] -= qty
            if st["open"] <= 0.001:
                close(slug)
    for slug in list(stays):
        close(slug)
    return sorted(rows, key=lambda r: -r["at"])


async def read_history(cfg, key, session, key_id=None):
    """(every activity of the account, whether that is all the API has)."""
    items, cursor, seen = [], None, set()
    for _ in range(LOSSES_MAX_PAGES):
        headers = sign_headers(key_id or cfg.key_id, key, "GET", ACTIVITIES_PATH)
        params = {"limit": "100"}
        if cursor:
            params["cursor"] = cursor
        for wait in (*LOOKUP_RETRY_SECONDS, None):
            async with session.get(cfg.api_base + ACTIVITIES_PATH, headers=headers, params=params) as r:
                if r.status == 429 and wait is not None:
                    await asyncio.sleep(wait)
                    continue
                if r.status != 200:
                    raise UpstreamError(r.status)
                payload = await r.json(content_type=None)
                break
        page = payload.get("activities") if isinstance(payload, dict) else None
        if not isinstance(page, list):
            raise ValueError("no activities field")
        items += page
        cursor = payload.get("nextCursor")
        if not cursor or payload.get("eof") is True:
            return items, True
        if cursor in seen:
            break
        seen.add(cursor)
    return items, False


async def losses(request):
    """All past losses of the account whose full token this is; read from its activity history when asked."""
    app = request.app
    cfg, state = app["cfg"], app["state"]
    nostore = {"Cache-Control": "no-store"}
    acct = _account(request)
    if acct is None:
        return web.json_response({"error": "unauthorized"}, status=401, headers=nostore)
    key, key_id = (app.get("key"), None) if acct is state else (app.get("ryan_key"), cfg.ryan_key_id)
    if key is None:
        return web.json_response({"error": "off"}, status=503, headers=nostore)
    if acct.losses_lock is None:
        acct.losses_lock = asyncio.Lock()
    async with acct.losses_lock:
        held = frozenset((s, p.get("side")) for s, p in acct.positions.items())
        if acct.losses is None or time.monotonic() - acct.losses_at > LOSSES_SECONDS or held != acct.losses_held:
            try:
                items, complete = await read_history(cfg, key, app["session"], key_id)
                rows = parse_losses(items)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.info("%slosses unavailable: %s", acct.label, f"status {e.status}" if isinstance(e, UpstreamError) else type(e).__name__)
                return web.json_response({"error": "unavailable"}, status=503, headers=nostore)
            times = [t for t in (_when(a)[1] for a in items) if t is not None]
            acct.losses = {"rows": rows, "since": int(min(times)) if times else None, "complete": complete}
            acct.losses_at, acct.losses_held = time.monotonic(), held
            log.info("%slosses: rows=%d activities=%d complete=%s no_odds=%d no_bought=%d", acct.label, len(rows), len(items), complete,
                     sum(r["odds"] is None for r in rows), sum(r["bought"] is None for r in rows))
    rows = acct.losses["rows"]
    for r in rows:
        ev = (r["meta"] or {}).get("eventSlug")
        if isinstance(ev, str) and ev:
            state.event_of[r["slug"]] = ev
    await resolve(app, [r["slug"] for r in rows], acct)
    out = []
    for r in rows:
        slug, side = r["slug"], r["side"]
        title, outcome = _title_outcome(r["meta"] or {})
        if slug in state.names:
            title, outcome = state.names[slug][0], state.names[slug][1]
        if slug in state.sport_names:
            title, outcome = state.sport_names[slug][side] if side else (state.sport_names[slug]["YES"][0], "")
        q = {"slug": slug, "title": title or slug, "outcome": outcome, "side": side, "how": r["how"], "bought": r["bought"], "at": r["at"],
             "odds": None if r["odds"] is None else round(r["odds"], 4), "exit": None if r["exit"] is None else round(r["exit"], 4),
             "loss": round(r["loss"], 4), "cost": None if r["cost"] is None else round(r["cost"], 4)}
        if state.event_of.get(slug):
            q["event"] = state.event_of[slug]
        out.append(q)
    resp = web.Response(text=json.dumps({"losses": out, "since": acct.losses["since"], "complete": acct.losses["complete"]}, separators=(",", ":")),
                        content_type="application/json", headers=nostore)
    resp.enable_compression()
    return resp


async def fetch_activities(cfg, key, session, key_id=None):
    """Newest-first activity, back to the closed window."""
    items, cursor, seen, floor = [], None, set(), time.time() - CLOSED_WINDOW
    for _ in range(CLOSED_MAX_PAGES):
        headers = sign_headers(key_id or cfg.key_id, key, "GET", ACTIVITIES_PATH)
        params = {"limit": "100"}
        if cursor:
            params["cursor"] = cursor
        async with session.get(cfg.api_base + ACTIVITIES_PATH, headers=headers, params=params) as r:
            if r.status != 200:
                raise UpstreamError(r.status)
            payload = await r.json(content_type=None)
        page = payload.get("activities") if isinstance(payload, dict) else None
        if not isinstance(page, list):
            raise ValueError("no activities field")
        items += page
        times = [t for t in (_when(a)[1] for a in page) if t is not None]
        cursor = payload.get("nextCursor")
        if not cursor or cursor in seen or (times and min(times) < floor):
            break
        seen.add(cursor)
    return items


def describe_activities(items):
    """Counts, field names and types, and protocol constants only: never a slug, size or amount."""
    kinds, shapes, constants = Counter(), {}, set()
    for a in items:
        kind = str(a.get("type", "")) if isinstance(a, dict) else ""
        kinds[kind] += 1
        body = _when(a)[0]
        if body is None:
            continue
        shapes.setdefault(kind, _describe(body))
        for f in ("side", "state"):
            v = str(body.get(f, ""))
            if re.fullmatch(r"[A-Z_]{1,60}", v):
                constants.add(v)
    return sorted(kinds.items()), sorted(constants), shapes


async def refresh_closed(app, acct, key, key_id, held):
    """Read the account's recent activity into acct.closed. A failure keeps the last list and never touches positions."""
    cfg, session = app["cfg"], app["session"]
    now = time.monotonic()
    if acct.closed_read is not None and now - acct.closed_read < CLOSED_POLL_SECONDS and held == acct.closed_held:
        return
    acct.closed_read, acct.closed_held = now, held
    try:
        items = await fetch_activities(cfg, key, session, key_id)
        acct.closed = parse_closed(items, dict(held), time.time())
        kinds, constants, shapes = describe_activities(items)
        note = "closed: positions=%d" % len(acct.closed)
        for kind, shape in shapes.items():
            if kind not in acct.closed_shapes:
                acct.closed_shapes.add(kind)
                log.info("%sactivity shape (no values): %s %s constants=%s", acct.label, kind, shape, constants)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        note = "closed unavailable: %s" % (f"status {e.status}" if isinstance(e, UpstreamError) else type(e).__name__)
    if note != acct.closed_log:
        acct.closed_log = note
        log.info("%s%s", acct.label, note)


def closed_rows(state, acct, now=None):
    """The closed positions as served: newest first, expired ones dropped, named like the held ones."""
    now = time.time() if now is None else now
    rows = []
    for slug, c in acct.closed.items():
        mine = acct.positions.get(slug)
        if c["at"] < now - CLOSED_WINDOW or (mine and c["side"] in (None, mine["side"])):
            continue
        meta = c["meta"] or {}
        title, outcome = _title_outcome(meta)
        if slug in state.names:
            title, outcome = state.names[slug][0], state.names[slug][1]
        side = c["side"] or state.seen_side.get(slug)
        if slug in state.sport_names:
            title, outcome = state.sport_names[slug][side] if side else (state.sport_names[slug]["YES"][0], "")
        q = {"slug": slug, "title": title or slug, "outcome": outcome, "result": c["result"], "at": c["at"],
             "cost": None if c["cost"] is None else round(c["cost"], 4), "pnl": round(c["pnl"], 4)}
        if side:
            q["side"] = side          # which side of the market was bought
        ev = state.event_of.get(slug)
        if isinstance(ev, str) and ev:
            q["event"] = ev
        rows.append(q)
    return sorted(rows, key=lambda q: -q["at"])


NAME_RETRY_SECONDS = 300
LOOKUPS_AT_ONCE = 4
LOOKUP_RETRY_SECONDS = (0.5, 1.0)      # after a 429


def pick_outcome(market, question):
    """Same rule as the scan's get_outcome: the market's own subtitle/title/long-side text, unless it is Yes/No or repeats the question."""
    skip = {"", "yes", "no", (question or "").strip().lower()}
    sides = market.get("marketSides") or []
    long_side = next((x.get("description") for x in sides if isinstance(x, dict) and x.get("long")), None)
    for v in (market.get("subtitle"), market.get("title"), long_side):
        if isinstance(v, str) and v.strip().lower() not in skip:
            return v.strip()
    return ""


MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _parse_dt(v):
    if not v:
        return None
    try:
        s = str(v).strip()
        if len(s) == 10:
            s += "T23:59:59+00:00"
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def own_deadline(m):
    """The deadline written in the market's own title or slug (e.g. 'June 30, 2027', '...-2026-12-31'): 11:59 PM Eastern
    that day, or None. Same idea as the scan's own_deadline (the market's endDate is often padded weeks past it).
    Eastern is approximated as UTC-4 from April to October and UTC-5 otherwise; it only has to be right to the day."""
    for t in (m.get("titleShort"), m.get("title")):
        r = re.search(r"\b([A-Za-z]{3,9})\.? (\d{1,2}),? (20\d\d)\b", t or "")
        if r and r.group(1).lower()[:3] in MONTHS:
            y, mo, d = int(r.group(3)), MONTHS[r.group(1).lower()[:3]], int(r.group(2))
            break
    else:
        sl = m.get("slug") or ""
        r = re.search(r"-(\d{2})-(\d{2})-(20\d\d)$", sl)
        if r:
            mo, d, y = int(r.group(1)), int(r.group(2)), int(r.group(3))
        else:
            r = re.search(r"-(20\d\d)-(\d{2})-(\d{2})(?:-[a-z0-9]+)?$", sl)
            if not r:
                return None
            y, mo, d = int(r.group(1)), int(r.group(2)), int(r.group(3))
    try:
        end = datetime(y, mo, d, 23, 59, tzinfo=timezone(timedelta(hours=-4 if 4 <= mo <= 10 else -5)))
    except ValueError:
        return None
    return end


def market_end(m):
    """Epoch seconds when the market ends: the earlier of its endDate and the deadline in its own title/slug; None if unknown."""
    ends = [d for d in (_parse_dt(m.get("endDate")), own_deadline(m)) if d]
    return int(min(ends).timestamp()) if ends else None


async def lookup_name(cfg, session, slug):
    """(title, outcome, end epoch or None) from the public market record, or None. The position metadata's own title is the shared
    question and its outcome is just Yes/No, so the real outcome (e.g. a candidate's name) has to come from here."""
    url = f"{cfg.gateway_base}/market/slug/{quote(slug, safe='')}"
    async with session.get(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"}) as r:
        if r.status != 200:
            raise UpstreamError(r.status)
        d = await r.json(content_type=None)
    m = d.get("market") if isinstance(d, dict) and isinstance(d.get("market"), dict) else d
    if not isinstance(m, dict):
        return None
    return market_name(m)


def market_name(m):
    """(title, outcome, end epoch or None) of a market record, or None when it has no title."""
    title = str(m.get("question") or m.get("title") or "").strip()
    return (title, pick_outcome(m, title), market_end(m)) if title else None


EVENT_TTL_SECONDS = 3600


def sports_names(event):
    """{slug: {"YES": (title, outcome), "NO": (title, outcome)}} for the sports markets of an event record, named by the same rule as the page's rows
    (screen.row_json): the event's title, then the team behind the side held (a game market) or the market's own outcome. A position on a game has no outcome of its own."""
    if rowlist is None:
        return {}
    screen, out = rowlist.screen, {}
    title = str(event.get("title") or "").strip()
    slugs = lambda tags: {str(t.get("slug") if isinstance(t, dict) else t).lower() for t in tags or []}
    for m in event.get("markets") or []:
        if not (title and isinstance(m, dict) and m.get("slug")):
            continue
        if str(m.get("category") or event.get("category") or "").lower() not in screen.SPORTS and not (slugs(event.get("tags")) | slugs(m.get("tags"))) & screen.SPORTS:
            continue
        sides = {}
        for side in ("YES", "NO"):
            if screen.is_game(m):
                name = screen.game_team(m, side)
            else:
                base_q = m.get("question") or m.get("title") or title
                name = screen.get_outcome(m, title, base_q) or (base_q if base_q != title else "")
                if name.lower() in title.lower():
                    name = ""
            sides[side] = (title, name)
        out[m["slug"]] = sides
    return out


async def lookup_event(cfg, session, event_slug):
    """(end, siblings, sports names, {slug: market_name}) from the event's public record (GET {gateway}/events?slug=...): epoch seconds of its own endDate, or None, and the
    slugs of its live outcomes (the scan's rule), or None when the record lists no markets. A market's own endDate is padded
    about two weeks past the real end (Oscars: ceremony Mar 14, market record Mar 28); the event's is the real one."""
    async with session.get(f"{cfg.gateway_base}/events", params={"slug": event_slug},
                           headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"}) as r:
        if r.status != 200:
            raise UpstreamError(r.status)
        d = await r.json(content_type=None)
    events = d if isinstance(d, list) else d.get("events") if isinstance(d, dict) else None
    for e in events or []:
        if isinstance(e, dict) and e.get("slug") == event_slug:
            dt = _parse_dt(e.get("endDate"))
            mk = [m for m in e.get("markets") or [] if isinstance(m, dict) and isinstance(m.get("slug"), str) and m["slug"]]
            sibs = [m["slug"] for m in mk if not (m.get("closed") or m.get("hidden") or m.get("active") is False)]
            return (int(dt.timestamp()) if dt else None), (sibs or None), sports_names(e), {m["slug"]: n for m in mk for n in [market_name(m)] if n}
    return None


async def _look_up_all(keys, one):
    """Run the lookups side by side, LOOKUPS_AT_ONCE at a time. {key: result}; None = failed (a miss). A key still throttled (429) after
    the retries is left out: it is not a miss, so the next poll asks again."""
    gate, out = asyncio.Semaphore(LOOKUPS_AT_ONCE), {}

    async def run(key):
        async with gate:
            for wait in (*LOOKUP_RETRY_SECONDS, None):
                try:
                    out[key] = await one(key)
                    return
                except asyncio.CancelledError:
                    raise
                except UpstreamError as e:
                    if e.status != 429:
                        out[key] = None
                        return
                    if wait is not None:
                        await asyncio.sleep(wait)
                except Exception:
                    out[key] = None
                    return
    await asyncio.gather(*(run(k) for k in keys))
    return out


async def resolve_event_ends(app, slugs, acct=None):
    cfg, state, session = app["cfg"], app["state"], app["session"]
    acct = acct or state
    now = time.monotonic()
    want = [ev for ev in dict.fromkeys(state.event_of[s] for s in slugs if s in state.event_of)
            if not (ev in state.event_end and now - state.event_end[ev][1] < EVENT_TTL_SECONDS) and now - state.event_miss.get(ev, -1e9) >= NAME_RETRY_SECONDS]
    for ev, got in (await _look_up_all(want, lambda ev: lookup_event(cfg, session, ev))).items():
        end, sibs, sports, names = got or (None, None, {}, {})
        state.sport_names.update(sports)
        for slug in slugs:
            if slug in names:
                state.names.setdefault(slug, names[slug])
        if sibs:
            state.event_sibs[ev] = sibs
        if end:
            state.event_end[ev] = (end, now)
            state.event_miss.pop(ev, None)
        else:
            state.event_miss[ev] = now
    evs = [state.event_of[s] for s in slugs if s in state.event_of]
    counts = (sum(1 for e in evs if e in state.event_end), sum(1 for e in evs if e not in state.event_end))
    if counts != acct.event_log:
        acct.event_log = counts
        log.info("%sevent end lookup: resolved=%d unresolved=%d", acct.label, *counts)


async def resolve_names(app, slugs, acct=None):
    """Names the event records did not give: one market record each."""
    cfg, state, session = app["cfg"], app["state"], app["session"]
    acct = acct or state
    now = time.monotonic()
    want = [s for s in slugs if s not in state.names and now - state.name_miss.get(s, -1e9) >= NAME_RETRY_SECONDS]
    for slug, got in (await _look_up_all(want, lambda s: lookup_name(cfg, session, s))).items():
        if got:
            state.names[slug] = got
            state.name_miss.pop(slug, None)
        else:
            state.name_miss[slug] = now
    counts = (sum(1 for s in slugs if s in state.names), sum(1 for s in slugs if s not in state.names))
    if counts != acct.names_log:
        acct.names_log = counts
        log.info("%sname lookup: resolved=%d unresolved=%d", acct.label, *counts)


async def resolve(app, slugs, acct):
    """Titles, outcomes and end times: the event records first (one can name several held markets), then a market record for each still unnamed."""
    await resolve_event_ends(app, slugs, acct)
    await resolve_names(app, slugs, acct)


async def fetch_balances(cfg, key, session, key_id=None):
    headers = sign_headers(key_id or cfg.key_id, key, "GET", BALANCES_PATH)
    async with session.get(cfg.api_base + BALANCES_PATH, headers=headers) as r:
        if r.status != 200:
            raise UpstreamError(r.status)
        return await r.json(content_type=None)


def parse_balances(payload):
    """Numeric fields (dollars) of the account's USD balance entry, or None. Shape is only known from an unofficial SDK
    (`balances: [{currency, buyingPower, currentBalance, ...}]`), so this accepts a list, a single object or a flat object."""
    if not isinstance(payload, dict):
        return None
    raw = payload.get("balances")
    entries = raw if isinstance(raw, list) else [raw] if isinstance(raw, dict) else [payload]
    entries = [e for e in entries if isinstance(e, dict)]
    pick = next((e for e in entries if str(e.get("currency", "USD")).upper() == "USD"), None) or (entries[0] if entries else None)
    if not pick:
        return None
    out = {}
    for k, v in pick.items():
        n = _num(v)
        if n is not None and k != "currency":
            out[k] = float(n)
    return out or None


POSITIONS_WAIT_SECONDS = 6.0


async def poll_loop(app, acct=None, key=None, key_id=None):
    """Poll one account's positions and cash (the first account unless given) into its own Account."""
    cfg, state = app["cfg"], app["state"]
    acct = acct or state
    key = key or app["key"]
    session = app["session"]
    failures = 0

    async def cash():
        """The balances, or the error: read alongside the positions, whose own failure is handled apart."""
        try:
            return await fetch_balances(cfg, key, session, key_id)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            return e

    while True:
        # on demand only: with no recent full-token request the account is not read at all
        if acct.pos_demand_at is None or time.monotonic() - acct.pos_demand_at > cfg.demand_seconds:
            acct.pos_fresh.clear()
            acct.pos_wake.clear()
            await acct.pos_wake.wait()
            continue
        delay = cfg.poll_seconds
        try:
            (positions, stats, top_keys, pos_keys), bal = await asyncio.gather(fetch_positions(cfg, key, session, key_id), cash())
            for slug, p in positions.items():
                ev = p.pop("eventSlug", None)
                if ev:
                    state.event_of[slug] = ev
            for slug, p in positions.items():
                state.seen_side[slug] = p["side"]
            await asyncio.gather(refresh_closed(app, acct, key, key_id, frozenset((s, p["side"]) for s, p in positions.items())), resolve(app, list(positions), acct))
            for slug, c in acct.closed.items():
                ev = (c["meta"] or {}).get("eventSlug")
                if isinstance(ev, str) and ev:
                    state.event_of[slug] = ev
            if any(s not in positions for s in acct.closed):
                await resolve(app, list(positions) + [s for s in acct.closed if s not in positions], acct)   # what the held markets needed is cached by now
            for slug, p in positions.items():
                market_end_at = None
                if slug in state.names:
                    p["title"], p["outcome"], market_end_at = state.names[slug]
                if slug in state.sport_names:
                    p["title"], p["outcome"] = state.sport_names[slug][p["side"]]
                ev_end = state.event_end.get(state.event_of.get(slug), (None, 0))[0]
                ends = [e for e in (market_end_at, ev_end) if e]
                if ends:
                    p["end"] = min(ends)          # the event's own end date beats a market's padded one
            acct.positions = positions
            try:  # cash is separate: a failure here must not take the positions down
                if isinstance(bal, Exception):
                    raise bal
                acct.balance, acct.balance_at = parse_balances(bal), time.monotonic()
                note = "balances types (no values): %s | numeric fields=%s" % (_describe(bal), sorted(acct.balance or {}))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                acct.balance = None
                note = "balances unavailable: %s" % (f"status {e.status}" if isinstance(e, UpstreamError) else type(e).__name__)
            if note != acct.balance_log:
                acct.balance_log = note
                log.info("%s%s", acct.label, note)
            acct.ok_at = time.monotonic()
            acct.ok_epoch = time.time()
            acct.last_error = None
            failures = 0
            shape = (tuple(top_keys), tuple(pos_keys))
            if shape != acct.shape:
                acct.shape = shape
                log.info("%spositions shape: top-level fields=%s position fields=%s", acct.label, top_keys, pos_keys)
            probe = repr(stats.get("probe"))
            if probe != acct.probe:
                acct.probe = probe
                log.info("%spositions types (diagnostic, no values): %s", acct.label, probe)
            summary = (len(positions), stats["expired"], stats["unparsed"], stats["pages"],
                       stats["eof"], stats["truncated"])
            if summary != acct.summary:
                acct.summary = summary
                log.info("%spoll summary: held=%d expired_skipped=%d unparsed=%d pages=%d eof=%s truncated=%s",
                         acct.label, *summary)
        except asyncio.CancelledError:
            raise
        except UpstreamError as e:
            failures += 1
            acct.last_error = f"upstream {e.status}"
            log.warning("%spoll failed: %s", acct.label, acct.last_error)
            delay = max(e.retry_after or 0, min(cfg.poll_seconds * 2 ** failures, 300))
        except Exception as e:  # network error, bad JSON, unexpected shape
            failures += 1
            acct.last_error = type(e).__name__
            log.warning("%spoll failed: %s", acct.label, acct.last_error)
            delay = min(cfg.poll_seconds * 2 ** failures, 300)
        acct.pos_fresh.set()   # this attempt is over (good or bad): answer whoever is waiting
        await asyncio.sleep(delay)


# ---- books: public order books for the scan's candidates plus held markets, kept fresh only while the page is asking ----

async def read_candidates(app):
    """Refresh state.cand from the scan's candidates.json (public). On failure keep the last list."""
    cfg, state, session = app["cfg"], app["state"], app["session"]
    if state.cand_at is not None and time.monotonic() - state.cand_at < cfg.cand_seconds:
        return
    try:
        async with session.get(cfg.candidates_url, headers={"Cache-Control": "no-cache"}) as r:
            if r.status != 200:
                raise UpstreamError(r.status)
            data = json.loads(await r.text())
        slugs = data.get("slugs") if isinstance(data, dict) else None
        if not isinstance(slugs, list):
            raise ValueError("no slugs list")
        state.cand = [x for x in slugs if isinstance(x, str) and x][: cfg.books_max]
        ends = data.get("ends")
        state.cand_ends = {k: int(v) for k, v in ends.items() if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0} if isinstance(ends, dict) else {}
        mkts = data.get("mkts")
        num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool) and x >= 0
        state.cand_mkts = {k: (float(v[0]), None if v[1] is None else float(v[1])) for k, v in mkts.items()
                           if isinstance(k, str) and isinstance(v, list) and len(v) == 2 and num(v[0]) and (v[1] is None or num(v[1]))} if isinstance(mkts, dict) else {}
        meta = data.get("meta")
        state.cand_meta = {k: (v[0], float(v[1])) for k, v in meta.items()
                           if isinstance(k, str) and isinstance(v, list) and len(v) == 2 and v[0] in ("YES", "NO")
                           and isinstance(v[1], (int, float)) and not isinstance(v[1], bool) and 0 <= v[1] <= 1} if isinstance(meta, dict) else {}
        state.cand_at = time.monotonic()
        note = None
    except asyncio.CancelledError:
        raise
    except Exception as e:
        note = "candidate list unavailable: %s" % (f"status {e.status}" if isinstance(e, UpstreamError) else type(e).__name__)
    if note != state.book_log:
        state.book_log = note
        if note:
            log.warning(note)


async def fetch_book(cfg, session, slug):
    """Return (status, text); text is the public book JSON when status is 200."""
    async with session.get(f"{cfg.gateway_base}/markets/{quote(slug, safe='')}/book",
                           timeout=ClientTimeout(total=8)) as r:
        if r.status != 200:
            return r.status, None
        text = await r.text()
    json.loads(text)  # must be JSON; garbage is treated as a failure
    return 200, text


async def _pace(state, gap):
    """Space out our REST book requests: one every `gap` seconds across all workers."""
    now = time.monotonic()
    at = max(state.rest_next, now)
    state.rest_next = at + gap
    if at > now:
        await asyncio.sleep(at - now)


async def refresh_books(app, only=None):
    """One pass over candidates + held markets (or just `only`), a few at a time. Returns (wanted, stats)."""
    cfg, state, session = app["cfg"], app["state"], app["session"]
    wanted = _wanted(app)
    stats = {"ok": 0, "bad": 0, "throttled": 0, "bytes": 0, "codes": {}}
    queue = list(wanted if only is None else only)
    held = set(state.positions) | set(state.ryan.positions)
    queue = [x for x in queue if x not in held] + [x for x in queue if x in held]   # popped from the end: held markets first
    t_start = time.time()

    async def worker():
        while queue and not stats["throttled"]:
            slug = queue.pop()
            await _pace(state, cfg.rest_gap)
            if stats["throttled"]:
                break
            try:
                status, text = await fetch_book(cfg, session, slug)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                status, text = type(e).__name__, None
            stats["codes"][status] = stats["codes"].get(status, 0) + 1
            if text is not None:
                cur = state.books.get(slug)
                if cur is None or cur[0] <= t_start:     # a stream message that arrived meanwhile is newer than this copy
                    state.books[slug] = (time.time(), text)
                stats["ok"] += 1
                stats["bytes"] += len(text)
            else:
                stats["bad"] += 1
                if status == 429:
                    stats["throttled"] = 1
                    state.rest_cool_until = time.monotonic() + 30

    await asyncio.gather(*(worker() for _ in range(max(1, cfg.book_workers))))
    if only is None:
        for slug in [k for k in state.books if k not in set(wanted)]:
            del state.books[slug]   # no longer a candidate or held
    return wanted, stats


def _relay_list_fresh(app):
    """True while the relay's own row list (the last complete screening pass) is recent enough to decide what is served; otherwise the scan's candidates.json does (the fallback)."""
    cfg, state = app["cfg"], app["state"]
    return state.rowlist_doc is not None and state.rowlist_at is not None and time.monotonic() - state.rowlist_at <= cfg.rowlist_stale


def _wanted(app):
    """The markets whose books are kept and served: held markets plus the rows of the relay's own list while that is fresh (cutover, 2026-12-20), else the scan's candidates (no screening yet, or it stopped)."""
    cfg, state = app["cfg"], app["state"]
    base = _list_slugs(app) + list(state.positions) + list(state.ryan.positions)
    return list(dict.fromkeys(base))[: cfg.books_max]


def _list_slugs(app):
    """The public row list: the relay's own while fresh, else the scan's candidates."""
    state = app["state"]
    return state.screen_slugs if _relay_list_fresh(app) else state.cand


def _visible(app, acct):
    """Which held-or-listed markets a caller may see: the public list plus its own account's held markets (acct None: the list only).
    Books are kept for both accounts' holdings, so without this a reply would reveal what the other one holds."""
    state = app["state"]
    others = set()
    for a in (state, state.ryan):
        if a is not acct:
            others.update(a.positions)
    return lambda slug: slug not in others or slug in _list_slugs(app) or (acct is not None and slug in acct.positions)


def _meta(app, slug):
    """(side, fee) a row's book is read with: the relay's own list while it is fresh, else (or for a slug it lacks) the scan's."""
    state = app["state"]
    if _relay_list_fresh(app):
        m = state.screen_meta.get(slug)
        if m:
            return m
    return state.cand_meta.get(slug)


def _seed_served_from_shadow(state):
    """A market that is wanted now but has no served book yet, and that the screening already streams, gets that book at once: a quiet market sends no second snapshot."""
    for k in state.wanted:
        if k not in state.books and k in state.subscribed and k in state.shadow_books:
            state.books[k] = (state.shadow_at.get(k, 0), json.dumps({"marketData": state.shadow_books[k]}, separators=(",", ":")))


def _adopt_screen_rows(app):
    """Take the relay's own row list (just completed) as what is served: remember its slugs, side, fee and end times, and give each of its markets a book at once."""
    state = app["state"]
    doc = state.rowlist_doc
    rows_ = doc.get("rows") if isinstance(doc, dict) else None
    slugs, meta, ends = [], {}, {}
    for r in rows_ or []:
        try:
            slug, side, fee = r["slug"], r["side"], float(r["fee"])
        except (KeyError, TypeError, ValueError):
            continue
        if side in ("YES", "NO") and 0 <= fee <= 1:
            slugs.append(slug)
            meta[slug] = (side, fee)
            end = r.get("end")
            if isinstance(end, int) and not isinstance(end, bool) and end > 0:
                ends[slug] = end
    state.screen_slugs, state.screen_meta, state.screen_ends = slugs, meta, ends
    state.wanted = set(_wanted(app))
    _seed_served_from_shadow(state)


async def _subscribe_new(app, ws):
    """Subscribe (full books, at most 100 markets per message) to every wanted market not yet subscribed."""
    state = app["state"]
    wanted = _wanted(app)
    state.wanted = set(wanted)
    for k in [k for k in state.books if k not in state.wanted]:
        del state.books[k]                 # dropped candidates stay subscribed (no unsubscribe) but are no longer kept or served
    _seed_served_from_shadow(state)         # a market that came back into the served set (the relay's list went stale) gets the screening's copy of its book
    new = [x for x in wanted if x not in state.subscribed]
    seen = set(new)
    new += [x for x in sorted(state.shadow_wanted) if x not in state.subscribed and x not in seen]   # the shadow screening's markets (nothing when it is off)
    state.shadow_dirty = False
    for i in range(0, len(new), 100):
        chunk = new[i:i + 100]
        state.sub_counter += 1
        await ws.send_json({"subscribe": {"requestId": f"books-{state.sub_counter}",
                                          "subscriptionType": "SUBSCRIPTION_TYPE_MARKET_DATA", "marketSlugs": chunk}})
        state.subscribed.update(chunk)
    return new


def _on_stream_message(app, data):
    state = app["state"]
    try:
        msg = json.loads(data)
    except ValueError:
        return
    md = msg.get("marketData") if isinstance(msg, dict) else None
    if isinstance(md, dict):
        slug = md.get("marketSlug")
        if slug in state.shadow_keep and slug in state.subscribed:
            state.shadow_books[slug] = md
            state.shadow_at[slug] = time.time()
        if slug in state.subscribed and slug in state.wanted:
            # every message is a complete book (verified by the probe), so the stored book is simply replaced
            state.books[slug] = (time.time(), json.dumps({"marketData": md}, separators=(",", ":")))
            state.stream_msgs += 1
            state.stream_seen.add(slug)
        return
    kind = "+".join(sorted(msg)) if isinstance(msg, dict) else type(msg).__name__
    if kind not in state.stream_kinds and "heartbeat" not in kind:
        state.stream_kinds.add(kind)
        # an error's own words, without anything that could be a market's name
        why = " text=%s" % re.sub(r"\S*[-_\d]\S*", "*", str(msg["error"]))[:160] if isinstance(msg, dict) and "error" in msg else ""
        log.info("stream: message kind with fields %s%s subscribed=%d", kind, why, len(state.subscribed))


def _stream_stats(app, force=False):
    cfg, state = app["cfg"], app["state"]
    now = time.monotonic()
    if not force and now < state.stats_next:
        return
    state.stats_next = now + cfg.stats_seconds
    log.info("stream stats: msgs=%d (+%d) distinct=%d subscribed=%d books=%d wanted=%d cap=%d%s",
             state.stream_msgs, state.stream_msgs - state.stream_msgs_prev, len(state.stream_seen),
             len(state.subscribed), len(state.books), len(state.wanted), cfg.books_max,
             (" shadow_books=%d shadow_wanted=%d" % (len(state.shadow_books), len(state.shadow_wanted))) if state.screener is not None else "")
    state.stream_msgs_prev = state.stream_msgs


async def stream_run(app):
    """One connection to the markets stream: subscribe (each subscription answers with a full book), then apply updates as they arrive."""
    cfg, state, key = app["cfg"], app["state"], app["key"]
    url = cfg.api_base.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/v1/ws/markets"
    state.stream_state, state.subscribed = "starting", set()
    state.shadow_books.clear()
    state.shadow_at.clear()
    try:
        async with ClientSession(timeout=ClientTimeout(total=None, sock_connect=15)) as ws_session, \
                ws_session.ws_connect(url, headers=sign_headers(cfg.key_id, key, "GET", "/v1/ws/markets"), heartbeat=20) as ws:
            await _subscribe_new(app, ws)
            if state.screener is not None:
                state.screener.restart_waits()     # before "ok", which lets the screening run again
            state.stream_state, state.stream_failures = "ok", 0
            state.stream_msgs = state.stream_msgs_prev = 0
            state.stream_seen = set()
            state.stats_next = time.monotonic() + min(10.0, cfg.stats_seconds)   # first counts after 10 s: do subscriptions send a book at once?
            log.info("stream: connected, subscribed=%d", len(state.subscribed))
            while True:
                try:
                    msg = await ws.receive(timeout=min(cfg.book_seconds, 5.0))
                except asyncio.TimeoutError:
                    await _subscribe_new(app, ws)          # pick up newly published candidates and newly held markets
                    _stream_stats(app)
                    continue
                if msg.type == WSMsgType.TEXT:
                    _on_stream_message(app, msg.data)
                    _stream_stats(app)
                    if state.shadow_dirty:
                        await _subscribe_new(app, ws)
                elif msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR):
                    log.warning("stream: closed by server (code %s)", ws.close_code)
                    break
    except asyncio.CancelledError:
        raise
    except WSServerHandshakeError as e:
        log.warning("stream: handshake refused with status %s", e.status)
    except Exception as e:
        log.warning("stream: failed: %s", type(e).__name__)
    finally:
        state.stream_failures += 1
        state.stream_backoff_until = time.monotonic() + min(cfg.ws_backoff * 2 ** (state.stream_failures - 1), 60.0)
        state.stream_state, state.subscribed = "backoff", set()
        state.shadow_books.clear()
        state.shadow_at.clear()


def ensure_stream(app):
    cfg, state = app["cfg"], app["state"]
    task = state.stream_task
    if (task is None or task.done()) and time.monotonic() >= state.stream_backoff_until:
        state.stream_state = "starting"
        state.stream_task = asyncio.create_task(stream_run(app))


async def stop_stream(app):
    state = app["state"]
    task = state.stream_task
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    state.stream_task, state.stream_state = None, "off"
    state.subscribed, state.stream_failures, state.stream_backoff_until = set(), 0, 0.0
    state.shadow_books.clear()
    state.shadow_at.clear()


async def recheck(app):
    """Confirm the books the stream has said nothing about for `recheck_seconds`, by reading them over REST (oldest first,
    paced, stops on a 429). The same book counts as confirmed now; a different one means a missed update: take the REST copy.
    A book's time is only ever when it was last heard or confirmed, so the page reads for itself what is too old."""
    cfg, state, session = app["cfg"], app["state"], app["session"]
    if time.monotonic() < state.rest_cool_until:
        return
    due = time.time() - cfg.recheck_seconds
    old = sorted((max(at, state.recheck_tried.get(k, 0)), k) for k, (at, _) in state.books.items() if k in state.subscribed and at <= due)
    queue = [k for t, k in old if t <= due][:max(1, cfg.recheck_max)]
    if not queue:
        return
    queue.reverse()      # workers take from the end: the oldest first
    stats = {"same": 0, "replaced": 0, "failed": 0, "throttled": 0}

    async def worker():
        while queue and not stats["throttled"]:
            slug = queue.pop()
            await _pace(state, cfg.rest_gap)
            held = state.books.get(slug)
            if stats["throttled"] or held is None or held[0] > due:
                continue
            state.recheck_tried[slug] = time.time()
            try:
                status, text = await fetch_book(cfg, session, slug)
                if status == 429:
                    stats["throttled"] = 1
                    state.rest_cool_until = time.monotonic() + 30
                    continue
                if text is None:
                    raise ValueError(status)
                rest = json.loads(text)
                md = rest.get("marketData", rest)
                same = _book_sig(md) == _book_sig(json.loads(held[1]).get("marketData", {}))
            except asyncio.CancelledError:
                raise
            except Exception:
                stats["failed"] += 1
                continue
            if state.books.get(slug) is not held:
                continue      # a stream message arrived meanwhile: it is newer
            now = time.time()
            state.books[slug] = (now, held[1] if same else text)     # the same text object keeps the row's cached summary
            if not same and slug in state.shadow_books:
                state.shadow_books[slug] = md      # the screening (the row list) was missing the update too
            if slug in state.shadow_books:
                state.shadow_at[slug] = now
            stats["same" if same else "replaced"] += 1

    await asyncio.gather(*(worker() for _ in range(max(1, cfg.book_workers))))
    if stats["replaced"] or stats["throttled"] or time.monotonic() >= state.recheck_log_at:
        state.recheck_log_at = time.monotonic() + 300
        log.info("stream recheck: due=%d same=%d replaced=%d failed=%d throttled=%d",
                 len(old), stats["same"], stats["replaced"], stats["failed"], stats["throttled"])


async def book_loop(app):
    cfg, state = app["cfg"], app["state"]
    backoff = 0.0
    while True:
        active = state.demand_at is not None and time.monotonic() - state.demand_at <= cfg.demand_seconds
        if not active:
            await stop_stream(app)      # nobody is looking: no stream and no polling until a request arrives
            state.wake.clear()
            await state.wake.wait()
            continue
        for acct in (state, state.ryan):
            await _wait_for_poll(app, acct)   # so the first pass knows which markets are held
        started = time.monotonic()
        try:
            await read_candidates(app)
            if cfg.ws_books and app.get("key") is not None:
                ensure_stream(app)
            if state.stream_state in ("starting", "ok"):
                # the stream feeds the books; the loop confirms the quiet ones over REST
                if state.stream_state == "ok":
                    await recheck(app)
            else:
                wanted, st = await refresh_books(app)    # no stream (off, refused, reconnecting): poll REST
                log.info("books: wanted=%d ok=%d failed=%d bytes=%d took=%.1fs codes=%s%s",
                         len(wanted), st["ok"], st["bad"], st["bytes"], time.monotonic() - started, dict(st["codes"]),
                         " THROTTLED" if st["throttled"] else "")
                backoff = min(max(backoff * 2, 30.0), 300.0) if st["throttled"] else 0.0
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("books pass failed: %s", type(e).__name__)
        await asyncio.sleep(backoff or max(0.05, cfg.book_seconds - (time.monotonic() - started)))


# ---- market totals (M) of held markets: the scan's total when it has one, else added up here from the event's live outcomes ----

HELD_MKT_SECONDS = 600     # a total worked out here is refreshed this often while someone looks at positions
HELD_MKT_MAX_AGE = 3600    # and not shown any more after this long
HELD_PASS_SECONDS = 5


def _book_stats(md):
    """(open interest, shares traded|None) of a book's stats, or None."""
    st = md.get("stats") if isinstance(md, dict) else None
    if not isinstance(st, dict) or st.get("openInterest") is None:
        return None
    try:
        return float(_num(st["openInterest"])), None if st.get("sharesTraded") is None else float(_num(st["sharesTraded"]))
    except (TypeError, ValueError):
        return None


def _held_stats(state, slug):
    """Stats of a market from a book the relay already holds, or None."""
    if slug in state.shadow_books and slug in state.subscribed:
        return _book_stats(state.shadow_books[slug])
    if slug in state.books:
        try:
            j = json.loads(state.books[slug][1])
            return _book_stats(j.get("marketData", j))
        except (ValueError, AttributeError):
            pass
    return None


def held_market(state, slug):
    """[open interest, turnover|None] of the whole market a held outcome belongs to, or None while it is not known (never the outcome's own figure in its place)."""
    ev = state.event_of.get(slug)
    known = state.cand_mkts.get(ev)
    if known is None and state.event_sibs.get(ev) == [slug]:      # a lone outcome is its own market
        s = _held_stats(state, slug)
        known = s and (s[0], s[1] / s[0] if s[0] and s[1] is not None else None)
    if known is None:
        c = state.held_mkts.get(ev)
        known = c if c and time.monotonic() - c[2] < HELD_MKT_MAX_AGE else None
    return None if known is None else [round(known[0], 2), None if known[1] is None else round(known[1], 4)]


async def refresh_held_totals(app):
    """Add up the held markets that have no total from the scan. Books already held are used first; the rest are read over REST at the shared
    pace, and a 429 stops the pass (what was read is kept, so the next pass goes on from there)."""
    cfg, state, session = app["cfg"], app["state"], app["session"]
    held = [x for a in (state, state.ryan) for x in a.positions]
    evs = [e for e in dict.fromkeys(state.event_of.get(x) for x in held) if e]
    for ev in evs:
        sibs, old = state.event_sibs.get(ev), state.held_mkts.get(ev)
        if ev in state.cand_mkts or not sibs or (len(sibs) == 1 and sibs[0] in held) or (old and time.monotonic() - old[2] < HELD_MKT_SECONDS):
            continue
        vals = []
        for slug in sibs:
            s = _held_stats(state, slug)
            c = state.sib_stats.get(slug)
            if s is None and c and time.monotonic() - c[2] < HELD_MKT_SECONDS:
                s = c[:2]
            if s is None:
                if time.monotonic() < state.rest_cool_until:
                    return
                await _pace(state, cfg.rest_gap)
                try:
                    status, text = await fetch_book(cfg, session, slug)
                    if status == 429:
                        state.rest_cool_until = time.monotonic() + 30
                        return
                    j = json.loads(text) if text else {}
                    s = _book_stats(j.get("marketData", j))
                except asyncio.CancelledError:
                    raise
                except Exception:
                    s = None
                if s is None:
                    break      # one outcome missing: no total (a partial sum would be wrong); tried again next pass
                state.sib_stats[slug] = (s[0], s[1], time.monotonic())
            vals.append(s)
        if len(vals) == len(sibs):
            oi = sum(v[0] for v in vals)
            state.held_mkts[ev] = (oi, sum(v[1] for v in vals) / oi if oi and all(v[1] is not None for v in vals) else None, time.monotonic())
    now = time.monotonic()
    state.held_mkts = {k: v for k, v in state.held_mkts.items() if now - v[2] < HELD_MKT_MAX_AGE}
    state.sib_stats = {k: v for k, v in state.sib_stats.items() if now - v[2] < HELD_MKT_SECONDS}
    note = "held totals: markets=%d from_scan=%d unknown=%d" % (len(held), sum(1 for x in held if state.event_of.get(x) in state.cand_mkts), sum(1 for x in held if held_market(state, x) is None))
    if note != state.held_log:
        state.held_log = note
        log.info(note)


async def held_totals_loop(app):
    cfg, state = app["cfg"], app["state"]
    failures = 0
    while True:
        await asyncio.sleep(min(HELD_PASS_SECONDS * 2 ** failures, 300))
        if not any(a.pos_demand_at is not None and time.monotonic() - a.pos_demand_at <= cfg.demand_seconds for a in (state, state.ryan)):
            continue
        try:
            await refresh_held_totals(app)
            waiting = [ev for ev in {state.event_of.get(x) for a in (state, state.ryan) for x in a.positions} if ev in state.event_sibs and ev not in state.cand_mkts and len(state.event_sibs[ev]) > 1 and ev not in state.held_mkts]
            failures = min(failures + 1, 6) if waiting else 0      # an outcome that can't be read: ask less and less often
        except asyncio.CancelledError:
            raise
        except Exception as e:
            failures = min(failures + 1, 6)
            log.warning("held totals failed: %s", type(e).__name__)


# ---- shadow screening: the relay screens its own stream books with screen.py and compares the result with the scan's rows.json. Logs counts only; serves nothing yet.

def _seed_shadow_from_served(state):
    """A market the relay already streams for the served books is not subscribed a second time, so its one snapshot went to the served books only and a quiet market never sends another: copy it over to the shadow's books (found live 2026-12-20: 8 of the scan's 11 missing rows were such markets)."""
    for k in state.shadow_keep:
        if k not in state.shadow_books and k in state.books and k in state.subscribed:
            try:
                state.shadow_books[k] = json.loads(state.books[k][1])["marketData"]
                state.shadow_at[k] = state.books[k][0]
            except (ValueError, KeyError, TypeError):
                pass


STREAM_MAX = 1000                # markets per connection. Seen 2026-12-30: three times out of three the stream answered with an error message as the total passed 1,000, never below it (the limit itself is not documented)
WARM_SECONDS = 4.0               # between screening passes until the relay's list is ready


def _shadow_sets(app):
    """After a screening pass: which markets to subscribe and which stream books to keep."""
    cfg, state, sc = app["cfg"], app["state"], app["state"].screener
    want, cands = sc.subscribe_set(), {it["slug"] for it in sc.candidates}
    have, take = len(state.subscribed), []
    for k in want:      # nothing is ever unsubscribed, so what counts is the connection's running total; the last part of it is kept for candidates (they may become rows)
        if k not in state.subscribed and have + len(take) < (max(STREAM_MAX, cfg.screen_max) if k in cands else cfg.screen_max):
            take.append(k)
    state.shadow_wanted = {k for k in want if k in state.subscribed}.union(take)
    state.shadow_over = set(want) - state.shadow_wanted
    state.shadow_keep = {it["slug"] for it in sc.candidates} | sc.need
    for k in [k for k in state.shadow_books if k not in state.shadow_keep]:
        del state.shadow_books[k]
    _seed_shadow_from_served(state)
    if any(x not in state.subscribed for x in state.shadow_wanted):
        state.shadow_dirty = True


async def shadow_loop(app):
    cfg, state, session = app["cfg"], app["state"], app["session"]
    loop = asyncio.get_running_loop()
    sc = state.screener = rowlist.Screener(rowlist.screen.get_json, ttl=cfg.screen_ttl)
    pause = 1.0
    while True:
        await asyncio.sleep(min(pause, cfg.screen_seconds))
        pause = 1.0      # idle or no stream yet: only look whether that changed
        active = state.demand_at is not None and time.monotonic() - state.demand_at <= cfg.demand_seconds
        if not active or state.stream_state != "ok":
            continue
        pause = cfg.screen_seconds
        try:
            if sc.events_at is None or sc.clock() - sc.events_at >= cfg.events_seconds:
                t0 = time.monotonic()
                try:
                    info = await loop.run_in_executor(None, sc.refresh_events)
                    log.info("shadow events: events=%d candidates=%d remembered=%d took=%.1fs", info["events"], info["candidates"], info["remembered"], time.monotonic() - t0)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    log.warning("shadow events failed: %s %s", type(e).__name__, getattr(e, "code", ""))
                    if sc.cfg is None:
                        continue
                _shadow_sets(app)
            t0 = time.monotonic()
            sc.known = state.cand_mkts
            out = await loop.run_in_executor(None, sc.screen, dict(state.shadow_books), None, frozenset(state.shadow_over))
            _shadow_sets(app)
            state.shadow_doc = out["doc"]
            if out["ready"] and out["doc"] is not None:
                state.rowlist_doc, state.rowlist_at = out["doc"], time.monotonic()
                _adopt_screen_rows(app)
            else:
                pause = WARM_SECONDS      # books are still coming in: look again soon, somebody is waiting for the list
            c = out["counts"]
            line = ("shadow screen: candidates=%d subscribe=%d keep=%d books=%d checked=%d remembered=%d pending=%d nobook=%d expired=%d rows=%d watching=%d siblings_pending=%d sib_ok=%d sib_nobook=%d sib_nooi=%d m_unknown=%d m_scan=%d mem=%d retest_ttl=%d retest_quote=%d retest_row=%d retest_again=%d ready=%d"
                    % (len(sc.candidates), len(state.shadow_wanted), len(state.shadow_keep), len(state.shadow_books), c.get("checked", 0), c.get("remembered", 0),
                       c.get("pending", 0), c.get("nobook", 0), c.get("expired", 0), c.get("rows", 0), c.get("watching", 0), c.get("siblings_pending", 0),
                       c.get("sib_ok", 0), c.get("sib_nobook", 0), c.get("sib_nooi", 0), c.get("m_unknown", 0), c.get("m_scan", 0),
                       c.get("remembered_total", 0), c.get("retest_ttl", 0), c.get("retest_quote", 0), c.get("retest_row", 0), c.get("retest_again", 0), int(out["ready"])))
            now = time.monotonic()
            key = (out["ready"], c.get("rows", 0), c.get("watching", 0), c.get("m_unknown", 0), c.get("retest_ttl", 0) + c.get("retest_quote", 0))   # a retest always gets its line
            if key != state.shadow_log or now - state.shadow_log_at >= 60:
                state.shadow_log, state.shadow_log_at = key, now
                log.info("%s took=%.2fs", line, now - t0)
            if out["ready"] and out["doc"] is not None and now - state.shadow_cmp_at >= cfg.compare_seconds:
                state.shadow_cmp_at = now
                try:
                    async with session.get(cfg.rows_url, headers={"Cache-Control": "no-cache"}) as r:
                        if r.status != 200:
                            raise UpstreamError(r.status)
                        scan = json.loads(await r.text())
                    cmp = rowlist.compare(out["doc"], scan)
                    log.info("shadow compare: relay=%d scan=%d both=%d relay_only=%d scan_only=%d fixed_diff=%s tier_disagree=%s scan_only_why=%s ratios(n,min,med,max)=%s scan_age=%ds",
                             cmp["relay"], cmp["scan"], cmp["both"], cmp["relay_only"], cmp["scan_only"], cmp["fixed_diff"], cmp["tier_disagree"],
                             sc.explain(cmp["scan_only_slugs"]), cmp["ratios"],
                             max(0, int(time.time() - (scan.get("asof") or 0))))
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    log.warning("shadow compare failed: %s", type(e).__name__)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("shadow pass failed: %s", type(e).__name__)


# ---- markets WebSocket probe: learn the stream's message shapes. Read-only; logs counts, timings, field names and types only ----

WS_TYPES = ("SUBSCRIPTION_TYPE_MARKET_DATA", "SUBSCRIPTION_TYPE_MARKET_DATA_LITE", "SUBSCRIPTION_TYPE_TRADE")
_ENUM = re.compile(r"[A-Z][A-Z0-9]*(_[A-Z0-9]+)+")


def _enums(v, out):
    """Collect protocol constants such as MARKET_STATE_OPEN (never slugs, titles or numbers) from message values."""
    if isinstance(v, str):
        if len(v) < 60 and _ENUM.fullmatch(v):
            out.add(v)
    elif isinstance(v, list):
        for x in v:
            _enums(x, out)
    elif isinstance(v, dict):
        for x in v.values():
            _enums(x, out)


def _levels(payload):
    """(bids, offers) when this looks like an order book message, else None."""
    if isinstance(payload, dict) and isinstance(payload.get("bids"), list) and isinstance(payload.get("offers"), list):
        return payload["bids"], payload["offers"]
    return None


def _px_qty(level):
    px = _num(level.get("px")) if isinstance(level, dict) else None
    qty = _num(level.get("qty")) if isinstance(level, dict) else None
    return (None if px is None else str(px), None if qty is None else str(qty))


def _spread(xs):
    return "-" if not xs else "%.1f/%.1f/%.1f" % (min(xs), statistics.median(xs), max(xs))


class WsProbe:
    """Aggregates what the stream sends. Everything it reports is a count, a timing, a field name or a type."""

    def __init__(self):
        self.kinds = {}      # top-level keys of a message -> {n, t[], shape, enums}
        self.books = {}      # market (kept in memory only) -> [signature of each book message]
        self.level_counts = {"first": [], "later": []}
        self.order_ok = True
        self.t0 = time.monotonic()

    def add(self, msg):
        if not isinstance(msg, dict):
            self.kinds.setdefault("non-object", {"n": 0, "t": [], "shape": type(msg).__name__, "enums": set()})["n"] += 1
            return
        kind = "+".join(sorted(msg)) or "empty"
        k = self.kinds.setdefault(kind, {"n": 0, "t": [], "shape": None, "enums": set()})
        k["n"] += 1
        k["t"].append(time.monotonic() - self.t0)
        _enums(msg, k["enums"])
        if k["shape"] is None:
            k["shape"] = _describe(msg)   # the payload's own fields with their types
            inner = next((x for x in msg.values() if isinstance(x, dict)), None)   # messages also carry requestId and subscriptionType
            lv = _levels(inner)
            if lv:
                k["shape"] += " | level=" + (_describe(lv[0][0]) if lv[0] else "none") + " | stats=" + _describe(inner.get("stats"))
            elif inner:
                k["shape"] += " | nested=" + ",".join("%s:%s" % (n, _describe(v)) for n, v in sorted(inner.items()) if isinstance(v, dict))
        for inner in msg.values():
            lv = _levels(inner)
            if not lv:
                continue
            bids, offers = lv
            sig = tuple(_px_qty(x) for x in bids) + (None,) + tuple(_px_qty(x) for x in offers)
            hist = self.books.setdefault(str(inner.get("marketSlug")), [])
            (self.level_counts["later"] if hist else self.level_counts["first"]).append((len(bids), len(offers)))
            hist.append(sig)
            try:
                bp = [Decimal(_px_qty(x)[0]) for x in bids if _px_qty(x)[0] is not None]
                op = [Decimal(_px_qty(x)[0]) for x in offers if _px_qty(x)[0] is not None]
                self.order_ok &= bp == sorted(bp, reverse=True) and op == sorted(op)
            except Exception:
                self.order_ok = False

    def lines(self):
        out = []
        for kind, k in sorted(self.kinds.items()):
            gaps = [b - a for a, b in zip(k["t"], k["t"][1:])]
            out.append("ws probe message %s: count=%d gap_s(min/median/max)=%s enums=%s shape=%s"
                       % (kind, k["n"], _spread(gaps), sorted(k["enums"]), k["shape"]))
        if self.books:
            ident = diff = 0
            for hist in self.books.values():
                for a, b in zip(hist, hist[1:]):
                    if a == b:
                        ident += 1
                    else:
                        diff += 1
            f, l = self.level_counts["first"], self.level_counts["later"]
            rng = lambda c, i: "-" if not c else "%d..%d" % (min(x[i] for x in c), max(x[i] for x in c))
            out.append("ws probe book messages: markets=%d first_message_levels bids=%s offers=%s | later_messages=%d levels bids=%s offers=%s "
                       "| same_as_previous=%d different=%d | best_first_order=%s"
                       % (len(self.books), rng(f, 0), rng(f, 1), len(l), rng(l, 0), rng(l, 1), ident, diff, self.order_ok))
        return out


async def ws_probe(app):
    cfg, state, key = app["cfg"], app["state"], app["key"]
    await asyncio.sleep(cfg.ws_probe_delay)
    slugs = []
    for _ in range(5):                       # the candidate list appears after the next scan; held markets are the fallback
        await read_candidates(app)
        slugs = (state.cand + list(state.positions))[:3]
        if slugs:
            break
        await asyncio.sleep(60)
    if not slugs:
        log.info("ws probe: no markets to subscribe to (no candidate list and no held markets)")
        return
    url = cfg.api_base.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/v1/ws/markets"
    probe, closed = WsProbe(), None
    try:
        # its own session: the shared one has a 15 s total timeout, which must not cut a long-lived stream short
        async with ClientSession(timeout=ClientTimeout(total=None, sock_connect=15)) as ws_session, \
                ws_session.ws_connect(url, headers=sign_headers(cfg.key_id, key, "GET", "/v1/ws/markets"), heartbeat=20) as ws:
            for i, typ in enumerate(WS_TYPES):
                await ws.send_json({"subscribe": {"requestId": f"probe-{i}", "subscriptionType": typ, "marketSlugs": slugs}})
            end = time.monotonic() + cfg.ws_probe_seconds
            while (left := end - time.monotonic()) > 0:
                try:
                    msg = await ws.receive(timeout=left)
                except asyncio.TimeoutError:
                    break
                if msg.type == WSMsgType.TEXT:
                    try:
                        probe.add(json.loads(msg.data))
                    except ValueError:
                        probe.add("not json")
                elif msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR):
                    closed = "closed by server (code %s)" % ws.close_code
                    break
        log.info("ws probe: connected, subscribed to %d markets x %d types, listened %.0fs, messages=%d, %s",
                 len(slugs), len(WS_TYPES), time.monotonic() - probe.t0, sum(k["n"] for k in probe.kinds.values()),
                 closed or "still open at the end")
    except asyncio.CancelledError:
        raise
    except WSServerHandshakeError as e:
        log.warning("ws probe: handshake refused with status %s", e.status)
    except Exception as e:
        log.warning("ws probe: failed: %s", type(e).__name__)
    for line in probe.lines():
        log.info(line)
    if probe.books:
        log.info(await _compare_with_rest(app, probe))


# ---- private WebSocket listener (probe): what do the position and balance messages look like, and how fast do they come? Read-only; logs counts, timings, field names and types, never values ----

PRIVATE_TYPES = ("SUBSCRIPTION_TYPE_POSITION", "SUBSCRIPTION_TYPE_ACCOUNT_BALANCE")


async def private_probe(app):
    cfg, key = app["cfg"], app["key"]
    url = cfg.api_base.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/v1/ws/private"
    probe = WsProbe()
    end = time.monotonic() + cfg.ws_private_seconds
    failures, reported, tries = 0, -1, 0
    log.info("private probe: listening for up to %.0f s", cfg.ws_private_seconds)

    def report(force=False):
        nonlocal reported
        total = sum(k["n"] for k in probe.kinds.values())
        if total != reported or force:
            reported = total
            log.info("private probe counts: %s", ", ".join("%s=%d" % (k, v["n"]) for k, v in sorted(probe.kinds.items())) or "no messages yet")

    while time.monotonic() < end:
        tries += 1
        t_conn = time.monotonic()
        try:
            async with ClientSession(timeout=ClientTimeout(total=None, sock_connect=15)) as ws_session, \
                    ws_session.ws_connect(url, headers=sign_headers(cfg.key_id, key, "GET", "/v1/ws/private"), heartbeat=20) as ws:
                log.info("private probe: connected (attempt %d)", tries)
                for i, typ in enumerate(PRIVATE_TYPES):
                    sub = {"requestId": f"priv-{tries}-{i}", "subscriptionType": typ}
                    if typ == "SUBSCRIPTION_TYPE_POSITION":
                        sub["marketSlugs"] = []          # empty = every market
                    await ws.send_json({"subscribe": sub})
                next_report = time.monotonic() + 600
                while (left := end - time.monotonic()) > 0:
                    try:
                        msg = await ws.receive(timeout=min(left, 60))
                    except asyncio.TimeoutError:
                        if time.monotonic() >= next_report:
                            next_report = time.monotonic() + 600
                            report()
                        continue
                    if msg.type == WSMsgType.TEXT:
                        try:
                            obj = json.loads(msg.data)
                        except ValueError:
                            obj = "not json"
                        known = set(probe.kinds)
                        probe.add(obj)
                        for kind in set(probe.kinds) - known:
                            k = probe.kinds[kind]
                            log.info("private probe first %s message %.1fs after connect: shape=%s enums=%s", kind, time.monotonic() - t_conn, k["shape"], sorted(k["enums"]))
                        if isinstance(obj, dict) and isinstance(obj.get("error"), str):
                            log.info("private probe error message: %s", obj["error"][:100])
                        if time.monotonic() >= next_report:
                            next_report = time.monotonic() + 600
                            report()
                    elif msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR):
                        log.warning("private probe: closed by server (code %s) after %.0f s", ws.close_code, time.monotonic() - t_conn)
                        break
        except asyncio.CancelledError:
            raise
        except WSServerHandshakeError as e:
            log.warning("private probe: handshake refused with status %s", e.status)
        except Exception as e:
            log.warning("private probe: failed: %s", type(e).__name__)
        if time.monotonic() >= end:
            break
        failures = 0 if time.monotonic() - t_conn > 60 else failures + 1
        await asyncio.sleep(min(cfg.ws_backoff * 2 ** failures, 60.0))
    report(force=True)
    for line in probe.lines():
        log.info(line.replace("ws probe", "private probe", 1))
    log.info("private probe: finished")


def _book_sig(md):
    return tuple(_px_qty(x) for x in md.get("bids", [])) + (None,) + tuple(_px_qty(x) for x in md.get("offers", []))


async def _compare_with_rest(app, probe):
    """Fetch the REST book of each probed market and compare level counts and contents with the last stream message."""
    cfg, session = app["cfg"], app["session"]
    n = same = 0
    rest_b, rest_o, ws_b, ws_o = [], [], [], []
    for slug, hist in probe.books.items():
        try:
            status, text = await fetch_book(cfg, session, slug)
            if text is None:
                continue
            j = json.loads(text)
            md = j.get("marketData", j) if isinstance(j, dict) else {}
            sig = _book_sig(md)
        except asyncio.CancelledError:
            raise
        except Exception:
            continue
        n += 1
        last = hist[-1]
        cut = last.index(None)
        ws_b.append(cut)
        ws_o.append(len(last) - cut - 1)
        cut2 = sig.index(None)
        rest_b.append(cut2)
        rest_o.append(len(sig) - cut2 - 1)
        same += sig == last
    return ("ws probe vs REST book: compared=%d identical=%d | rest_levels bids=%s offers=%s | last_ws_levels bids=%s offers=%s"
            % (n, same, rest_b, rest_o, ws_b, ws_o))


# ---- HTTP ----

def _bearer_ok(request, token):
    if not token:
        return False
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return False
    return hmac.compare_digest(header[7:].encode(), token.encode())


@web.middleware
async def cors_middleware(request, handler):
    cfg = request.app["cfg"]
    origin = request.headers.get("Origin")
    allowed = bool(origin) and origin == cfg.allowed_origin
    if request.method == "OPTIONS":
        resp = web.Response(status=204)
    else:
        try:
            resp = await handler(request)
        except web.HTTPException as e:
            resp = e
    if allowed:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
        resp.headers["Access-Control-Max-Age"] = "600"
    resp.headers["Vary"] = "Origin"
    return resp


async def health(request):
    state = request.app["state"]
    age = None if state.ok_at is None else round(time.monotonic() - state.ok_at, 1)
    return web.json_response({"ok": True, "lastSuccessAgeSec": age, "lastError": state.last_error},
                             headers={"Cache-Control": "no-store"})


def _demand(state, acct=None):
    """A request arrived. acct: the account whose token it carried, which is then worth polling."""
    state.demand_at = time.monotonic()
    if acct is not None:
        acct.pos_demand_at = state.demand_at
        if acct.pos_wake is not None:
            acct.pos_wake.set()
    if state.wake is not None:
        state.wake.set()


async def _wait_for_poll(app, acct):
    """After an idle spell, wait for the first fresh poll (bounded; the page gives up at 8 s)."""
    if acct.task not in app or acct.pos_demand_at is None or time.monotonic() - acct.pos_demand_at > app["cfg"].demand_seconds:
        return
    try:
        await asyncio.wait_for(acct.pos_fresh.wait(), POSITIONS_WAIT_SECONDS)
    except asyncio.TimeoutError:
        pass


async def books(request):
    """Public books (JSON text kept as fetched) for candidates + held markets, each with the epoch it was fetched."""
    cfg, state = request.app["cfg"], request.app["state"]
    if not _bearer_ok(request, cfg.token):
        return web.json_response({"error": "unauthorized"}, status=401, headers={"Cache-Control": "no-store"})
    _demand(state, state)
    visible = _visible(request.app, state)
    now = int(time.time())
    parts = ['"%s":{"at":%d,"d":%s}' % (json.dumps(k)[1:-1], int(at), text)
             for k, (at, text) in state.books.items() if visible(k)]
    body = '{"asOf":%d,"staleAfter":%d,"books":{%s}}' % (now, int(cfg.book_stale_seconds), ",".join(parts))
    resp = web.Response(text=body, content_type="application/json", headers={"Cache-Control": "no-store"})
    resp.enable_compression()
    return resp


def _account(request):
    """The account whose full token the request carries, or None."""
    cfg, state = request.app["cfg"], request.app["state"]
    if _bearer_ok(request, cfg.token):
        return state
    if _ryan_token(cfg) and _bearer_ok(request, cfg.ryan_token):
        return state.ryan
    return None


def _ryan_token(cfg):
    """RYAN_TOKEN if usable: 24+ chars and different from the other two (a shared one would show positions to the wrong holder)."""
    t = cfg.ryan_token
    return t if len(t) >= 24 and t not in (cfg.token, cfg.public_token) else ""


def _rows_scope(request):
    """'full' for an account's token, 'public' for the optional public token, else None."""
    cfg = request.app["cfg"]
    if _account(request) is not None:
        return "full"
    if cfg.public_token and _bearer_ok(request, cfg.public_token):
        return "public"
    return None


def row_summaries(app):
    """slug -> (at, summary) for every book held: the page's per-row numbers for every win size, computed here once."""
    cfg, state = app["cfg"], app["state"]
    now = int(time.time())
    out, bad = {}, 0
    for slug, (at, text) in list(state.books.items()):
        meta = _meta(app, slug)
        hit = state.rows_cache.get(slug)
        if hit is not None and hit[0] is text and hit[1] == meta:
            summ = hit[2]
        else:
            try:
                j = json.loads(text)
                summ = rowmath.summarize(j.get("marketData", j), meta[0] if meta else None, meta[1] if meta else None, cfg.tiers)
            except Exception:
                summ = None
            state.rows_cache[slug] = (text, meta, summ)
        if summ is None:
            bad += 1
            continue
        out[slug] = (int(at), summ)
    for k in [k for k in state.rows_cache if k not in state.books]:
        del state.rows_cache[k]
    note = "rows: served=%d unreadable=%d with_meta=%d" % (len(out), bad, sum(1 for k in out if _meta(app, k)))
    if note != state.rows_log:
        state.rows_log = note
        log.info(note)
    return out


async def rows(request):
    """Per-row summaries (public market data) for candidates + held markets; the relay token or the optional public token may read it."""
    cfg, state = request.app["cfg"], request.app["state"]
    scope = _rows_scope(request)
    if scope is None:
        return web.json_response({"error": "unauthorized"}, status=401, headers={"Cache-Control": "no-store"})
    acct = _account(request)
    _demand(state, acct)
    visible = _visible(request.app, acct)
    summ = {k: v for k, v in row_summaries(request.app).items() if visible(k)}
    body = {"asOf": int(time.time()), "staleAfter": int(cfg.book_stale_seconds), "scope": scope, "tiers": cfg.tiers,
            "rows": {k: ({"at": at, "s": s, "m": list(_meta(request.app, k))} if _meta(request.app, k) else {"at": at, "s": s})
                     for k, (at, s) in summ.items()}}
    resp = web.Response(text=json.dumps(body, separators=(",", ":")), content_type="application/json", headers={"Cache-Control": "no-store"})
    resp.enable_compression()
    return resp


async def rowlist_endpoint(request):
    """The relay's own screened row list (the scan's rows.json format, plus src/scope/age), for the page to prefer over the scan's file. The relay token or the public token may read it.
    503 {"error":"off"} when screening is not enabled, {"error":"starting"} while the first complete pass is not in yet or the last one is older than ROWLIST_STALE_SECONDS: the page then uses the scan's list."""
    cfg, state = request.app["cfg"], request.app["state"]
    scope = _rows_scope(request)
    if scope is None:
        return web.json_response({"error": "unauthorized"}, status=401, headers={"Cache-Control": "no-store"})
    if state.screener is None:
        return web.json_response({"error": "off"}, status=503, headers={"Cache-Control": "no-store"})
    _demand(state)   # a request wakes the stream and the screening, so the next ask is warm
    age = None if state.rowlist_at is None else time.monotonic() - state.rowlist_at
    if state.rowlist_doc is None or age > cfg.rowlist_stale:
        return web.json_response({"error": "starting"}, status=503, headers={"Cache-Control": "no-store"})
    body = dict(state.rowlist_doc, src="relay", scope=scope, age=int(age))
    resp = web.Response(text=json.dumps(body, separators=(",", ":")), content_type="application/json", headers={"Cache-Control": "no-store"})
    resp.enable_compression()
    return resp


async def positions(request):
    cfg, state = request.app["cfg"], request.app["state"]
    acct = _account(request)
    if acct is None:
        return web.json_response({"error": "unauthorized"}, status=401,
                                 headers={"Cache-Control": "no-store"})
    _demand(state, acct)
    await _wait_for_poll(request.app, acct)   # rather than answer "stale" on the first request
    fresh = acct.ok_at is not None and (time.monotonic() - acct.ok_at) <= cfg.stale_seconds
    if not fresh:
        # Never serve stale markers as if they were current.
        return web.json_response({"error": "stale"}, status=503, headers={"Cache-Control": "no-store"})
    cash_fresh = acct.balance_at is not None and (time.monotonic() - acct.balance_at) <= cfg.stale_seconds
    ends = dict(state.cand_ends)   # the scan's end time for a market that is also a candidate; else the one looked up from the market record
    if _relay_list_fresh(request.app):
        ends.update(state.screen_ends)   # the relay's own list's end time (the same end_dt) for a held market that is one of its rows
    held = {}
    for k, p in acct.positions.items():
        q = dict(p)
        if k in ends:
            q["end"] = ends[k]
        ev = state.event_of.get(k)
        if isinstance(ev, str) and ev:
            q["event"] = ev   # the event's slug (public): the page links a position to its market page with it
        meta = _meta(request.app, k)
        if meta:
            q["fee"] = meta[1]   # the market's fee coefficient, when it is on a list: the trade box prices with it
        q["m"] = held_market(state, k)   # the whole market's open interest and turnover; null = not known (yet)
        held[k] = q
    body = {"asOf": int(acct.ok_epoch), "positions": held, "balance": acct.balance if cash_fresh else None,
            "closed": closed_rows(state, acct), "history": True}   # history: /losses is there to be asked
    if acct is state and cfg.max_trade and request.app.get("key") is not None:
        body["trade"] = {"max": cfg.max_trade}   # only the first account's full token may place orders; the page shows paper for everyone else
    if acct is state and state.stops is not None:
        body["stops"] = state.stops.public()     # the owner's full token only
        body["stopInfo"] = {"test": True, "hold": state.stops.hold, "durable": state.stops.durable}
    return web.json_response(body, headers={"Cache-Control": "no-store"})


# ---- orders: a fill-or-kill limit buy (/order) or sale of a held position (/sell) from the page's slider. RELAY_TOKEN only, only when MAX_TRADE is above 0, never retried.
# MAX_TRADE caps what a buy may cost; it does not cap sales. Sales have their own path so that a relay that doesn't know them can't take one for a buy. ----

ORDERS_PATH = "/v1/orders"
ORDER_FEE_DEFAULT = 0.11            # fee coefficient assumed for the limit when the market's own is unknown (the highest seen)
ORDER_SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]{0,199}$", re.I)
ORDER_ID = re.compile(r"^[A-Za-z0-9-]{16,64}$")


def _order_reply(result, status=200, **extra):
    log.info("order: result=%s%s", result, " why=%s" % extra["why"] if extra.get("why") else "")   # never the market, size or price
    return web.json_response(dict(extra, result=result), status=status, headers={"Cache-Control": "no-store"})


def order_outcome(payload, qty):
    """What a synchronous 200 says happened: ('filled'|'partial'|'none'|'unknown', contracts filled)."""
    ex = payload.get("executions") if isinstance(payload, dict) else None
    got, kinds = 0.0, set()
    for e in ex if isinstance(ex, list) else []:
        if not isinstance(e, dict):
            continue
        kind = str(e.get("type", "")).replace("EXECUTION_TYPE_", "")
        kinds.add(kind)
        if kind in ("FILL", "PARTIAL_FILL"):
            got += float(_num(e.get("lastShares")) or 0)
    if "FILL" in kinds:
        return "filled", got or qty
    if "PARTIAL_FILL" in kinds:
        return "partial", got
    if kinds & {"CANCELED", "REJECTED", "EXPIRED"}:
        return "none", 0.0
    return "unknown", 0.0


async def sell(request):
    return await order(request, selling=True)


async def order(request, selling=False):
    cfg, state = request.app["cfg"], request.app["state"]
    if not _bearer_ok(request, cfg.token):   # not the second account's token, not the public one
        return web.json_response({"error": "unauthorized"}, status=401, headers={"Cache-Control": "no-store"})
    if not cfg.max_trade or request.app.get("key") is None:
        return _order_reply("rejected", 403, why="trading is off")
    try:
        b = await request.json()
        oid, slug, side, qty, limit = b["id"], b["slug"], b["side"], b["qty"], b["limit"]
        ok = (isinstance(oid, str) and ORDER_ID.match(oid) and isinstance(slug, str) and ORDER_SLUG.match(slug) and side in ("YES", "NO")
              and (type(qty) in (int, float) and 0 < qty < 1e9 if selling else type(qty) is int and qty >= 1) and type(limit) in (int, float) and 0.01 <= limit <= 0.99)
    except Exception:
        ok = False
    if not ok:
        return _order_reply("rejected", 400, why="bad request")
    limit = round(float(limit), 4)
    if not selling:
        meta = _meta(request.app, slug)
        fee = float(meta[1]) if meta else ORDER_FEE_DEFAULT
        if qty * (limit + fee * limit * (1 - limit)) > cfg.max_trade + 0.005:
            return _order_reply("rejected", 400, why="over the $%s limit" % format(cfg.max_trade, ",.0f"))
        held = state.positions.get(slug)
        if held and held.get("side") != side:
            return _order_reply("rejected", 409, why="you hold the other side")
    elif float(qty) == int(qty):
        qty = int(qty)
    if oid in state.order_ids:
        return _order_reply("rejected", 409, why="already sent")
    if state.ordering:
        return _order_reply("rejected", 409, why="another order is in progress")
    state.order_ids.add(oid)
    state.ordering = True
    try:
        if selling:   # a sale never exceeds what is held right now: asked of the account for this order, not taken from the last poll
            try:
                now_held = (await fetch_positions(cfg, request.app["key"], request.app["session"]))[0]
            except asyncio.CancelledError:
                raise
            except Exception:
                return _order_reply("rejected", 503, why="couldn't confirm your position, nothing was sent")
            held = now_held.get(slug)
            if not held or held["side"] != side or qty > held["qty"] + 1e-9:
                return _order_reply("rejected", 409, why="you don't hold that many")
        yes = limit if side == "YES" else round(1 - limit, 4)   # price.value is always the YES price
        body = {"marketSlug": slug, "type": "ORDER_TYPE_LIMIT", "price": {"value": "%.4f" % yes, "currency": "USD"}, "quantity": qty,
                "tif": "TIME_IN_FORCE_FILL_OR_KILL", "intent": "ORDER_INTENT_%s_%s" % ("SELL" if selling else "BUY", "LONG" if side == "YES" else "SHORT"),
                "manualOrderIndicator": "MANUAL_ORDER_INDICATOR_MANUAL", "synchronousExecution": True, "maxBlockTime": "10"}
        headers = sign_headers(cfg.key_id, request.app["key"], "POST", ORDERS_PATH)
        async with request.app["session"].post(cfg.api_base + ORDERS_PATH, headers=headers, json=body) as r:   # one attempt: there is no client order id, so a retry would be a second order
            status = r.status
            try:
                payload = await r.json(content_type=None)
            except Exception:
                payload = None
    except asyncio.CancelledError:
        raise
    except Exception as e:
        return _order_reply("unknown", why=type(e).__name__)
    finally:
        state.ordering = False
    if status == 200:
        result, got = order_outcome(payload, qty)
        return _order_reply(result, filled=got)
    text = json.dumps(payload) if payload is not None else ""
    if "FOK_NOT_FILLED" in text:
        return _order_reply("none", filled=0)
    if 400 <= status < 500:
        msg = payload.get("message") if isinstance(payload, dict) else None
        log.info("order: result=rejected upstream=%d", status)   # the upstream's words go to the page only, never to the log
        return web.json_response({"result": "rejected", "why": "Polymarket refused it (%d)%s" % (status, ": " + str(msg)[:120] if msg else "")},
                                 headers={"Cache-Control": "no-store"})
    return _order_reply("unknown", why="upstream %d" % status)


# ---- stops on held positions: log-only (stops.py). RELAY_TOKEN only; none of this can place an order. ----

def _stop_reply(result, status=200, **extra):
    return web.json_response(dict(extra, result=result), status=status, headers={"Cache-Control": "no-store"})


async def _stop_request(request):
    """(Stops, body) for an owner's request, or a refusal."""
    cfg, state = request.app["cfg"], request.app["state"]
    if not _bearer_ok(request, cfg.token):
        return None, web.json_response({"error": "unauthorized"}, status=401, headers={"Cache-Control": "no-store"})
    if state.stops is None:
        return None, _stop_reply("rejected", 503, why="the relay isn't watching")
    try:
        b = await request.json()
        if not (isinstance(b["slug"], str) and ORDER_SLUG.match(b["slug"])):
            raise ValueError
    except Exception:
        return None, _stop_reply("rejected", 400, why="bad request")
    return state.stops, b


async def stop_set(request):
    st, b = await _stop_request(request)
    if st is None:
        return b
    slug, side, price = b["slug"], b.get("side"), b.get("price")
    if side not in ("YES", "NO") or type(price) not in (int, float) or not 0.01 <= price <= 0.98:
        return _stop_reply("rejected", 400, why="bad request")
    if slug not in st.items and len(st.items) >= stops.MAX_STOPS:
        return _stop_reply("rejected", 409, why="too many stops")
    held = await _stop_positions(request.app)
    if held is None:
        return _stop_reply("rejected", 503, why="couldn't confirm your position")
    p = held.get(slug)
    if not p or p["side"] != side or p["qty"] <= stops.KEEP:
        return _stop_reply("rejected", 409, why="you don't hold more than 1 of that")
    try:
        md = await _stop_book(request.app, slug)
    except asyncio.CancelledError:
        raise
    except Exception:
        md = None
    if md is None:
        return _stop_reply("rejected", 503, why="couldn't read the market's book")
    levels = stops.best_first(md, side)
    if not stops.is_open(md) or not levels:
        return _stop_reply("rejected", 409, why="nobody is bidding right now")
    if price >= levels[0][0] - 1e-9:
        return _stop_reply("rejected", 409, why="the bid is already at or under that")
    meta = _meta(request.app, slug)
    st.set(slug, side, price, meta[1] if meta else ORDER_FEE_DEFAULT)
    st.take(slug, md)
    return _stop_reply("set", stop=st.public()[slug])


async def stop_remove(request):
    st, b = await _stop_request(request)
    if st is None:
        return b
    st.remove(b["slug"])
    return _stop_reply("removed")


async def _stop_positions(app):
    try:
        return (await fetch_positions(app["cfg"], app["key"], app["session"]))[0]
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.warning("stops: positions read failed: %s", "status %s" % e.status if isinstance(e, UpstreamError) else type(e).__name__)
        return None


async def _stop_book(app, slug):
    status, text = await fetch_book(app["cfg"], app["session"], slug)
    if status != 200:
        return None
    j = json.loads(text)
    md = j.get("marketData", j) if isinstance(j, dict) else None
    return md if isinstance(md, dict) else None


async def _stop_stream(app, slugs, on_book):
    """A markets-stream connection for the watched markets only, apart from the page's: it stays up with no page open."""
    cfg, key = app["cfg"], app["key"]
    url = cfg.api_base.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/v1/ws/markets"
    try:
        async with ClientSession(timeout=ClientTimeout(total=None, sock_connect=15)) as session, \
                session.ws_connect(url, headers=sign_headers(cfg.key_id, key, "GET", "/v1/ws/markets"), heartbeat=20) as ws:
            await ws.send_json({"subscribe": {"requestId": "stops-1", "subscriptionType": "SUBSCRIPTION_TYPE_MARKET_DATA", "marketSlugs": slugs}})
            log.info("stops: stream connected, watching=%d", len(slugs))
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    md = json.loads(msg.data).get("marketData")
                except (ValueError, AttributeError):
                    continue
                if isinstance(md, dict) and md.get("marketSlug") in slugs:
                    on_book(md["marketSlug"], md)
            log.warning("stops: stream closed (code %s)", ws.close_code)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.warning("stops: stream failed: %s", type(e).__name__)


def start_stops(app):
    cfg, state = app["cfg"], app["state"]
    st = state.stops = stops.Stops(cfg.stops_file or None, cfg.stop_hold)
    st.wake = asyncio.Event()
    st.load()
    app["stops"] = asyncio.create_task(st.run(
        lambda slug: _stop_book(app, slug), lambda: _stop_positions(app),
        (lambda slugs, on_book: _stop_stream(app, slugs, on_book)) if cfg.ws_books else None))


async def preflight(request):
    return web.Response(status=204)


async def on_startup(app):
    cfg = app["cfg"]
    if len(cfg.token) < 24:
        log.error("RELAY_TOKEN missing or shorter than 24 characters; /positions will refuse requests")
    app["session"] = ClientSession(timeout=ClientTimeout(total=15))
    app["state"].wake = asyncio.Event()
    app["state"].pos_wake = asyncio.Event()
    app["state"].pos_fresh = asyncio.Event()
    app["booker"] = asyncio.create_task(book_loop(app))
    app["heldtotals"] = asyncio.create_task(held_totals_loop(app))
    app["key"] = None
    start_second_account(app)
    if not (cfg.key_id and cfg.secret):
        log.error("PM_KEY_ID / PM_SECRET not set; not polling")
        return
    try:
        app["key"] = load_private_key(cfg.secret)
    except Exception as e:
        log.error("PM_SECRET could not be loaded: %s", e)
        return
    app["poller"] = asyncio.create_task(poll_loop(app))
    start_stops(app)
    if cfg.screen_on:
        if rowlist is None:
            log.error("RELAY_SCREEN is on but rowlist could not be imported (%s); the relay screening is off", _ROWLIST_ERROR)
        else:
            app["shadow"] = asyncio.create_task(shadow_loop(app))
            log.info("shadow screening is on")
    if cfg.ws_probe:
        app["wsprobe"] = asyncio.create_task(ws_probe(app))
    if cfg.ws_private_probe and app["key"] is not None:
        app["privprobe"] = asyncio.create_task(private_probe(app))


def start_second_account(app):
    cfg, acct = app["cfg"], app["state"].ryan
    if not (cfg.ryan_key_id or cfg.ryan_secret or cfg.ryan_token):
        return
    acct.pos_wake = asyncio.Event()
    acct.pos_fresh = asyncio.Event()
    if not _ryan_token(cfg):
        log.error("second account: RYAN_TOKEN missing, shorter than 24 characters or equal to another token; it cannot be used")
    if not (cfg.ryan_key_id and cfg.ryan_secret):
        log.error("second account: PM_KEY_ID_RYAN / PM_SECRET_RYAN not set; not polling")
        return
    try:
        key = load_private_key(cfg.ryan_secret)
    except Exception as e:
        log.error("second account: PM_SECRET_RYAN could not be loaded: %s", type(e).__name__)
        return
    app["ryan_key"] = key
    app[acct.task] = asyncio.create_task(poll_loop(app, acct, key, cfg.ryan_key_id))
    log.info("second account: ready")


async def on_cleanup(app):
    await stop_stream(app)
    for name in ("poller", "poller_ryan", "booker", "wsprobe", "privprobe", "shadow", "heldtotals", "stops"):
        task = app.get(name)
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    await app["session"].close()


def make_app(cfg=None):
    app = web.Application(middlewares=[cors_middleware])
    app["cfg"] = cfg or Config()
    app["state"] = State()
    app.router.add_get("/health", health)
    app.router.add_get("/positions", positions)
    app.router.add_post("/order", order)
    app.router.add_post("/sell", sell)
    app.router.add_post("/stop", stop_set)
    app.router.add_post("/stop/remove", stop_remove)
    app.router.add_get("/books", books)
    app.router.add_get("/losses", losses)
    app.router.add_get("/rows", rows)
    app.router.add_get("/rowlist", rowlist_endpoint)
    app.router.add_route("OPTIONS", "/{tail:.*}", preflight)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(message)s")
    cfg = Config()
    web.run_app(make_app(cfg), host="0.0.0.0", port=cfg.port, access_log=None)
