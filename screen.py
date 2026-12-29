"""screen.py: which markets are candidates and how each row's numbers are worked out. The part of Polywatch the scan and (later) the relay share.

No page, no files, no clock of its own: the caller says what "now" is (Config) and how to fetch (`get_json`), so the same code can run in the scan (REST, from a GitHub runner)
and in the relay (the books it already holds from the markets stream). Pieces, in the order a run uses them:
  fetch_events(get_json, cfg)             every active event in the window
  list_candidates(events, cfg)            classify (core / US-league sports / short-cycle), date window, quote pre-filter
  check_book(it, md, market, tally)       one candidate + its order book -> a row, or None when the book drops it (the bands, the $50 floor, Watching)
  order_results(results)                  group time and sort
  add_market_oi(results, events, oi_source)  the whole-market open interest (M) from the event's other outcomes
  row_summary(md, side, fee)              the per-row numbers the page draws (same shape the relay's /rows serves)
  row_json(m, raw)                        one entry of the row list (rows.json)
  finish(results, events, cfg, tally, oi_source, started)  everything after the book stage (order, market open interest, floor, Watching, log): the relay calls this with stream books
  run(get_json, cfg)                      all of the above in the scan's order; prints its progress; returns what the scan needs to write its files
dev/golden_test.py holds the output to a recorded copy; dev/rows_parity_test.py holds the row math to the shared fixtures.
"""
import concurrent.futures as cf, gzip, json, os, re, threading, time
import urllib.error as ue
from collections import Counter
import urllib.parse as up, urllib.request as ur
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

DAYS_AHEAD, MIN_PROFIT = 7, 50
LIQ_BAND = 0.05  # only used to skip quotes with a wide spread
PRICE_CAP = 0.99  # never walk the book past this price per contract
DONE_RETURN = 0.01  # an outcome whose best price returns under 1% after fees is "done": not worth watching
TAKER_FEE = 0.10  # fallback only: each market carries its own feeCoefficient (0.11 on Micron), used when present; fee = coefficient x price x (1 - price) per contract
MIN_MARKET_OI = 1_000  # hide markets whose whole-market open interest ($) is below this
# Sports: only these US leagues, shown in their own view (Rob, 2026-12-28). The league is read from the series slug ("nfl-2025", "cfb-2026"); every other sports market is dropped.
SPORTS = {"sports","esports"}
US_LEAGUES = ("nfl", "nba", "nhl", "cfb", "cbb", "mlb", "wnba", "mls")
def league(series):
    """The US league a series slug belongs to ("nfl-2025" -> "nfl"), or "" for every other series."""
    r = re.match(r"([a-z]+)(?:-\d{4}|$)", series or "")
    return r.group(1) if r and r.group(1) in US_LEAGUES else ""
SHORT_TAGS = {"15m","1h","daily","daily-close","up-or-down","recurring"}
SHORT_SUFFIX = ("-15m","-1h","-1d","-hourly","-daily")
# Sports and short-cycle markets are scanned too and shown in their own views (Main / Sports / Short-cycle). INCLUDE (comma separated: sports, short) picks which classes are scanned; unset = both; INCLUDE= (empty) = none, the old behavior.
def include_from_env():
    return {x.strip() for x in os.environ.get("INCLUDE", "sports,short").split(",") if x.strip()}

BASE = "https://gateway.polymarket.us/v1"
HEADERS = {"User-Agent": "polymarket-us-scanner/1.0", "Accept-Encoding": "gzip"}
# Sports and short-cycle markets get a shorter window than the main list (Rob, 2026-12-20): the end date (for a game, the end of the game day) within 2 days
CLASS_DAYS = {"sports": 2, "short": 2}

class Config:
    """The clock and the window one run works to. `include` = which classes to scan (`sports`, `short`; default: INCLUDE from the environment); `full` = download every event, to check the date filter isn't losing anything."""
    def __init__(self, now=None, days_ahead=DAYS_AHEAD, include=None, full=False):
        self.now = now or datetime.now(timezone.utc)
        self.days_ahead, self.full = days_ahead, full
        self.include = include_from_env() if include is None else set(include)
        self.cutoff = self.now + timedelta(days=days_ahead)
        self.cutoff_by = {c: min(self.cutoff, self.now + timedelta(days=d)) for c, d in CLASS_DAYS.items()}

class Tally:
    """What the book stage drops, and why (for the log)."""
    def __init__(self):
        self.book_drop = Counter()
        self.onesided = []

bk = lambda it, k: f"[{it['cls']}] {k}" if it.get("cls") else k

# ---- REST fetcher (what the scan passes as get_json)
gate, next_slot = threading.Lock(), [0.0]
def pace():
    # stay under the documented 25 requests/s
    with gate:
        t = max(time.monotonic(), next_slot[0])
        next_slot[0] = t + 1 / 18
    time.sleep(max(0.0, t - time.monotonic()))

def get_json(url, timeout=12):
    for attempt in range(4):
        try:
            pace()
            with ur.urlopen(ur.Request(url, headers=HEADERS), timeout=timeout) as r:
                body = r.read()
                if r.headers.get("Content-Encoding") == "gzip": body = gzip.decompress(body)
                return json.loads(body.decode())
        except ue.HTTPError as e:
            if e.code != 429 or attempt == 3: raise
            time.sleep(2 ** attempt)

# ---- the money math
cost = lambda p, f=TAKER_FEE: p + f * p * (1 - p)  # price plus fee for one contract
def walk_ladder(ladder, target):
    """Buy up the book from the best price until the after-fee profit reaches target (or the book runs out). Returns (stake, profit, contracts)."""
    stake = prof = n = 0.0
    for px, q, f in ladder:
        c = cost(px, f); per = 1 - c  # price incl. fee, and profit per contract after fees
        if per <= 0: break
        take = q if prof + per * q < target else (target - prof) / per
        stake += c * take; prof += per * take; n += take
        if prof >= target - 1e-9: break
    return stake, prof, n

# ---- reading a market
def num(v):
    if isinstance(v, dict): v = v.get("value")
    try: return float(v)
    except (TypeError, ValueError): return 0.0
def parse_dt(v):
    if not v: return None
    try:
        s = str(v).strip()
        if len(s) == 10: s += "T23:59:59+00:00"
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError: return None
def is_game(m):
    """A two-team game market (marketType "moneyline": one market per game, the two teams are its two sides, YES = the long side's team wins)."""
    return m.get("marketType") == "moneyline"

def game_team(m, side):
    """The team behind the side we'd buy in a game market: YES = the long side's team, NO = the other team. "" if the sides are not two teams."""
    sides = m.get("marketSides") or []
    pick = [x for x in sides if bool(x.get("long")) == (side == "YES")]
    if len(sides) != 2 or len(pick) != 1: return ""
    return str((pick[0].get("team") or {}).get("name") or pick[0].get("description") or "").strip()

def get_outcome(m, ev_title, base_q):
    if is_game(m): return ""  # named later, once the side we'd buy is known (game_team)
    skip = {"", "yes", "no", base_q.lower(), (ev_title or "").lower()}
    long_side = next((x.get("description") for x in (m.get("marketSides") or []) if x.get("long")), None)
    for v in (m.get("subtitle"), m.get("title"), long_side):
        if isinstance(v, str) and v.strip().lower() not in skip: return v.strip()
    return ""
MONTHS = {m: i for i, m in enumerate(["jan","feb","mar","apr","may","jun","jul","aug","sep","oct","nov","dec"], 1)}
def own_deadline(m):
    """The deadline in this market's own title or slug (e.g. 'June 30, 2027'), or None.
    Needed because event.endDate is just the earliest market's date and is shared by every market under the event."""
    from zoneinfo import ZoneInfo
    for t in (m.get("titleShort"), m.get("title")):
        r = re.search(r"\b([A-Za-z]{3,9})\.? (\d{1,2}),? (20\d\d)\b", t or "")
        if r and r.group(1).lower()[:3] in MONTHS: y, mo, d = int(r.group(3)), MONTHS[r.group(1).lower()[:3]], int(r.group(2)); break
    else:
        sl = m.get("slug") or ""
        r = re.search(r"-(\d{2})-(\d{2})-(20\d\d)$", sl)  # ...-06-30-2027
        if r: mo, d, y = int(r.group(1)), int(r.group(2)), int(r.group(3))
        else:
            r = re.search(r"-(20\d\d)-(\d{2})-(\d{2})$", sl)  # ...-2026-12-31
            if not r: return None
            y, mo, d = int(r.group(1)), int(r.group(2)), int(r.group(3))
    try: return datetime(y, mo, d, 23, 59, tzinfo=ZoneInfo("America/New_York"))
    except ValueError: return None

# Flags for markets whose odds drift with time instead of waiting for one event (the API has no field for this, so it's a text/field heuristic)
MONTH_RE = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
NARROW_RE = re.compile(r"\b(gas prices?|gasoline|price of|closing price|close (?:above|below)|(?:trade|trading) (?:above|below)|bitcoin|btc|ethereum|solana|xrp|dogecoin|s&p|nasdaq|dow jones|crude|brent|wti|oil price|(?:gold|silver|copper|platinum) (?:price|above|below)|natural gas|temperature|snowfall|rainfall)\b", re.I)
BYDATE_RE = re.compile(r"\b(?:by|before)\s+(?:the end of\s+|end of\s+)?(?:" + MONTH_RE + r"(?:\s+\d{1,2})?|20\d\d|q[1-4])\b", re.I)
def flag_kind(m, ev):
    """'n' = a measurable quantity that keeps moving until the deadline (odds narrow as time runs out); 'd' = 'by <date>' (odds slide as the date nears); None = waits on one event."""
    if m.get("assetPriceTerms"): return "n"
    head = " ".join(str(x) for x in (m.get("title"), m.get("question"), ev.get("title"), m.get("slug")) if x)
    if NARROW_RE.search(head + " " + (m.get("description") or "")[:600]): return "n"
    if BYDATE_RE.search(head): return "d"
    return None

# ---- the per-row numbers
def norm_px(v):
    p = num(v)
    return p if 0 < p < 1 else None

def parse_levels(lvls):
    return [(p, q) for x in (lvls or []) for p, q in [(norm_px(x.get("px")), num(x.get("qty")))] if p and q > 0]

ROW_TIERS = (5, 10, 20, 50, 100, 200, 500, 1000)  # every win size the page can show
def row_summary(md, side, fee):
    """One row's numbers from its public book, in the shape the relay serves from /rows and the page's summarize() makes: {o: open, p: YES probability, L: null|{p0, w:{size:[stake,contracts]}, T:[stake,profit]}, st: null|{oi,sh,lt}}.
    Rounded to 6 decimals. dev/rows_parity_test.py holds it to the shared fixtures (dev/fixtures/rows.json)."""
    r6 = lambda x: round(x, 6)
    st = md.get("stats") if isinstance(md.get("stats"), dict) else None
    is_open = 0 if (md.get("state") and md.get("state") != "MARKET_STATE_OPEN") else 1
    bids, asks = parse_levels(md.get("bids")), parse_levels(md.get("offers"))
    prob = None
    if is_open:
        lp = norm_px((st or {}).get("lastTradePx"))
        px_only = lambda lv: [p for p in (norm_px(x.get("px")) for x in lv or []) if p]  # the probability looks at prices only (a level with no size still counts), as the page and the relay do
        bpx, apx = px_only(md.get("bids")), px_only(md.get("offers"))
        bb, ba = (max(bpx) if bpx else None), (min(apx) if apx else None)
        if bb is not None and ba is not None: prob = lp if (ba - bb > 0.10 and lp is not None and bb <= lp <= ba) else (bb + ba) / 2
        else: prob = lp if lp is not None else (bb if bb is not None else ba)
    L = None
    if is_open and bids and asks and side in ("YES", "NO") and fee is not None:
        ladder = sorted((px, q, fee) for px, q in (asks if side == "YES" else [(1 - p, q) for p, q in bids]) if px <= PRICE_CAP + 1e-9)
        if ladder:
            sT, pT, _ = walk_ladder(ladder, float("inf"))
            w = {}
            for t in ROW_TIERS:
                if t <= pT + 1e-6:
                    s_, _, n_ = walk_ladder(ladder, t); w[str(t)] = [r6(s_), r6(n_)]
            L = {"p0": r6(ladder[0][0]), "w": w, "T": [r6(sT), r6(pT)]}
    stats = None
    if st and st.get("openInterest") is not None:
        lt, sh = st.get("lastTradeSetTime"), st.get("sharesTraded")
        stats = {"oi": r6(num(st.get("openInterest"))), "sh": None if sh is None else r6(num(sh)), "lt": lt if isinstance(lt, str) else None}
    return {"o": is_open, "p": None if prob is None else r6(prob), "L": L, "st": stats}

# ---- stages
def fetch_events(get_json, cfg):
    """Every active event ending inside the window (plus margins), all pages."""
    def get_page(offset):
        params = {"active":"true","closed":"false","limit":100,"offset":offset}
        if not cfg.full:
            # have the server skip events far outside the window (margins cover padded or stale event dates)
            stamp = "%Y-%m-%dT%H:%M:%SZ"
            params["endDateMin"] = (cfg.now - timedelta(days=2)).strftime(stamp)
            params["endDateMax"] = (cfg.cutoff + timedelta(days=30)).strftime(stamp)
        q = up.urlencode(params)
        data = get_json(f"{BASE}/events?{q}")
        return data if isinstance(data, list) else data.get("events", [])
    first = get_page(0)
    pages, step = [first], len(first)
    with cf.ThreadPoolExecutor(max_workers=6) as pool:
        for i in range(0, 100, 6):
            if not step or len(pages[-1]) < step: break
            pages += list(pool.map(get_page, [step * n for n in range(i + 1, i + 7)]))
    events = list({e.get("id", e.get("slug")): e for p in pages for e in p}.values())
    return events

def list_candidates(events, cfg):
    """Classify every market of every event, apply the date window and the quote pre-filter. Returns (candidates, drop counts, raw records by slug)."""
    candidates, drop, raw = [], Counter(), {}
    for ev in events:
        mkts = ev.get("markets") or []
        if ev.get("closed") or ev.get("archived") or ev.get("ended") or ev.get("active") is False:
            drop["event closed/ended"] += len(mkts); continue
        eslug = ev.get("slug", "")
        ecat, esub = (ev.get("category") or "").lower(), (ev.get("subcategory") or "").lower()
        eser = (ev.get("seriesSlug") or "").lower()
        etags = {(t.get("slug") if isinstance(t, dict) else str(t)).lower() for t in (ev.get("tags") or [])}
        for m in mkts:
            slug = m.get("slug", "")
            if not slug or not eslug: drop["no slug"] += 1; continue
            if m.get("closed") or m.get("active") is False or m.get("hidden"): drop["market closed/hidden"] += 1; continue
            cat, sub = (m.get("category") or ecat).lower(), (m.get("subcategory") or esub).lower()
            ser = (m.get("seriesSlug") or eser).lower()
            tags = etags | {(t.get("slug") if isinstance(t, dict) else str(t)).lower() for t in (m.get("tags") or [])}
            cls, lg = "", ""  # "" = the normal watchlist; "sports"/"short" only appear when cfg.include lets them in
            if cat in SPORTS or (tags & SPORTS):
                lg = league(ser)
                if "sports" not in cfg.include: drop["sports"] += 1; continue
                if not lg: drop["sports: not a US league"] += 1; continue
                cls = "sports"
            elif ser.endswith(SHORT_SUFFIX) or (tags & SHORT_TAGS):
                if "short" not in cfg.include: drop["short cycle"] += 1; continue
                cls = "short"
            dk = (lambda k: f"[{cls}] {k}") if cls else (lambda k: k)
            # market.endDate can be padded weeks past the event (Voice S30: Dec 29 vs Dec 15 UTC)
            ends = [d for d in (parse_dt(m.get("endDate")), parse_dt(ev.get("endDate"))) if d and d >= cfg.now]
            if not ends: drop[dk("no future endDate")] += 1; continue
            end_dt = min(ends)
            cut = cfg.cutoff_by.get(cls, cfg.cutoff)
            if end_dt > cut: drop[dk("endDate beyond window")] += 1; continue
            own = own_deadline(m)
            if own and own > cut: drop[dk("this outcome's own date beyond window")] += 1; continue
            base_q = m.get("question") or m.get("title") or ev.get("title") or slug
            opt = get_outcome(m, ev.get("title"), base_q)
            qb, qa = num(m.get("bestBidQuote")), num(m.get("bestAskQuote"))
            # a market with no quote at all has no book worth fetching: measured 2026-12-20 (DIAG run, 566 books), 286 had no listing quotes and gave 261 one-sided/empty books, 22 outside the bands and 1 kept row
            if not (qb or qa): drop[dk("no quotes")] += 1; continue
            if not (qb and qa): drop[dk("one-sided quote")] += 1; continue
            # a spread over 10c leaves nothing within 5c of the midpoint (2c slack for quote lag)
            if qa - qb > LIQ_BAND * 2 + 0.02: drop[dk("spread too wide")] += 1; continue
            mid = (qa + qb) / 2
            if not (0.005 <= mid <= 0.27 or 0.73 <= mid <= 0.995): drop[dk("quote outside bands")] += 1; continue
            dates = {"market.endDate": m.get("endDate"), "event.endDate": ev.get("endDate"), "event.eventDate": ev.get("eventDate"), "event.startTime": ev.get("startTime")}
            candidates.append({"ev":ev.get("title") or base_q,"slug":slug,"eslug":eslug,"q":base_q,"opt":opt,"game":is_game(m),"start":parse_dt(ev.get("startTime")),"tag":lg or (f"{cat} - {sub}" if sub else (cat or "general")),"end_dt":end_dt,"v24":num(m.get("volume24hr")),"vtot":num(m.get("volume")),"oi":0.0,"fee":num(m.get("feeCoefficient")),"kind":flag_kind(m, ev),"cls":cls,"dates":{k:v for k,v in dates.items() if v}})
            raw[slug] = {"event":{k:v for k,v in ev.items() if k not in ("markets","description")},"market":{k:v for k,v in m.items() if k != "description"}}
    return candidates, drop, raw

def check_book(it, md, market, tally):
    """One candidate's order book -> its row (the dict `it`, filled in), or None when the book drops it. `md` is the book (marketData), `market` the raw market record, `tally` collects drop counts.
    The book can come from anywhere: the scan fetches it over REST, the relay already holds it from the markets stream."""
    st = md.get("stats") or {}
    if md.get("state") not in (None, "MARKET_STATE_OPEN"): tally.book_drop[bk(it, "not open")] += 1; return None
    bids, asks = sorted(parse_levels(md.get("bids")), reverse=True), sorted(parse_levels(md.get("offers")))
    if not bids or not asks:
        tally.book_drop[bk(it, "one-sided/empty")] += 1
        # diagnostic only (log): would the side we'd buy still pass? YES buys the offers, NO buys against the bids at 1 - bid
        lp0 = norm_px(st.get("lastTradePx"))
        fee0 = it.get("fee") or TAKER_FEE
        lad = sorted((px, q, fee0) for px, q in asks if px <= PRICE_CAP + 1e-9)
        lad_no = sorted((1 - p, q, fee0) for p, q in bids if 1 - p <= PRICE_CAP + 1e-9)
        kind = "no quotes" if not bids and not asks else ("offers only" if asks else "bids only")
        ladd = lad if asks else lad_no
        pr = walk_ladder(ladd, float("inf"))[1] if ladd else 0.0
        ref = lp0 if lp0 is not None else (asks[0][0] if asks else (bids[0][0] if bids else None))
        tally.onesided.append((kind, it["ev"], it["opt"], ref, pr, num(st.get("openInterest"))))
        return None
    bb, ba = bids[0][0], asks[0][0]
    lp = norm_px(st.get("lastTradePx"))
    prob = lp if ((ba - bb) > 0.10 and lp is not None and bb <= lp <= ba) else (bb + ba) / 2.0
    if not (0.01 <= prob <= 0.25 or 0.75 <= prob <= 0.99): tally.book_drop[bk(it, "price outside bands")] += 1; return None
    # Yes favorite: buy Yes from the offers. Longshot: buy No against the Yes bids at (1 - bid).
    side, mid = ("YES" if prob >= 0.5 else "NO"), (bb + ba) / 2
    book = asks if side == "YES" else bids
    # Buy side of the book, cheapest first, never paying more than PRICE_CAP per contract (the top of the 75-99% band).
    fee = it.get("fee") or TAKER_FEE
    ladder = sorted((px, q, fee) for px, q in ((p if side == "YES" else 1 - p, q) for p, q in book) if px <= PRICE_CAP + 1e-9)
    s_lo, p_lo, n_lo = walk_ladder(ladder, MIN_PROFIT)
    vtot = max(it["vtot"], num(st.get("sharesTraded")))
    if it["v24"] + vtot <= 0: tally.book_drop[bk(it, "never traded")] += 1; return None
    if n_lo <= 0: tally.book_drop[bk(it, "no buy-side book")] += 1; return None
    # a book that can't make the minimum by PRICE_CAP right now stays on the Watching list (it may refill), unless it is "done" (best price returns < DONE_RETURN)
    near = p_lo < MIN_PROFIT - 1e-6
    if near:
        c0 = cost(ladder[0][0], ladder[0][2])
        if (1 - c0) / c0 < DONE_RETURN: tally.book_drop[bk(it, "done (best return under 1%)")] += 1; return None
        tally.book_drop[bk(it, "profit under floor")] += 1
    cap_profit = walk_ladder(ladder, float("inf"))[1]  # the most this outcome's book can pay
    it.update({"side":side,"opt":game_team(market, side) if it.get("game") else it["opt"],"ladder":ladder,"best_usd":s_lo,"best_cost":s_lo / n_lo,"cap_profit":cap_profit,"prob":prob,"bid":bb,"ask":ba,"oi":num(st.get("openInterest")),"last_trade":parse_dt(st.get("lastTradeSetTime")),"traded_qty":num(st.get("sharesTraded")),"vtot":vtot,"near":near})
    return it

def order_results(results):
    """Add each row's group time (`grp_dt`) and sort in place: days in date order, then group time, then highest return."""
    # group time: the end time to the minute, with :59 snapped forward a minute (8:59 PM Pacific = 11:59 PM Eastern belongs with 9:00 PM = midnight Eastern; 11:59 PM moves to the next day's 12:00 AM).
    # Used only for grouping, sorting and the sub-bar label; the real end time is kept on the row.
    for x in results:
        g = (x["start"] if x.get("cls") == "sports" and x.get("start") else x["end_dt"]).astimezone().replace(second=0, microsecond=0)  # sports: kickoff (the end date is the end of the game day, up to a day late)
        x["grp_dt"] = g + timedelta(minutes=1) if g.minute == 59 else g
    # days stay in date order; within a day, earliest group time first; within the same group time, highest return first (lower cost = higher return)
    results.sort(key=lambda x: (x["grp_dt"].date(), x["grp_dt"], x["best_cost"], x["end_dt"], -x["cap_profit"]))

def rest_oi_source(get_json):
    """The scan's open-interest source: one book request per slug over REST. Returns a function slugs -> {slug: (open interest, shares traded)}; a failed lookup gives (None, None)."""
    def fetch_oi(slug):
        try:
            resp = get_json(f"{BASE}/markets/{up.quote(slug)}/book", timeout=8)
            st = (resp.get("marketData") or resp).get("stats") or {}
            return slug, num(st.get("openInterest")), num(st.get("sharesTraded"))
        except Exception:
            return slug, None, None
    def source(slugs):
        with cf.ThreadPoolExecutor(max_workers=16) as pool:
            return {slug: (oi, tr) for slug, oi, tr in pool.map(fetch_oi, slugs)}
    return source

def add_market_oi(results, events, oi_source):
    """Fill in each row's whole-market open interest (M), turnover and live-outcome count by looking at its event's other outcomes. `oi_source(slugs)` returns {slug: (open interest, shares traded)} for the siblings not already known (REST in the scan, stream stats in the relay). Returns open interest by slug."""
    # Money in play = open interest: contracts bought and still outstanding, $1 each (resting orders don't count).
    # Per outcome from its book; per market (event) by adding up every live outcome of the event.
    oi_of = {r["slug"]: r["oi"] for r in results}
    traded_of = {r["slug"]: r["traded_qty"] for r in results}
    shown_ev = {r["eslug"] for r in results}
    siblings = {e["slug"]: [m["slug"] for m in e.get("markets") or [] if m.get("slug") and not (m.get("closed") or m.get("hidden") or m.get("active") is False)] for e in events if e.get("slug") in shown_ev}
    for slug, (oi, tr) in oi_source(sorted({x for v in siblings.values() for x in v} - oi_of.keys())).items():
        oi_of[slug], traded_of[slug] = oi, tr
    for r in results:
        sl = siblings.get(r["eslug"]) or [r["slug"]]
        vals = [oi_of.get(x) for x in sl]
        r["ev_oi"], r["ev_n"] = (sum(vals) if None not in vals else None), len(sl)
        trs = [traded_of.get(x) for x in sl]
        r["ev_turn"] = (sum(trs) / r["ev_oi"]) if r["ev_oi"] and None not in trs else None  # market turnover: contracts traded across its live outcomes / contracts outstanding
        r["mkt_oi"] = r["ev_oi"] if r["ev_n"] > 1 and r["ev_oi"] is not None else r["oi"]  # M: whole market (a lone outcome is its own market)
    return oi_of

# ---- the row list entry
# everything about a row that does not change second to second, plus the book summary at scan time ("s", the same shape the relay's /rows serves)
def row_json(m, raw):
    ev = m["ev"]
    if m.get("game"): out, keep = m["opt"], True  # the team we'd back: shown even though the event title names it
    else:
        out = m["opt"] or (m["q"] if m["q"] != ev else "")
        keep = bool(out) and out.lower() not in ev.lower()
    fee = m.get("fee") or TAKER_FEE
    has_m = m["ev_n"] > 1 and m["ev_oi"] is not None
    unknown = {"mu": 1} if m["ev_n"] > 1 and m["ev_oi"] is None else {}  # M unknown: some outcome's open interest could not be read, so the outcome's own figure must not pass for the market's
    return {**unknown, "slug": m["slug"], "event": m["eslug"], "title": ev, "out": out if out and keep else "",
            "side": m["side"], "fee": fee, "cls": m.get("cls") or "", "cat": m["tag"].upper(), "chip": m.get("kind") or "",
            "end": int(m["end_dt"].timestamp()), "grp": int(m["grp_dt"].timestamp()), **({"start": int(m["start"].timestamp())} if m.get("cls") == "sports" and m.get("start") else {}),
            "mo": m["ev_oi"] if has_m else None, "mt": m.get("ev_turn") if has_m else None,  # M: whole-market open interest and its turnover (only when the event has 2+ live outcomes)
            "s": row_summary(raw[m["slug"]]["book"], m["side"], fee)}

# ---- a whole run, in the scan's order
def _diag_rec(it, md, market, t, r):
    """DIAG only: one candidate's listing quotes against what its book did (to see which books the listing could have spared)."""
    qb, qa = num(market.get("bestBidQuote")), num(market.get("bestAskQuote"))
    qstate = "both" if (qb and qa) else "none"
    label = next(iter(t.book_drop), "kept").replace(f"[{it['cls']}] ", "") if it.get("cls") else next(iter(t.book_drop), "kept")
    rec = {"cls": it.get("cls") or "core", "qstate": qstate, "label": label, "kept": r is not None, "ev": it["ev"][:50], "pred_done": None, "dmid": None, "pred_buy": None}
    if qstate == "both":
        side_yes = (qa + qb) / 2 >= 0.5
        pb = qa if side_yes else 1 - qb
        fee = it.get("fee") or TAKER_FEE
        rec["pred_buy"] = pb
        rec["pred_done"] = pb > PRICE_CAP + 1e-9 or (1 - cost(pb, fee)) / cost(pb, fee) < DONE_RETURN
        bids, asks = sorted(parse_levels(md.get("bids")), reverse=True), sorted(parse_levels(md.get("offers")))
        if bids and asks: rec["dmid"] = abs((bids[0][0] + asks[0][0]) / 2 - (qa + qb) / 2)
    return rec

def _diag_print(drec):
    n = len(drec)
    print(f"DIAGQ books fetched {n} | kept (rows + watching) {sum(r['kept'] for r in drec)}", flush=True)
    c = Counter((r["cls"], r["qstate"], r["label"]) for r in drec)
    for k, v in sorted(c.items(), key=lambda x: (x[0][0], x[0][1], -x[1])): print(f"DIAGQ   {k[0]:5} quotes={k[1]:4} -> {k[2]}: {v}", flush=True)
    for cl in ("core", "short", "all"):
        rs = [r for r in drec if cl == "all" or r["cls"] == cl]
        none = [r for r in rs if r["qstate"] == "none"]
        pdn = [r for r in rs if r["pred_done"]]
        both_ok = [r for r in rs if r["qstate"] == "both" and r["dmid"] is not None]
        print(f"DIAGQ {cl}: books {len(rs)} | rule A (drop listings with no quotes) would save {len(none)}, loses kept rows: {sum(r['kept'] for r in none)} | rule B (drop if listing buy price is done) would save {len(pdn)}, loses kept rows: {sum(r['kept'] for r in pdn)}, of which actually done at the book: {sum(r['label'].startswith('done') for r in pdn)} | A+B saves {len({id(r) for r in none + pdn})} | listing mid vs book mid: >2c apart {sum(r['dmid'] > 0.02 for r in both_ok)} of {len(both_ok)}, >5c {sum(r['dmid'] > 0.05 for r in both_ok)}", flush=True)
        dn = [r for r in rs if r["label"].startswith("done")]
        print(f"DIAGQ {cl}: actually done {len(dn)} | listing said done {sum(bool(r['pred_done']) for r in dn)} | listing had no quotes {sum(r['qstate'] == 'none' for r in dn)}", flush=True)
    for r in [r for r in drec if r["kept"] and (r["qstate"] == "none" or r["pred_done"])][:15]:
        print(f"DIAGQ   would-be loss | {r['cls']} | {r['ev']} | quotes={r['qstate']} pred_done={r['pred_done']} buy={r['pred_buy']} | book: {r['label']}", flush=True)

def finish(results, events, cfg, tally, oi_source, started, candidates=(), drec=(), say=print, known=None, mkts=None):
    """Everything after the book stage: order the rows, add the whole-market open interest (siblings from `oi_source`), apply the market floor, split off the Watching rows, print the log. Takes the rows `check_book` kept, so it does not care where the books came from. Returns (qualifying rows, Watching rows, open interest by slug). `say` prints the log (the relay passes a function that discards it).
    `known`: {event slug: (open interest, turnover)} from somewhere else (the relay passes the scan's), used only for a market whose own lookup is incomplete. `mkts`: a dict to fill with the totals found here, the markets the floor hides included."""
    # diagnostic: what the one-sided/empty drops look like
    _c = Counter(k for k, *_ in tally.onesided)
    _in_band = [x for x in tally.onesided if x[3] is not None and ((x[0] == "offers only" and 0.75 <= x[3] <= 0.99) or (x[0] == "bids only" and 0.01 <= x[3] <= 0.25))]  # the side we'd buy must be the side that exists
    _pay = [x for x in _in_band if x[4] >= MIN_PROFIT]
    say(f"One-sided drops: {dict(_c)} | with a price in band: {len(_in_band)} | of those, buy side pays >= ${MIN_PROFIT}: {len(_pay)}", flush=True)
    for k, e, o, rf, pr, oi in sorted(_pay, key=lambda x: -x[4])[:25]:
        say(f"  OS {k} | {e[:60]} | {(o or '')[:30]} | ref {rf:.2f} | pays ${pr:,.0f} | OI ${oi:,.0f}", flush=True)

    order_results(results)
    say(f"Found {len(results)} markets within {cfg.days_ahead} days. Book drops: {dict(tally.book_drop)} | total {time.monotonic() - started:.0f}s", flush=True)
    oi_of = add_market_oi(results, events, oi_source)
    for r in results:
        if r["ev_n"] > 1 and r["ev_oi"] is None and r["eslug"] in (known or {}):
            r["ev_oi"], r["ev_turn"] = known[r["eslug"]]
            r["mkt_oi"], r["m_known"] = r["ev_oi"], True
        elif mkts is not None and r["ev_n"] > 1 and r["ev_oi"] is not None:
            mkts[r["eslug"]] = (r["ev_oi"], r["ev_turn"])
    n_before = len(results)
    # keep a row when M is big enough, or when the sibling lookups failed and M is unknown (the page then shows "M:?")
    results = [r for r in results if r["mkt_oi"] >= MIN_MARKET_OI or (r["ev_n"] > 1 and r["ev_oi"] is None)]
    _nom = [r for r in results if not (r["ev_n"] > 1 and r["ev_oi"] is not None)]  # diagnostic: rows that show no M, and why
    say(f"No-M rows: {len(_nom)} of {len(results)} | single live outcome: {sum(1 for r in _nom if r['ev_n'] <= 1)} | lookup failed: {sum(1 for r in _nom if r['ev_n'] > 1)}", flush=True)
    for r in _nom[:25]:
        ev0 = next((e for e in events if e.get("slug") == r["eslug"]), {})
        sts = [(x.get("slug", "?")[-14:], bool(x.get("closed")), bool(x.get("hidden")), x.get("active")) for x in (ev0.get("markets") or [])]
        say(f"  NOM {r['ev'][:55]} | {r['opt'][:28]} | ev_n={r['ev_n']} ev_oi={r['ev_oi']} | listed markets={len(sts)} {sts[:6]}", flush=True)
    say(f"Market open interest under ${MIN_MARKET_OI:,}: hid {n_before - len(results)} of {n_before}", flush=True)
    near = [r for r in results if r["near"]]  # Watching list: in the price band, books too thin for the minimum right now
    results = [r for r in results if not r["near"]]
    say(f"Watching {len(near)} outcomes whose books are too thin right now; {len(results)} qualify", flush=True)
    if os.environ.get("DIAG"): _diag_print(drec)
    if os.environ.get("DIAG"):  # diag-include workflow only
        say(f"DIAG include={sorted(cfg.include)} | candidates by class: {dict(Counter(c['cls'] or 'core' for c in candidates))}", flush=True)
        for cl in ("core", "sports", "short"):
            q = [r for r in results if (r["cls"] or "core") == cl]; w = [r for r in near if (r["cls"] or "core") == cl]
            say(f"DIAG {cl}: qualifying {len(q)} | watching {len(w)} | qualifying by category {dict(Counter(r['tag'] for r in q).most_common(8))}", flush=True)
            for r in sorted(q, key=lambda r: r["best_cost"])[:15]:
                hrs = (r["end_dt"] - cfg.now).total_seconds() / 3600
                say(f"DIAG   {cl} | {r['ev'][:55]} | {(r['opt'] or '')[:24]} | {r['side']} {r['prob']:.0%} | ret {1/r['best_cost']-1:.1%} | whole-book ${r['cap_profit']:,.0f} | M ${r['mkt_oi']:,.0f} | ends in {hrs:.1f}h", flush=True)
            for r in sorted(q, key=lambda r: r["best_cost"])[:3]:
                if cl != "core": say(f"DIAG   dates {cl} | {r['ev'][:40]} | {r['dates']}", flush=True)
    say(f"Open interest looked up for {len(oi_of)} outcomes | total {time.monotonic() - started:.0f}s", flush=True)
    return results, near, oi_of

def run(get_json=get_json, cfg=None):
    """Fetch, screen and rank. Prints its progress to stdout. Returns a namespace: cfg, events, candidates, raw (market + book by slug), tally, results (qualifying rows, in page order), near (Watching rows), started."""
    cfg = cfg or Config()
    print(f"Fetching Polymarket US events ({cfg.days_ahead}d)...", flush=True)
    started = time.monotonic()
    events = fetch_events(get_json, cfg)
    print(f"Events fetched: {len(events)} in {time.monotonic() - started:.0f}s", flush=True)
    candidates, drop, raw = list_candidates(events, cfg)
    shortlist = candidates  # check every one; a cap would silently cut markets off
    print(f"Candidates: {len(candidates)} | dropped: {dict(drop)}", flush=True)
    tally = Tally()
    diag, drec = bool(os.environ.get("DIAG")), []
    def check(it):
        try:
            resp = get_json(f"{BASE}/markets/{up.quote(it['slug'])}/book", timeout=8)
            md = resp.get("marketData") or resp
            raw[it["slug"]]["book"] = md
            if diag:  # DIAG only: check with a private tally so the drop reason can be tied to this candidate
                t = Tally(); r = check_book(it, md, raw[it["slug"]]["market"], t)
                tally.book_drop.update(t.book_drop); tally.onesided.extend(t.onesided)
                drec.append(_diag_rec(it, md, raw[it["slug"]]["market"], t, r))
                return r
            return check_book(it, md, raw[it["slug"]]["market"], tally)
        except Exception as e:
            tally.book_drop[f"ERROR {type(e).__name__} {getattr(e, 'code', '')}".strip()] += 1
            return None
    print(f"Checking {len(shortlist)} books...", flush=True)
    with cf.ThreadPoolExecutor(max_workers=16) as pool:
        results = [r for r in pool.map(check, shortlist) if r] if shortlist else []

    mkts, rest = {}, rest_oi_source(get_json)
    def oi_source(slugs):
        # a sibling that was a candidate itself had its book fetched seconds ago (the book stage dropped it): take its open interest from that book instead of asking again
        have = {x: raw[x]["book"].get("stats") or {} for x in slugs if "book" in raw.get(x, {})}
        print(f"Sibling lookups: {len(slugs)} | already read: {len(have)}", flush=True)
        return {**{x: (num(st.get("openInterest")), num(st.get("sharesTraded"))) for x, st in have.items()}, **rest([x for x in slugs if x not in have])}
    results, near, oi_of = finish(results, events, cfg, tally, oi_source, started, candidates, drec, mkts=mkts)
    return SimpleNamespace(mkts=mkts, cfg=cfg, events=events, candidates=candidates, shortlist=shortlist, raw=raw, tally=tally, results=results, near=near, started=started)
