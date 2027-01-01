"""A relay request that never settles, not even when aborted, must not stop the refreshing. python3 dev/mock_scan.py first (TZ=America/Los_Angeles)."""
import json, sys
from pwsite import SITE, route_site
from playwright.sync_api import sync_playwright

RELAY = "https://polywatch-relay-production.up.railway.app"
H = {"access-control-allow-origin": "*", "access-control-allow-headers": "*"}
fails = 0


def check(name, ok, got=""):
    global fails
    print("PASS" if ok else "FAIL", name, "" if ok else got)
    fails += not ok


with sync_playwright() as p:
    br = p.chromium.launch()
    for path in ("/rows", "/positions"):
        asked = {"/rows": 0, "/positions": 0}

        def relay(r):
            if r.request.method == "OPTIONS":
                return r.fulfill(status=204, headers=H)
            u = r.request.url.split("?")[0]
            if u.endswith("/positions"):
                asked["/positions"] += 1
                body = {"asOf": asof, "positions": {"m3": {"side": "YES", "qty": 20, "cost": 15, "title": "Held", "outcome": ""}}}
            elif u.endswith("/rows"):
                asked["/rows"] += 1
                body = {"asOf": asof, "rows": {}, "scope": "full"}
            else:
                return r.fulfill(status=404, headers=H, body="")
            r.fulfill(status=200, headers=H, content_type="application/json", body=json.dumps(body))

        ctx = br.new_context(viewport={"width": 430, "height": 900})
        ctx.add_init_script("""try{localStorage.setItem('pw_tok','t'.repeat(30));localStorage.setItem('pw_scope','full')}catch(e){}
            const real=window.fetch;window.hang='';window.fetch=(u,o)=>window.hang&&String(u).endsWith(window.hang)?new Promise(()=>{}):real(u,o);""")
        pg = ctx.new_page()
        pg.clock.install()
        asof = pg.evaluate("Date.now()/1000")
        pg.route(RELAY + "/**", relay)
        pg.route("https://gateway.polymarket.us/**", lambda r: r.fulfill(status=404, body=""))
        route_site(pg)
        pg.goto(SITE)

        def step(seconds):
            for _ in range(seconds):
                pg.clock.run_for(1000)
                pg.wait_for_timeout(20)

        step(8)
        check(path + ": positions show", pg.locator("details.hd2").count() == 1)
        pg.evaluate("p=>{window.hang=p}", path)
        step(12)
        pg.evaluate("()=>{window.hang=''}")
        before = asked["/rows"], asked["/positions"]
        step(45)
        after = asked["/rows"], asked["/positions"]
        check(path + ": a request that never answers does not stop the next ones", after[0] > before[0] + 1 and after[1] > before[1] + 1, (before, after))
        ctx.close()
    br.close()
sys.exit(1 if fails else 0)
