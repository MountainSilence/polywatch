"""Stops on held positions (test mode): the chip, the set / move / remove slides, the list tag, the banner and the cards, against a fake relay.
python3 dev/mock_scan.py first (TZ=America/Los_Angeles). Usage: python3 dev/stop_test.py"""
import json, os, sys, time
from playwright.sync_api import sync_playwright
from pwsite import route_site, SITE, OUT
BOOKS = json.load(open(os.path.join(OUT, "books.json"))); ok = True
def check(name, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, extra if not cond else "")
S = {"stops": {}, "posts": [], "sells": [], "durable": True, "answer": True}
POS = {"m2": {"side": "NO", "qty": 200, "cost": 168, "value": 114, "title": "Top Movie", "outcome": "Movie A", "end": time.time() + 7200}}
with sync_playwright() as p:
    br = p.chromium.launch(); ctx = br.new_context(viewport={"width": 430, "height": 932}, device_scale_factor=2, has_touch=True); pg = ctx.new_page(); errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    ctx.route("https://polymarket.us/**", lambda r: r.fulfill(status=200, content_type="text/html", body="x"))
    pg.route("https://gateway.polymarket.us/**", lambda r: r.fulfill(status=200, content_type="application/json", headers={"access-control-allow-origin": "*"}, body=json.dumps(BOOKS[r.request.url.split("/")[-2]])))
    H = {"access-control-allow-origin": "*", "access-control-allow-headers": "authorization"}
    def relay(r):
        u = r.request.url
        def j(body): return r.fulfill(status=200, content_type="application/json", headers=H, body=json.dumps(body))
        if r.request.method == "OPTIONS": return r.fulfill(status=204, headers=dict(H, **{"access-control-allow-headers": "authorization, content-type", "access-control-allow-methods": "GET, POST"}))
        if u.endswith("/stop"):
            b = r.request.post_data_json; S["posts"].append(("set", b))
            if not S["answer"]: return r.abort()
            S["stops"][b["slug"]] = {"side": b["side"], "price": b["price"], "set": int(time.time()), "state": "armed", "watching": True}
            return j({"result": "set", "stop": S["stops"][b["slug"]]})
        if u.endswith("/stop/remove"):
            b = r.request.post_data_json; S["posts"].append(("remove", b)); S["stops"].pop(b["slug"], None); return j({"result": "removed"})
        if u.endswith(("/sell", "/order")): S["sells"].append(r.request.post_data_json); return j({"result": "filled"})
        if u.endswith("/rows"): return j({"asOf": 0, "scope": "full", "rows": {}})
        if u.endswith("/positions"): return j({"asOf": 4e9, "balance": {"buyingPower": 3100}, "positions": POS, "trade": {"max": 3000}, "stops": S["stops"], "stopInfo": {"test": True, "hold": 20, "durable": S["durable"]}})
        r.fulfill(status=404, headers=H, body="")
    pg.route("https://polywatch-relay-production.up.railway.app/**", relay)
    route_site(pg)
    pg.goto(SITE); pg.evaluate("localStorage.setItem('pw_tok','x'.repeat(30));localStorage.setItem('pw_held_open','1')")
    def ready():
        pg.goto(SITE); pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=20000); pg.wait_for_selector(".hv2 .hr"); pg.wait_for_timeout(500)
    def slide(sel, frac):
        k = pg.locator(sel + " i").bounding_box(); s = pg.locator(sel).bounding_box(); y = k["y"] + k["height"] / 2; x = k["x"] + k["width"] / 2
        pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x + (s["width"] - k["width"] - 8) * frac, y, steps=10); pg.mouse.up(); pg.wait_for_timeout(500)
    T = lambda s: pg.inner_text(s)
    shot = lambda n: pg.screenshot(path=os.path.join(OUT, n + ".png"))
    ready()
    check("no stop: no tag, no banner", pg.locator(".stg").count() == 0 and pg.locator(".stpb").count() == 0)
    pg.locator(".hv2 .hr .od").click(); pg.wait_for_selector("#buy .pos .stp"); shot("stop-1-chip")
    pg.click("#buy .stp"); pg.wait_for_selector("#buy .bx.stop .big"); pg.wait_for_function("document.querySelector('#buy .big').textContent!=='\u2013'")
    check("sheet: keeps one, says test mode", "Sell 199 of 200 NO" in T("#buy .say") and "TEST MODE" in T("#buy .lead") and "keeps 1" in T("#buy .now"), (T("#buy .say"), T("#buy .now")))
    px = int(T("#buy .big")); shot("stop-2-set")
    slide("#buy .sl.go", -1); slide("#buy .sl.go", 0.5); check("half a slide or a backward one sets nothing", S["posts"] == [])
    r = pg.locator("#buy .trk").bounding_box(); pg.mouse.click(r["x"] + r["width"] * 0.5, r["y"] + r["height"] / 2); pg.wait_for_timeout(200)
    px = int(T("#buy .big")); check("the slider moves the price and the slide text", f"stop at {px}" in T("#buy .sl.go span"), (px, T("#buy .sl.go")))
    slide("#buy .sl.go", 1)
    check("sliding right sets it", S["posts"] == [("set", {"slug": "m2", "side": "NO", "price": px / 100})], S["posts"])
    check("then shows it armed with a remove slide", f"ARMED AT {px}" in T("#buy .sv").upper() and "relay is watching" in T("#buy .set") and pg.locator("#buy .sl.undo").count() == 1 and "on" not in pg.get_attribute("#buy .sl.go", "class"))
    shot("stop-4-armed")
    pg.click("#buy .x"); check("tag on the position", T(".hv2 .stg") == f"STOP {px}", pg.locator(".stg").all_inner_texts()); shot("stop-3-list")
    S["stops"]["m2"]["watching"] = False; ready(); check("not watching says so", "NOT WATCHING" in T(".hv2 .stg")); S["stops"]["m2"]["watching"] = True; ready()
    pg.click(".hv2 .stg"); pg.wait_for_selector("#buy .sl.undo")
    n = len(S["posts"]); pg.click("#buy .sl.undo"); slide("#buy .sl.undo", 1); check("a tap or a left-to-right drag removes nothing", len(S["posts"]) == n)
    slide("#buy .sl.undo", -1); check("sliding right to left removes it", S["posts"][-1] == ("remove", {"slug": "m2"}) and "Stop removed" in T("#buy"), S["posts"])
    pg.click("#buy .btn"); check("tag gone", pg.locator(".stg").count() == 0)
    now = int(time.time())
    fired = {"at": now, "crossed": now - 21, "bid": 0.41, "qty": 199, "sold": 199, "avg": 0.41, "get": 81.0, "paid": 167.16, "kept": 1, "test": True}
    S["stops"]["m2"] = {"side": "NO", "price": 0.45, "set": now - 3600, "state": "fired", "fired": fired}; ready()
    check("banner after it fires (test)", "Stop would have sold 199 Movie A at 41" in T(".stpb"), pg.locator(".stpb").all_inner_texts()); shot("stop-5-banner")
    pg.click(".stpb"); pg.wait_for_selector("#buy .would")
    check("card: nothing was sold, with the figures", "Nothing was sold" in T("#buy") and "\u2212$86" in T("#buy .would") and pg.locator("details.hd2[open]").count() == 1, T("#buy"))
    shot("stop-6-fired"); pg.click("#buy .btn"); check("seen: the banner goes, the tag stays", pg.locator(".stpb").count() == 0 and "FIRED (TEST)" in T(".hv2 .stg"))
    S["stops"]["m2"] = {"side": "NO", "price": 0.45, "set": now - 3600, "state": "failed", "fired": dict(fired, at=now + 1, test=False)}; ready()
    pg.click(".stpb"); pg.wait_for_selector("#buy .sl.go.on"); shot("stop-7-failed")
    check("could not sell: offers the sale and a right-to-left stop trying", "Still holding 200" in T("#buy") and "sell 199 now" in T("#buy .sl.go") and pg.locator("#buy .sl.undo").count() == 1 and S["sells"] == [], T("#buy"))
    slide("#buy .sl.go", 1); check("its slide sends one ordinary sale", len(S["sells"]) == 1 and S["sells"][0]["qty"] == 199, S["sells"])
    S["stops"] = {}; S["answer"] = False; ready()
    pg.locator(".hv2 .hr .od").click(); pg.click("#buy .stp"); pg.wait_for_selector("#buy .sl.go.on"); slide("#buy .sl.go", 1)
    check("no answer is said as such", "Not confirmed" in T("#buy"), T("#buy"))
    pg.evaluate("localStorage.setItem('pw_theme','light')")
    S["answer"] = True; S["stops"] = {"m2": {"side": "NO", "price": 0.45, "set": now, "state": "armed", "watching": True}}; ready(); shot("stop-3-list-light")
    pg.click(".hv2 .stg"); pg.wait_for_function("document.querySelector('#buy .big')&&document.querySelector('#buy .now').textContent.includes('bid now')"); shot("stop-4-armed-light")
    check("no page errors", not errs, errs)
    br.close()
sys.exit(0 if ok else 1)
