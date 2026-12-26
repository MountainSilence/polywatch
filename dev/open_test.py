"""Opening the page: the rows do not wait for a slow relay, a quick relay's list is drawn once, and rows whose numbers did not change are left alone. Also the page-only build (page.py). Run dev/mock_scan.py first."""
import json, os, sys, tempfile
from playwright.sync_api import sync_playwright
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.dirname(HERE))
from pwsite import route_site, SITE, ROWS, OUT
import page
RELAY = "https://polywatch-relay-production.up.railway.app"; SCAN = json.load(open(ROWS)); fails = []
def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, "" if cond else extra)
    if not cond: fails.append(name)
H = {"access-control-allow-origin": "*", "access-control-allow-headers": "authorization"}
RL = json.loads(json.dumps(SCAN)); RL["rows"][0]["title"] = "RELAY-MARK"
def load(br, hold, rows_status=200):
    """hold: the relay's /rowlist waits until the test answers it. Counts how often the rows are drawn from scratch."""
    ctx = br.new_context(viewport={"width": 430, "height": 900}, timezone_id="America/Los_Angeles")
    ctx.add_init_script("localStorage.setItem('pw_tok','" + "t" * 30 + "');window.__draws=0;document.addEventListener('DOMContentLoaded',()=>new MutationObserver(()=>window.__draws++).observe(document.querySelector('.vw[data-v=main]'),{childList:true}))")
    pg = ctx.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e))); held = []; st = {"n": 0, "bump": set()}
    def answer(r): r.fulfill(status=200, headers=H, content_type="application/json", body=json.dumps(RL))
    def relay(r):
        if r.request.method == "OPTIONS": return r.fulfill(status=204, headers=H)
        u = r.request.url
        if u.endswith("/rowlist"): return held.append(r) if hold else answer(r)
        if u.endswith("/rows"):
            import time
            st["n"] += 1; rows = {x["slug"]: {"at": time.time(), "m": [x["side"], x["fee"]], "s": json.loads(json.dumps(x["s"]))} for x in SCAN["rows"]}
            for k in st["bump"]: rows[k]["s"]["st"]["oi"] = 77000
            return r.fulfill(status=200, headers=H, content_type="application/json", body=json.dumps({"asOf": time.time(), "staleAfter": 90, "scope": "public", "rows": rows}))
        r.fulfill(status=404, headers=H, body="")
    pg.route(RELAY + "/**", relay); pg.route("https://gateway.polymarket.us/**", lambda r: r.abort()); route_site(pg, rows_status=rows_status); pg.goto(SITE)
    return ctx, pg, held, errs, st, answer
has = "()=>document.body.textContent.includes('RELAY-MARK')"; built = "document.documentElement.classList.contains('built')"; head = "()=>document.getElementById('live').textContent"
with sync_playwright() as p:
    br = p.chromium.launch()
    ctx, pg, held, errs, st, answer = load(br, True)
    pg.wait_for_function(built, timeout=3000); pg.wait_for_timeout(300)
    check("slow relay: the scan's rows are on the page before it answers", pg.locator(".rw").count() == len(SCAN["rows"]) and not pg.evaluate(has) and "scan list" in pg.evaluate(head), pg.evaluate(head))
    check("slow relay: live numbers do not wait for its list either", st["n"] >= 1, st)
    pg.evaluate("()=>{window.__same=1}"); answer(held.pop()); pg.wait_for_function(has, timeout=3000); pg.wait_for_timeout(1100)
    check("its list replaces the scan's in place when it comes", "relay list" in pg.evaluate(head) and pg.evaluate("window.__same") == 1, pg.evaluate(head)); check("slow relay: no page errors", not errs, errs); ctx.close()
    ctx, pg, held, errs, st, answer = load(br, True, rows_status=404)
    pg.wait_for_timeout(900); check("no scan list and the relay still to answer: no error message yet", "Couldn't load" not in pg.evaluate("()=>document.querySelector('.vw').textContent"))
    answer(held.pop()); pg.wait_for_function(has, timeout=3000); check("then the relay's list is drawn", True); ctx.close()
    ctx, pg, held, errs, st, answer = load(br, False)
    pg.wait_for_function(built, timeout=3000); check("quick relay: its list is drawn at once, the scan's never", pg.evaluate(has) and pg.evaluate("window.__draws") == 1, pg.evaluate("window.__draws"))
    pg.wait_for_function(head[4:] + ".includes('ago')", timeout=5000); pg.wait_for_timeout(300)
    s1, s2 = [x["slug"] for x in SCAN["rows"] if x["s"].get("st")][:2]
    pg.evaluate("()=>{window.__touched=new Set();for(const r of document.querySelectorAll('.rw'))new MutationObserver(()=>window.__touched.add(r.dataset.s)).observe(r,{childList:true,subtree:true,characterData:true})}")
    n = st["n"]; st["bump"] = {s1}
    for _ in range(80):
        if st["n"] >= n + 2: break
        pg.wait_for_timeout(100)
    pg.wait_for_timeout(300); t = pg.evaluate("[...window.__touched]")
    check("only the row whose numbers changed is redrawn", t == [s1], (t, s1)); check("and it shows the new number", "$77.0K" in pg.locator(f".rw[data-s={s1}]").inner_text(), pg.locator(f".rw[data-s={s1}]").inner_text())
    check("quick relay: no page errors", not errs, errs); ctx.close(); br.close()
# the page-only build
a, va = page.html(True); b, vb = page.html(True); c, vc = page.html(False)
check("the same files give the same page and version; version.txt matches the page", a == b and va == vb and f"VER='{va}'" in a and vc == open(os.path.join(OUT, "version.txt")).read())
check("no placeholder is left in the page", not __import__("re").search(r"__[A-Z]+__", a))
d = tempfile.mkdtemp(); data = {k: open(os.path.join(OUT, k), "rb").read() for k in ("rows.json", "candidates.json")}
page.keep_data(d, data.get); check("the online row list is kept as it is", all(open(os.path.join(d, k), "rb").read() == v for k, v in data.items()))
for what, broken in (("an empty list", b'{"rows":[]}'), ("a web page instead of the list", b"<html>")):
    e = tempfile.mkdtemp()
    try: page.keep_data(e, dict(data, **{"rows.json": broken}).get); bad = True
    except Exception: bad = False
    check(f"{what} online stops the page-only build (the scan runs instead), nothing written", not bad and not os.listdir(e))
print("\nALL PASS" if not fails else "\nFAILED: " + "; ".join(fails)); sys.exit(1 if fails else 0)
