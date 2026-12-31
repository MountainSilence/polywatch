"""A failed /positions request keeps the last positions; after 30 s the bar says how old they are; a refused token clears them.
Checks both appearances. python3 dev/mock_scan.py first (TZ=America/Los_Angeles)."""
import json, os, sys, time
from pwsite import SITE, route_site
from playwright.sync_api import sync_playwright

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")
RELAY = "https://polywatch-relay-production.up.railway.app"
H = {"access-control-allow-origin": "*", "access-control-allow-headers": "*"}
BG = {"dark": "rgb(28, 26, 11)", "light": "rgb(254, 243, 199)"}
fails = 0


def check(name, ok, got=""):
    global fails
    print("PASS" if ok else "FAIL", name, "" if ok else got)
    fails += not ok


with sync_playwright() as p:
    br = p.chromium.launch()
    for scheme in ("dark", "light"):
        state = {"mode": "ok"}

        def relay(r):
            if r.request.method == "OPTIONS":
                return r.fulfill(status=204, headers=H)
            if not r.request.url.split("?")[0].endswith("/positions"):
                return r.fulfill(status=404, headers=H, body="")
            m = state["mode"]
            if m == "down":
                return r.abort()
            if m != "ok":
                return r.fulfill(status=int(m), headers=H, body="{}")
            r.fulfill(status=200, headers=H, content_type="application/json", body=json.dumps(
                {"asOf": state["asof"], "balance": {"buyingPower": 100.0},
                 "positions": {"m3": {"side": "YES", "qty": 20, "cost": 15, "title": "Held", "outcome": ""}}}))

        ctx = br.new_context(viewport={"width": 430, "height": 900})
        ctx.add_init_script("try{localStorage.setItem('pw_tok','t'.repeat(30))}catch(e){}")
        pg = ctx.new_page()
        pg.clock.install()
        state["asof"] = pg.evaluate("Date.now()/1000")
        pg.route(RELAY + "/**", relay)
        pg.route("https://gateway.polymarket.us/**", lambda r: r.fulfill(status=404, body=""))
        route_site(pg, scheme=scheme)
        pg.goto(SITE)

        def step(seconds):
            for _ in range(seconds):
                pg.clock.run_for(1000)
                pg.wait_for_timeout(20)

        step(3)
        bar = pg.locator("details.hd2 > summary")
        check(scheme + ": positions show", "1 held" in bar.inner_text())
        state["mode"] = "down"
        step(12)
        check(scheme + ": a short failure keeps them, with no note", "1 held" in bar.inner_text() and pg.locator(".hd2 .old").count() == 0, bar.inner_text())
        step(60)
        note = pg.locator(".hd2 .old")
        check(scheme + ": a long one keeps them and says how old, list closed", "1 held" in bar.inner_text() and note.is_visible() and "positions as of" in note.inner_text(), bar.inner_text())
        if note.count():
            bg = note.evaluate("e=>getComputedStyle(e).backgroundColor")
            check(scheme + ": note colors", bg == BG[scheme], bg)
            a, b = note.bounding_box(), bar.bounding_box()
            check(scheme + ": note spans the bar", abs(a["width"] - b["width"]) < 1 and a["y"] >= b["y"] + 30, (a, b))
            pg.screenshot(path=os.path.join(OUT, "stale_%s.png" % scheme), clip={"x": 0, "y": 0, "width": 430, "height": 240})
        state["mode"] = "503"
        step(40)
        check(scheme + ": a relay error keeps them too", "1 held" in bar.inner_text())
        state["mode"] = "ok"
        state["asof"] = pg.evaluate("Date.now()/1000")
        step(40)
        check(scheme + ": the note goes on the next good answer", pg.locator(".hd2 .old").count() == 0 and "1 held" in bar.inner_text())
        state["mode"] = "401"
        step(40)
        check(scheme + ": a refused token clears them", pg.locator("details.hd2").count() == 0 and "check the token" in pg.locator("#held").inner_text(), pg.locator("#held").inner_text())
        ctx.close()
    br.close()
sys.exit(1 if fails else 0)
