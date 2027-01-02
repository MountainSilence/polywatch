"""Closed positions (last 8 hours) on the mock page: python3 dev/mock_scan.py first. The relay is faked with Playwright routes.
Usage: python3 dev/closed_test.py [--shot PATH]"""
import json, os, sys, time
from playwright.sync_api import sync_playwright
from pwsite import route_site, SITE

RELAY = "https://polywatch-relay-production.up.railway.app"
shot = sys.argv[sys.argv.index("--shot") + 1] if "--shot" in sys.argv else None
failed = []


def check(name, cond, extra=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else " " + str(extra)))
    if not cond: failed.append(name)


def run(br, held, closed):
    now = int(time.time())
    positions = {"a": {"side": "YES", "qty": 760, "cost": 640, "value": 669, "title": "Lakers vs. Suns", "outcome": "Lakers", "end": now + 21600}} if held else {}
    body = {"asOf": now, "balance": {"buyingPower": 2140}, "positions": positions}
    if closed is not None: body["closed"] = closed

    def relay(route):
        h = {"access-control-allow-origin": "*", "access-control-allow-headers": "authorization"}
        if route.request.method == "OPTIONS": return route.fulfill(status=204, headers=h)
        if not route.request.url.split("?")[0].endswith("/positions"): return route.fulfill(status=404, headers=h, body="")
        route.fulfill(status=200, headers=h, content_type="application/json", body=json.dumps(body))

    ctx = br.new_context(viewport={"width": 430, "height": 900}, device_scale_factor=2)
    ctx.add_init_script("try{localStorage.setItem('pw_tok','%s');localStorage.setItem('pw_held_open','1')}catch(e){}" % ("t" * 30))
    pg = ctx.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.route(RELAY + "/**", relay); pg.route("https://gateway.polymarket.us/**", lambda r: r.fulfill(status=404, body=""))
    route_site(pg); pg.goto(SITE)
    pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000); pg.wait_for_timeout(600)
    return ctx, pg, errs


now = int(time.time())
row = lambda slug, title, result, cost, pnl, ago: {"slug": slug, "title": title, "outcome": "", "result": result, "cost": cost, "pnl": pnl, "at": now - ago, "event": "ev-" + slug}
CLOSED = [row("w", "Chiefs vs. Broncos: Chiefs", "won", 662, 119, 3600), row("s", "Fed decision in December: Hold", "sold", 540, 22, 9000),
          row("l", "Bitcoin above $100K on Dec 29", "lost", 543, -543, 12000)]
CLOSED[0]["side"], CLOSED[2]["side"] = "YES", "NO"   # the middle one has no known side: no tag

with sync_playwright() as p:
    br = p.chromium.launch()
    ctx, pg, errs = run(br, True, CLOSED)
    bar = pg.locator(".cbar")
    check("one folded line with count and net result", bar.count() == 1 and "3 closed" in bar.inner_text() and "last 8 hours" in bar.inner_text() and "\u2212$402" in bar.inner_text() and pg.locator(".cr").count() == 0, bar.all_inner_texts())
    check("the open count and total leave closed out", "1 held" in pg.locator("details.hd2 summary").inner_text() and "1 position" in pg.locator(".ht").inner_text())
    if shot: pg.screenshot(path=shot.replace(".png", "-closed.png"), clip={"x": 0, "y": 0, "width": 430, "height": 300})
    bar.click(); pg.wait_for_timeout(200)
    text = pg.locator(".cl").inner_text()
    check("a tap opens the rows", pg.locator(".cr").count() == 3 and all(x in text for x in ("WON", "SOLD", "LOST", "$781", "+$119", "$0", "\u2212$543")), text)
    check("each row shows the side bought, when known", pg.evaluate("()=>[...document.querySelectorAll('.cr')].map(r=>(r.querySelector('.nm .tg')||{}).textContent||'')") == ["YES", "", "NO"])
    check("the block is above the open positions", pg.evaluate("()=>document.querySelector('.hv2').firstElementChild.classList.contains('cl')"))
    check("no sideways overflow", pg.evaluate("()=>document.documentElement.scrollWidth<=430"))
    if shot: pg.screenshot(path=shot, clip={"x": 0, "y": 0, "width": 430, "height": 420})
    check("no page errors", not errs, errs); ctx.close()
    ctx, pg, errs = run(br, False, CLOSED)
    check("with nothing open the closed line still shows, without a total row", pg.locator(".cbar").count() == 1 and pg.locator(".ht, .hh2").count() == 0 and not errs, errs); ctx.close()
    ctx, pg, errs = run(br, True, [])
    check("nothing closed: no line", pg.locator(".cl").count() == 0 and pg.locator(".hr").count() == 1 and not errs, errs); ctx.close()
    ctx, pg, errs = run(br, True, None)
    check("an older relay: no line", pg.locator(".cl").count() == 0 and pg.locator(".hr").count() == 1 and not errs, errs); ctx.close()
    br.close()
sys.exit(1 if failed else 0)
