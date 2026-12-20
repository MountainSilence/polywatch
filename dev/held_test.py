"""Checks the held-positions feature on the mock page (no network): python3 dev/mock_scan.py first (TZ=America/Los_Angeles).
Relay responses are faked with Playwright routes. Verifies: no token -> nothing shown; token -> bar, list, inline %; shares sum to ~100;
opposite side is orange; stale/failing relay hides everything; the token is sent as a bearer header only to the relay.
Usage: python3 dev/held_test.py [--shot PATH]"""
import json, os, sys
from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__)); OUT = os.path.join(HERE, "out")
PAGE = os.path.join(OUT, "watchlist.html"); BOOKS = json.load(open(os.path.join(OUT, "books.json")))
RELAY = "https://polywatch-relay-production.up.railway.app"; TOKEN = "t" * 30
shot = sys.argv[sys.argv.index("--shot") + 1] if "--shot" in sys.argv else None


def payload(age=0):
    import time
    VAL = {"m4": 21.0, "m3": 5.0, "off-page": 480.0}  # API cashValue; m2 has none, so the page falls back to contracts x current odds
    P = {"m4": ("YES", 20, 4.3, "Top Netflix Movie This Week", "Movie A"), "m3": ("NO", 30, 10.0, "Oracle Q2 FY2027 Remaining Performance Obligations (RPO)?", "Above $717.5 Billion"),
         "m2": ("YES", 10, 2.0, "The Voice S30 Winner", "Connor Closs"), "off-page": ("YES", 500, 90.0, "Fed holds rates in January", "")}
    return {"asOf": int(time.time()) - age, "balance": {"buyingPower": 1240.0, "currentBalance": 1300.0}, "positions": {k: dict({"side": s, "qty": q, "cost": c, "title": t, "outcome": o}, **({"value": VAL[k]} if k in VAL else {})) for k, (s, q, c, t, o) in P.items()}}


def run(br, mode, token=TOKEN):
    seen = {}
    def relay(route):
        req = route.request
        h = {"access-control-allow-origin": "*", "access-control-allow-headers": "authorization"}
        if req.method == "OPTIONS": return route.fulfill(status=204, headers=h)
        if req.url.split("?")[0].endswith("/books"):
            seen.setdefault("books_auth", req.headers.get("authorization"))
            if mode not in ("books", "books-stale", "books-partial"): return route.fulfill(status=404, headers=h, body="")  # an older relay without /books
            import time
            at = int(time.time()) - (1000 if mode == "books-stale" else 0)
            b = {k: {"at": at, "d": v} for k, v in dict(BOOKS, **{"off-page": BOOKS["m1"]}).items() if not (mode == "books-partial" and k == "m2")}  # the relay also carries held markets that are not on the page
            return route.fulfill(status=200, headers=h, content_type="application/json", body=json.dumps({"asOf": int(time.time()), "staleAfter": 90, "books": b}))
        seen["auth"] = req.headers.get("authorization")
        if mode == "503": return route.fulfill(status=503, headers=h, content_type="application/json", body='{"error":"stale"}')
        route.fulfill(status=200, headers=h, content_type="application/json", body=json.dumps(payload(900 if mode == "old" else 0)))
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
    pg.goto("file://" + PAGE)
    pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000); pg.wait_for_timeout(600)
    return ctx, pg, seen, errs


ok = True
def check(name, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, extra if not cond else "")

with sync_playwright() as p:
    br = p.chromium.launch()
    ctx, pg, seen, errs = run(br, "ok", token=""); check("no token: no bar, no markers, no request", pg.locator("#held").inner_text() == "" and pg.locator(".hp").count() == 0 and "auth" not in seen); ctx.close()
    ctx, pg, seen, errs = run(br, "ok")
    check("bearer header sent", seen.get("auth") == "Bearer " + TOKEN)
    sm = pg.locator("details.hd2 summary").inner_text(); check("summary: count, cash, at-risk status; no invested/win", "4 held" in sm and "$1,240 cash" in sm and "at risk" in sm and " in" not in sm.replace("held", "") and "win $" not in sm, sm)
    check("3 on-page rows get inline %", pg.locator(".rw .hp").count() == 3, pg.locator(".rw .hp").count())
    check("opposite-side row is orange (m3: held NO)", pg.evaluate("()=>{const r=document.querySelector('.rw[data-s=\"m3\"]'),h=r.querySelector('.hp');return h.classList.contains('opp')===(r.dataset.side!=='NO')}"))
    rows = pg.evaluate("()=>[...document.querySelectorAll('.hv2 .hr')].map(r=>({od:r.querySelector('.od span').textContent,dl:(r.querySelector('.dl')||{}).textContent||'',name:r.querySelector('.nm').textContent,glued:[...r.querySelectorAll('.nm .tg')].every(t=>t.parentElement.classList.contains('nw')),sh:r.querySelector('.sh').textContent}))")
    check("4 list rows, off-page one included", len(rows) == 4 and any("Fed holds rates in January" in r["name"] for r in rows), rows)
    check("unknown odds shown as a dash and sorted last", rows[-1]["od"] == "\u2013" and all(r["od"].endswith("%") for r in rows[:-1]), rows)
    ods = [int(r["od"][:-1]) for r in rows[:-1]]; check("riskiest first", ods == sorted(ods), ods)
    check("at risk means held odds below 70%", pg.evaluate("()=>[...document.querySelectorAll('.hv2 .hr')].every(r=>{const o=parseInt(r.querySelector('.od span').textContent);return isNaN(o)||r.classList.contains('risk')===(o<70)})"))
    check("delta format +X% / -X%", all(__import__("re").fullmatch(r"[+\u2212\u00b1]\d+%", r["dl"]) for r in rows[:-1]), rows)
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
    # --- books via the relay ---
    box = lambda pg: pg.evaluate("()=>[...document.querySelectorAll('.rw[data-s]')].map(r=>r.dataset.s+'|'+(r.querySelector('.pl')||{}).textContent).sort().join('~')")
    ctx, pg, seen, errs = run(br, "ok"); direct_state = box(pg); n_direct = len(seen["gw"]); live_direct = pg.locator("#live").inner_text()
    check("old relay without /books: page falls back to direct fetches and says nothing about the relay", n_direct > 5 and "relay" not in live_direct, (n_direct, live_direct)); ctx.close()
    ctx, pg, seen, errs = run(br, "books")
    check("relay books: bearer sent to /books", seen.get("books_auth") == "Bearer " + TOKEN)
    check("relay books: no gateway book requests at all", not seen.get("gw"), seen.get("gw"))
    check("relay books: header says relay", "relay" in pg.locator("#live").inner_text() and "direct" not in pg.locator("#live").inner_text(), pg.locator("#live").inner_text())
    check("relay books: rows and held list identical to direct fetching", box(pg) == direct_state and pg.locator(".hv2 .hr").count() == 4, (box(pg), direct_state))
    check("relay books: no page errors", not errs, errs); ctx.close()
    ctx, pg, seen, errs = run(br, "books-stale")
    check("stale relay books are ignored: every book fetched directly", len(seen.get("gw", [])) >= n_direct - 1 and "relay" not in pg.locator("#live").inner_text(), (len(seen.get("gw", [])), n_direct)); ctx.close()
    ctx, pg, seen, errs = run(br, "books-partial")
    check("one book missing from the relay: only that one is fetched directly", set(seen.get("gw", [])) == {"m2"} and "relay+direct" in pg.locator("#live").inner_text(), (seen.get("gw"), pg.locator("#live").inner_text())); ctx.close()
    ctx, pg, seen, errs = run(br, "books", token=""); check("no token: /books never called", "books_auth" not in seen and len(seen.get("gw", [])) > 5); ctx.close()
    for mode in ("503", "old"):
        ctx, pg, seen, errs = run(br, mode); check(f"relay {mode}: everything hidden", pg.locator(".hp").count() == 0 and pg.locator("details.hd2").count() == 0 and "unavailable" in pg.locator("#held").inner_text(), pg.locator("#held").inner_text()); ctx.close()
    br.close()
sys.exit(0 if ok else 1)
