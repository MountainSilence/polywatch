"""Held positions on opening: with a full token known from before they are asked for at once, not after the lists; they show with outcome and odds as soon as they are there; a public token never asks.
Run dev/mock_scan.py first."""
import json, os, sys, time
from playwright.sync_api import sync_playwright
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pwsite import route_site, SITE, ROWS
RELAY = "https://polywatch-relay-production.up.railway.app"; SCAN = json.load(open(ROWS)); fails = []
def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, "" if cond else extra)
    if not cond: fails.append(name)
H = {"access-control-allow-origin": "*", "access-control-allow-headers": "authorization"}
R = next(r for r in SCAN["rows"] if r["s"].get("p") is not None)
def load(br, saved, scope):
    """The relay's /rows and /rowlist wait until the test lets them go; /positions answers at once."""
    ctx = br.new_context(viewport={"width": 430, "height": 900}, timezone_id="America/Los_Angeles")
    ctx.add_init_script("if(!localStorage.getItem('pw_tok')){localStorage.setItem('pw_tok','" + "t" * 30 + "');" + (f"localStorage.setItem('pw_scope','{saved}');" if saved else "") + "localStorage.setItem('pw_held_open','1')}")
    pg = ctx.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e))); held = []; asked = []
    def relay(r):
        if r.request.method == "OPTIONS": return r.fulfill(status=204, headers=H)
        u = r.request.url.split("?")[0].rsplit("/", 1)[1]; asked.append(u)
        if u == "positions":
            if scope == "public": return r.fulfill(status=401, headers=H, body="{}")
            return r.fulfill(status=200, headers=H, content_type="application/json", body=json.dumps({"asOf": time.time(), "balance": {"buyingPower": 5}, "positions": {
                R["slug"]: {"side": R["side"], "qty": 100, "cost": 80, "value": 85, "title": "Market text", "outcome": "Outcome text", "end": R["end"], "event": R["event"]}}}))
        held.append((u, r))
    def go():
        while held:
            u, r = held.pop()
            if u == "rowlist": r.fulfill(status=503, headers=H, content_type="application/json", body='{"error":"starting"}')
            else: r.fulfill(status=200, headers=H, content_type="application/json", body=json.dumps({"asOf": time.time(), "staleAfter": 90, "scope": scope, "rows": {}}))
    pg.route(RELAY + "/**", relay); pg.route("https://gateway.polymarket.us/**", lambda r: r.abort()); route_site(pg); pg.goto(SITE)
    pg.wait_for_function("document.documentElement.classList.contains('built')", timeout=5000); pg.wait_for_timeout(400)
    return ctx, pg, asked, go, errs
with sync_playwright() as p:
    br = p.chromium.launch()
    ctx, pg, asked, go, errs = load(br, "full", "full"); t = pg.evaluate("()=>document.getElementById('held').textContent")
    check("full token: positions are on the page while the relay's lists are still to come, market and outcome together", "Market text: Outcome text" in t, t)
    want = str(round((R["s"]["p"] if R["side"] == "YES" else 1 - R["s"]["p"]) * 100))
    check("with the odds its row on the page shows", pg.evaluate("()=>document.querySelector('.hv2 .hr .od span').textContent") == want, want)
    check("its row is marked as owned", pg.locator(".rw.own").count() == 1)
    go(); pg.wait_for_timeout(500); check("asked for once, not again when the first refresh finishes", asked.count("positions") == 1, asked); check("full token: no page errors", not errs, errs); ctx.close()
    ctx, pg, asked, go, errs = load(br, None, "full"); check("a token not known yet: positions wait until the relay says what it may read", "positions" not in asked, asked)
    go(); pg.wait_for_timeout(700); check("then they come, and the next opening knows", "positions" in asked and pg.evaluate("localStorage.getItem('pw_scope')") == "full", asked); ctx.close()
    ctx, pg, asked, go, errs = load(br, "public", "public"); go(); pg.wait_for_timeout(700)
    check("public token: never asked", "positions" not in asked, asked); check("public token: no page errors", not errs, errs); ctx.close(); br.close()
print("\nALL PASS" if not fails else "\nFAILED: " + "; ".join(fails)); sys.exit(1 if fails else 0)
