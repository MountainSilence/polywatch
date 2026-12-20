import concurrent.futures as cf, gzip, html, json, os, re, subprocess, sys, threading, time
import urllib.error as ue
from collections import Counter
import urllib.parse as up, urllib.request as ur
from datetime import datetime, timedelta, timezone

DAYS_AHEAD, MIN_PROFIT, HTML_FILE = 7, 50, os.environ.get("HTML_FILE", "watchlist.html")
ON_GITHUB = bool(os.environ.get("GITHUB_ACTIONS"))
LIQ_BAND = 0.05  # only used to skip quotes with a wide spread
PRICE_CAP = 0.99  # never walk the book past this price per contract
DONE_RETURN = 0.01  # an outcome whose best price returns under 1% after fees is "done": not worth watching
WINS = (50, 100, 200)  # every row shows the stake needed to win each of these (as far as its book goes)
TAKER_FEE = 0.10  # fallback only: each market carries its own feeCoefficient (0.11 on Micron), used when present; fee = coefficient x price x (1 - price) per contract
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
MIN_MARKET_OI = 1_000  # hide markets whose whole-market open interest ($) is below this
# Only sports and short-cycle markets are excluded
SPORTS = {"sports","esports"}
SHORT_TAGS = {"15m","1h","daily","daily-close","up-or-down","recurring"}
SHORT_SUFFIX = ("-15m","-1h","-1d","-hourly","-daily")
# Sports and short-cycle markets are scanned too and shown in their own views (Main / Sports / Short-cycle strip). INCLUDE (comma separated: sports, short) picks which classes are scanned; unset = both; INCLUDE= (empty) = neither, the old behavior.
INCLUDE = {x.strip() for x in os.environ.get("INCLUDE", "sports,short").split(",") if x.strip()}

BASE = "https://gateway.polymarket.us/v1"
HEADERS = {"User-Agent": "polymarket-us-scanner/1.0", "Accept-Encoding": "gzip"}
FULL = "--full" in sys.argv  # download every event, to check the date filter isn't losing anything
now = datetime.now(timezone.utc)
cutoff = now + timedelta(days=DAYS_AHEAD)
# Sports and short-cycle markets get a shorter window than the main list (Rob, 2026-12-20): end of the game day (the end date) within 2 days
CLASS_DAYS = {"sports": 2, "short": 2}
cutoff_by = {c: min(cutoff, now + timedelta(days=d)) for c, d in CLASS_DAYS.items()}
print(f"Fetching Polymarket US events ({DAYS_AHEAD}d)...", flush=True)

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

def get_page(offset):
    params = {"active":"true","closed":"false","limit":100,"offset":offset}
    if not FULL:
        # have the server skip events far outside the window (margins cover padded or stale event dates)
        stamp = "%Y-%m-%dT%H:%M:%SZ"
        params["endDateMin"] = (now - timedelta(days=2)).strftime(stamp)
        params["endDateMax"] = (cutoff + timedelta(days=30)).strftime(stamp)
    q = up.urlencode(params)
    data = get_json(f"{BASE}/events?{q}")
    return data if isinstance(data, list) else data.get("events", [])

started = time.monotonic()
first = get_page(0)
pages, step = [first], len(first)
with cf.ThreadPoolExecutor(max_workers=6) as pool:
    for i in range(0, 100, 6):
        if not step or len(pages[-1]) < step: break
        pages += list(pool.map(get_page, [step * n for n in range(i + 1, i + 7)]))
events = list({e.get("id", e.get("slug")): e for p in pages for e in p}.values())
print(f"Events fetched: {len(events)} in {time.monotonic() - started:.0f}s", flush=True)

def parse_dt(v):
    if not v: return None
    try:
        s = str(v).strip()
        if len(s) == 10: s += "T23:59:59+00:00"
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError: return None

def get_outcome(m, ev_title, base_q):
    skip = {"", "yes", "no", base_q.lower(), (ev_title or "").lower()}
    long_side = next((x.get("description") for x in (m.get("marketSides") or []) if x.get("long")), None)
    for v in (m.get("subtitle"), m.get("title"), long_side):
        if isinstance(v, str) and v.strip().lower() not in skip: return v.strip()
    return ""

def num(v):
    if isinstance(v, dict): v = v.get("value")
    try: return float(v)
    except (TypeError, ValueError): return 0.0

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
        cls = ""  # "" = the normal watchlist; "sports"/"short" only appear when INCLUDE lets them in
        if cat in SPORTS or (tags & SPORTS):
            if "sports" not in INCLUDE: drop["sports"] += 1; continue
            cls = "sports"
        elif ser.endswith(SHORT_SUFFIX) or (tags & SHORT_TAGS):
            if "short" not in INCLUDE: drop["short cycle"] += 1; continue
            cls = "short"
        dk = (lambda k: f"[{cls}] {k}") if cls else (lambda k: k)
        # market.endDate can be padded weeks past the event (Voice S30: Dec 29 vs Dec 15 UTC)
        ends = [d for d in (parse_dt(m.get("endDate")), parse_dt(ev.get("endDate"))) if d and d >= now]
        if not ends: drop[dk("no future endDate")] += 1; continue
        end_dt = min(ends)
        cut = cutoff_by.get(cls, cutoff)
        if end_dt > cut: drop[dk("endDate beyond window")] += 1; continue
        own = own_deadline(m)
        if own and own > cut: drop[dk("this outcome's own date beyond window")] += 1; continue
        base_q = m.get("question") or m.get("title") or ev.get("title") or slug
        opt = get_outcome(m, ev.get("title"), base_q)
        qb, qa = num(m.get("bestBidQuote")), num(m.get("bestAskQuote"))
        if qb or qa:
            if not (qb and qa): drop[dk("one-sided quote")] += 1; continue
            # a spread over 10c leaves nothing within 5c of the midpoint (2c slack for quote lag)
            if qa - qb > LIQ_BAND * 2 + 0.02: drop[dk("spread too wide")] += 1; continue
            mid = (qa + qb) / 2
            if not (0.005 <= mid <= 0.27 or 0.73 <= mid <= 0.995): drop[dk("quote outside bands")] += 1; continue
        dates = {"market.endDate": m.get("endDate"), "event.endDate": ev.get("endDate"), "event.eventDate": ev.get("eventDate"), "event.startTime": ev.get("startTime")}
        candidates.append({"ev":ev.get("title") or base_q,"slug":slug,"eslug":eslug,"q":base_q,"opt":opt,"tag":f"{cat} - {sub}" if sub else (cat or "general"),"end_dt":end_dt,"v24":num(m.get("volume24hr")),"vtot":num(m.get("volume")),"oi":0.0,"fee":num(m.get("feeCoefficient")),"kind":flag_kind(m, ev),"cls":cls,"start":parse_dt(ev.get("startTime")),"dates":{k:v for k,v in dates.items() if v}})
        raw[slug] = {"event":{k:v for k,v in ev.items() if k not in ("markets","description")},"market":{k:v for k,v in m.items() if k != "description"}}

shortlist = candidates  # check every one; a cap would silently cut markets off
print(f"Candidates: {len(candidates)} | dropped: {dict(drop)}", flush=True)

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

book_drop = Counter()
bk = lambda it, k: f"[{it['cls']}] {k}" if it.get("cls") else k
onesided = []

def check_book(it):
    try:
        resp = get_json(f"{BASE}/markets/{up.quote(it['slug'])}/book", timeout=8)
        md = resp.get("marketData") or resp
        raw[it["slug"]]["book"] = md
        st = md.get("stats") or {}
        if md.get("state") not in (None, "MARKET_STATE_OPEN"): book_drop[bk(it, "not open")] += 1; return None
        bids, asks = sorted(parse_levels(md.get("bids")), reverse=True), sorted(parse_levels(md.get("offers")))
        if not bids or not asks:
            book_drop[bk(it, "one-sided/empty")] += 1
            # diagnostic only (log): would the side we'd buy still pass? YES buys the offers, NO buys against the bids at 1 - bid
            lp0 = norm_px(st.get("lastTradePx"))
            fee0 = it.get("fee") or TAKER_FEE
            lad = sorted((px, q, fee0) for px, q in asks if px <= PRICE_CAP + 1e-9)
            lad_no = sorted((1 - p, q, fee0) for p, q in bids if 1 - p <= PRICE_CAP + 1e-9)
            kind = "no quotes" if not bids and not asks else ("offers only" if asks else "bids only")
            ladd = lad if asks else lad_no
            pr = walk_ladder(ladd, float("inf"))[1] if ladd else 0.0
            ref = lp0 if lp0 is not None else (asks[0][0] if asks else (bids[0][0] if bids else None))
            onesided.append((kind, it["ev"], it["opt"], ref, pr, num(st.get("openInterest"))))
            return None
        bb, ba = bids[0][0], asks[0][0]
        lp = norm_px(st.get("lastTradePx"))
        prob = lp if ((ba - bb) > 0.10 and lp is not None and bb <= lp <= ba) else (bb + ba) / 2.0
        if not (0.01 <= prob <= 0.25 or 0.75 <= prob <= 0.99): book_drop[bk(it, "price outside bands")] += 1; return None
        # Yes favorite: buy Yes from the offers. Longshot: buy No against the Yes bids at (1 - bid).
        side, mid = ("YES" if prob >= 0.5 else "NO"), (bb + ba) / 2
        book = asks if side == "YES" else bids
        # Buy side of the book, cheapest first, never paying more than PRICE_CAP per contract (the top of the 75-99% band).
        fee = it.get("fee") or TAKER_FEE
        ladder = sorted((px, q, fee) for px, q in ((p if side == "YES" else 1 - p, q) for p, q in book) if px <= PRICE_CAP + 1e-9)
        s_lo, p_lo, n_lo = walk_ladder(ladder, MIN_PROFIT)
        vtot = max(it["vtot"], num(st.get("sharesTraded")))
        if it["v24"] + vtot <= 0: book_drop[bk(it, "never traded")] += 1; return None
        if n_lo <= 0: book_drop[bk(it, "no buy-side book")] += 1; return None
        # a book that can't make the minimum by PRICE_CAP right now stays on the Watching list (it may refill), unless it is "done" (best price returns < DONE_RETURN)
        near = p_lo < MIN_PROFIT - 1e-6
        if near:
            c0 = cost(ladder[0][0], ladder[0][2])
            if (1 - c0) / c0 < DONE_RETURN: book_drop[bk(it, "done (best return under 1%)")] += 1; return None
            book_drop[bk(it, "profit under floor")] += 1
        cap_profit = walk_ladder(ladder, float("inf"))[1]  # the most this outcome's book can pay
        it.update({"side":side,"ladder":ladder,"best_usd":s_lo,"best_cost":s_lo / n_lo,"cap_profit":cap_profit,"prob":prob,"bid":bb,"ask":ba,"oi":num(st.get("openInterest")),"last_trade":parse_dt(st.get("lastTradeSetTime")),"traded_qty":num(st.get("sharesTraded")),"vtot":vtot,"near":near})
        return it
    except Exception as e:
        book_drop[f"ERROR {type(e).__name__} {getattr(e, 'code', '')}".strip()] += 1
        return None

print(f"Checking {len(shortlist)} books...", flush=True)
with cf.ThreadPoolExecutor(max_workers=16) as pool:
    results = [r for r in pool.map(check_book, shortlist) if r] if shortlist else []

# diagnostic: what the one-sided/empty drops look like
_c = Counter(k for k, *_ in onesided)
_in_band = [x for x in onesided if x[3] is not None and ((x[0] == "offers only" and 0.75 <= x[3] <= 0.99) or (x[0] == "bids only" and 0.01 <= x[3] <= 0.25))]  # the side we'd buy must be the side that exists
_pay = [x for x in _in_band if x[4] >= MIN_PROFIT]
print(f"One-sided drops: {dict(_c)} | with a price in band: {len(_in_band)} | of those, buy side pays >= ${MIN_PROFIT}: {len(_pay)}", flush=True)
for k, e, o, rf, pr, oi in sorted(_pay, key=lambda x: -x[4])[:25]:
    print(f"  OS {k} | {e[:60]} | {(o or '')[:30]} | ref {rf:.2f} | pays ${pr:,.0f} | OI ${oi:,.0f}", flush=True)

# group time: the end time to the minute, with :59 snapped forward a minute (8:59 PM Pacific = 11:59 PM Eastern belongs with 9:00 PM = midnight Eastern; 11:59 PM moves to the next day's 12:00 AM).
# Used only for grouping, sorting and the sub-bar label; the real end time is kept on the row.
for x in results:
    g = (x["start"] if x["cls"] == "sports" and x.get("start") else x["end_dt"]).astimezone().replace(second=0, microsecond=0)  # sports: kickoff (the end date is the end of the game day, up to a day late)
    x["grp_dt"] = g + timedelta(minutes=1) if g.minute == 59 else g
# days stay in date order; within a day, earliest group time first; within the same group time, highest return first (lower cost = higher return)
results.sort(key=lambda x: (x["grp_dt"].date(), x["grp_dt"], x["best_cost"], x["end_dt"], -x["cap_profit"]))
print(f"Found {len(results)} markets within {DAYS_AHEAD} days. Book drops: {dict(book_drop)} | total {time.monotonic() - started:.0f}s", flush=True)
# Money in play = open interest: contracts bought and still outstanding, $1 each (resting orders don't count).
# Per outcome from its book; per market (event) by adding up every live outcome of the event.
oi_of = {r["slug"]: r["oi"] for r in results}
traded_of = {r["slug"]: r["traded_qty"] for r in results}
shown_ev = {r["eslug"] for r in results}
siblings = {e["slug"]: [m["slug"] for m in e.get("markets") or [] if m.get("slug") and not (m.get("closed") or m.get("hidden") or m.get("active") is False)] for e in events if e.get("slug") in shown_ev}
def fetch_oi(slug):
    try:
        resp = get_json(f"{BASE}/markets/{up.quote(slug)}/book", timeout=8)
        st = (resp.get("marketData") or resp).get("stats") or {}
        return slug, num(st.get("openInterest")), num(st.get("sharesTraded"))
    except Exception:
        return slug, None, None
with cf.ThreadPoolExecutor(max_workers=16) as pool:
    for slug, oi, tr in pool.map(fetch_oi, sorted({x for v in siblings.values() for x in v} - oi_of.keys())):
        oi_of[slug], traded_of[slug] = oi, tr
for r in results:
    sl = siblings.get(r["eslug"]) or [r["slug"]]
    vals = [oi_of.get(x) for x in sl]
    r["ev_oi"], r["ev_n"] = (sum(vals) if None not in vals else None), len(sl)
    trs = [traded_of.get(x) for x in sl]
    r["ev_turn"] = (sum(trs) / r["ev_oi"]) if r["ev_oi"] and None not in trs else None  # market turnover: contracts traded across its live outcomes / contracts outstanding
    r["mkt_oi"] = r["ev_oi"] if r["ev_n"] > 1 and r["ev_oi"] is not None else r["oi"]  # M: whole market (a lone outcome is its own market)
n_before = len(results)
# keep a row when M is big enough, or when the sibling lookups failed and M is unknown
results = [r for r in results if r["mkt_oi"] >= MIN_MARKET_OI or (r["ev_n"] > 1 and r["ev_oi"] is None)]
_nom = [r for r in results if not (r["ev_n"] > 1 and r["ev_oi"] is not None)]  # diagnostic: rows that show no M, and why
print(f"No-M rows: {len(_nom)} of {len(results)} | single live outcome: {sum(1 for r in _nom if r['ev_n'] <= 1)} | lookup failed: {sum(1 for r in _nom if r['ev_n'] > 1)}", flush=True)
for r in _nom[:25]:
    ev0 = next((e for e in events if e.get("slug") == r["eslug"]), {})
    sts = [(x.get("slug", "?")[-14:], bool(x.get("closed")), bool(x.get("hidden")), x.get("active")) for x in (ev0.get("markets") or [])]
    print(f"  NOM {r['ev'][:55]} | {r['opt'][:28]} | ev_n={r['ev_n']} ev_oi={r['ev_oi']} | listed markets={len(sts)} {sts[:6]}", flush=True)
print(f"Market open interest under ${MIN_MARKET_OI:,}: hid {n_before - len(results)} of {n_before}", flush=True)
near = [r for r in results if r["near"]]  # Watching list: in the price band, books too thin for the minimum right now
results = [r for r in results if not r["near"]]
print(f"Watching {len(near)} outcomes whose books are too thin right now; {len(results)} qualify", flush=True)
if os.environ.get("DIAG"):  # diag-include workflow only
    print(f"DIAG include={sorted(INCLUDE)} | candidates by class: {dict(Counter(c['cls'] or 'core' for c in candidates))}", flush=True)
    for cl in ("core", "sports", "short"):
        q = [r for r in results if (r["cls"] or "core") == cl]; w = [r for r in near if (r["cls"] or "core") == cl]
        print(f"DIAG {cl}: qualifying {len(q)} | watching {len(w)} | qualifying by category {dict(Counter(r['tag'] for r in q).most_common(8))}", flush=True)
        for r in sorted(q, key=lambda r: r["best_cost"])[:15]:
            hrs = (r["end_dt"] - now).total_seconds() / 3600
            print(f"DIAG   {cl} | {r['ev'][:55]} | {(r['opt'] or '')[:24]} | {r['side']} {r['prob']:.0%} | ret {1/r['best_cost']-1:.1%} | whole-book ${r['cap_profit']:,.0f} | M ${r['mkt_oi']:,.0f} | ends in {hrs:.1f}h", flush=True)
        for r in sorted(q, key=lambda r: r["best_cost"])[:3]:
            if cl != "core": print(f"DIAG   dates {cl} | {r['ev'][:40]} | {r['dates']}", flush=True)
print(f"Open interest looked up for {len(oi_of)} outcomes | total {time.monotonic() - started:.0f}s", flush=True)
if ON_GITHUB:
    # fail the run, keeping the last good page online, rather than publish a broken list
    failed = sum(n for k, n in book_drop.items() if k.startswith("ERROR"))
    if not events or failed > len(shortlist) * 0.1:
        sys.exit(f"Not publishing: {len(events)} events, {failed} failed book requests")
for kind in ("n", "d"):
    hit = [r for r in results if r.get("kind") == kind]
    print(f"Flag {kind}: {len(hit)} of {len(results)} rows;", "; ".join(f"{r['ev']} | {r['opt']}" for r in hit[:12]))
print("Unflagged sample:", "; ".join(f"{r['ev']}" for r in [r for r in results if not r.get("kind")][:12]))
print("assetPriceTerms seen:", [raw[r["slug"]]["market"].get("assetPriceTerms") for r in results if raw[r["slug"]]["market"].get("assetPriceTerms")][:3])
for r in results[:5]:
    print(f"- {r['q']} | {r['opt']} | {r['dates']}")
sample = [r["slug"] for r in results[:2]] or [c["slug"] for c in shortlist[:2]]
with open("sample.json", "w", encoding="utf-8") as f: json.dump([raw[x] for x in sample], f, indent=1)

fmt_usd = lambda v: f"${v/1e6:.2f}M" if v >= 1e6 else (f"${v/1e3:.{0 if v >= 1e5 else 1}f}K" if v >= 1e3 else f"${v:,.0f}")
clock = lambda d: d.strftime("%I:%M %p").lstrip("0")

VIEWS = (("main", "Main", ""), ("sports", "Sports", "sports"), ("short", "Short-cycle", "short"))  # key, button label, candidate class
days, ndays = {}, {}
def set_view(cl):
    # day_block/whole_day read the module-level days/ndays: point them at one view's rows
    global days, ndays
    days, ndays = {}, {}
    for m in results:
        if (m.get("cls") or "") == cl: days.setdefault(m["grp_dt"].date(), []).append(m)
    for m in near:
        if (m.get("cls") or "") == cl: ndays.setdefault(m["grp_dt"].date(), []).append(m)
whole_day = lambda d: days.get(d, []) + ndays.get(d, [])  # listed + watching rows of one day: header and end-time column are judged on all of them, so a row promoted in place still fits

span = lambda mins: f"{mins}m" if mins < 60 else (f"{mins // 60}h" if mins < 2880 else f"{mins // 1440}d")
def until(end):
    return span(max(0, int((end - now).total_seconds() // 60)))

def sub_label(m):
    # a group's sub-bar text: "5:29 PM · 30h" (time to the end); sports: "7:15 AM · kickoff in 9h", or "started 2h ago" once under way
    if m.get("cls") == "sports" and m.get("start"):
        mins = int((m["grp_dt"] - now).total_seconds() // 60)
        return f"{clock(m['grp_dt'])} · " + (f"kickoff in {span(mins)}" if mins > 0 else f"started {span(-mins)} ago")
    return f"{clock(m['grp_dt'])} · {until(m['grp_dt'])}"

def day_header(day, rows):
    # date only; the end times (and countdowns) live in the thin sub-bars under it
    first = min(r["grp_dt"] for r in rows)
    if day == now.astimezone().date():
        return "TONIGHT" if first.hour >= 17 else "TODAY"
    return (first.strftime("%a %b ") + str(day.day)).upper()

# Link for the Yes/No tag and numbers: the event page with one outcome picked. Change here if it lands wrong.
OUTCOME_URL = "https://polymarket.us/event/{event}?marketSlug={market}"

def ago(t):
    # time since the outcome's last trade
    if not t: return "?"
    sec = max(0, (now - t).total_seconds())
    return f"{int(sec // 60)}m" if sec < 3600 else (f"{int(sec // 3600)}h" if sec < 86400 else f"{int(sec // 86400)}d")

def row_html(m):
    ev = m["ev"]
    out = m["opt"] or (m["q"] if m["q"] != ev else "")
    tail = f":<span class='out'> {html.escape(out)}</span>" if out and out.lower() not in ev.lower() else ""
    # show a per-row end time only when the day's markets end at different times
    grp = f" data-g='{sub_label(m)}'"  # label of this row's same-end-time group (its sub-bar)
    event_url = f"https://polymarket.us/event/{up.quote(m['eslug'])}"
    outcome_url = OUTCOME_URL.format(event=up.quote(m['eslug']), market=up.quote(m['slug']))
    has_m = m["ev_n"] > 1 and m["ev_oi"] is not None
    m_warn = has_m and (m["ev_oi"] > 100_000 or m["ev_oi"] < 5_000)  # whole market too big or too small
    o_warn = m["oi"] < 1_000 or (not has_m and m["oi"] < 5_000)  # outcome nearly empty (a one-outcome market is its own whole market)
    def mult(t, cls=""):  # turnover multiple, in parentheses, yellow when under 10x (or unknown); cls marks the one the live refresh rewrites
        slow = t is None or round(t) < 10
        txt = "n/a" if t is None else ("<1x" if t < 1 else f"{t:.0f}x")
        return f"<span class='{cls}{' warn' if slow else ''}'>({html.escape(txt)})</span>"
    o_turn = m["traded_qty"] / m["oi"] if m["oi"] else None  # outcome turnover: contracts ever traded in this outcome / contracts outstanding
    left = (f"<span class='mv{' warn' if m_warn else ''}'>M:{fmt_usd(m['ev_oi'])}</span> {mult(m.get('ev_turn'))} &nbsp;·&nbsp; " if has_m else "") + f"<span class='ov{' warn' if o_warn else ''}'>O:{fmt_usd(m['oi'])}</span> {mult(o_turn, 'ot')}"
    play = f"<span class='l'>{left}</span><span class='r'>{ago(m['last_trade'])}</span>"  # time since this outcome's last trade, far right"
    shown = [w for w in WINS if w <= m["cap_profit"] + 1e-6]
    pts = [(walk_ladder(m["ladder"], w)[0], w, f"c{c}") for c, w in enumerate(shown, 1)]
    stake, prof, _ = walk_ladder(m["ladder"], float("inf"))  # the whole book up to PRICE_CAP, small and gray
    if not shown or prof - shown[-1] >= 1: pts.append((stake, prof, "c4"))
    ln, prev = "", None
    for st, wn, cls in pts:  # each line: its average return (profit / stake), written only when it differs from the line above
        txt = f"{wn / st * 100:.1f}%"
        ln += f"<div class='ln {cls}'><span class='pc'>{txt if txt != prev else ''}</span><span>{fmt_usd(st)}</span><span>{fmt_usd(wn)}</span></div>"
        prev = txt
    chip = {"n": "<span class='chip n'>NARROWS</span>", "d": "<span class='chip d'>BY DATE</span>"}.get(m.get("kind"), "")
    return (f"<div class='rw' data-s='{html.escape(m['slug'])}' data-side='{m['side']}' data-f='{m.get('fee') or TAKER_FEE}'{' data-near=1' if m['near'] else ''} data-d='{m['grp_dt'].date().isoformat()}' data-m='{int(m['grp_dt'].timestamp()) // 60}'{grp} data-c='{m['best_cost']:.6f}' data-p='{m['cap_profit']:.2f}' data-k='{stake:.2f}' data-e='{int(m['end_dt'].timestamp())}' data-oi='{m['oi']:.2f}' data-mi='{m['ev_oi'] if has_m else ''}'><div class='row'><a class='title' href='{event_url}' target='_blank' rel='noopener noreferrer'><div><div>{html.escape(ev)}{tail} <span class='tg {m['side'].lower()}'>{m['side']}</span> <span class='cat'>{html.escape(m['tag'].upper())}</span>{chip}</div><div class='oi'>{play}</div></div></a>"
            f"<a class='pick' href='{html.escape(outcome_url)}' target='_blank' rel='noopener noreferrer'>"
            f"<div class='b2'>"
            f"<div class=pl>{ln}</div></div></a></div></div>")

gkey = lambda m: int(m["grp_dt"].timestamp()) // 60

def drawer(day, k, wrows):
    # the group's Watching rows: a collapsed drawer at the bottom of the group, nearest-to-qualifying first; the bar shows how close the best one is
    wrows = sorted(wrows, key=lambda m: -m["cap_profit"])
    st, pr, _ = walk_ladder(wrows[0]["ladder"], float("inf"))  # the best row's whole-book line, drawn like a row's own gray line so it lines up with the columns below
    best = f"<div class='ln c4'><span class='pc'>{pr / st * 100:.1f}%</span><span>{fmt_usd(st)}</span><span>{fmt_usd(pr)}</span></div>"
    return (f"<details class='wd' data-d='{day.isoformat()}' data-m='{k}'><summary><span class='cv'></span><b class='wc'>{len(wrows)}</b> watching<span class='tt'> · books too thin</span>"
            f"<span class='wb'><span class='bl'>best:</span><div class='pl'>{best}</div></span></summary>{''.join(row_html(m) for m in wrows)}</details>")

def day_block(into, day):
    # day bar; then per same-end-time group: a thin sub-bar (end time and countdown), the listed rows, and a Watching drawer if any row there is too thin right now
    into.append(f"<h2 data-d='{day.isoformat()}'>{day_header(day, whole_day(day))}</h2>")
    lst, wat = {}, {}
    for m in days.get(day, []): lst.setdefault(gkey(m), []).append(m)
    for m in ndays.get(day, []): wat.setdefault(gkey(m), []).append(m)
    for k in sorted(lst.keys() | wat.keys()):
        any_m = (lst.get(k) or wat.get(k))[0]
        into.append(f"<h3 data-d='{day.isoformat()}' data-m='{k}'>{sub_label(any_m)}</h3>")
        into.extend(row_html(m) for m in lst.get(k, []))
        if k in wat: into.append(drawer(day, k, wat[k]))

body_by, n_by = {}, {}
for key, _label, cl in VIEWS:
    set_view(cl)
    body_by[key] = []
    for day in sorted(days.keys() | ndays.keys()): day_block(body_by[key], day)
    n_by[key] = sum(len(v) for v in days.values())  # listed rows (the strip's counts; the page keeps them live)
if not body_by["main"]:
    body_by["main"].insert(0, f"<p>No markets matched ${MIN_PROFIT} of profit by {PRICE_CAP*100:.0f}c in 1-25% or 75-99% over {DAYS_AHEAD} days.</p>")

css = """
body{margin:0;background:#0b0f19;color:#f1f5f9;font-family:-apple-system,system-ui,sans-serif;font-variant-numeric:tabular-nums}
.wrap{max-width:540px;margin:auto;padding-bottom:calc(140px + env(safe-area-inset-bottom))}
header{display:flex;align-items:center;gap:6px;padding:12px 10px 8px}
h1{margin:0;font-size:18px;display:flex;align-items:center;gap:7px}
h1 svg{width:24px;height:24px;flex:none;border-radius:6px}
#live{flex:1;margin-left:6px;min-width:0;overflow:hidden;text-overflow:ellipsis}  /* one dot-separated status line (live age, relay, rows source) left-justified right after the title; only the floor button sits at the right */
.cols{width:142px;display:flex;justify-content:space-between;box-sizing:border-box;padding-left:14px;font-size:10px;font-weight:700;color:#94a3b8}
h2{margin:0;height:26px;line-height:26px;padding:0 10px;background:#2f3a4d;font-size:12px;font-weight:500;color:#cbd5e1}
p{padding:0 10px}
.rw{border-bottom:1px solid #1e293b}
.row{display:flex;align-items:stretch;min-height:49px}
.row a{display:flex;align-items:center;padding:4px 0;color:inherit;text-decoration:none}
.pick{flex:none;gap:6px;padding:4px 10px 4px 6px!important}
.title{flex:1;padding-left:10px!important;min-width:0;font-size:13.5px;line-height:17px;font-weight:600;overflow-wrap:anywhere}
.out{color:#b8c4d6}
.oi{display:flex;flex-wrap:wrap;column-gap:10px;font-size:10.5px;font-weight:500;color:#8290a8;margin-top:2px}
.oi span{white-space:nowrap}
.oi .r{margin-left:auto}
.oi .warn{color:#facc15}
.title>div{flex:1;min-width:0}
.cat{font-size:9.5px;font-weight:600;letter-spacing:.04em;color:#8290a8;margin-left:2px;white-space:nowrap}
.chip{display:inline-block;font-size:9px;font-weight:800;letter-spacing:.4px;padding:1px 5px;border-radius:4px;margin-left:5px;vertical-align:1px}
.chip.n{color:#fb923c;background:#3a2410}
.chip.d{color:#f472b6;background:#3b1530}
.tg{display:inline-block;font-size:9px;font-weight:800;letter-spacing:.4px;padding:1px 5px;border-radius:4px;margin-left:3px;vertical-align:1px}
.tg.yes{background:#172b4d;color:#93c5fd}
.tg.no{background:#43161c;color:#fca5a5}
h3{margin:0;height:18px;line-height:18px;padding:0 10px;background:#17233b;border-bottom:1px solid #26385a;font-size:10px;font-weight:700;letter-spacing:.04em;color:#8fb0dc}
.b2{flex:none;display:flex;align-items:center;gap:10px;box-sizing:border-box;padding:3px 8px 3px 9px;border-radius:7px;background:#131a2a;font-weight:700}
.pl{display:grid;grid-template-columns:40px 52px 44px;column-gap:8px;row-gap:1px;align-items:center}
.ln{display:contents;font-size:13px;line-height:17px}
.pl span{text-align:right;white-space:nowrap}
.pl span.pc{text-align:left;font-size:10px;font-weight:600;color:#94a3b8!important}
.pl>.ln:first-child span.pc{color:#fff!important;font-size:11.5px;font-weight:700}
.livestamp{font-size:10px;color:#64748b;white-space:nowrap}
.livestamp.bad{color:#facc15}
.fltap{font:inherit;font-size:10px;color:#93c5fd;background:none;border:0;border-bottom:1px dotted #93c5fd;padding:0 0 1px;margin:0;white-space:nowrap;cursor:pointer}
.flsheet{background:#0f1626;border-bottom:1px solid #26385a;padding:8px 10px 10px}
.flsheet .t{font-size:10px;font-weight:700;letter-spacing:.06em;color:#64748b;margin:0 0 6px}
.flsheet .r{display:flex;gap:6px}
.flsheet .c{flex:1;text-align:center;border:1px solid #26385a;border-radius:8px;padding:6px 0 5px;color:#cbd5e1;background:#17233b;font:inherit;cursor:pointer}
.flsheet .c b{display:block;font-size:15px;font-weight:700}
.flsheet .c i{display:block;font-style:normal;font-size:9px;color:#64748b;margin-top:2px}
.flsheet .c.on{border-color:#bef264;background:#1c2b1a}.flsheet .c.on b{color:#bef264}
.rw.dim{opacity:.4}
.rw.hot{box-shadow:inset 3px 0 0 #bef264}
details.wd{border-bottom:1px solid #1e293b;background:#0d1320}
.wd>summary{list-style:none;display:flex;align-items:center;gap:5px;height:32px;padding:0 10px;font-size:11px;color:#8290a8;cursor:pointer;-webkit-tap-highlight-color:transparent}
.wd>summary::-webkit-details-marker{display:none}
.wd .cv::before{content:'\\25B8';display:inline-block;width:10px}
.wd[open] .cv::before{content:'\\25BE'}
.wd[open] .tt{display:none}
.wd b{color:#cbd5e1;font-weight:600}
.wd .wb{margin-left:auto;display:flex;align-items:center;gap:8px;padding-right:8px;color:#64748b}
.wd .bl{font-size:10px;font-weight:600}
.wd .wb .pl>.ln:first-child span{color:#a9b6ca!important}  /* best: line, % / stake / win all one color */
.wd .rw{border-left:2px dashed #334155;opacity:.7}
.ln.c1 span{color:#bef264}.ln.c2 span{color:#22c55e}.ln.c3 span{color:#14b8a6}.ln.c4 span{color:#64748b}.ln.c4{font-size:10px;line-height:13px}
.ln.c4 span.pc{font-size:9px}
.pl>.ln:first-child.c4 span.pc{font-size:10px}
.hoff{padding:5px 10px;font-size:11px;color:#facc15;background:#0d1320;border-bottom:1px solid #1e293b}
.hp{color:#22c55e;font-weight:700;font-size:10.5px;margin-right:7px}
.hp.opp{color:#f59e0b}
.hd2{border-bottom:1px solid #1e293b;background:#0d1320}
.hd2>summary{list-style:none;display:flex;align-items:center;gap:8px;height:34px;padding:0 10px;font-size:11px;color:#8290a8;cursor:pointer;-webkit-tap-highlight-color:transparent}
.hd2>summary::-webkit-details-marker{display:none}
.hd2 .cv::before{content:'\\25B8';display:inline-block;width:10px;color:#86efac}
.hd2[open] .cv::before{content:'\\25BE'}
.hd2 b{color:#86efac;font-weight:700}
.hd2 .sm{margin-left:auto;font-size:11px;font-weight:700;color:#bbf7d0;white-space:nowrap}
.hd2 .sm s{text-decoration:none;color:#64748b;font-weight:600;margin:0 4px}
.hd2 .sm .rk{color:#f59e0b}
.hd2 .sm .ok{color:#4ade80}
.hv2{background:#0d1320}
.hv2 .g{display:grid;grid-template-columns:1fr 34px 50px 46px;column-gap:6px;align-items:center;padding:0 10px}
.hv2 .hh2{height:20px;font-size:9px;font-weight:700;letter-spacing:.05em;color:#64748b;border-bottom:1px solid #162033}
.hv2 .hh2 span{text-align:right}
.hv2 .hr{padding-top:6px;padding-bottom:6px;border-bottom:1px solid #162033}
.hv2 .hr.risk{box-shadow:inset 3px 0 0 #f59e0b}
.hv2 a.g{color:inherit;text-decoration:none;-webkit-tap-highlight-color:rgba(148,163,184,.18)}
.hv2 a.hr:active,.hv2 a.ht:active{background:#17233b}
.hv2 .nm{font-size:13.5px;line-height:17px;font-weight:600;overflow-wrap:anywhere}
.hv2 .nm .tg{font-size:8px;padding:0 4px;margin-left:4px;vertical-align:1px}
.hv2 .nw{white-space:nowrap}
.hv2 .nm .tl{float:right;font-size:10px;font-weight:700;color:#64748b;margin:0 0 0 6px;line-height:17px}
.hv2 .dv{position:relative;height:17px;background:#0a0f1a;border-bottom:1px solid #162033}
.hv2 .dv:before{content:'';position:absolute;left:10px;right:10px;top:8px;height:1px;background:#26385a}
.hv2 .dv span{position:relative;grid-column:1;justify-self:end;font-size:9px;font-weight:700;letter-spacing:.06em;color:#64748b;background:#0a0f1a;padding-left:7px;box-shadow:5px 0 0 #0a0f1a;line-height:17px}
.hv2 .od{display:flex;flex-direction:column;align-items:flex-end;font-size:12px;font-weight:700;color:#e2e8f0}
.hv2 .od.lo{color:#f59e0b}
.hv2 .dl{font-style:normal;font-size:10px;font-weight:700;line-height:11px;color:#64748b}
.hv2 .dl.dn{color:#f59e0b}
.hv2 .dl.up{color:#4ade80}
.hv2 .iv{text-align:right;font-size:12px;font-weight:600;color:#94a3b8;display:flex;flex-direction:column;align-items:flex-end;line-height:1.15}
.hv2 .iv small{font-size:10.5px;font-weight:600;color:#64748b}.hv2 .iv small.up{color:#22c55e}.hv2 .iv small.dn{color:#f59e0b}
.hv2 .wn{display:flex;flex-direction:column;align-items:flex-end;font-size:12px;font-weight:700;color:#cbd5e1}
.hv2 .sh{font-size:10px;line-height:11px;font-weight:700;color:#22c55e}
.hv2 .ht{padding-top:7px;padding-bottom:7px;background:#111b2e;border-top:1px solid #26385a;border-bottom:1px solid #1e293b}
.hv2 .ht .nm{font-size:12px;color:#cbd5e1}
.hv2 .ht .od{color:#8290a8}
.hv2 .ht .iv{color:#cbd5e1;font-weight:700}
.hv2 .ht .wn{color:#e2e8f0}
.vs{display:flex;margin:6px 10px 8px;background:#121b2e;border:1px solid #26385a;border-radius:10px;padding:2px}
.vs button{flex:1;font:inherit;font-size:12.5px;font-weight:600;color:#8290a8;background:none;border:0;border-radius:8px;padding:7px 0;cursor:pointer;-webkit-tap-highlight-color:transparent}
.vs button small{font-weight:500;font-size:11px;color:#64748b;margin-left:3px}
.vs button.on{background:#1c2b1a;color:#bef264;box-shadow:inset 0 0 0 1px #bef264}.vs button.on small{color:#a3b88a}
.vw[hidden]{display:none}
.jsrc:not(.built) .vs,.jsrc:not(.built) .vw{visibility:hidden}
.vw.empty:not([data-v=main])::before{content:'Nothing here right now.';display:block;padding:22px 10px;color:#64748b;font-size:13px}
"""
RELAY_URL = os.environ.get("RELAY_URL", "https://polywatch-relay-production.up.railway.app")  # public address; the bearer token lives only on Rob's phone
LIVE_JS = r"""
(async()=>{
const BASE='__BASE__',CAP=__CAP__,MINPX=0.75,RISKPX=0.70,SLOW=30000,FAST=5000,DIRECT=25000;
// the view: a floor picks three consecutive win sizes out of 5, 10, 20, 50, 100, 200, 500, 1000 (floor 5: $5/$10/$20; 20: $20/$50/$100; default 50: $50/$100/$200). A row is listed when its book can pay the floor.
// Only floors that leave three lines exist (5, 10, 20, 50, 100, 200). The header's "$N floor" button picks one; ?floor=N does the same, and any number snaps to the nearest size (below 5 -> 5, above 200 -> 200, in between by ratio, ties go up).
// Saved on this device so the home-screen icon keeps it.
const ALL=[5,10,20,50,100,200,500,1000],FK='pw_floor',DEFLOOR=__MIN__;
const tiersFor=f=>{const i=ALL.indexOf(+f);return i>=0&&i+3<=ALL.length?ALL.slice(i,i+3):null};
const FV=ALL.filter(tiersFor);
const snap=t=>{const x=Number(String(t==null?'':t).trim().replace(/^\$/,''));if(!(x>0)||!isFinite(x))return null;if(x<=FV[0])return FV[0];if(x>=FV[FV.length-1])return FV[FV.length-1];let b=null,bd=0;for(const v of FV){const d=Math.abs(Math.log(x/v));if(b===null||d<bd-1e-9||(d<=bd+1e-9&&v>b)){b=v;bd=d}}return b};
let FL=DEFLOOR;
try{const q=new URLSearchParams(location.search).get('floor'),n=snap(q);if(n){FL=n;localStorage.setItem(FK,String(n))}else{const v=snap(localStorage.getItem(FK));if(v)FL=v}}catch(e){}
const WINS=tiersFor(FL)||__WINS__,MIN=WINS[0];
let every=SLOW;
const num=v=>{if(v&&typeof v==='object')v=v.value;v=parseFloat(v);return isNaN(v)?0:v};
const pxv=v=>{const p=num(v);return p>0&&p<1?p:null};
const cost=(p,f)=>p+f*p*(1-p);
function walk(L,t){let s=0,pr=0,n=0;for(const [p,q,f] of L){const c=cost(p,f),per=1-c;if(per<=0)break;const take=pr+per*q<t?q:(t-pr)/per;s+=c*take;pr+=per*take;n+=take;if(pr>=t-1e-9)break}return [s,pr,n]}
const usd=v=>v>=1e6?'$'+(v/1e6).toFixed(2)+'M':v>=1e3?'$'+(v/1e3).toFixed(v>=1e5?0:1)+'K':'$'+Math.round(v).toLocaleString('en-US');
// One row's numbers from its public book. The relay computes the same thing (rowmath.py) and serves it from /rows; this copy is used when the relay isn't available.
// Both must reproduce dev/fixtures/rows.json (dev/rows_parity_test.py runs this one against it). Shape: {o: open, p: YES probability, L: null|{p0, w:{size:[stake,contracts]}, T:[stake,profit]}, st: null|{oi,sh,lt}}
const rd=x=>Math.round(x*1e6)/1e6;
function ladderFor(md,side,fee){
  if(md.state&&md.state!=='MARKET_STATE_OPEN')return null;
  const lv=a=>(a||[]).map(x=>[pxv(x&&x.px),num(x&&x.qty)]).filter(x=>x[0]&&x[1]>0);
  const bids=lv(md.bids),asks=lv(md.offers);
  if(!bids.length||!asks.length)return null;
  const src=side==='YES'?asks:bids.map(x=>[1-x[0],x[1]]);
  return src.filter(x=>x[0]<=CAP+1e-9).sort((a,b)=>a[0]-b[0]).map(x=>[x[0],x[1],fee]);
}
function probOf(md){
  if(md.state&&md.state!=='MARKET_STATE_OPEN')return null;
  const lv=a=>(a||[]).map(x=>pxv(x&&x.px)).filter(Boolean),b=lv(md.bids),o=lv(md.offers),lp=pxv(md.stats&&md.stats.lastTradePx);
  const bb=b.length?Math.max(...b):null,ba=o.length?Math.min(...o):null;
  if(bb!==null&&ba!==null)return (ba-bb>0.10&&lp!==null&&bb<=lp&&lp<=ba)?lp:(bb+ba)/2;
  return lp!==null?lp:(bb!==null?bb:ba);
}
function summarize(md,side,fee,tiers){
  const open=md.state&&md.state!=='MARKET_STATE_OPEN'?0:1,p=probOf(md);
  let L=null;const lad=(side==='YES'||side==='NO')&&fee!=null?ladderFor(md,side,fee):null;
  if(lad&&lad.length){
    const [sT,pT]=walk(lad,Infinity),w={};
    for(const t of tiers)if(t<=pT+1e-6){const [s,,n]=walk(lad,t);w[t]=[rd(s),rd(n)]}
    L={p0:rd(lad[0][0]),w,T:[rd(sT),rd(pT)]};
  }
  const s=md.stats;let st=null;
  if(s&&typeof s==='object'&&s.openInterest!=null)st={oi:rd(num(s.openInterest)),sh:s.sharesTraded==null?null:rd(num(s.sharesTraded)),lt:typeof s.lastTradeSetTime==='string'?s.lastTradeSetTime:null};
  return {o:open,p:p===null?null:rd(p),L,st};
}
function paint(row,S){
  const pl=row.querySelector('.pl'),L=S&&S.L;
  if(!L){pl.innerHTML='';row.dataset.p='0';row.dataset.k='0';return false}
  const [sT,pT]=L.T,wf=L.w[MIN];
  row.dataset.p=pT.toFixed(2);row.dataset.k=sT.toFixed(2);  // the whole book (profit, stake): the drawer's "best:" line
  if(wf&&wf[1]>0)row.dataset.c=(wf[0]/wf[1]).toFixed(6);  // live cost per contract of the floor line ($50, or $10 in that view): the sort key (lower cost = higher return)
  const shown=WINS.filter(w=>L.w[w]);
  const pts=shown.map((w,i)=>[L.w[w][0],w,'c'+(i+1)]);
  if(!shown.length||pT-shown[shown.length-1]>=1)pts.push([sT,pT,'c4']);
  let prev=null;  // each line's average return, written only when it differs from the line above (same rule as the Python render)
  pl.innerHTML=pts.map(([st,wn,c])=>{const t=(wn/st*100).toFixed(1)+'%',h=`<div class='ln ${c}'><span class='pc'>${t===prev?'':t}</span><span>${usd(st)}</span><span>${usd(wn)}</span></div>`;prev=t;return h}).join('');
  return !!wf&&L.p0>=MINPX-1e-9;
}
const $=id=>document.getElementById(id),wrap=document.querySelector('.wrap');
// views: Main / Sports / Short-cycle strip under the positions bar; one container shows at a time, the choice is saved on this device (the page reloads every 2 minutes)
const VK='pw_view';let VIEW='main';
function setView(v,save){
  if(![...document.querySelectorAll('.vw')].some(x=>x.dataset.v===v))v='main';
  VIEW=v;document.querySelectorAll('.vw').forEach(x=>{x.hidden=x.dataset.v!==v});
  document.querySelectorAll('#vs button').forEach(b=>b.classList.toggle('on',b.dataset.v===v));
  if(save)try{localStorage.setItem(VK,v)}catch(e){}
  tidy();
}
// ---- rows from rows.json instead of the scan's HTML rows (?src=json saves the choice on this device in pw_src; ?src=html goes back) ----
// rows.json (written by the scan) lists every candidate row with its fixed fields plus its book summary at scan time (same shape as the relay's /rows). Grouping, the listed/Watching split at THIS floor and the sorting are done here.
const SK='pw_src';let SRC='html',srcNote='';
try{const q=new URLSearchParams(location.search).get('src');if(q==='json'||q==='html'){SRC=q;localStorage.setItem(SK,q)}else if(localStorage.getItem(SK)==='json')SRC='json'}catch(e){}
const JDN=['SUN','MON','TUE','WED','THU','FRI','SAT'],JMN=['JAN','FEB','MAR','APR','MAY','JUN','JUL','AUG','SEP','OCT','NOV','DEC'];
const jesc=s=>String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#x27;');
const jpad=n=>(n<10?'0':'')+n,jday=d=>d.getFullYear()+'-'+jpad(d.getMonth()+1)+'-'+jpad(d.getDate());
const jclock=d=>{const h=d.getHours();return (h%12||12)+':'+jpad(d.getMinutes())+' '+(h<12?'AM':'PM')};
const jspan=m=>m<60?m+'m':m<2880?Math.floor(m/60)+'h':Math.floor(m/1440)+'d';
const jmult=(t,cls)=>{const slow=t===null||Math.round(t)<10;return `<span class='${cls||''}${slow?' warn':''}'>(${t===null?'n/a':t<1?'<1x':Math.round(t)+'x'})</span>`};
function jsub(r,nowS){  // a group's sub-bar text: "5:29 PM \u00b7 30h"; sports: "7:15 AM \u00b7 kickoff in 9h", or "started 2h ago" once under way
  const g=new Date(r.grp*1000);
  if(r.cls==='sports'&&r.start){const m=Math.floor((r.grp-nowS)/60);return jclock(g)+' \u00b7 '+(m>0?'kickoff in '+jspan(m):'started '+jspan(-m)+' ago')}
  return jclock(g)+' \u00b7 '+jspan(Math.max(0,Math.floor((r.grp-nowS)/60)));
}
function jhead(first,d){  // a day bar: the date only; TODAY / TONIGHT (first group at 5 PM or later) for today
  if(jday(new Date())===d)return first.getHours()>=17?'TONIGHT':'TODAY';
  return JDN[first.getDay()]+' '+JMN[first.getMonth()]+' '+first.getDate();
}
function jrow(x,nowS){
  const r=x.r,S=x.S,st=S&&S.st,oi=st?st.oi:0,hasM=r.mo!=null,g=new Date(r.grp*1000);
  const eurl='https://polymarket.us/event/'+encodeURIComponent(r.event),ourl=eurl+'?marketSlug='+encodeURIComponent(r.slug);
  const t=oi?(st&&st.sh!=null?st.sh:0)/oi:null;
  const lt=Date.parse(st&&st.lt),sec=Math.max(0,nowS-lt/1000),ago=isNaN(lt)?'?':sec<3600?Math.floor(sec/60)+'m':sec<86400?Math.floor(sec/3600)+'h':Math.floor(sec/86400)+'d';
  const tail=r.out?`:<span class='out'> ${jesc(r.out)}</span>`:'';
  const chip=r.chip==='n'?"<span class='chip n'>NARROWS</span>":r.chip==='d'?"<span class='chip d'>BY DATE</span>":'';
  const left=(hasM?`<span class='mv${r.mo>1e5||r.mo<5e3?' warn':''}'>M:${usd(r.mo)}</span> ${jmult(r.mt==null?null:r.mt)} &nbsp;\u00b7&nbsp; `:'')+`<span class='ov${oi<1000||(!hasM&&oi<5000)?' warn':''}'>O:${usd(oi)}</span> ${jmult(t,'ot')}`;
  return `<div class='rw' data-s='${jesc(r.slug)}' data-side='${r.side}' data-f='${r.fee}'${x.near?' data-near=1':''} data-d='${jday(g)}' data-m='${Math.floor(r.grp/60)}' data-g='${jesc(jsub(r,nowS))}' data-c='${x.c.toFixed(6)}' data-p='0' data-k='0' data-e='${r.end}' data-oi='${oi.toFixed(2)}' data-mi='${hasM?r.mo:''}'><div class='row'><a class='title' href='${jesc(eurl)}' target='_blank' rel='noopener noreferrer'><div><div>${jesc(r.title)}${tail} <span class='tg ${r.side.toLowerCase()}'>${r.side}</span> <span class='cat'>${jesc(r.cat)}</span>${chip}</div><div class='oi'><span class='l'>${left}</span><span class='r'>${ago}</span></div></div></a><a class='pick' href='${jesc(ourl)}' target='_blank' rel='noopener noreferrer'><div class='b2'><div class=pl></div></div></a></div></div>`;
}
function jbuild(j){
  if(!j||!Array.isArray(j.rows))throw 0;
  const nowS=Date.now()/1000,V={main:[],sports:[],short:[]},SM=new Map();
  for(const r of j.rows){  // listed when its book can pay the floor, else Watching (near)
    const S=r.s||null,wf=S&&S.L&&S.L.w[MIN],ok=!!(wf&&wf[1]>0);SM.set(r.slug,S);
    (V[r.cls||'main']||V.main).push({r,S,near:!ok,c:ok?wf[0]/wf[1]:(S&&S.L?cost(S.L.p0,r.fee):1),p:S&&S.L?S.L.T[1]:0});
  }
  for(const k in V){
    const days={};
    for(const x of V[k]){const d=jday(new Date(x.r.grp*1000)),m=Math.floor(x.r.grp/60),D=days[d]=days[d]||{},G=D[m]=D[m]||{l:[],w:[]};G[x.near?'w':'l'].push(x)}
    const out=[];
    for(const d of Object.keys(days).sort()){
      const D=days[d],ms=Object.keys(D).map(Number).sort((a,b)=>a-b),all=ms.flatMap(m=>[...D[m].l,...D[m].w]);
      out.push(`<h2 data-d='${d}'>${jhead(new Date(Math.min(...all.map(x=>x.r.grp))*1000),d)}</h2>`);
      for(const m of ms){
        const G=D[m],any=G.l[0]||G.w[0];
        out.push(`<h3 data-d='${d}' data-m='${m}'>${jsub(any.r,nowS)}</h3>`);
        G.l.sort((a,b)=>a.c-b.c||a.r.end-b.r.end||b.p-a.p).forEach(x=>out.push(jrow(x,nowS)));  // best return first, as the scan sorts
        if(G.w.length){
          G.w.sort((a,b)=>b.p-a.p);const T=G.w[0].S&&G.w[0].S.L?G.w[0].S.L.T:null;  // nearest to qualifying first; the bar shows the best one's whole-book line
          const best=T&&T[0]>0?`<div class='ln c4'><span class='pc'>${(T[1]/T[0]*100).toFixed(1)}%</span><span>${usd(T[0])}</span><span>${usd(T[1])}</span></div>`:'';
          out.push(`<details class='wd' data-d='${d}' data-m='${m}'><summary><span class='cv'></span><b class='wc'>${G.w.length}</b> watching<span class='tt'> \u00b7 books too thin</span><span class='wb'><span class='bl'>best:</span><div class='pl'>${best}</div></span></summary>${G.w.map(x=>jrow(x,nowS)).join('')}</details>`);
        }
      }
    }
    if(k==='main'&&!out.length)out.push(`<p>No markets matched $${MIN} of profit by ${Math.round(CAP*100)}c in 1-25% or 75-99% over __DAYS__ days.</p>`);
    document.querySelector(`.vw[data-v=${k}]`).innerHTML=out.join('');
  }
  document.querySelectorAll('.rw[data-s]').forEach(row=>paint(row,SM.get(row.dataset.s)));  // lines, whole-book numbers and the sort key from the same summary the live refresh uses
}
if(SRC==='json'){
  try{const r=await fetch('rows.json?t='+Date.now(),{cache:'no-store'});if(!r.ok)throw 0;jbuild(await r.json());srcNote='rows.json'}catch(e){srcNote='rows.json failed'}  // on failure the scan's own HTML rows stay
}
document.documentElement.classList.add('built');
// each group's Watching drawer remembers whether it was left open (the page reloads every 2 minutes); stale keys are dropped on the next toggle
const OK='pw_open',gk=d=>((d.closest('.vw')||{dataset:{}}).dataset.v||'')+'|'+d.dataset.d+'|'+d.dataset.m;
try{const o=new Set(JSON.parse(localStorage.getItem(OK)||'[]'));document.querySelectorAll('.wd').forEach(d=>{if(o.has(gk(d)))d.open=true})}catch(e){}
document.addEventListener('toggle',()=>{try{localStorage.setItem(OK,JSON.stringify([...document.querySelectorAll('.wd[open]')].map(gk)))}catch(e){}},true);
// a Watching row whose book refilled moves out of its group's drawer into the listed rows of the same group, in its live return order, with the lime edge
function place(row){
  const W=row.closest('.vw')||wrap,d=row.dataset.d,m=+row.dataset.m,c=+row.dataset.c,e=+row.dataset.e,top=()=>[...W.children].filter(x=>['H2','H3'].includes(x.tagName)||x.classList.contains('rw'));
  const endDay=x=>!x||x.tagName==='H2',stop=x=>endDay(x)||x.classList.contains('wd');  // a group's rows end at the next sub-bar, its drawer or the next day
  W.querySelectorAll(':scope>p').forEach(p=>p.remove());
  let h=top().find(x=>x.tagName==='H2'&&x.dataset.d===d);
  if(!h){
    h=document.createElement('h2');h.dataset.d=d;h.textContent=d;
    W.insertBefore(h,top().find(x=>x.tagName==='H2'&&x.dataset.d>d)||null);
  }
  let start=h;
  if(row.dataset.g){  // a day with different end times: the row belongs under its own same-end-time sub-bar
    let g=top().find(x=>x.tagName==='H3'&&x.dataset.d===d&&+x.dataset.m===m);
    if(!g){
      g=document.createElement('h3');g.dataset.d=d;g.dataset.m=m;g.textContent=row.dataset.g;
      let nx=h.nextElementSibling;while(!endDay(nx)&&!(nx.tagName==='H3'&&+nx.dataset.m>m))nx=nx.nextElementSibling;
      W.insertBefore(g,nx);
    }
    start=g;
  }
  let nx=start.nextElementSibling;
  while(!stop(nx)&&nx.tagName!=='H3'){
    if(nx.classList.contains('rw')&&(+nx.dataset.c>c||(+nx.dataset.c===c&&+nx.dataset.e>e)))break;
    nx=nx.nextElementSibling;
  }
  W.insertBefore(row,nx);
}
// after each refresh, re-sort every same-end-time group in the main list by live $50-line return (dimmed rows last), as the scan does
function resort(){
  document.querySelectorAll('.vw').forEach(W=>{  // each view on its own
  const kids=[...W.children];let seg=[];
  const flush=()=>{if(seg.length>1){const s=[...seg].sort((a,b)=>(a.classList.contains('dim')-b.classList.contains('dim'))||(+a.dataset.c-+b.dataset.c)||(+a.dataset.e-+b.dataset.e));
    if(s.some((r,i)=>r!==seg[i])){const after=seg[seg.length-1].nextSibling;s.forEach(r=>W.insertBefore(r,after))}}seg=[]};
  for(const x of kids){if(x.classList&&x.classList.contains('rw'))seg.push(x);else flush()}flush();
  });
}
// open interest, turnover and last-trade age come in the same book (summary st), so rewrite them live too; M moves by this outcome's change since the scan
function stats(row,s){
  if(!s)return;
  const oi=s.oi,hasM=row.dataset.mi!=='';
  const ov=row.querySelector('.ov');
  if(ov){ov.textContent='O:'+usd(oi);ov.classList.toggle('warn',oi<1000||(!hasM&&oi<5000))}
  const ot=row.querySelector('.ot');
  if(ot&&s.sh!=null){const t=oi?s.sh/oi:null,slow=t===null||Math.round(t)<10;
    ot.textContent='('+(t===null?'n/a':t<1?'<1x':Math.round(t)+'x')+')';ot.classList.toggle('warn',slow)}
  const mv=row.querySelector('.mv');
  if(mv&&hasM){const m=+row.dataset.mi+(oi-+row.dataset.oi);mv.textContent='M:'+usd(m);mv.classList.toggle('warn',m>100000||m<5000)}
  const r=row.querySelector('.oi .r'),lt=Date.parse(s.lt);
  if(r&&!isNaN(lt)){const sec=Math.max(0,(Date.now()-lt)/1000);r.textContent=sec<3600?Math.floor(sec/60)+'m':sec<86400?Math.floor(sec/3600)+'h':Math.floor(sec/86400)+'d'}
}
function apply(row,ok){
  const near=row.hasAttribute('data-near'),hot=row.classList.contains('hot');
  if(near&&!hot){if(ok){row.classList.add('hot');row.classList.remove('dim');place(row)}}
  else row.classList.toggle('dim',!ok);
}
function tidy(){
  document.querySelectorAll('.wd').forEach(d=>{  // each drawer: count, best row's line, nearest-to-qualifying first; hidden when empty
    const cur=[...d.children].filter(e=>e.classList.contains('rw')),s=[...cur].sort((a,b)=>(+b.dataset.p||0)-(+a.dataset.p||0));
    if(s.some((r,i)=>r!==cur[i]))s.forEach(r=>d.appendChild(r));
    d.querySelector('.wc').textContent=cur.length;d.style.display=cur.length?'':'none';
    if(cur.length){const p=+s[0].dataset.p||0,k=+s[0].dataset.k||0;  // best row's whole-book line, same markup as a row's gray line
      d.querySelector('.wb .pl').innerHTML=k>0?`<div class='ln c4'><span class='pc'>${(p/k*100).toFixed(1)}%</span><span>${usd(k)}</span><span>${usd(p)}</span></div>`:''}
  });
  const cn={};  // listed (not watching, not dimmed) rows per view: the strip's counts
  document.querySelectorAll('.vw').forEach(v=>{cn[v.dataset.v]=[...v.querySelectorAll('.rw[data-s]')].filter(r=>!r.closest('.wd')&&!r.classList.contains('dim')).length;v.classList.toggle('empty',!v.querySelector('.rw'))});
  for(const k in cn){const n=$('n-'+k);if(n)n.textContent=cn[k]}
}
// ---- held positions (private): fetched from the token-protected relay with a bearer token kept only in this phone's localStorage ----
const RELAY='__RELAY__',TK='pw_tok',HO='pw_held_open';
let pos=null,bal=null,hstate='off';  // pos: slug -> {side, qty, cost, name}; null = hide every marker (no token, relay stale, or failing)
const tok=()=>{try{return localStorage.getItem(TK)||''}catch(e){return ''}};
async function pull(){
  const t=tok();if(!t||rrScope==='public'){pos=null;bal=null;hstate='off';return}  // a public token (a view for someone else) has no positions to show
  const ctl=new AbortController(),to=setTimeout(()=>ctl.abort(),8000);
  try{
    const r=await fetch(RELAY+'/positions',{headers:{Authorization:'Bearer '+t},cache:'no-store',signal:ctl.signal});
    if(!r.ok)throw 0;
    const j=await r.json();
    if(!j||!j.positions||typeof j.positions!=='object'||Date.now()/1000-j.asOf>600)throw 0;
    pos=j.positions;bal=j.balance&&typeof j.balance==='object'?j.balance:null;hstate='ok';  // bal: cash fields from the account balance (dollars)
  }catch(e){pos=null;bal=null;hstate='bad'}finally{clearTimeout(to)}
}
const el=(tag,cls,txt)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(txt!=null)e.textContent=txt;return e};
const money=n=>'$'+Math.round(n).toLocaleString('en-US'),kfmt=n=>n>=1000?'$'+(n/1000).toFixed(1)+'K':money(n);
// rows: one call to the relay returns every candidate's and held market's row summary (computed there from the live books); a row that is missing, older than staleAfter, or was summarized for a different side or fee is fetched directly and summarized here, as before
let rr=null,rrAsOf=0,rrStale=90,rrScope='';
async function pullRows(){
  const t=tok();rr=null;rrScope='';if(!t)return;
  const ctl=new AbortController(),to=setTimeout(()=>ctl.abort(),10000);
  try{
    const r=await fetch(RELAY+'/rows',{headers:{Authorization:'Bearer '+t},cache:'no-store',signal:ctl.signal});
    if(!r.ok)throw 0;
    const j=await r.json();
    if(j&&j.rows&&typeof j.rows==='object'){rr=j.rows;rrAsOf=+j.asOf||0;rrStale=+j.staleAfter||90;rrScope=j.scope||''}
  }catch(e){rr=null}finally{clearTimeout(to)}
}
const dlast={};  // when this page last fetched a book directly, per row (key: slug) and per held market (slug|h)
async function getSum(slug,side,fee,throttle){
  const c=rr&&rr[slug];
  if(c&&c.s&&rrAsOf-c.at<=rrStale&&(!side||(c.m&&c.m[0]===side&&Math.abs(c.m[1]-fee)<1e-9)))return {S:c.s,via:'r'};
  if(throttle){const k=side?slug:slug+'|h';if(Date.now()-(dlast[k]||0)<DIRECT)return {S:null,via:'s'};dlast[k]=Date.now()}  // not served by the relay: fetch it directly at most about every 25 s (the gateway caches a book for 30 s), whatever the cycle rate; until then the row keeps what it shows
  const ctl=new AbortController(),to=setTimeout(()=>ctl.abort(),8000);
  try{
    const r=await fetch(BASE+'/markets/'+encodeURIComponent(slug)+'/book',{cache:'no-store',signal:ctl.signal});
    if(!r.ok)throw 0;
    const j=await r.json();return {S:summarize(j.marketData||j,side||null,side?fee:null,WINS),via:'d'};
  }finally{clearTimeout(to)}
}
// current odds of the side we hold (0..1), from the row summary's probability (the book's mid price, or the last trade when the spread is over 10c: same rule as the scan); null when unknown
const odds={};
async function oddsOne(slug,side){
  try{
    const {S}=await getSum(slug,null,null,true);
    if(!S)return;
    odds[slug]=S.p==null?null:(side==='YES'?S.p:1-S.p);
  }catch(e){}
}
async function pullOdds(){
  const L=pos?Object.entries(pos):[];let i=0;
  await Promise.all(Array.from({length:6},async()=>{while(i<L.length){const [s,p]=L[i++];await oddsOne(s,p.side)}}));
}
const left=e=>{const s=e-Date.now()/1000;return s<=0?'ended':s<3600?'<1h':s<48*3600?Math.round(s/3600)+'h':Math.round(s/86400)+'d'};  // time to the end, abbreviated: <1h, 5h, 3d
const nameEl=p=>{
  const d=el('div','nm'),chip=el('span','tg '+p.side.toLowerCase(),p.side);
  const tail=t=>{const i=t.lastIndexOf(' '),w=el('span','nw');w.append(t.slice(i+1),chip);return [t.slice(0,i+1),w]};  // the chip stays glued to the last word
  if(p.outcome){d.append(p.title+': ');const o=el('span','out'),[a,w]=tail(p.outcome);o.append(a,w);d.append(o)}
  else{const [a,w]=tail(p.title);d.append(a,w)}
  if(p.end)d.append(el('span','tl',left(p.end)));  // time left, floated to the right edge of the name column (last line, like the last-trade age below)
  return d;
};
function heldRender(){
  document.querySelectorAll('.hp').forEach(x=>x.remove());
  const box=$('held');if(!box)return;
  const L=pos?Object.entries(pos).map(([slug,p])=>({slug,side:p.side,title:p.title||slug,outcome:p.outcome||'',cost:+p.cost,win:(+p.qty)-(+p.cost),qty:+p.qty,event:typeof p.event==='string'?p.event:'',odds:odds[slug]==null?null:Math.round(odds[slug]*100),val:Number.isFinite(+p.value)&&p.value!==null?+p.value:(odds[slug]==null?null:(+p.qty)*odds[slug])})).filter(p=>(p.side==='YES'||p.side==='NO')&&p.win>0.005):[];  // win = profit if it settles our way: contracts x $1 minus what we paid
  if(!L.length){box.replaceChildren();if(hstate==='bad')box.append(el('div','hoff','positions unavailable \u00b7 tap the title to relink'));return}
  const wt=L.reduce((a,p)=>a+p.win,0),ct=L.reduce((a,p)=>a+p.cost,0);L.forEach(p=>p.pct=p.win/wt*100);
  const pc=p=>p.pct<1?'<1%':Math.round(p.pct)+'%',risk=p=>p.odds!==null&&p.odds<RISKPX*100;  // at risk: the side we hold has slipped below 70% (Rob's call; the scan's own window is still 75%)
  const rows={};document.querySelectorAll('.rw[data-s]').forEach(r=>rows[r.dataset.s]=r);
  for(const p of L){const r=rows[p.slug],e=r?+r.dataset.e:0;p.end=e>0?e:(+pos[p.slug].end>0?+pos[p.slug].end:null)}  // the scan's own end time when the row is on the page, else the relay's
  for(const p of L){const r=rows[p.slug],l=r&&r.querySelector('.oi .l');if(l)l.prepend(el('span','hp'+(p.side!==r.dataset.side?' opp':''),pc(p)))}
  const known=L.filter(p=>p.odds!==null),kc=known.reduce((a,p)=>a+p.cost,0),wodds=kc?Math.round(known.reduce((a,p)=>a+p.cost*p.odds,0)/kc):null;
  const nrisk=L.filter(risk).length;
  let det=box.querySelector('details.hd2');
  if(!det){det=el('details','hd2');try{det.open=localStorage.getItem(HO)==='1'}catch(e){}
    det.addEventListener('toggle',()=>{try{localStorage.setItem(HO,det.open?'1':'0')}catch(e){}});box.replaceChildren(det)}
  const sum=el('summary'),sm=el('span','sm');sum.append(el('span','cv'),el('b',null,L.length+' held'),sm);
  const dot=()=>el('s',null,'\u00b7');
  const cash=bal&&Number.isFinite(+bal.buyingPower)?+bal.buyingPower:null;  // cash available to invest (the account's buying power)
  const pv=cash!==null&&L.every(p=>p.val!==null)?L.reduce((a,p)=>a+p.val,0)+cash:null;  // portfolio value: what the positions are worth now plus cash (needs every position's value and the cash figure)
  if(pv!==null)sm.append(money(pv)+' value',dot());
  if(cash!==null)sm.append(money(cash)+' cash',dot());
  sm.append(nrisk?el('span','rk','\u26a0 '+nrisk+' at risk'):el('span','ok','\u2713 none at risk'));
  const iv=(cost,v)=>{const w=el('span','iv');w.append(el('span',null,money(cost)));if(v!==null)w.append(el('small',v>cost+1?'up':v<cost-1?'dn':'',money(v)));return w};  // amount in, with what it is worth now underneath
  const wn=(a,b)=>{const w=el('span','wn');w.append(el('span',null,a),el('span','sh',b));return w};  // win $ with its share of the total win underneath, small
  const list=el('div','hv2'),g=(cls,...kids)=>{const d=el('div','g '+cls);d.append(...kids);return d};
  const ga=(cls,href,...kids)=>{if(!href)return g(cls,...kids);const d=el('a','g '+cls);d.href=href;d.target='_blank';d.rel='noopener noreferrer';d.append(...kids);return d};  // a whole row as a link (opens in a new tab, like the rows below)
  const mkt=p=>{if(p.event)return 'https://polymarket.us/event/'+encodeURIComponent(p.event)+'?marketSlug='+encodeURIComponent(p.slug);const a=document.querySelector(`.rw[data-s="${CSS.escape(p.slug)}"] a.pick`);return a?a.href:null};  // the market's page: from the event slug the relay sends, else the link of the same row below
  list.append(g('hh2',el('span'),el('span',null,'ODDS'),el('span',null,'IN'),el('span',null,'WIN')));
  const gk=p=>{if(!p.end)return Infinity;return Math.floor(p.end/60)+(new Date(p.end*1000).getMinutes()===59?1:0)};  // end time to the minute, :59 snapped forward a minute: the same "group time" the rows use
  L.sort((a,b)=>gk(a)-gk(b)||a.win-b.win||a.cost-b.cost);  // soonest end first; if the same time, the least money to win first; no end time last
  const DN=['SUN','MON','TUE','WED','THU','FRI','SAT'],MN=['JAN','FEB','MAR','APR','MAY','JUN','JUL','AUG','SEP','OCT','NOV','DEC'];
  const dk=p=>{if(!p.end)return 'none';const d=new Date((p.end+(new Date(p.end*1000).getMinutes()===59?60:0))*1000);return d.getFullYear()+'-'+d.getMonth()+'-'+d.getDate()};  // the day it ends (local), :59 snapped forward like the sort
  const dl=p=>{if(!p.end)return 'NO END TIME';const d=new Date((p.end+(new Date(p.end*1000).getMinutes()===59?60:0))*1000);return d.toDateString()===new Date().toDateString()?'TODAY':DN[d.getDay()]+' '+MN[d.getMonth()]+' '+d.getDate()};
  let pk=null;
  for(const p of L){
    if(dk(p)!==pk){pk=dk(p);list.append(g('dv',el('span',null,dl(p))))}  // a day divider: the label sits under the time-left column, the line runs the full width
    const od=el('span','od'+(risk(p)?' lo':'')),ent=Math.round(p.cost/p.qty*100);
    od.append(el('span',null,p.odds===null?'\u2013':p.odds+'%'));
    if(p.odds!==null){const d=p.odds-ent;od.append(el('em','dl'+(d<-1?' dn':d>1?' up':''),(d>0?'+':d<0?'\u2212':'\u00b1')+Math.abs(d)+'%'))}
    list.append(ga('hr'+(risk(p)?' risk':''),mkt(p),nameEl(p),od,iv(p.cost,p.val),wn(money(p.win),pc(p))));
  }
  list.append(ga('ht','https://polymarket.us/portfolio',el('span','nm','Total \u00b7 '+L.length+' position'+(L.length===1?'':'s')),el('span','od',wodds===null?'\u2013':wodds+'%'),iv(ct,L.every(p=>p.val!==null)?L.reduce((a,p)=>a+p.val,0):null),wn(money(wt),'100%')));
  det.replaceChildren(sum,list);
}
const refreshHeld=async()=>{await pull();heldRender();if(pos){await pullOdds();heldRender()}};
// tap the title to paste or clear the relay token (typed on the phone only; blank clears it)
const h1=document.querySelector('h1');
if(h1)h1.addEventListener('click',()=>{const v=prompt('Relay token (leave blank to unlink)','');if(v===null)return;
  try{v.trim()?localStorage.setItem(TK,v.trim()):localStorage.removeItem(TK)}catch(e){}refreshHeld()});
let last=0,busy=false,fails=0,total=0;
let nrel=0,ndir=0;  // this cycle: rows served from the relay's books vs rows the relay did not serve (fetched directly, or kept as they were until their next direct fetch is due)
async function one(row){
  try{
    const {S,via}=await getSum(row.dataset.s,row.dataset.side,parseFloat(row.dataset.f),true);
    if(!S){ndir++;return}
    apply(row,paint(row,S));
    stats(row,S.st);
    via==='r'?nrel++:ndir++;
  }catch(e){fails++}
}
async function cycle(){
  if(busy)return;busy=true;fails=0;nrel=0;ndir=0;await pullRows();refreshHeld();
  const rows=[...document.querySelectorAll('.rw[data-s]')];total=rows.length;let i=0;
  await Promise.all(Array.from({length:6},async()=>{while(i<rows.length)await one(rows[i++])}));
  last=Date.now();busy=false;resort();tidy();
  every=rr?FAST:SLOW;  // while the relay answers, ask it every 5 s (cheap); rows it does not serve are fetched directly on their own slower schedule (DIRECT), so a few of them no longer slow every row down; with no relay at all everything is direct, every 30 s
}
function stamp(){
  const el=$('live');if(!el)return;
  if(!last){el.textContent='live · loading';return}
  el.textContent=['live · '+Math.round((Date.now()-last)/1000)+'s ago',nrel?(ndir?'relay+direct':'relay'):'',SRC==='json'?srcNote:''].filter(Boolean).join(' · ');
  el.className='livestamp'+(fails>total*0.2?' bad':'');
}
// the floor button (right of the live stamp) opens a row of the six sizes; picking one saves it on this device and reloads the page in that view
{const hd=document.querySelector('header'),fb=document.createElement('button'),fz=n=>n>=1000?(n/1000)+'K':''+n;
 fb.id='flb';fb.type='button';fb.className='fltap';fb.textContent='$'+FL+' floor ▾';hd.appendChild(fb);
 fb.onclick=()=>{const old=$('flsheet');if(old){old.remove();return}
  const d=document.createElement('div');d.id='flsheet';d.className='flsheet';
  d.innerHTML="<div class='t'>SHOW ROWS THAT CAN PAY AT LEAST</div><div class='r'>"+FV.map(f=>"<button type='button' class='c"+(f===FL?" on":"")+"' data-f='"+f+"'><b>$"+f+"</b><i>"+tiersFor(f).map(fz).join('·')+"</i></button>").join('')+"</div>";
  d.onclick=e=>{const c=e.target.closest('.c');if(!c)return;const f=+c.dataset.f;
   try{localStorage.setItem(FK,String(f))}catch(x){}
   const q=new URLSearchParams(location.search);q.delete('floor');q.set('t',Date.now());location.replace(location.pathname+'?'+q)};
  hd.after(d)}}
{const vs=$('vs');if(vs)vs.onclick=e=>{const b=e.target.closest('button');if(b)setView(b.dataset.v,true)};
 let v='main';try{v=localStorage.getItem(VK)||'main'}catch(e){}setView(v)}
setInterval(stamp,1000);
setInterval(()=>{if(!document.hidden&&!busy&&Date.now()-last>=every)cycle()},1000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&Date.now()-last>every)cycle()});
cycle();
})();
"""
live_js = "<script>" + LIVE_JS.replace("__RELAY__", RELAY_URL).replace("__BASE__", BASE).replace("__CAP__", str(PRICE_CAP)).replace("__MIN__", str(MIN_PROFIT)).replace("__WINS__", json.dumps(list(WINS))).replace("__DAYS__", str(DAYS_AHEAD)) + "</script>"
# reload every 2 minutes, and on returning to the tab; the timestamp in the URL dodges the cached copy
reload_js = ("<script>const born=Date.now(),go=()=>{const q=new URLSearchParams(location.search);q.set('t',Date.now());location.replace(location.pathname+'?'+q)};"
             "setInterval(go,120000);document.addEventListener('visibilitychange',()=>{if(!document.hidden&&Date.now()-born>60000)go()})</script>"
             if ON_GITHUB else "")
page = (f"<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><link rel='apple-touch-icon' href='apple-touch-icon.png'><link rel='icon' type='image/png' sizes='32x32' href='favicon-32.png'><meta name='apple-mobile-web-app-title' content='Polywatch'><title>Polywatch · {clock(now.astimezone())}</title><script>try{{var q=new URLSearchParams(location.search).get('src'),s=q||localStorage.getItem('pw_src');if(s==='json')document.documentElement.className='jsrc'}}catch(e){{}}</script><style>{css}</style></head><body><div class='wrap'>"
        f"<header><h1><svg viewBox='0 0 32 32' aria-hidden='true'><rect width='32' height='32' fill='#0f1626'/><circle cx='16' cy='16' r='10.2' fill='none' stroke='#2a3a55' stroke-width='3.2'/><circle cx='16' cy='16' r='10.2' fill='none' stroke='#bef264' stroke-width='3.2' stroke-linecap='round' stroke-dasharray='57.7 64.1' transform='rotate(-90 16 16)'/><path d='M18.8 12.9L13.2 19.1' stroke='#fff' stroke-width='1.4'/><circle cx='13.9' cy='13.9' r='1.1' fill='none' stroke='#fff' stroke-width='1.1'/><circle cx='18.1' cy='18.1' r='1.1' fill='none' stroke='#fff' stroke-width='1.1'/></svg>Polywatch</h1><span id='live' class='livestamp'></span></header><div id='held'></div>"
        # the view strip sits under the positions bar (and its list); one view shows at a time, each its own container so day bars, sub-bars and drawers never mix
        f"<div class='vs' id='vs'>{''.join(f'<button type=button data-v={k}' + (' class=on' if k == 'main' else '') + f'>{lb}<small id=n-{k}>{n_by[k]}</small></button>' for k, lb, _ in VIEWS)}</div>"
        f"{''.join(f'<div class=vw data-v={k}' + ('' if k == 'main' else ' hidden') + '>' + ''.join(body_by[k]) + '</div>' for k, _, _ in VIEWS)}"
        + f"</div>{live_js}{reload_js}</body></html>")

with open(HTML_FILE, "w", encoding="utf-8") as f: f.write(page)
# the relay reads this (public: slugs and end times only) to know which books to keep fresh: every row on the page, watching ones included
with open(os.path.join(os.path.dirname(os.path.abspath(HTML_FILE)), "candidates.json"), "w", encoding="utf-8") as f:
    json.dump({"generated": int(time.time()), "slugs": [m["slug"] for m in results + near],
               "ends": {m["slug"]: int(m["end_dt"].timestamp()) for m in results + near},  # ends: when each market ends (epoch s), the same time the rows carry as data-e
               "meta": {m["slug"]: [m["side"], m.get("fee") or TAKER_FEE] for m in results + near}}, f, separators=(",", ":"))  # meta: the side and fee each row uses, so the relay can read a book the way the page does
# the row list: everything about each row that does not change second to second, plus the book summary at scan time ("s", the same shape the relay's /rows serves).
# The page can draw itself from this instead of the HTML rows above (?src=json); the relay's candidates.json stays as it is.
def row_json(m):
    ev = m["ev"]; out = m["opt"] or (m["q"] if m["q"] != ev else "")
    fee = m.get("fee") or TAKER_FEE
    has_m = m["ev_n"] > 1 and m["ev_oi"] is not None
    return {"slug": m["slug"], "event": m["eslug"], "title": ev, "out": out if out and out.lower() not in ev.lower() else "",
            "side": m["side"], "fee": fee, "cls": m.get("cls") or "", "cat": m["tag"].upper(), "chip": m.get("kind") or "",
            "end": int(m["end_dt"].timestamp()), "grp": int(m["grp_dt"].timestamp()), "start": int(m["start"].timestamp()) if m.get("start") else None,
            "mo": m["ev_oi"] if has_m else None, "mt": m.get("ev_turn") if has_m else None,  # M: whole-market open interest and its turnover (only when the event has 2+ live outcomes)
            "s": row_summary(raw[m["slug"]]["book"], m["side"], fee)}
with open(os.path.join(os.path.dirname(os.path.abspath(HTML_FILE)), "rows.json"), "w", encoding="utf-8") as f:
    json.dump({"v": 1, "generated": int(time.time()), "asof": now.timestamp(), "rows": [row_json(m) for m in results + near]}, f, separators=(",", ":"))  # asof: the scan's clock, which the countdowns and ages in the HTML are measured from
if not ON_GITHUB:
    subprocess.run(["view", os.path.abspath(HTML_FILE)], check=False)
