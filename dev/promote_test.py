"""A watched row whose book refills: it joins the bar of its end time, and gets a new bar (same text, same place) when there is none. Needs dev/mock_scan.py output."""
import copy, json, os, sys, time
from playwright.sync_api import sync_playwright
from pwsite import SITE, route_site
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")
B = json.load(open(os.path.join(OUT, "books.json")))
amt = lambda v: {"value": str(v), "currency": "USD"}
B["m6"]["marketData"]["offers"] = [{"px": amt(.90), "qty": "5000"}, {"px": amt(.92), "qty": "5000"}]
ok = True
def check(name, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, "" if cond else extra)
BARS = "()=>[...document.querySelectorAll('.vw:not([hidden])>h3')].map(h=>h.outerHTML)"
with sync_playwright() as p:
    br = p.chromium.launch()
    for gone in (False, True):
        pg = br.new_context(viewport={"width": 430, "height": 900}).new_page(); held = []; free = []
        def book(route):
            if not free: held.append(route); return
            answer(route)
        def answer(route):
            route.fulfill(status=200, content_type="application/json", headers={"access-control-allow-origin": "*"}, body=json.dumps(B[route.request.url.split("/")[-2]]))
        pg.route("https://gateway.polymarket.us/**", book); route_site(pg); pg.goto(SITE)
        pg.wait_for_selector(".rw[data-s=m6]", state="attached"); pg.wait_for_timeout(300)
        was = pg.evaluate(BARS)
        if gone: pg.evaluate("()=>{const r=document.querySelector('.rw[data-s=m6]');[...document.querySelectorAll('.vw>h3')].find(h=>h.dataset.m===r.dataset.m).remove()}")
        free.append(1); [answer(r) for r in held]
        pg.wait_for_selector(".vw>.rw.hot[data-s=m6]", timeout=10000)
        what = "bar missing" if gone else "bar there"
        check(what + ": the bars are what they were", pg.evaluate(BARS) == was, (pg.evaluate(BARS), was))
        check(what + ": the row sits under its own bar", pg.evaluate("()=>{const r=document.querySelector('.rw[data-s=m6]');let e=r;while(e&&e.tagName!=='H3')e=e.previousElementSibling;return !!e&&e.dataset.m===r.dataset.m}"))
    br.close()
sys.exit(0 if ok else 1)
