import concurrent.futures as cf, gzip, html, json, os, re, subprocess, sys, threading, time
import urllib.error as ue
from collections import Counter
import urllib.parse as up, urllib.request as ur
from datetime import datetime, timedelta, timezone

DAYS_AHEAD, MIN_PROFIT, HTML_FILE = 30, 50, os.environ.get("HTML_FILE", "watchlist.html")
ON_GITHUB = bool(os.environ.get("GITHUB_ACTIONS"))
LIQ_BAND = 0.05  # only used to skip quotes with a wide spread
PRICE_CAP = 0.99  # never walk the book past this price per contract
PLANS = (200, 300, 400)  # daily profit lines: each plan spreads its target over up to target / MIN_PROFIT positions (fewer, and bigger, if the day has fewer rows)
DEPTH_MARGIN = 0.25  # books move between scans, so count only this much less than the posted size at every price level
SPARE_WINS = (50, 100, 200)  # rows beyond every plan show the stake for each of these wins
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
MIN_MARKET_OI = 10_000  # hide markets whose whole-market open interest ($) is below this
# Only sports and short-cycle markets are excluded
SPORTS = {"sports","esports"}
SHORT_TAGS = {"15m","1h","daily","daily-close","up-or-down","recurring"}
SHORT_SUFFIX = ("-15m","-1h","-1d","-hourly","-daily")

BASE = "https://gateway.polymarket.us/v1"
HEADERS = {"User-Agent": "polymarket-us-scanner/1.0", "Accept-Encoding": "gzip"}
FULL = "--full" in sys.argv  # download every event, to check the date filter isn't losing anything
now = datetime.now(timezone.utc)
cutoff = now + timedelta(days=DAYS_AHEAD)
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
        if cat in SPORTS or (tags & SPORTS): drop["sports"] += 1; continue
        if ser.endswith(SHORT_SUFFIX) or (tags & SHORT_TAGS): drop["short cycle"] += 1; continue
        # market.endDate can be padded weeks past the event (Voice S30: Dec 29 vs Dec 15 UTC)
        ends = [d for d in (parse_dt(m.get("endDate")), parse_dt(ev.get("endDate"))) if d and d >= now]
        if not ends: drop["no future endDate"] += 1; continue
        end_dt = min(ends)
        if end_dt > cutoff: drop["endDate beyond window"] += 1; continue
        own = own_deadline(m)
        if own and own > cutoff: drop["this outcome's own date beyond window"] += 1; continue
        base_q = m.get("question") or m.get("title") or ev.get("title") or slug
        opt = get_outcome(m, ev.get("title"), base_q)
        qb, qa = num(m.get("bestBidQuote")), num(m.get("bestAskQuote"))
        if qb or qa:
            if not (qb and qa): drop["one-sided quote"] += 1; continue
            # a spread over 10c leaves nothing within 5c of the midpoint (2c slack for quote lag)
            if qa - qb > LIQ_BAND * 2 + 0.02: drop["spread too wide"] += 1; continue
            mid = (qa + qb) / 2
            if not (0.005 <= mid <= 0.27 or 0.73 <= mid <= 0.995): drop["quote outside bands"] += 1; continue
        dates = {"market.endDate": m.get("endDate"), "event.endDate": ev.get("endDate"), "event.eventDate": ev.get("eventDate"), "event.startTime": ev.get("startTime")}
        candidates.append({"ev":ev.get("title") or base_q,"slug":slug,"eslug":eslug,"q":base_q,"opt":opt,"tag":f"{cat} - {sub}" if sub else (cat or "general"),"end_dt":end_dt,"v24":num(m.get("volume24hr")),"vtot":num(m.get("volume")),"oi":0.0,"fee":num(m.get("feeCoefficient")),"kind":flag_kind(m, ev),"dates":{k:v for k,v in dates.items() if v}})
        raw[slug] = {"event":{k:v for k,v in ev.items() if k not in ("markets","description")},"market":{k:v for k,v in m.items() if k != "description"}}

shortlist = candidates  # check every one; a cap would silently cut markets off
print(f"Candidates: {len(candidates)} | dropped: {dict(drop)}", flush=True)

def norm_px(v):
    p = num(v)
    return p if 0 < p < 1 else None

def parse_levels(lvls):
    return [(p, q) for x in (lvls or []) for p, q in [(norm_px(x.get("px")), num(x.get("qty")))] if p and q > 0]

book_drop = Counter()

def check_book(it):
    try:
        resp = get_json(f"{BASE}/markets/{up.quote(it['slug'])}/book", timeout=8)
        md = resp.get("marketData") or resp
        raw[it["slug"]]["book"] = md
        st = md.get("stats") or {}
        if md.get("state") not in (None, "MARKET_STATE_OPEN"): book_drop["not open"] += 1; return None
        bids, asks = sorted(parse_levels(md.get("bids")), reverse=True), sorted(parse_levels(md.get("offers")))
        if not bids or not asks: book_drop["one-sided/empty"] += 1; return None
        bb, ba = bids[0][0], asks[0][0]
        lp = norm_px(st.get("lastTradePx"))
        prob = lp if ((ba - bb) > 0.10 and lp is not None and bb <= lp <= ba) else (bb + ba) / 2.0
        if not (0.01 <= prob <= 0.25 or 0.75 <= prob <= 0.99): book_drop["price outside bands"] += 1; return None
        # Yes favorite: buy Yes from the offers. Longshot: buy No against the Yes bids at (1 - bid).
        side, mid = ("YES" if prob >= 0.5 else "NO"), (bb + ba) / 2
        book = asks if side == "YES" else bids
        # Buy side of the book, cheapest first, never paying more than PRICE_CAP per contract (the top of the 75-99% band).
        fee = it.get("fee") or TAKER_FEE
        ladder = sorted((px, q * (1 - DEPTH_MARGIN), fee) for px, q in ((p if side == "YES" else 1 - p, q) for p, q in book) if px <= PRICE_CAP + 1e-9)
        s_lo, p_lo, n_lo = walk_ladder(ladder, MIN_PROFIT)
        if p_lo < MIN_PROFIT - 1e-6: book_drop["profit under floor"] += 1; return None  # book can't make the minimum by PRICE_CAP
        vtot = max(it["vtot"], num(st.get("sharesTraded")))
        if it["v24"] + vtot <= 0: book_drop["never traded"] += 1; return None
        cap_profit = walk_ladder(ladder, float("inf"))[1]  # the most this outcome's book can pay
        it.update({"side":side,"ladder":ladder,"best_usd":s_lo,"best_cost":s_lo / n_lo,"cap_profit":cap_profit,"prob":prob,"bid":bb,"ask":ba,"oi":num(st.get("openInterest")),"last_trade":parse_dt(st.get("lastTradeSetTime")),"traded_qty":num(st.get("sharesTraded")),"vtot":vtot})
        return it
    except Exception as e:
        book_drop[f"ERROR {type(e).__name__} {getattr(e, 'code', '')}".strip()] += 1
        return None

print(f"Checking {len(shortlist)} books...", flush=True)
with cf.ThreadPoolExecutor(max_workers=16) as pool:
    results = [r for r in pool.map(check_book, shortlist) if r] if shortlist else []

# days stay in date order; within a day, highest return first (lower cost = higher return)
results.sort(key=lambda x: (x["end_dt"].astimezone().date(), x["best_cost"], x["end_dt"], -x["cap_profit"]))
print(f"Found {len(results)} markets within {DAYS_AHEAD} days. Book drops: {dict(book_drop)} | total {time.monotonic() - started:.0f}s", flush=True)
# Money in play = open interest: contracts bought and still outstanding, $1 each (resting orders don't count).
# Per outcome from its book; per market (event) by adding up every live outcome of the event.
oi_of = {r["slug"]: r["oi"] for r in results}
shown_ev = {r["eslug"] for r in results}
siblings = {e["slug"]: [m["slug"] for m in e.get("markets") or [] if m.get("slug") and not (m.get("closed") or m.get("hidden") or m.get("active") is False)] for e in events if e.get("slug") in shown_ev}
def fetch_oi(slug):
    try:
        resp = get_json(f"{BASE}/markets/{up.quote(slug)}/book", timeout=8)
        return slug, num(((resp.get("marketData") or resp).get("stats") or {}).get("openInterest"))
    except Exception:
        return slug, None
with cf.ThreadPoolExecutor(max_workers=16) as pool:
    oi_of.update(pool.map(fetch_oi, sorted({x for v in siblings.values() for x in v} - oi_of.keys())))
for r in results:
    sl = siblings.get(r["eslug"]) or [r["slug"]]
    vals = [oi_of.get(x) for x in sl]
    r["ev_oi"], r["ev_n"] = (sum(vals) if None not in vals else None), len(sl)
    r["mkt_oi"] = r["ev_oi"] if r["ev_n"] > 1 and r["ev_oi"] is not None else r["oi"]  # M: whole market (a lone outcome is its own market)
n_before = len(results)
# keep a row when M is big enough, or when the sibling lookups failed and M is unknown
results = [r for r in results if r["mkt_oi"] >= MIN_MARKET_OI or (r["ev_n"] > 1 and r["ev_oi"] is None)]
print(f"Market open interest under ${MIN_MARKET_OI:,}: hid {n_before - len(results)} of {n_before}", flush=True)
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

def gain(px):
    # profit as a share of money put in (px includes the taker fee), if the bet wins
    g = (1 - px) / px * 100
    return f"{g:.1f}%"

days = {}
for m in results:
    days.setdefault(m["end_dt"].astimezone().date(), []).append(m)

def day_header(day, rows):
    times = {clock(r["end_dt"].astimezone()) for r in rows}
    first = min(r["end_dt"] for r in rows)
    label = first.astimezone().strftime("%a %b ") + str(day.day)
    if day == now.astimezone().date():
        label = "Tonight" if first.astimezone().hour >= 17 else "Today"
    label, countdown = label.upper(), ""
    if len(times) == 1:
        today = day == now.astimezone().date()
        label += (" " if today else " · ") + times.pop()
        if today:
            mins = max(0, int((first - now).total_seconds() // 60))
            countdown = f" · {mins // 60}h" if mins >= 60 else f" · {mins}m"
    return label + countdown

# Link for the Yes/No tag and numbers: the event page with one outcome picked. Change here if it lands wrong.
OUTCOME_URL = "https://polymarket.us/event/{event}?marketSlug={market}"

def ago(t):
    # time since the outcome's last trade
    if not t: return "?"
    sec = max(0, (now - t).total_seconds())
    return f"{int(sec // 60)}m" if sec < 3600 else (f"{int(sec // 3600)}h" if sec < 86400 else f"{int(sec // 86400)}d")

def row_html(m, mixed, lines):
    ev = m["ev"]
    out = m["opt"] or (m["q"] if m["q"] != ev else "")
    tail = f"<span class='out'> - {html.escape(out)}</span>" if out and out.lower() not in ev.lower() else ""
    # show a per-row end time only when the day's markets end at different times
    when = f"<small>{clock(m['end_dt'].astimezone())[:-1].replace(' ', '').lower()}</small>" if mixed else ""
    event_url = f"https://polymarket.us/event/{up.quote(m['eslug'])}"
    outcome_url = OUTCOME_URL.format(event=up.quote(m['eslug']), market=up.quote(m['slug']))
    left = (f"<span class='{'warn' if m['ev_oi'] > 100_000 else ''}'>M:{fmt_usd(m['ev_oi'])}</span> | " if m["ev_n"] > 1 and m["ev_oi"] is not None else "") + f"<span>O:{fmt_usd(m['oi'])}</span>"
    turn = m["traded_qty"] / m["oi"] if m["oi"] else None  # turnover: contracts ever traded in this outcome / contracts outstanding (like for like)
    slow = turn is None or round(turn) < 10  # yellow when turnover is under 10x (or unknown)
    turn = "n/a" if turn is None else ("<1x" if turn < 1 else f"{turn:.0f}x")
    play = f"<span class='l'>{left}</span><span class='r'>{ago(m['last_trade'])} | <span class='{'warn' if slow else ''}'>(T:{html.escape(turn)})</span></span>"
    ln = "".join(f"<div class='ln c{c}'><span>{fmt_usd(stake)}</span><span>{fmt_usd(win)}</span></div>" for c, stake, win in lines)
    chip = {"n": "<span class='chip n'>NARROWS</span>", "d": "<span class='chip d'>BY DATE</span>"}.get(m.get("kind"), "")
    ref = "".join(f"<span>{fmt_usd(win)}: <b>{fmt_usd(stake)}</b></span>" for stake, win in ref_wins(m, lines))
    strip = f"<div class='strip'>{ref}</div>" if ref else ""
    return (f"<div class='rw'><div class='row{'' if lines else ' spare'}'><a class='title' href='{event_url}'><div><div>{html.escape(ev)}{tail} <span class='cat'>{html.escape(m['tag'].upper())}</span>{chip}</div><div class='oi'>{play}</div></div></a>"
            f"<a class='pick' href='{html.escape(outcome_url)}'>"
            f"<div class='b2'><div class='rc'><span class='rt'>{gain(m['best_cost'])}</span><div class='side'><span class='{m['side'].lower()}'>{m['side']}</span>{when}</div></div>"
            f"{f'<div class=pl>{ln}</div>' if ln else ''}</div></a></div>{strip}</div>")

def split_profit(caps, total):
    """Share total profit equally over rows, but no row beyond what its book supports; the rest goes to the others. None if the books can't cover it."""
    if sum(caps) < total - 1e-6: return None
    alloc, remaining, left = [0.0] * len(caps), total, len(caps)
    for i in sorted(range(len(caps)), key=lambda i: caps[i]):
        alloc[i] = min(caps[i], remaining / left); remaining -= alloc[i]; left -= 1
    return alloc

def plan_day(rows):
    """For a day's rows (highest return first): the lines each row shows [(class, stake, win)], and the bars [(after row, class, text, total)].
    Class 1-3 = the PLANS in order; 4 = books can't reach the plan (yellow, shows the most they can do). A row outside every plan has no lines."""
    m, lines, bars, used = len(rows), [[] for _ in rows], [], 0
    for k, T in enumerate(PLANS, 1):
        full = int(T // MIN_PROFIT)  # positions at MIN_PROFIT each
        n = min(m, full)
        alloc = split_profit([r["cap_profit"] for r in rows[:n]], T)
        if alloc is None:
            fills = [walk_ladder(r["ladder"], float("inf")) for r in rows]
            for i, (stake, prof, _) in enumerate(fills): lines[i].append((4, stake, prof))
            bars.append((m - 1, 4, f"${T} line · books top out at {fmt_usd(sum(f[1] for f in fills))}", f"${sum(f[0] for f in fills):,.0f} in"))
            used = m
            break
        stakes = [walk_ladder(rows[i]["ladder"], w)[0] for i, w in enumerate(alloc)]
        for i, w in enumerate(alloc): lines[i].append((k, stakes[i], w))
        each = ""
        if n < full:
            groups = {}
            for w in alloc: groups[round(w)] = groups.get(round(w), 0) + 1
            if len(groups) == 1: each = f" · ${max(groups):,} each"
            elif len(groups) == 2: each = " · " + " + ".join(f"{c} × ${w:,}" for w, c in sorted(groups.items(), reverse=True))  # a thin book caps one row below the rest
            else: each = f" · ${max(groups):,} down to ${min(groups):,}"
        bars.append((n - 1, k, f"${T} line · {n} position{'s' if n != 1 else ''}{each}", f"${sum(stakes):,.0f} in"))
        used = max(used, n)
    return lines, bars

def ref_wins(m, lines):
    """What it costs to win $50 / $100 / $200 on this row, as far as its book goes, leaving out any win the row's plan lines already show."""
    have = {round(w) for _, _, w in lines}
    return [(walk_ladder(m["ladder"], w)[0], w) for w in SPARE_WINS if round(w) not in have and w <= m["cap_profit"] + 1e-6]

body = []
for day, rows in days.items():
    mixed = len({clock(r["end_dt"].astimezone()) for r in rows}) > 1
    body.append(f"<h2>{day_header(day, rows)}</h2>")
    lines, bars = plan_day(rows)
    for i, m in enumerate(rows):
        body.append(row_html(m, mixed, lines[i]))
        body.extend(f"<div class='cut k{c}'><span>{html.escape(left)}</span><span>{right}</span></div>" for after, c, left, right in bars if after == i)
if not body:
    body = [f"<p>No markets matched ${MIN_PROFIT} of profit by {PRICE_CAP*100:.0f}c in 1-25% or 75-99% over {DAYS_AHEAD} days.</p>"]

css = """
body{margin:0;background:#0b0f19;color:#f1f5f9;font-family:-apple-system,system-ui,sans-serif;font-variant-numeric:tabular-nums}
.wrap{max-width:540px;margin:auto}
header{display:flex;align-items:flex-end;gap:6px;padding:14px 10px 8px}
h1{margin:0;font-size:18px}
.stamp{flex:1;font-size:11px;color:#94a3b8;margin-left:2px}
.cols{width:142px;display:flex;justify-content:space-between;box-sizing:border-box;padding-left:14px;font-size:10px;font-weight:700;color:#94a3b8}
h2{margin:0;height:26px;line-height:26px;padding:0 10px;background:#3f6699;font-size:11px;color:#0b1220}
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
.rc{display:flex;flex-direction:column;align-items:center;gap:3px}
.side{width:30px;flex:none;text-align:center;font-size:10px;font-weight:700}
.rc .side{width:auto;min-width:30px}
.strip{display:flex;justify-content:flex-end;gap:12px;padding:0 14px 6px 10px;margin-top:-2px;font-size:11px;font-weight:700;color:#64748b}
.strip b{color:#7b8aa3}
.chip{display:inline-block;font-size:9px;font-weight:800;letter-spacing:.4px;padding:1px 5px;border-radius:4px;margin-left:5px;vertical-align:1px}
.chip.n{color:#fb923c;background:#3a2410}
.chip.d{color:#f472b6;background:#3b1530}
.side span{display:block;border-radius:4px;padding:2px 0}
.side small{display:block;font-size:9px;font-weight:400;color:#94a3b8;margin-top:2px;white-space:nowrap}
.yes{background:#172b4d;color:#93c5fd}
.no{background:#43161c;color:#fca5a5}
.b2{flex:none;display:flex;align-items:center;gap:10px;box-sizing:border-box;padding:3px 8px 3px 9px;border-radius:7px;background:#131a2a;font-weight:700}
.rt{font-size:17px;color:#f1f5f9;min-width:38px}
.pl{display:flex;flex-direction:column;gap:1px}
.ln{display:flex;justify-content:space-between;gap:9px;font-size:13px;line-height:17px;min-width:84px}
.ln.c1 span{color:#bef264}.ln.c2 span{color:#22c55e}.ln.c3 span{color:#14b8a6}.ln.c4 span{color:#facc15}
.row.spare .rt{color:#94a3b8}
.cut{height:22px;line-height:22px;padding:0 10px;font-size:10.5px;font-weight:700;border-bottom:1px solid #1e293b;display:flex;justify-content:space-between}
.cut.k1{background:#26300f;color:#bef264}.cut.k1 span:last-child{color:#d9f99d}
.cut.k2{background:#0f2d1b;color:#22c55e}.cut.k2 span:last-child{color:#6ee7a0}
.cut.k3{background:#0b2a29;color:#14b8a6}.cut.k3 span:last-child{color:#5eead4}
.cut.k4{background:#2b2508;color:#facc15}.cut.k4 span:last-child{color:#fde047}
"""
# reload every 2 minutes, and on returning to the tab; the timestamp in the URL dodges the cached copy
reload_js = ("<script>const born=Date.now(),go=()=>location.replace(location.pathname+'?t='+Date.now());"
             "setInterval(go,120000);document.addEventListener('visibilitychange',()=>{if(!document.hidden&&Date.now()-born>60000)go()})</script>"
             if ON_GITHUB else "")
page = (f"<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><style>{css}</style></head><body><div class='wrap'>"
        f"<header><h1>{len(results)} markets</h1><span class='stamp'>{clock(now.astimezone())}</span></header>"
        f"{''.join(body)}</div>{reload_js}</body></html>")

with open(HTML_FILE, "w", encoding="utf-8") as f: f.write(page)
if not ON_GITHUB:
    subprocess.run(["view", os.path.abspath(HTML_FILE)], check=False)
