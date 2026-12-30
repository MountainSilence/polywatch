"""Books are fetched directly only for the list that is showing; another list's when it is switched to. What the relay serves is used in every list. Run dev/mock_scan.py first."""
import json, os, sys, time
from playwright.sync_api import sync_playwright
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pwsite import route_site, SITE, ROWS, OUT
RELAY = "https://polywatch-relay-production.up.railway.app"; SCAN = json.load(open(ROWS)); BOOKS = json.load(open(os.path.join(OUT, "books.json"))); fails = []
def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, "" if cond else extra)
    if not cond: fails.append(name)
H = {"access-control-allow-origin": "*", "access-control-allow-headers": "authorization"}
of = lambda c: {r["slug"] for r in SCAN["rows"] if (r["cls"] or "main") == c}
def load(br, token, hold=False):
    ctx = br.new_context(viewport={"width": 430, "height": 900}, timezone_id="America/Los_Angeles")
    if token: ctx.add_init_script("localStorage.setItem('pw_tok','" + "t" * 30 + "')")
    pg = ctx.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e))); got = []; held = []; st = {"hold": hold}
    def book(r):
        s = r.request.url.split("/")[-2]; got.append(s)
        if st["hold"]: return held.append((r, s))
        r.fulfill(status=200, headers=H, content_type="application/json", body=json.dumps(BOOKS[s]))
    def go():
        st["hold"] = False
        while held: r, s = held.pop(); r.fulfill(status=200, headers=H, content_type="application/json", body=json.dumps(BOOKS[s]))
    def relay(r):
        if r.request.method == "OPTIONS": return r.fulfill(status=204, headers=H)
        if not r.request.url.endswith("/rows"): return r.fulfill(status=404, headers=H, body="")
        rows = {x["slug"]: {"at": time.time(), "m": [x["side"], x["fee"]], "s": json.loads(json.dumps(x["s"]))} for x in SCAN["rows"]}
        for x in rows.values(): x["s"]["st"]["oi"] = 77000
        r.fulfill(status=200, headers=H, content_type="application/json", body=json.dumps({"asOf": time.time(), "staleAfter": 90, "scope": "public", "rows": rows}))
    pg.route(RELAY + "/**", relay); pg.route("https://gateway.polymarket.us/**", book); route_site(pg); pg.goto(SITE)
    pg.wait_for_function("document.documentElement.classList.contains('built')", timeout=10000)
    return ctx, pg, got, errs, go
def switch(pg, v): pg.click("#vt"); pg.click(f"#flsheet .c[data-f={v}]")
ago = "document.getElementById('live').textContent.includes('ago')"
with sync_playwright() as p:
    br = p.chromium.launch()
    ctx, pg, got, errs, go = load(br, False); pg.wait_for_function(ago, timeout=10000); pg.wait_for_timeout(300)
    check("on opening only the main list's books are fetched", set(got) == of("main"), got)
    del got[:]; switch(pg, "short"); pg.wait_for_timeout(700)
    check("switching fetches the other list's at once, and only those", set(got) == of("short") and of("short"), got)
    del got[:]; switch(pg, "main"); pg.wait_for_timeout(700); check("going straight back fetches nothing again", not got, got); check("no page errors", not errs, errs); ctx.close()
    ctx, pg, got, errs, go = load(br, False, hold=True); pg.wait_for_timeout(1200); switch(pg, "short"); pg.wait_for_timeout(300)
    check("switched during a refresh: nothing extra yet", not set(got) & of("short"), got); go(); pg.wait_for_timeout(900)
    check("the list now showing is fetched as soon as that refresh is done", of("short") <= set(got), got); ctx.close()
    ctx, pg, got, errs, go = load(br, True); pg.wait_for_function(ago, timeout=10000); pg.wait_for_timeout(300)
    s = sorted(of("short"))[0]
    check("with the relay serving, a list that is not showing is live too and nothing is fetched directly", not got and "$77.0K" in pg.evaluate(f"document.querySelector('.rw[data-s={s}]').textContent"), got); ctx.close(); br.close()
print("\nALL PASS" if not fails else "\nFAILED: " + "; ".join(fails)); sys.exit(1 if fails else 0)
