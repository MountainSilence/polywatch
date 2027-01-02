"""Checks the held-positions feature on the mock page (no network): python3 dev/mock_scan.py first (TZ=America/Los_Angeles).
Relay responses are faked with Playwright routes. Verifies: no token -> nothing shown; token -> bar, list, inline %; shares sum to ~100;
opposite side is orange; stale/failing relay hides everything; the token is sent as a bearer header only to the relay.
Usage: python3 dev/held_test.py [--shot PATH]"""
import urllib.parse, json, os, re, sys
from playwright.sync_api import sync_playwright
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import make_fixtures as mf   # expect(): the row summary the relay serves, built from the scan's own Python

HERE = os.path.dirname(os.path.abspath(__file__)); OUT = os.path.join(HERE, "out")
PAGE = os.path.join(OUT, "watchlist.html"); BOOKS = json.load(open(os.path.join(OUT, "books.json")))
from pwsite import route_site, SITE
RELAY = "https://polywatch-relay-production.up.railway.app"; TOKEN = "t" * 30
shot = sys.argv[sys.argv.index("--shot") + 1] if "--shot" in sys.argv else None


ROWMETA = {r["slug"]: (r["side"], float(r["fee"])) for r in json.load(open(os.path.join(OUT, "rows.json")))["rows"]}


def rows_body(at, scope="full", skip=()):
    """What the relay's /rows sends for the mock books: a summary per slug (lines only where the scan's side and fee are known)."""
    import time
    rows = {}
    for k, v in dict(BOOKS, **{"off-page": BOOKS["m1"]}).items():
        if k in skip: continue
        md = v.get("marketData", v); side, fee = ROWMETA.get(k, (None, None))
        e = {"at": at, "s": mf.expect(md, side, fee)}
        if side: e["m"] = [side, fee]
        rows[k] = e
    return {"asOf": int(time.time()), "staleAfter": 90, "scope": scope, "tiers": mf.TIERS, "rows": rows}


def payload(age=0, extra=False):
    import time
    VAL = {"m4": 21.0, "m3": 5.0, "off-page": 480.0}  # API cashValue; m2 has none, so the page falls back to contracts x current odds
    P = {"m4": ("YES", 20, 4.3, "Top Netflix Movie This Week", "Movie A"), "m3": ("NO", 30, 10.0, "Oracle Q2 FY2027 Remaining Performance Obligations (RPO)?", "Above $717.5 Billion"),
         "m2": ("YES", 10, 2.0, "The Voice S30 Winner", "Connor Closs"), "off-page": ("YES", 500, 90.0, "Fed holds rates in January", "")}
    EV = {"off-page": "fed-event", "m4": "ev m4"}  # the event slug the relay sends: m4 and off-page have one; m3 and m2 don't (m3/m2 are on the page, so their row's own link is used)
    now = int(time.time()); END = {"off-page": OFF_END["off-page"]}  # the relay's end time (epoch s); on-page rows use the scan's own, so the relay's is ignored there
    if extra:  # two off-page positions that end on the same (local) day, far after everything on the page: the less money in goes first
        base = int(time.mktime(time.localtime(now + 60 * 86400)[:3] + (12, 0, 0, 0, 0, -1)))
        P.update({"off-a": ("YES", 60, 50.0, "Alpha market", ""), "off-b": ("YES", 20, 8.0, "Beta market", ""), "off-c": ("YES", 400, 10.0, "Gamma market", "")})
        END.update({"off-a": base, "off-b": base, "off-c": base - 3600})  # a and b end at the same time: the one that wins less goes first (a wins $10 on $50 in, b wins $12 on $8 in); c ends an hour earlier but wins the most, and still goes first
    M = {"off-page": [412000.0, 38.2], "off-a": None, "off-b": [3100.0, 6.0]}  # whole-market open interest and turnover from the relay; None = no total yet; absent = an older relay
    return {"asOf": now - age, "balance": {"buyingPower": 1240.0, "currentBalance": 1300.0}, "positions": {k: dict({"side": s, "qty": q, "cost": c, "title": t, "outcome": o}, **({"value": VAL[k]} if k in VAL else {}), **({"end": END[k]} if k in END else {}), **({"event": EV[k]} if k in EV else {}), **({"m": M[k]} if k in M else {})) for k, (s, q, c, t, o) in P.items()}}


def run(br, mode, token=TOKEN, query="", https=False):
    seen = {}
    def relay(route):
        req = route.request
        h = {"access-control-allow-origin": "*", "access-control-allow-headers": "authorization"}
        if req.method == "OPTIONS": return route.fulfill(status=204, headers=h)
        if req.url.split("?")[0].endswith("/rows"):
            seen.setdefault("books_auth", req.headers.get("authorization"))
            if mode not in ("books", "books-stale", "books-partial", "books-public"): return route.fulfill(status=404, headers=h, body="")  # an older relay without /rows
            import time
            at = int(time.time()) - (1000 if mode == "books-stale" else 0)
            body = rows_body(at, "public" if mode == "books-public" else "full", skip=("m2",) if mode == "books-partial" else ())  # the relay also carries held markets that are not on the page
            return route.fulfill(status=200, headers=h, content_type="application/json", body=json.dumps(body))
        if req.url.split("?")[0].endswith("/rowlist"): return route.fulfill(status=404, headers=h, body="")  # the row list, not positions: answer none so the page draws the scan's rows.json
        seen["auth"] = req.headers.get("authorization")
        if mode == "503": return route.fulfill(status=503, headers=h, content_type="application/json", body='{"error":"stale"}')
        route.fulfill(status=200, headers=h, content_type="application/json", body=json.dumps(payload(900 if mode == "old" else 0, mode == "sort")))
    def book(route):
        u = route.request.url
        slug = u.split("/")[-2]
        seen.setdefault("gw", []).append(slug)
        if slug not in BOOKS: return route.fulfill(status=404, headers={"access-control-allow-origin": "*"}, body="")
        route.fulfill(status=200, content_type="application/json", headers={"access-control-allow-origin": "*"}, body=json.dumps(BOOKS[slug]))
    ctx = br.new_context(viewport={"width": 430, "height": 900}, device_scale_factor=2)
    if token: ctx.add_init_script("try{localStorage.setItem('pw_tok','%s')}catch(e){}" % token)
    pg = ctx.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.route(RELAY + "/**", relay); pg.route("https://gateway.polymarket.us/**", book)
    route_site(pg); pg.goto(SITE + query)  # always the https origin: localStorage persists there and the page fetches rows.json (file:// can do neither)
    pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000); pg.wait_for_timeout(600)
    return ctx, pg, seen, errs


import re, time
def kf(v): return f"${v/1000:.1f}K" if v >= 1000 else "$" + format(int(v + .5), ",")  # the list's short form
WIN = {"m4": 15.7, "m3": 20.0, "m2": 8.0, "off-page": 410.0, "off-a": 10.0, "off-b": 12.0, "off-c": 390.0}  # contracts - cost: what each position wins
NAMES = {"Top Ne": "m4", "Oracle": "m3", "The Vo": "m2", "Fed ho": "off-page", "Alpha ": "off-a", "Beta m": "off-b", "Gamma ": "off-c"}
OFF_END = {"off-page": int(time.time()) + 5400}  # relay end times of the off-page positions, as the fake relay sends them (the sort scenario adds two)
def lab(e, ago=0):
    """A divider's clock time and time left, both of the group time (:59 snapped forward), rounded down like the rows' bars."""
    now = time.time() - ago; g = (e // 60 + (1 if time.localtime(e).tm_min == 59 else 0)) * 60; t = time.localtime(g); m = int((g - now) // 60)
    span = "ended" if e <= now else "<1m" if m < 1 else f"{m}m" if m < 60 else f"{m // 60}h" if m < 2880 else f"{m // 1440}d"
    return f"{t.tm_hour % 12 or 12}:{t.tm_min:02d} {'AM' if t.tm_hour < 12 else 'PM'}", span
def order_check(pg, what):
    """The held list is ordered by end time (to the minute, :59 snapped forward; soonest first), then least money to win; each name ends with its time left."""
    rows = pg.evaluate("()=>[...document.querySelectorAll('.hv2 .hr')].map(r=>({name:r.querySelector('.nm').textContent}))")
    page_e = pg.evaluate("()=>Object.fromEntries([...document.querySelectorAll('.rw[data-s]')].map(r=>[r.dataset.s,+r.dataset.e]))")
    got = [next(v for k, v in NAMES.items() if r["name"].startswith(k)) for r in rows]
    end = {k: page_e.get(k) or OFF_END.get(k) for k in got}
    gk = lambda e: e // 60 + (1 if time.localtime(e).tm_min == 59 else 0)
    want = sorted(got, key=lambda k: (gk(end[k]), WIN[k]))
    check(f"{what}: sorted by end time, then least money to win (risk is not a sort key)", got == want, (got, want))
    pg.evaluate("()=>{document.querySelector('details.hd2').open=true}")  # a closed list has no layout to measure
    seq = pg.evaluate("()=>[...document.querySelectorAll('.hv2 > .hr, .hv2 > .dv')].map(r=>r.classList.contains('dv')?{dv:[...r.children].map(x=>x.textContent),l:r.firstChild.getBoundingClientRect().left,r:r.lastChild.getBoundingClientRect().right,h:r.offsetHeight,cols:new Set([...r.children].map(x=>getComputedStyle(x).color)).size}:{name:r.querySelector('.nm').textContent})")
    def day(e):
        t = time.localtime(e + (60 if time.localtime(e).tm_min == 59 else 0)); n = time.localtime()
        return "TODAY" if (t.tm_year, t.tm_yday) == (n.tm_year, n.tm_yday) else f"{time.strftime('%a %b', t).upper()} {t.tm_mday}"
    atrisk = {next(v for k, v in NAMES.items() if n.startswith(k)) for n in pg.evaluate("()=>[...document.querySelectorAll('.hv2 .hr.risk .nm')].map(e=>e.textContent)")}
    def seq_at(ago):
        out, prev = [], None
        for k in got:
            if gk(end[k]) != prev:
                clock, span = lab(end[k], ago); total = kf(sum(payload(extra=True)["positions"][x]["qty"] for x in got if gk(end[x]) == gk(end[k]) and x not in atrisk))
                lost = sum(payload(extra=True)["positions"][x]["cost"] for x in got if gk(end[x]) == gk(end[k]) and x in atrisk)
                out.append([f"{day(end[k])} \u00b7 {clock}", (f"\u2212{kf(lost)} \u00b7 " if lost else "") + f"{total} \u00b7 {span}"]); prev = gk(end[k])
            out.append(k)
        return out
    got_seq = [x["dv"] if "dv" in x else next(v for k, v in NAMES.items() if x["name"].startswith(k)) for x in seq]
    check(f"{what}: one bar before each end time: the day and clock time, then at-risk money, the payout of the rest and time left", got_seq in (seq_at(0), seq_at(20)), (got_seq, seq_at(0)))  # the list is redrawn at least every 15 s, so a label may lag a minute that just turned
    dvs = [x for x in seq if "dv" in x]
    check(f"{what}: bars run edge to edge at the old height, the total in the win color", all(x["l"] == 10 and x["r"] == 420 and x["h"] == 18 and x["cols"] <= 3 for x in dvs), dvs)
    pg.evaluate("()=>{document.querySelector('details.hd2').open=false}")

ok = True
def check(name, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, extra if not cond else "")

with sync_playwright() as p:
    br = p.chromium.launch()
    ctx, pg, seen, errs = run(br, "ok", token=""); check("no token: no bar, no markers, no request", pg.locator("#held").inner_text() == "" and pg.locator(".mine, .own").count() == 0 and "auth" not in seen); ctx.close()
    ctx, pg, seen, errs = run(br, "ok")
    check("bearer header sent", seen.get("auth") == "Bearer " + TOKEN)
    sm = pg.locator("details.hd2 summary").inner_text(); check("summary: count, cash, at-risk status; no invested/win", "4 held" in sm and "$1,240 cash" in sm and "at risk" in sm and " in" not in sm.replace("held", "") and "win $" not in sm, sm)
    import re as _re
    pvm = _re.search(r"\$([\d,]+) value", sm); pvn = int(pvm.group(1).replace(",", "")) if pvm else None
    check("summary: portfolio value (positions now + cash) sits left of cash", pvn is not None and abs(pvn - (21 + 5 + 480 + 1.15 + 1240)) <= 3 and sm.index("value") < sm.index("cash"), sm)
    own = pg.evaluate("()=>[...document.querySelectorAll('.rw[data-s]')].map(r=>{const m=r.querySelector('.mine');return {s:r.dataset.s,own:r.classList.contains('own'),t:m&&m.textContent,opp:!!m&&m.classList.contains('opp'),tri:!!m&&!!m.querySelector('.tri svg'),side:r.dataset.side,bg:getComputedStyle(r).backgroundColor,gap:m&&Math.round(r.querySelector('.title').getBoundingClientRect().right-m.getBoundingClientRect().right)}})")
    P = payload()["positions"]; usd = lambda v: "$" + format(int(v + .5), ",")
    mine = [r for r in own if r["own"]]
    check("the 3 on-page rows we own are tinted, no others", sorted(r["s"] for r in mine) == ["m2", "m3", "m4"] and all(r["bg"] == "rgb(21, 35, 27)" for r in mine) and all(r["t"] is None for r in own if not r["own"]), own)
    want = lambda r, p: re.fullmatch(("%s " % p["side"] if r["opp"] else "") + "(\\([+\u2212\u00b1]\\d+\\)\\|)?" + re.escape(usd(p["cost"]) + "|" + usd(p["qty"] - p["cost"])), r["t"])
    check("owned rows: (change) | dollars in | dollars to win", all(want(r, P[r["s"]]) for r in mine), mine)
    check("owned rows: the amounts end at one right edge", len({r["gap"] for r in mine}) == 1, mine)
    check("the other side is orange with our side in front, our own side is not; no triangle", all(r["opp"] == (P[r["s"]]["side"] != r["side"]) and not r["tri"] for r in mine) and any(r["opp"] for r in mine), mine)
    check("no triangle on the positions themselves", pg.locator(".hv2 .tri").count() == 0)
    check("the at-risk count has the drawn triangle", pg.locator(".hd2 .rk .tri svg").count() == 1)
    rows = pg.evaluate("()=>[...document.querySelectorAll('.hv2 .hr')].map(r=>({od:r.querySelector('.od span').textContent,dl:(r.querySelector('.dl')||{}).textContent||'',name:r.querySelector('.nm').textContent,glued:[...r.querySelectorAll('.nm .tg')].every(t=>t.parentElement.classList.contains('nw')),sh:r.querySelector('.sh').textContent}))")
    hm = pg.evaluate("()=>[...document.querySelectorAll('.hv2 .hr')].map(r=>{const h=r.querySelector('.hm'),m=h&&h.firstChild;return [r.querySelector('.nm').textContent.slice(0,6),h&&h.textContent,m&&m.className]})")
    hm = {NAMES[a]: (t, c) for a, t, c in hm}
    onrow = pg.evaluate("()=>Object.fromEntries([...document.querySelectorAll('.rw[data-s]')].map(r=>[r.dataset.s,[...r.querySelectorAll('.oi .l > span')].map(x=>x.textContent).join(' ')]))")
    check("M on held positions: the row's own figure when it is on the page", all(hm[k][0] == onrow[k] for k in ("m4", "m3", "m2")), (hm, onrow))
    check("M on held positions: the relay's figure off the page, purple over $100K", hm["off-page"] == ("M:$412K (38x)", "good"), hm)
    check("4 list rows, off-page one included", len(rows) == 4 and any("Fed holds rates in January" in r["name"] for r in rows), rows)
    check("unknown odds shown as a dash", sum(r["od"] == "\u2013" for r in rows) == 1 and all(r["od"].isdigit() or r["od"] == "\u2013" for r in rows), rows)
    hrefs = pg.evaluate("()=>Object.fromEntries([...document.querySelectorAll('.hv2 .hr')].map(r=>[r.querySelector('.nm').textContent.slice(0,6),[r.tagName,r.getAttribute('href'),r.target,r.rel]]))")
    byname = {k: v for k, v in hrefs.items()}
    check("every position row is a link opening in a new tab", all(v[0] == "A" and v[1] and v[2] == "_blank" and "noopener" in v[3] for v in byname.values()) and len(byname) == 4, byname)
    check("a position with an event slug links to that event and market", byname["Fed ho"][1] == "https://polymarket.us/event/fed-event?marketSlug=off-page" and byname["Top Ne"][1] == "https://polymarket.us/event/ev%20m4?marketSlug=m4", byname)
    check("a position without one uses the link of the same row on the page", byname["The Vo"][1] == pg.evaluate("()=>document.querySelector('.rw[data-s=\"m2\"] a.pick').href") and byname["Oracle"][1] == pg.evaluate("()=>document.querySelector('.rw[data-s=\"m3\"] a.pick').href"), byname)
    tot = pg.evaluate("()=>{const t=document.querySelector('.hv2 .ht');return [t.tagName,t.getAttribute('href'),t.target,t.rel]}")
    check("the Total row is one link to the portfolio page", tot[0] == "A" and tot[1] == "https://polymarket.us/portfolio" and tot[2] == "_blank" and "noopener" in tot[3], tot)
    order_check(pg, "default order")
    check("at risk means held odds below 70%", pg.evaluate("()=>[...document.querySelectorAll('.hv2 .hr')].every(r=>{const o=parseInt(r.querySelector('.od span').textContent);return isNaN(o)||r.classList.contains('risk')===(o<70)})"))
    check("delta format (+X) / (-X)", all(__import__("re").fullmatch(r"\([+\u2212\u00b1]\d+\)", r["dl"]) for r in rows if r["od"] != "\u2013"), rows)
    check("chip glued to the last word", all(r["glued"] for r in rows))
    check("share sits under win, right-aligned, no separate column", pg.evaluate("()=>{const r=[...document.querySelectorAll('.hv2 .hr')];return r.length>0&&r.every(x=>x.querySelector('.wn .sh'))&&getComputedStyle(r[0]).gridTemplateColumns.split(' ').length===4&&document.querySelectorAll('.hv2 .hh2 span').length===4&&getComputedStyle(r[0].querySelector('.wn')).alignItems.endsWith('-end')}"))
    pv = pg.evaluate("()=>Object.fromEntries([...document.querySelectorAll('.hv2 .hr')].map(r=>[r.querySelector('.nm').textContent.slice(0,6),(r.querySelector('.iv small')||{}).textContent+'|'+((r.querySelector('.iv small')||{}).className)]))")
    check("present value under IN: API value, green when up, amber when down", pv.get("Top Ne") == "$21|up" and pv.get("Oracle") == "$5|dn", pv)
    check("present value falls back to contracts x odds when the API has none", pv.get("The Vo", "").startswith("$") and "undefined" not in pv.get("The Vo", ""), pv)
    check("total row shows summed present value", pg.locator(".hv2 .ht .iv small").count() == 1 and pg.locator(".hv2 .ht .iv small").text_content().startswith("$"), pg.locator(".hv2 .ht").text_content())
    check("totals row with 100%", pg.locator(".hv2 .ht").text_content().endswith("100%") and "Total" in pg.locator(".hv2 .ht").text_content(), pg.locator(".hv2 .ht").text_content())
    check("shares sum to ~100", abs(sum(float(x) for x in pg.evaluate("()=>[...document.querySelectorAll('.hv2 .hr .sh')].map(e=>e.textContent.replace('<1%','0.5').replace('%',''))")) - 100) <= 3)
    pg.locator("details.hd2 summary").click(); pg.wait_for_timeout(200)
    check("open state remembered", pg.evaluate("localStorage.getItem('pw_held_open')") == "1")
    if shot: pg.screenshot(path=shot, clip={"x": 0, "y": 0, "width": 430, "height": 760})
    check("no page errors", not errs, errs); ctx.close()
    # --- sort: by end time, then the least money to win; positions without an end time sort last ---
    import time as _t
    _now = int(_t.time()); _base = int(_t.mktime(_t.localtime(_now + 60 * 86400)[:3] + (12, 0, 0, 0, 0, -1)))
    OFF_END.update({"off-page": _now + 5400, "off-a": _base, "off-b": _base, "off-c": _base - 3600})
    ctx, pg, seen, errs = run(br, "sort")
    order_check(pg, "same-day tie-break")
    names = pg.evaluate("()=>[...document.querySelectorAll('.hv2 .hr .nm')].map(n=>n.textContent)")
    ix = lambda p: next(i for i, n in enumerate(names) if n.startswith(p))
    check("time comes first: Gamma (ends an hour earlier, wins the most) is before Alpha and Beta", ix("Gamma") < ix("Alpha") and ix("Gamma") < ix("Beta"), names)
    check("same end time: Alpha (wins $10, $50 in) is before Beta (wins $12, $8 in)", ix("Alpha") < ix("Beta"), names)
    check("sort scenario: no page errors", not errs, errs); ctx.close()
    # --- books via the relay ---
    box = lambda pg: pg.evaluate("()=>[...document.querySelectorAll('.rw[data-s]')].map(r=>r.dataset.s+'|'+(r.querySelector('.pl')||{}).textContent).sort().join('~')")
    ctx, pg, seen, errs = run(br, "ok"); direct_state = box(pg); n_direct = len(seen["gw"]); live_direct = pg.locator("#live").inner_text()
    check("old relay without /rows: page falls back to direct fetches and says nothing about the relay", n_direct > 5 and "relay" not in live_direct, (n_direct, live_direct)); ctx.close()
    ctx, pg, seen, errs = run(br, "books")
    check("relay rows: bearer sent to /rows", seen.get("books_auth") == "Bearer " + TOKEN)
    check("relay rows: no gateway book requests at all", not seen.get("gw"), seen.get("gw"))
    check("relay rows: header says relay", "relay" in pg.locator("#live").inner_text() and "direct" not in pg.locator("#live").inner_text(), pg.locator("#live").inner_text())
    check("relay rows: rows and held list identical to direct fetching", box(pg) == direct_state and pg.locator(".hv2 .hr").count() == 4, (box(pg), direct_state))
    check("relay rows: no page errors", not errs, errs); ctx.close()
    ctx, pg, seen, errs = run(br, "books-stale")
    check("stale relay rows are ignored: every book fetched directly", len(seen.get("gw", [])) >= n_direct - 1 and "relay" not in pg.locator("#live").inner_text(), (len(seen.get("gw", [])), n_direct)); ctx.close()
    ctx, pg, seen, errs = run(br, "books-partial")
    check("one row missing from the relay: only that one is fetched directly", set(seen.get("gw", [])) == {"m2"} and "relay+direct" in pg.locator("#live").inner_text(), (seen.get("gw"), pg.locator("#live").inner_text())); ctx.close()
    ctx, pg, seen, errs = run(br, "books", token=""); check("no token: /rows never called", "books_auth" not in seen and len(seen.get("gw", [])) > 5); ctx.close()
    # --- the floor view: ?floor=10 shows $10/$20/$50 lines and lists a row when its book can pay $10; the choice is remembered ---
    lines = lambda pg: [tuple(x) for x in pg.evaluate("()=>[...document.querySelectorAll('.rw[data-s]:not(.dim) .ln')].map(l=>[l.className.replace('ln ',''),l.children[1].textContent])")]
    listed = lambda pg: pg.evaluate("()=>[...document.querySelectorAll('.rw[data-s]')].filter(r=>!r.closest('.wd')&&!r.classList.contains('dim')).map(r=>r.dataset.s).sort()")
    ctx, pg, seen, errs = run(br, "books"); l50, rows50 = lines(pg), listed(pg)
    check("floor 50 (default): the lines are $50 / $100 / $200", {w for c, w in l50 if c in ("c1", "c2", "c3")} <= {"$50", "$100", "$200"} and ("c1", "$50") in l50, l50[:6])
    fbt = lambda pg: pg.locator("#flb").inner_text()
    check("floor 50 (default): the header button reads $50 floor", fbt(pg) == "$50 floor ▾", fbt(pg)); ctx.close()
    ctx, pg, seen, errs = run(br, "books", query="?floor=10"); l10, rows10 = lines(pg), listed(pg)
    check("floor 10: the lines are $10 / $20 / $50", {w for c, w in l10 if c in ("c1", "c2", "c3")} <= {"$10", "$20", "$50"} and ("c1", "$10") in l10, l10[:6])
    check("floor 10: header button says so", fbt(pg) == "$10 floor ▾", fbt(pg))
    check("floor 10: every row listed at 50 is still listed, and rows paying $10-$49 join them", set(rows50) <= set(rows10), (rows50, rows10))
    ctx.close()
    ctx, pg, seen, errs = run(br, "books", query="?floor=10", https=True); pg.goto(SITE); pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000); pg.wait_for_timeout(800)
    check("floor 10 is remembered on this device (no parameter next time)", fbt(pg) == "$10 floor ▾" and ("c1", "$10") in lines(pg), (fbt(pg), lines(pg)[:4]))
    pg.goto(SITE + "?floor=50"); pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000); pg.wait_for_timeout(800)
    check("?floor=50 switches back to the default view", fbt(pg) == "$50 floor ▾" and ("c1", "$50") in lines(pg)); ctx.close()
    ctx, pg, seen, errs = run(br, "ok", query="?floor=10")
    check("floor 10 also works without the relay (direct fetching)", ("c1", "$10") in lines(pg) and fbt(pg) == "$10 floor ▾"); ctx.close()
    for fl, want in ((5, ("$5", "$10", "$20")), (20, ("$20", "$50", "$100")), (100, ("$100", "$200", "$500")), (200, ("$200", "$500", "$1.0K"))):
        ctx, pg, seen, errs = run(br, "books", query=f"?floor={fl}"); ls = lines(pg)
        check(f"floor {fl}: the lines are {' / '.join(want)} (three consecutive sizes), header says so", {w for c, w in ls if c in ("c1", "c2", "c3")} <= set(want) and ("c1", want[0]) in ls and fbt(pg) == f"${fl} floor ▾", (ls[:6], fbt(pg))); ctx.close()
    ctx, pg, seen, errs = run(br, "ok", query="?floor=5")
    check("floor 5 also works without the relay (direct fetching)", ("c1", "$5") in lines(pg)); ctx.close()
    # any number snaps to the nearest size (by ratio; below 5 -> 5, above 200 -> 200, ties go up); junk is ignored
    snaps = {"3": 5, "0.5": 5, "5": 5, "7": 5, "8": 10, "14": 10, "15": 20, "25": 20, "30": 20, "35": 50, "70": 50, "75": 100, "150": 200, "300": 200, "500": 200, "1000": 200, "99999": 200, "$20": 20, "20.4": 20,
             "0": 50, "-5": 50, "abc": 50, "": 50, "20abc": 50}
    for q, want in snaps.items():
        ctx, pg, seen, errs = run(br, "books", query="?floor=" + urllib.parse.quote(q)); ls = lines(pg)
        check(f"floor={q!r} {'snaps to' if q not in ('0', '-5', 'abc', '', '20abc') else 'is ignored, stays'} ${want}", fbt(pg) == f"${want} floor ▾" and ("c1", f"${want}") in ls and not errs, (fbt(pg), errs)); ctx.close()
    # the picker: tap the button, six chips, the current one is highlighted; picking one saves it and reloads in that view
    ctx, pg, seen, errs = run(br, "books", query="?floor=20", https=True)
    pg.locator("#flb").click(); chips = pg.evaluate("()=>[...document.querySelectorAll('#flsheet .c')].map(c=>[c.querySelector('b').textContent,c.querySelector('i').textContent,c.classList.contains('on')])")
    check("picker: six chips with their sizes, $20 highlighted", chips == [["$5", "5·10·20", False], ["$10", "10·20·50", False], ["$20", "20·50·100", True], ["$50", "50·100·200", False], ["$100", "100·200·500", False], ["$200", "200·500·1K", False]], chips)
    pg.locator("#flb").click(); check("picker: tapping the button again closes it", pg.locator("#flsheet").count() == 0)
    pg.locator("#flb").click(); pg.locator("#flsheet .c[data-f='100']").click()
    pg.wait_for_function("document.getElementById('flb') && document.getElementById('flb').textContent.startsWith('$100')", timeout=15000)
    pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000); pg.wait_for_timeout(800)
    check("picker: choosing $100 reloads in that view (lines $100 / $200 / $500), the old ?floor=20 is gone from the address", ("c1", "$100") in lines(pg) and "floor=" not in pg.url, (pg.url, lines(pg)[:4]))
    pg.goto(SITE); pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000)
    check("picker: the choice is remembered on this device", fbt(pg) == "$100 floor ▾", fbt(pg)); check("picker: no page errors", not errs, errs); ctx.close()
    # --- a public token: rows only, positions are never requested ---
    ctx, pg, seen, errs = run(br, "books-public")
    check("public token: rows come from the relay, /positions is never requested, nothing about positions is shown", "auth" not in seen and not seen.get("gw") and pg.locator("details.hd2").count() == 0 and pg.locator(".mine, .own").count() == 0 and "unavailable" not in pg.locator("#held").inner_text(), (seen.get("auth"), pg.locator("#held").inner_text()))
    check("public token: no page errors", not errs, errs); ctx.close()
    for mode in ("503", "old"):
        ctx, pg, seen, errs = run(br, mode); check(f"relay {mode}: everything hidden", pg.locator(".mine, .own").count() == 0 and pg.locator("details.hd2").count() == 0 and "unavailable" in pg.locator("#held").inner_text(), pg.locator("#held").inner_text()); ctx.close()
    br.close()
sys.exit(0 if ok else 1)
