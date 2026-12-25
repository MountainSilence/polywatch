"""Pull down to refresh in the iOS home-screen app (navigator.standalone), with real touch events in Chromium: python3 dev/mock_scan.py first.
Not covered: how it feels against iOS's own bounce (only a phone shows that)."""
import json, os, sys
from playwright.sync_api import sync_playwright
from pwsite import route_site, SITE, OUT
BOOKS = json.load(open(os.path.join(OUT, "books.json"))); VER = open(os.path.join(OUT, "version.txt")).read(); ok = True
def check(name, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, extra if not cond else "")
def load(br, standalone=True):
    ctx = br.new_context(viewport={"width": 430, "height": 500}, has_touch=True, device_scale_factor=2); pg = ctx.new_page(); n = {"list": 0, "errs": [], "ver": VER, "loads": 0}
    pg.on("pageerror", lambda e: n["errs"].append(str(e))); pg.on("load", lambda: n.__setitem__("loads", n["loads"] + 1))
    pg.on("request", lambda r: n.__setitem__("list", n["list"] + ("/rows.json" in r.url)))
    pg.add_init_script(("Object.defineProperty(navigator,'standalone',{value:true});" if standalone else "") + "window.go=()=>{window.__go=1}")
    pg.route("https://gateway.polymarket.us/**", lambda r: r.fulfill(status=200, content_type="application/json", headers={"access-control-allow-origin": "*"}, body=json.dumps(BOOKS[r.request.url.split("/")[-2]])))
    route_site(pg); pg.route(SITE + "version.txt*", lambda r: r.fulfill(status=200, content_type="text/plain", body=n["ver"]))
    pg.goto(SITE); pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000); pg.wait_for_timeout(300)
    return ctx, pg, n
def touch(cdp, kind, pts): cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [{"x": x, "y": y} for x, y in pts]})
def drag(cdp, x0, y0, x1, y1, hold=False):
    touch(cdp, "touchStart", [(x0, y0)])
    for i in range(1, 11): touch(cdp, "touchMove", [(x0 + (x1 - x0) * i / 10, y0 + (y1 - y0) * i / 10)])
    if not hold: touch(cdp, "touchEnd", [])
H = "()=>{const p=document.getElementById('ptr');return p?Math.round(p.getBoundingClientRect().height):null}"
with sync_playwright() as p:
    br = p.chromium.launch(); ctx, pg, n = load(br); cdp = ctx.new_cdp_session(pg); pg.evaluate("window.__same=1")
    check("nothing shows until you pull", pg.evaluate(H) == 0)
    drag(cdp, 200, 200, 200, 270, hold=True); check("a short pull opens the ring", 20 < pg.evaluate(H) < 56, pg.evaluate(H)); touch(cdp, "touchEnd", []); pg.wait_for_timeout(400)
    check("letting go early closes it without a refresh", pg.evaluate(H) == 0 and n["list"] == 1, n)
    pg.click("#flt-o"); pg.click("#flsheet .c[data-f='80']"); pg.evaluate("()=>{document.querySelector('.vw .wd').open=true;window.__row=document.querySelector('.rw')}")
    drag(cdp, 200, 150, 200, 330, hold=True); pg.screenshot(path=os.path.join(OUT, "pull.png")); touch(cdp, "touchEnd", []); pg.wait_for_timeout(250)
    check("a full pull spins", pg.evaluate("()=>document.getElementById('ptr').classList.contains('spin')"))
    pg.wait_for_function("()=>!document.getElementById('ptr').classList.contains('spin')", timeout=16000); pg.wait_for_timeout(400)
    s = pg.evaluate("()=>({same:window.__same,old:window.__row.isConnected,odds:document.getElementById('flt-o').textContent,open:document.querySelector('.vw .wd').open})")
    check("it fetches the list again and redraws in place, once", n["list"] == 2 and not s["old"] and s["same"] == 1 and n["loads"] == 1, (n, s))
    check("the filter and the open drawer stay", s["odds"].startswith("80%") and s["open"], s); check("the ring closes", pg.evaluate(H) == 0)
    drag(cdp, 100, 200, 300, 260); drag(cdp, 200, 350, 200, 250); pg.wait_for_timeout(300); check("a sideways or upward drag is not a pull", n["list"] == 2 and pg.evaluate(H) == 0, n)
    pg.evaluate("scrollTo(0,150)"); pg.wait_for_timeout(200); drag(cdp, 200, 100, 200, 400); pg.wait_for_timeout(500); check("a pull that starts scrolled down does not refresh", n["list"] == 2, n)
    pg.evaluate("scrollTo(0,0)"); n["ver"] = "0" * 12; pg.wait_for_timeout(200); drag(cdp, 200, 150, 200, 330); pg.wait_for_timeout(900); check("a new page version does a full reload", pg.evaluate("()=>window.__go") == 1)
    check("no page errors", not n["errs"], n["errs"]); ctx.close()
    ctx, pg, n = load(br, standalone=False); cdp = ctx.new_cdp_session(pg); drag(cdp, 200, 150, 200, 330); pg.wait_for_timeout(500)
    check("in a normal browser tab it is off", pg.evaluate(H) is None and n["list"] == 1, n); br.close()
print("ALL PASS" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
