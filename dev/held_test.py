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
    P = {"m4": ("YES", 20, 4.3, "Top Netflix Movie This Week: Movie A"), "m3": ("NO", 30, 10.0, "Oracle Q2 FY2027 RPO: Above $717.5 Billion"),
         "m2": ("YES", 10, 2.0, "The Voice S30 Winner: Connor Closs"), "off-page": ("YES", 500, 90.0, "Fed holds rates in January")}
    return {"asOf": int(time.time()) - age, "positions": {k: {"side": s, "qty": q, "cost": c, "name": n} for k, (s, q, c, n) in P.items()}}


def run(br, mode, token=TOKEN):
    seen = {}
    def relay(route):
        req = route.request
        h = {"access-control-allow-origin": "*", "access-control-allow-headers": "authorization"}
        if req.method == "OPTIONS": return route.fulfill(status=204, headers=h)
        seen["auth"] = req.headers.get("authorization")
        if mode == "503": return route.fulfill(status=503, headers=h, content_type="application/json", body='{"error":"stale"}')
        route.fulfill(status=200, headers=h, content_type="application/json", body=json.dumps(payload(900 if mode == "old" else 0)))
    def book(route):
        u = route.request.url
        route.fulfill(status=200, content_type="application/json", headers={"access-control-allow-origin": "*"}, body=json.dumps(BOOKS[u.split("/")[-2]]))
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
    check("bar shows count and total win", "4 held" in pg.locator("details.hd2 summary").inner_text() and "win $" in pg.locator("details.hd2 summary").inner_text(), pg.locator("details.hd2 summary").inner_text())
    check("3 on-page rows get inline %", pg.locator(".rw .hp").count() == 3, pg.locator(".rw .hp").count())
    check("opposite-side row is orange (m3: held NO)", pg.evaluate("()=>{const r=document.querySelector('.rw[data-s=\"m3\"]'),h=r.querySelector('.hp');return h.classList.contains('opp')===(r.dataset.side!=='NO')}"))
    pcts = pg.evaluate("()=>[...document.querySelectorAll('.hs .pc')].map(x=>x.textContent)"); check("list has 4 rows, off-page one included", len(pcts) == 4 and "Fed holds rates in January" in pg.locator(".hs").text_content(), pcts)
    segs = pg.evaluate("()=>[...document.querySelectorAll('.hd2 .seg i')].map(i=>parseFloat(i.style.width))"); check("segments sum to 100", abs(sum(segs) - 100) < 0.01, segs)
    check("sorted by win, biggest first", pg.evaluate("()=>{const w=[...document.querySelectorAll('.hs .wn')].map(x=>+x.textContent.replace(/[$,]/g,''));return w.every((v,i)=>!i||w[i-1]>=v)}"))
    pg.locator("details.hd2 summary").click(); pg.wait_for_timeout(200)
    check("open state remembered", pg.evaluate("localStorage.getItem('pw_held_open')") == "1")
    if shot: pg.screenshot(path=shot, clip={"x": 0, "y": 0, "width": 430, "height": 760})
    check("no page errors", not errs, errs); ctx.close()
    for mode in ("503", "old"):
        ctx, pg, seen, errs = run(br, mode); check(f"relay {mode}: everything hidden", pg.locator(".hp").count() == 0 and pg.locator("details.hd2").count() == 0 and "unavailable" in pg.locator("#held").inner_text(), pg.locator("#held").inner_text()); ctx.close()
    br.close()
sys.exit(0 if ok else 1)
