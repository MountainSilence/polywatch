"""Checks the Main / Short-cycle view strip on the mock page (no network): python3 dev/mock_scan.py first (TZ=America/Los_Angeles).
Verifies: the strip sits under the positions area; Main shows by default; counts per view; switching shows only that view and updates the strip counts;
the choice survives a reload (on the real https origin, where localStorage persists); a thinned short-cycle row leaves its own count only.
Usage: python3 dev/views_test.py"""
import json, os, re, sys
from playwright.sync_api import sync_playwright
HERE = os.path.dirname(os.path.abspath(__file__)); OUT = os.path.join(HERE, "out"); PAGE = os.path.join(OUT, "watchlist.html")
BOOKS = json.load(open(os.path.join(OUT, "books.json"))); 
from pwsite import route_site, SITE
ok = True
def check(name, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, extra if not cond else "")
def load(br, books=BOOKS, https=False):
    ctx = br.new_context(viewport={"width": 430, "height": 900}, device_scale_factor=2); pg = ctx.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.route("https://gateway.polymarket.us/**", lambda r: r.fulfill(status=200, content_type="application/json", headers={"access-control-allow-origin": "*"}, body=json.dumps(books[r.request.url.split("/")[-2]])) if r.request.url.endswith("/book") else r.fulfill(status=404, body=""))
    route_site(pg); pg.goto(SITE)  # always on the https origin: the page fetches rows.json
    pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000); pg.wait_for_timeout(500)
    return ctx, pg, errs
state = lambda pg: pg.evaluate("""()=>({vis:[...document.querySelectorAll('.vw')].filter(v=>!v.hidden).map(v=>v.dataset.v),
  counts:Object.fromEntries([...document.querySelectorAll('#vs button')].map(b=>[b.dataset.v,+b.querySelector('small').textContent])),
  on:[...document.querySelectorAll('#vs button.on')].map(b=>b.dataset.v),head:document.querySelector('h1').textContent,stamp:!!document.querySelector('.stamp'),
  slugs:[...document.querySelectorAll('.vw:not([hidden]) .rw[data-s]')].map(r=>r.dataset.s),bars:[...document.querySelectorAll('.vw:not([hidden]) h3')].map(h=>h.textContent)})""")
with sync_playwright() as p:
    br = p.chromium.launch()
    ctx, pg, errs = load(br)
    check("strip comes after the positions area and before the rows", pg.evaluate("()=>{const h=document.getElementById('held'),v=document.getElementById('vs'),w=document.querySelector('.vw');return !!(h.compareDocumentPosition(v)&4)&&!!(v.compareDocumentPosition(w)&4)}"))
    s = state(pg); check("default view is Main, alone", s["vis"] == ["main"] and s["on"] == ["main"], s)
    check("two buttons only, counts: Main 5, Short-cycle 1", s["counts"] == {"main": 5, "short": 1}, s["counts"])
    check("header is just the logo and Polywatch (no count, no clock)", s["head"] == "Polywatch" and not s["stamp"], s["head"])
    check("main has no short rows and no sports markets", not set(s["slugs"]) & {"m9", "m10", "m11", "m14", "m15"}, s["slugs"])
    pg.click("#vs button[data-v=short]"); s = state(pg)
    check("Short-cycle view: its one row", s["vis"] == ["short"] and s["slugs"] == ["m11"], s)
    check("short-cycle sub-bar is an end time countdown", len(s["bars"]) == 1 and re.search(r"\d+[mhd]$", s["bars"][0]), s["bars"])
    pg.click("#vs button[data-v=main]"); s = state(pg); check("back to Main", s["vis"] == ["main"], s)
    check("no page errors", not errs, errs); ctx.close()
    # a thin book makes the short-cycle row dim, and the Short-cycle count drops while Main is unchanged (m11 buys the offers: YES at 81%)
    import copy
    st = copy.deepcopy(BOOKS); st["m11"]["marketData"]["offers"] = [{"px": {"value": "0.82", "currency": "USD"}, "qty": "20"}]
    ctx, pg, errs = load(br, st); s = state(pg); check("a thinned short-cycle row leaves the Short-cycle count (0) and not Main (5)", s["counts"] == {"main": 5, "short": 0}, s["counts"]); ctx.close()
    # persistence on the real origin
    ctx, pg, errs = load(br, https=True); pg.click("#vs button[data-v=short]"); pg.goto(SITE); pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000); pg.wait_for_timeout(400)
    s = state(pg); check("the chosen view survives a reload", s["vis"] == ["short"] and s["on"] == ["short"], s)
    # a phone that saved the old Sports view falls back to Main
    pg.evaluate("localStorage.setItem('pw_view','sports')"); pg.goto(SITE); pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000); pg.wait_for_timeout(400)
    s = state(pg); check("a saved 'sports' view falls back to Main", s["vis"] == ["main"] and s["on"] == ["main"], s); ctx.close()
    br.close()
print("ALL PASS" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
