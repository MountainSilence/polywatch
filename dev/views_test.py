"""Checks the Main / Sports / Short-cycle view strip on the mock page (no network): python3 dev/mock_scan.py first (TZ=America/Los_Angeles).
Verifies: the strip sits under the positions area; Main shows by default; counts per view; switching shows only that view and updates the header count;
sports sub-bars read kickoff times; the choice survives a reload (on the real https origin, where localStorage persists); a thin sports row promotes inside the sports view only.
Usage: python3 dev/views_test.py"""
import json, os, re, sys
from playwright.sync_api import sync_playwright
HERE = os.path.dirname(os.path.abspath(__file__)); OUT = os.path.join(HERE, "out"); PAGE = os.path.join(OUT, "watchlist.html")
BOOKS = json.load(open(os.path.join(OUT, "books.json"))); SITE = "https://mountainsilence.github.io/polywatch/"
ok = True
def check(name, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, extra if not cond else "")
def load(br, books=BOOKS, https=False):
    ctx = br.new_context(viewport={"width": 430, "height": 900}, device_scale_factor=2); pg = ctx.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.route("https://gateway.polymarket.us/**", lambda r: r.fulfill(status=200, content_type="application/json", headers={"access-control-allow-origin": "*"}, body=json.dumps(books[r.request.url.split("/")[-2]])) if r.request.url.endswith("/book") else r.fulfill(status=404, body=""))
    if https:
        pg.route(SITE + "**", lambda r: r.fulfill(status=200, content_type="text/html", body=open(PAGE, encoding="utf-8").read())); pg.goto(SITE)
    else: pg.goto("file://" + PAGE)
    pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000); pg.wait_for_timeout(500)
    return ctx, pg, errs
state = lambda pg: pg.evaluate("""()=>({vis:[...document.querySelectorAll('.vw')].filter(v=>!v.hidden).map(v=>v.dataset.v),
  counts:Object.fromEntries([...document.querySelectorAll('#vs button')].map(b=>[b.dataset.v,+b.querySelector('small').textContent])),
  on:[...document.querySelectorAll('#vs button.on')].map(b=>b.dataset.v),head:document.getElementById('cnt').textContent+' '+document.getElementById('cs').textContent,
  slugs:[...document.querySelectorAll('.vw:not([hidden]) .rw[data-s]')].map(r=>r.dataset.s),bars:[...document.querySelectorAll('.vw:not([hidden]) h3')].map(h=>h.textContent)})""")
with sync_playwright() as p:
    br = p.chromium.launch()
    ctx, pg, errs = load(br)
    check("strip comes after the positions area and before the rows", pg.evaluate("()=>{const h=document.getElementById('held'),v=document.getElementById('vs'),w=document.querySelector('.vw');return !!(h.compareDocumentPosition(v)&4)&&!!(v.compareDocumentPosition(w)&4)}"))
    s = state(pg); check("default view is Main, alone", s["vis"] == ["main"] and s["on"] == ["main"], s)
    check("counts: Main 5, Sports 2, Short-cycle 1", s["counts"] == {"main": 5, "sports": 2, "short": 1}, s["counts"])
    check("header counts the view shown", s["head"] == "5 s", s["head"])
    check("main has no sports or short rows", not set(s["slugs"]) & {"m9", "m10", "m11"}, s["slugs"])
    pg.click("#vs button[data-v=sports]"); s = state(pg)
    check("Sports view: only sports rows, header 2", s["vis"] == ["sports"] and sorted(s["slugs"]) == ["m10", "m9"] and s["head"] == "2 s", s)
    check("sports sub-bars give kickoff times, one group per kickoff", len(s["bars"]) == 2 and all(re.search(r"kickoff in \d+h$", b) for b in s["bars"]), s["bars"])
    pg.click("#vs button[data-v=short]"); s = state(pg)
    check("Short-cycle view: its one row, header 1", s["vis"] == ["short"] and s["slugs"] == ["m11"] and s["head"] == "1 ", s)
    check("short-cycle sub-bar is an end time countdown", len(s["bars"]) == 1 and "kickoff" not in s["bars"][0], s["bars"])
    pg.click("#vs button[data-v=main]"); s = state(pg); check("back to Main", s["vis"] == ["main"] and s["head"] == "5 s", s)
    check("no page errors", not errs, errs); ctx.close()
    # a thin book makes a sports row dim, and the Sports count drops while Main is unchanged
    import copy
    st = copy.deepcopy(BOOKS); st["m9"]["marketData"]["bids"] = [{"px": {"value": "0.23", "currency": "USD"}, "qty": "20"}]
    ctx, pg, errs = load(br, st); s = state(pg); check("a thinned sports row leaves the Sports count (1) and not Main (5)", s["counts"] == {"main": 5, "sports": 1, "short": 1}, s["counts"]); ctx.close()
    # persistence on the real origin
    ctx, pg, errs = load(br, https=True); pg.click("#vs button[data-v=sports]"); pg.goto(SITE); pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000); pg.wait_for_timeout(400)
    s = state(pg); check("the chosen view survives a reload", s["vis"] == ["sports"] and s["on"] == ["sports"], s); ctx.close()
    br.close()
print("ALL PASS" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
