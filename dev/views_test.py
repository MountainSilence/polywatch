"""Checks the view dropdown and the two views on the mock page (no network): python3 dev/mock_scan.py first (TZ=America/Los_Angeles).
Verifies: the toggle sits under the positions area; the normal list shows by default; switching shows only that view; it survives a reload but not a new session.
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
  counts:Object.fromEntries([...document.querySelectorAll('.vw')].map(v=>[v.dataset.v,[...v.querySelectorAll('.rw[data-s]')].filter(r=>!r.closest('.wd')&&!r.classList.contains('dim')).length])),label:document.getElementById('vt').textContent,choices:[...document.querySelectorAll('#flsheet .c')].map(b=>b.textContent+(b.classList.contains('on')?'*':'')),
  on:document.getElementById('vt').classList.contains('on'),head:document.querySelector('h1').textContent,stamp:!!document.querySelector('.stamp'),
  slugs:[...document.querySelectorAll('.vw:not([hidden]) .rw[data-s]')].map(r=>r.dataset.s),bars:[...document.querySelectorAll('.vw:not([hidden]) h3')].map(h=>h.textContent)})""")
with sync_playwright() as p:
    br = p.chromium.launch()
    ctx, pg, errs = load(br)
    check("toggle comes after the positions area and before the rows", pg.evaluate("()=>{const h=document.getElementById('held'),v=document.getElementById('vt'),w=document.querySelector('.vw');return !!(h.compareDocumentPosition(v)&4)&&!!(v.compareDocumentPosition(w)&4)}"))
    s = state(pg); check("default view is Main, alone", s["vis"] == ["main"] and not s["on"], s)
    check("no strip, the control names the current view and has no number; rows: main 5, sports 2, short 1", s["label"] == "Main ▾" and s["choices"] == [] and s["counts"] == {"main": 5, "sports": 2, "short": 1} and pg.locator("#vs").count() == 0, s)
    check("header is just the logo and Polywatch (no count, no clock)", s["head"] == "Polywatch" and not s["stamp"], s["head"])
    check("main has no short rows and no sports markets", not set(s["slugs"]) & {"m9", "m10", "m11", "m14", "m15"}, s["slugs"])
    pg.click("#vt"); s = state(pg)
    check("a tap opens the three choices and switches nothing", s["choices"] == ["Main*", "Sports", "Short-cycle"] and s["label"] == "Main ▴" and s["vis"] == ["main"], s)
    pg.click("#vt"); s = state(pg); check("a second tap closes them", s["choices"] == [] and s["vis"] == ["main"], s)
    pick = lambda pg, v: (pg.click("#vt"), pg.click(f"#flsheet .c[data-f={v}]"))
    pick(pg, "short"); s = state(pg)
    check("Short-cycle view: its one row", s["vis"] == ["short"] and s["slugs"] == ["m11"], s)
    check("the control says Short-cycle, lit, and the choices are closed", s["label"] == "Short-cycle ▾" and s["on"] and s["choices"] == [], s)
    check("short-cycle sub-bar is an end time countdown", len(s["bars"]) == 1 and re.search(r"\d+[mhd]$", s["bars"][0]), s["bars"])
    check("no league line outside Sports", pg.locator("#lgl").is_hidden())
    pick(pg, "sports"); s = state(pg)
    check("Sports view: the two US games only", s["vis"] == ["sports"] and sorted(s["slugs"]) == ["m14", "m15"] and s["label"] == "Sports ▾", s)
    check("sports bars give kickoff times", len(s["bars"]) == 2 and all(re.search(r"kickoff in \d+h$", b) for b in s["bars"]), s["bars"])
    line = lambda: pg.evaluate("()=>[...document.querySelectorAll('#lgl button')].map(b=>b.textContent+(b.classList.contains('on')?'*':''))")
    check("league line: All picked, five leagues", line() == ["All*", "NFL", "NBA", "NHL", "CFB", "CBB"], line())
    pg.click("#lgl button[data-l=nba]"); s = state(pg); check("NBA only", s["slugs"] == ["m14"] and line()[0] == "All" and "NBA*" in line(), (s["slugs"], line()))
    pg.click("#lgl button[data-l=cfb]"); s = state(pg); check("NBA and college football", sorted(s["slugs"]) == ["m14", "m15"], s["slugs"])
    pg.click("#lgl button[data-l=nba]"); pg.click("#lgl button[data-l=cfb]"); check("unpicking the last one goes back to All", line()[0] == "All*", line())
    pg.click("#lgl button[data-l=nhl]"); s = state(pg); check("a league with no games leaves the view empty", s["slugs"] == [], s["slugs"])
    pick(pg, "main"); s = state(pg); check("the league pick does not touch Main", s["counts"]["main"] == 5, s["counts"])
    pick(pg, "sports"); pg.click("#lgl button[data-l='']"); s = state(pg); check("All shows both again", sorted(s["slugs"]) == ["m14", "m15"], s["slugs"])
    pick(pg, "main"); s = state(pg); check("back to Main", s["vis"] == ["main"], s)
    check("no page errors", not errs, errs); ctx.close()
    # a thin book makes the short-cycle row dim, and the Short-cycle count drops while Main is unchanged (m11 buys the offers: YES at 81%)
    import copy
    st = copy.deepcopy(BOOKS); st["m11"]["marketData"]["offers"] = [{"px": {"value": "0.82", "currency": "USD"}, "qty": "20"}]
    ctx, pg, errs = load(br, st); pick(pg, "short"); pg.wait_for_timeout(500); s = state(pg); check("a thinned short-cycle row leaves the Short-cycle count (0) and not Main (5)", s["counts"] == {"main": 5, "sports": 2, "short": 0}, s["counts"]); ctx.close()
    # persistence on the real origin
    ctx, pg, errs = load(br, https=True); pick(pg, "short"); pg.goto(SITE); pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000); pg.wait_for_timeout(400)
    s = state(pg); check("the view survives a reload in the same session", s["vis"] == ["short"] and s["on"] and s["label"] == "Short-cycle ▾", s)
    # a new session (the app closed and opened again) starts on the normal list, whatever an older version saved
    pg2 = ctx.new_page(); pg.evaluate("localStorage.setItem('pw_view','short')"); pg2.route("https://gateway.polymarket.us/**", lambda r: r.fulfill(status=404, body="")); route_site(pg2); pg2.goto(SITE); pg2.wait_for_selector(".rw"); pg2.wait_for_timeout(300)
    s = state(pg2); check("a new session opens on the normal list", s["vis"] == ["main"] and not s["on"], s); ctx.close()
    br.close()
print("ALL PASS" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
