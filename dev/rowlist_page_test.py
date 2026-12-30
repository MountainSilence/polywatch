"""Which row list the page draws: the relay's /rowlist when it has a complete one, the scan's rows.json otherwise (python3 dev/mock_scan.py first; TZ=America/Los_Angeles).
The relay and the gateway are faked with Playwright routes. Verifies: with a saved token and a relay list, the page draws THAT list (a title marker only the relay's list has) and the header says
"relay list"; with no token, ?list=scan, a 401, a 503 off/stale, an empty list, a malformed list, a network failure, or a slow relay (4 s) the page draws the scan's list and says "scan list";
no token means the relay's /rowlist is never asked; a 503 "starting" makes the page look again in 30 s (bounded: 3 in a row), redrawing in place; the scan's rows.json failing too shows the message.
Usage: TZ=America/Los_Angeles python3 dev/rowlist_page_test.py"""
import json, os, sys
from playwright.sync_api import sync_playwright
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pwsite import route_site, SITE, ROWS

RELAY = "https://polywatch-relay-production.up.railway.app"; TOKEN = "t" * 30
SCAN = json.load(open(ROWS))
MARK = "RELAY-LIST-MARKER"
fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, "" if cond else extra)
    if not cond: fails.append(name)


HUNG = []


def close(ctx, pg):
    while HUNG:
        try: HUNG.pop().abort()
        except Exception: pass
    pg.unroute_all(behavior="ignoreErrors"); ctx.close()


def relay_list():
    """The scan's list with one title changed (so the page's source is visible) and the last row left out (so the lists differ)."""
    j = json.loads(json.dumps(SCAN)); j["rows"] = j["rows"][:-1]; j["rows"][0]["title"] = MARK; j["src"] = "relay"; j["scope"] = "full"; j["age"] = 3
    return j


def load(br, answer, token=True, query="", rows_status=200):
    """answer: (status, body, delay_ms) for /rowlist, or "abort". Returns (page text, header text, asked, errors, page)."""
    seen = {"asked": 0, "auth": []}
    ctx = br.new_context(viewport={"width": 430, "height": 900}, timezone_id="America/Los_Angeles")
    if token: ctx.add_init_script("try{localStorage.setItem('pw_tok','%s')}catch(e){}" % TOKEN)
    pg = ctx.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    h = {"access-control-allow-origin": "*", "access-control-allow-headers": "authorization"}
    def relay(route):
        if route.request.method == "OPTIONS": return route.fulfill(status=204, headers=h)
        if route.request.url.split("?")[0].endswith("/rowlist"):
            seen["asked"] += 1; seen["auth"].append(route.request.headers.get("authorization"))
            if answer == "abort": return route.abort()
            st, body, delay = answer
            if delay: HUNG.append(route); return   # a relay that never answers: the page gives up after 4 s
            return route.fulfill(status=st, headers=h, content_type="application/json", body=body if isinstance(body, str) else json.dumps(body))
        route.fulfill(status=404, headers=h, body="")
    pg.route(RELAY + "/**", relay); pg.route("https://gateway.polymarket.us/**", lambda r: r.abort())
    route_site(pg, rows_status=rows_status); pg.goto(SITE + query)
    pg.wait_for_function("document.documentElement.classList.contains('built')", timeout=20000)
    pg.wait_for_function("(()=>{const t=document.getElementById('live').textContent;return t.includes('list')||t.includes('rows.json')})()", timeout=15000); pg.wait_for_timeout(300)
    text = pg.evaluate("()=>document.body.textContent"); head = pg.evaluate("()=>document.getElementById('live').textContent")
    return text, head, seen, errs, ctx, pg


with sync_playwright() as p:
    br = p.chromium.launch()
    n_scan = len(SCAN["rows"])

    text, head, seen, errs, ctx, pg = load(br, (200, relay_list(), 0))
    rows_on_page = pg.evaluate("()=>document.querySelectorAll('.rw[data-s]').length")
    check("relay list: the page draws it (marker title present)", MARK in text)
    check("relay list: it has exactly the relay's rows (one fewer than the scan's)", rows_on_page == n_scan - 1, (rows_on_page, n_scan))
    check("relay list: the header says so", "relay list" in head, head)
    check("relay list: the token was sent as a bearer", seen["auth"] == ["Bearer " + TOKEN], seen["auth"])
    check("relay list: no page errors", not errs, errs); close(ctx, pg)

    cases = [
        ("401 from the relay", (401, {"error": "unauthorized"}, 0), True, ""),
        ("503 off", (503, {"error": "off"}, 0), True, ""),
        ("503 starting", (503, {"error": "starting"}, 0), True, ""),
        ("empty relay list", (200, {"v": 1, "rows": []}, 0), True, ""),
        ("malformed relay list", (200, "not json", 0), True, ""),
        ("relay list without rows", (200, {"v": 1}, 0), True, ""),
        ("network failure", "abort", True, ""),
        ("slow relay (no answer within 4 s)", (200, relay_list(), 1), True, ""),
        ("?list=scan", (200, relay_list(), 0), True, "?list=scan"),
    ]
    for name, ans, tok, q in cases:
        text, head, seen, errs, ctx, pg = load(br, ans, token=tok, query=q)
        got = pg.evaluate("()=>document.querySelectorAll('.rw[data-s]').length")
        check(f"{name}: the scan's list is drawn ({n_scan} rows, no marker), header says scan list", MARK not in text and got == n_scan and "scan list" in head, (got, head))
        check(f"{name}: no page errors", not errs, errs)
        if q: check(f"{name}: the relay's list is not even asked for", seen["asked"] == 0, seen["asked"])
        close(ctx, pg)

    text, head, seen, errs, ctx, pg = load(br, (200, relay_list(), 0), token=False)
    check("no token: the relay's /rowlist is never asked, the scan's list is drawn", seen["asked"] == 0 and MARK not in text and "scan list" in head, (seen["asked"], head)); close(ctx, pg)

    # "starting": the page looks again every 10 s, at most 8 times in a row; a ready relay clears the count
    ctx = br.new_context(viewport={"width": 430, "height": 900}); ctx.add_init_script("try{localStorage.setItem('pw_tok','%s')}catch(e){}" % TOKEN)
    pg = ctx.new_page(); pg.clock.install()
    state = {"mode": "starting", "asked": 0}
    h = {"access-control-allow-origin": "*", "access-control-allow-headers": "authorization"}
    def relay(route):
        if route.request.method == "OPTIONS": return route.fulfill(status=204, headers=h)
        if route.request.url.split("?")[0].endswith("/rowlist"):
            state["asked"] += 1
            if state["mode"] == "starting": return route.fulfill(status=503, headers=h, content_type="application/json", body='{"error":"starting"}')
            return route.fulfill(status=200, headers=h, content_type="application/json", body=json.dumps(relay_list()))
        route.fulfill(status=404, headers=h, body="")
    pg.route(RELAY + "/**", relay); pg.route("https://gateway.polymarket.us/**", lambda r: r.abort()); route_site(pg)
    pg.goto(SITE); pg.wait_for_function("document.documentElement.classList.contains('built')", timeout=20000)
    pg.evaluate("()=>{window.__same=1}")
    state["asked"] = 0; state["mode"] = "starting"
    pg.clock.run_for(11000); pg.wait_for_timeout(500)
    check("503 starting: one early second look in 10 s", state["asked"] == 1, state["asked"])
    state["mode"] = "ready"
    for _ in range(30):  # in steps, so the page's requests are answered between them on a busy machine
        pg.clock.run_for(5000); pg.wait_for_timeout(100)
        if MARK in pg.evaluate("()=>document.body.textContent"): break
    pg.wait_for_timeout(300); head = pg.evaluate("()=>document.getElementById('live').textContent")
    check("the list is redrawn in place: the relay's rows appear and the page did not reload", MARK in pg.evaluate("()=>document.body.textContent") and pg.evaluate("()=>window.__same") == 1 and "relay list" in head, head)
    close(ctx, pg)

    # the scan's rows.json failing too
    text, head, seen, errs, ctx, pg = load(br, (503, {"error": "starting"}, 0), rows_status=404)
    check("both lists failing: the message is shown and the header says so", "Couldn't load the rows" in text and "rows.json failed" in head, head); close(ctx, pg)
    br.close()

print("\nALL PASS" if not fails else "\nFAILED: " + "; ".join(fails)); sys.exit(1 if fails else 0)
