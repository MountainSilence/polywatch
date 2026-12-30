"""Checks the page's refresh cadence on the mock page (no network): python3 dev/mock_scan.py first.
The relay and the gateway are faked with Playwright routes, and time is a fake clock (a simulated minute takes a few real seconds).
Verifies that rows the relay does not serve no longer slow the whole page down: the page keeps asking the relay about every 5 s
while those rows are fetched directly only about every 25 s each; with no relay at all everything is direct at the slow rate (30 s).
Usage: python3 dev/cadence_test.py"""
import json, os, re, sys, time
from playwright.sync_api import sync_playwright
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import make_fixtures as mf
from pwsite import route_site, SITE

HERE = os.path.dirname(os.path.abspath(__file__)); OUT = os.path.join(HERE, "out")
PAGE = os.path.join(OUT, "watchlist.html"); BOOKS = json.load(open(os.path.join(OUT, "books.json")))
RELAY = "https://polywatch-relay-production.up.railway.app"; TOKEN = "t" * 30
ROWMETA = {r["slug"]: (r["side"], float(r["fee"])) for r in json.load(open(os.path.join(OUT, "rows.json")))["rows"]}
fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, "" if cond else extra)
    if not cond: fails.append(name)


def rows_body(serve):
    rows = {}
    for k in serve:
        md = BOOKS[k].get("marketData", BOOKS[k]); side, fee = ROWMETA[k]
        rows[k] = {"at": int(time.time()), "m": [side, fee], "s": mf.expect(md, side, fee)}
    return {"asOf": int(time.time()), "staleAfter": 90, "scope": "full", "tiers": mf.TIERS, "rows": rows}


def run(br, serve, seconds=60):
    """Open the page with a relay that serves only the slugs in `serve` (None = no /rows endpoint at all), let `seconds` of fake time pass; return the request counts."""
    seen = {"gw": [], "rows": 0}
    def relay(route):
        h = {"access-control-allow-origin": "*", "access-control-allow-headers": "authorization"}
        if route.request.method == "OPTIONS": return route.fulfill(status=204, headers=h)
        if route.request.url.split("?")[0].endswith("/rows"):
            seen["rows"] += 1
            if serve is not None: return route.fulfill(status=200, headers=h, content_type="application/json", body=json.dumps(rows_body(serve)))
        route.fulfill(status=404, headers=h, body="")
    def book(route):
        slug = route.request.url.split("/")[-2]; seen["gw"].append(slug)
        route.fulfill(status=200, content_type="application/json", headers={"access-control-allow-origin": "*"}, body=json.dumps(BOOKS[slug]))
    ctx = br.new_context(viewport={"width": 430, "height": 900})
    ctx.add_init_script("try{localStorage.setItem('pw_tok','%s')}catch(e){}" % TOKEN)
    pg = ctx.new_page(); pg.clock.install(); pg.route(RELAY + "/**", relay); pg.route("https://gateway.polymarket.us/**", book)
    route_site(pg); pg.goto(SITE)
    for _ in range(40):  # let the first cycle finish and the live stamp show
        pg.clock.run_for(1000); pg.wait_for_timeout(120)
        if "ago" in pg.evaluate("()=>document.getElementById('live').textContent"): break
    seen["gw"].clear(); seen["rows"] = 0
    for _ in range(seconds): pg.clock.run_for(1000); pg.wait_for_timeout(100)
    seen["label"] = pg.evaluate("()=>document.getElementById('live').textContent")
    ctx.close()
    return seen


with sync_playwright() as p:
    br = p.chromium.launch()
    showing = {r["slug"] for r in json.load(open(os.path.join(OUT, "rows.json")))["rows"] if not r["cls"]}  # the main list: only the list that is showing is fetched directly
    slugs = sorted(ROWMETA)
    served = slugs[:2]; direct = [s for s in slugs if s not in served and s in showing]
    check("setup: more than 5 rows are left for direct fetching (the old rule would have dropped everything to 30 s)", len(direct) > 5, len(direct))

    s = run(br, served)
    cnt = {k: s["gw"].count(k) for k in slugs}
    check("relay serves 2 rows, the rest are direct: the relay is still asked about every 5 s (about 12 times a minute)", 10 <= s["rows"] <= 13, s["rows"])
    check("each direct row is fetched about every 25-30 s (2 or 3 times a minute), not every cycle", all(2 <= cnt[k] <= 3 for k in direct), cnt)
    check("rows the relay serves are never fetched directly", all(cnt[k] == 0 for k in served), cnt)
    check("rows of a list that is not showing are not fetched directly", all(cnt[k] == 0 for k in slugs if k not in showing), cnt)
    check("the header says relay+direct", "relay+direct" in s["label"], s["label"])

    s = run(br, None)
    cnt = {k: s["gw"].count(k) for k in slugs}
    check("no relay at all: the slow rate, /rows asked about every 30 s", 1 <= s["rows"] <= 3, s["rows"])
    check("no relay at all: every row showing is direct, about every 30 s", all(1 <= cnt[k] <= 3 for k in showing), cnt)
    br.close()

print("ALL PASS" if not fails else "FAILED: " + "; ".join(fails)); sys.exit(1 if fails else 0)
