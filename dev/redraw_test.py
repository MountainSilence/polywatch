"""The page redraws its list in place every 2 minutes: no reload, the reader keeps their place, view and open drawers; a new version.txt does reload it.
Run dev/mock_scan.py first."""
import os, sys
from playwright.sync_api import sync_playwright
from pwsite import route_site, SITE, OUT

fails = []
def check(name, ok, info=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {info}"))
    if not ok: fails.append(name)

VER = open(os.path.join(OUT, "version.txt")).read()
with sync_playwright() as p:
    br = p.chromium.launch(); ctx = br.new_context(viewport={"width": 430, "height": 300}, timezone_id="America/Los_Angeles"); pg = ctx.new_page()
    errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.clock.install(); pg.route("https://gateway.polymarket.us/**", lambda r: r.abort()); route_site(pg)
    ver = {"v": VER, "loads": 0}
    pg.route(SITE + "version.txt*", lambda r: r.fulfill(status=200, content_type="text/plain", body=ver["v"]))
    pg.on("load", lambda: ver.__setitem__("loads", ver["loads"] + 1))
    pg.add_init_script("window.go=()=>{window.__go=(window.__go||0)+1}")
    pg.goto(SITE); pg.wait_for_function("document.documentElement.classList.contains('built')", timeout=20000)
    state = "()=>({same:window.__same,y:Math.round(scrollY),rows:document.querySelectorAll('.rw[data-s]').length,open:[...document.querySelectorAll('.wd')].map(d=>d.open),go:window.__go||0,old:!!window.__row&&window.__row.isConnected})"
    pg.evaluate("()=>{window.__same=1;const d=document.querySelector('.vw[data-v=main] .wd');if(d)d.open=true;window.__row=document.querySelector('.rw[data-s]');scrollTo(0,150)}")
    pg.wait_for_timeout(300); a = pg.evaluate(state)
    pg.clock.run_for(121000); pg.wait_for_timeout(800); b = pg.evaluate(state)
    check("the list was redrawn (new row elements)", a["old"] and not b["old"], (a, b))
    check("no reload, same rows", b["same"] == 1 and ver["loads"] == 1 and b["rows"] == a["rows"] and b["go"] == 0, (a, b, ver))
    check("scroll position kept", a["y"] > 0 and abs(a["y"] - b["y"]) <= 2, (a["y"], b["y"]))
    check("open drawers stay open", any(a["open"]) and a["open"] == b["open"], (a["open"], b["open"]))
    ver["v"] = "0" * 12; pg.clock.run_for(121000); pg.wait_for_timeout(800)
    check("a new page version does a full reload", pg.evaluate("()=>window.__go||0") >= 1)
    check("no page errors", not errs, errs)
    br.close()
print("\nALL PASS" if not fails else "\nFAILED: " + "; ".join(fails)); sys.exit(1 if fails else 0)
