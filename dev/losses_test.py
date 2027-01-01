"""All-time losses on the mock page: python3 dev/mock_scan.py first. The relay is faked with Playwright routes.
Usage: python3 dev/losses_test.py [--shot PATH]"""
import json, sys, time
from playwright.sync_api import sync_playwright
from pwsite import route_site, SITE

RELAY = "https://polywatch-relay-production.up.railway.app"
shot = sys.argv[sys.argv.index("--shot") + 1] if "--shot" in sys.argv else None
failed = []


def check(name, cond, extra=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else " " + str(extra)))
    if not cond: failed.append(name)


def row(title, how, bought, at, odds, loss, cost, side="YES", exit=None, outcome=""):
    return {"slug": title[:6], "title": title, "outcome": outcome, "side": side, "how": how, "bought": bought, "at": at, "odds": odds, "exit": exit, "loss": loss, "cost": cost}


def run(br, held, history, fail_first=False, scheme="dark"):
    now = int(time.time())
    day = 86400
    rows = [row("Bitcoin above $100K on Dec 29?", "lost", now - 2 * day, now - day, .91, 543, 543),
            row("Lakers vs. Suns", "sold", now - 9 * day, now - 9 * day, .84, 162, 522, exit=.58, outcome="Suns"),
            row("Highest temperature in NYC: 41\u00b0 to 42\u00b0", "lost", now - 13 * day, now - 12 * day, .88, 219, 219, side="NO"),
            row("Fed decision in November: Hold", "sold", None, now - 44 * day, None, 88, None, side=None)]
    positions = {"a": {"side": "YES", "qty": 760, "cost": 640, "value": 669, "title": "Lakers vs. Suns", "outcome": "Lakers", "end": now + 21600}} if held else {}
    body = {"asOf": now, "balance": {"buyingPower": 2140}, "positions": positions, "closed": []}
    if history: body["history"] = True
    asked = []

    def relay(route):
        h = {"access-control-allow-origin": "*", "access-control-allow-headers": "authorization"}
        u = route.request.url
        if route.request.method == "OPTIONS": return route.fulfill(status=204, headers=h)
        if u.endswith("/positions"): return route.fulfill(status=200, headers=h, content_type="application/json", body=json.dumps(body))
        if u.endswith("/losses"):
            asked.append(1)
            if fail_first and len(asked) == 1: return route.fulfill(status=503, headers=h, body="")
            return route.fulfill(status=200, headers=h, content_type="application/json", body=json.dumps({"losses": rows, "since": now - 60 * day, "complete": True}))
        return route.fulfill(status=404, headers=h, body="")

    ctx = br.new_context(viewport={"width": 430, "height": 900}, device_scale_factor=2)
    pg = ctx.new_page(); errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.route("https://gateway.polymarket.us/**", lambda r: r.fulfill(status=404, body=""))
    route_site(pg, scheme=scheme)
    pg.route(RELAY + "/**", relay)
    pg.add_init_script("try{localStorage.setItem('pw_tok','x'.repeat(30));localStorage.setItem('pw_held_open','1');localStorage.setItem('pw_scope','full')}catch(e){}")
    pg.goto(SITE); pg.wait_for_timeout(2500)
    return ctx, pg, errs, asked


with sync_playwright() as p:
    br = p.chromium.launch()
    ctx, pg, errs, asked = run(br, True, True)
    bar = pg.locator(".lbar")
    check("a folded line, nothing asked yet", bar.count() == 1 and "Losses" in bar.inner_text() and "all time" in bar.inner_text() and not asked, (bar.all_inner_texts(), asked))
    bar.click(); pg.wait_for_timeout(500)
    text = pg.locator(".cl.ls").inner_text()
    check("a tap asks once and shows every loss with the count and total", len(asked) == 1 and pg.locator(".cl.ls .cr").count() == 4 and "4 losses" in text and "\u2212$1,012" in text, text)
    check("bought, odds, how it ended and the stake", all(x in text for x in ("91", "Lost ", "Sold ", " at 58", "of $543", "History goes back to")), text)
    check("unknown figures show a dash, no side no chip", "\u2013" in pg.locator(".cl.ls .cr").nth(3).inner_text() and pg.locator(".cl.ls .cr").nth(3).locator(".tg").count() == 0)
    check("no sideways overflow", pg.evaluate("()=>document.documentElement.scrollWidth<=430"))
    if shot: pg.screenshot(path=shot, clip={"x": 0, "y": 0, "width": 430, "height": 640})
    bar.click(); bar.click(); pg.wait_for_timeout(300)
    check("reopening soon does not ask again", len(asked) == 1 and pg.locator(".cl.ls .cr").count() == 4, asked)
    check("no page errors", not errs, errs); ctx.close()
    ctx, pg, errs, asked = run(br, False, True, fail_first=True, scheme="light")
    check("with nothing open the line is still there", pg.locator(".lbar").count() == 1)
    pg.locator(".lbar").click(); pg.wait_for_timeout(500)
    check("a failure says so", "try again" in pg.locator(".lmsg").inner_text(), pg.locator(".cl.ls").inner_text())
    pg.locator(".lmsg").click(); pg.wait_for_timeout(500)
    check("and a tap retries", pg.locator(".cl.ls .cr").count() == 4)
    if shot: pg.screenshot(path=shot.replace(".png", "-light.png"), clip={"x": 0, "y": 0, "width": 430, "height": 640})
    ctx.close()
    ctx, pg, errs, asked = run(br, True, False)
    check("an older relay shows no losses line", pg.locator(".lbar").count() == 0)
    ctx.close(); br.close()
print("FAILED: %s" % failed if failed else "all passed"); sys.exit(1 if failed else 0)
