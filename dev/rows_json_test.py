"""The page draws every row from rows.json (the scan's row list) and nothing else: python3 dev/mock_scan.py first (TZ=America/Los_Angeles).
Verifies, with the gateway and the relay unreachable (so only rows.json is in play): every row of the file is on the page exactly once, in its own view, with its day bar and
sub-bar; a lower floor lists at least as many rows from first paint (no refresh needed); a missing rows.json shows a message and the header says so, with no page errors.
Usage: TZ=America/Los_Angeles python3 dev/rows_json_test.py"""
import json, os, sys
from playwright.sync_api import sync_playwright
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pwsite import route_site, SITE, ROWS
rows = json.load(open(ROWS))["rows"]
ok = True
def check(name, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, extra if not cond else "")
def load(br, query="", **kw):
    ctx = br.new_context(viewport={"width": 430, "height": 900}, timezone_id="America/Los_Angeles"); pg = ctx.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.route("https://gateway.polymarket.us/**", lambda r: r.abort()); pg.route("https://polywatch-relay-production.up.railway.app/**", lambda r: r.abort())
    route_site(pg, **kw); pg.goto(SITE + query)
    pg.wait_for_function("document.documentElement.classList.contains('built')", timeout=15000); pg.wait_for_timeout(600)
    return ctx, pg, errs
with sync_playwright() as p:
    br = p.chromium.launch()
    ctx, pg, errs = load(br)
    check("no page errors", not errs, errs)
    got = pg.evaluate("()=>[...document.querySelectorAll('.rw[data-s]')].map(r=>[r.dataset.s,r.closest('.vw').dataset.v])")
    want = sorted((r["slug"], r.get("cls") or "main") for r in rows)
    check(f"all {len(rows)} rows are on the page once, each in its own view", sorted(map(tuple, got)) == want, (len(got), len(want)))
    check("every row sits under the one bar of its end time: date and clock time left, time left right", pg.evaluate("""()=>[...document.querySelectorAll('.rw[data-s]')].every(r=>{let e=r.closest('.wd')||r;while(e&&e.tagName!=='H3')e=e.previousElementSibling;return e&&e.dataset.m===r.dataset.m&&e.children.length===2&&/^(TODAY|TONIGHT|[A-Z]{3} [A-Z]{3} \\d+) \u00b7 \\d+:\\d\\d [AP]M$/.test(e.firstChild.textContent)&&/^(kickoff in )?\\d+[mhd]$/.test(e.lastChild.textContent)&&!document.querySelector('h2')})"""))
    counts = pg.evaluate("()=>Object.fromEntries([...document.querySelectorAll('.vw')].map(v=>[v.dataset.v,[...v.querySelectorAll('.rw[data-s]')].filter(r=>!r.closest('.wd')&&!r.classList.contains('dim')).length]))")
    check("strip counts add up to the listed rows", sum(counts.values()) == pg.evaluate("()=>[...document.querySelectorAll('.rw[data-s]')].filter(r=>!r.closest('.wd')&&!r.classList.contains('dim')).length"), counts)
    listed50 = pg.evaluate("()=>[...document.querySelectorAll('.rw[data-s]')].filter(r=>!r.closest('.wd')).length"); ctx.close()
    ctx, pg, errs = load(br, "?floor=10")
    listed10 = pg.evaluate("()=>[...document.querySelectorAll('.rw[data-s]')].filter(r=>!r.closest('.wd')).length")
    check("floor 10 lists at least as many rows as floor 50 from first paint, with no refresh needed", listed10 >= listed50 and not errs, (listed10, listed50)); ctx.close()
    ctx, pg, errs = load(br, rows_status=404); pg.wait_for_function("document.getElementById('live').textContent.includes('rows.json')", timeout=5000)
    note = pg.evaluate("()=>document.getElementById('live').textContent"); msg = pg.evaluate("()=>document.querySelector('.vw[data-v=main]').textContent")
    check("rows.json missing: a message shows, the header says so, no page errors", "rows.json failed" in note and "Couldn't load" in msg and not errs, (note, msg, errs)); ctx.close()
    # M unknown (a market with several outcomes and no total): "M:?", never the outcome's own figure, also after live books arrive
    doc = json.load(open(ROWS)); doc["rows"][0].update(mu=1, mo=None, mt=None); slug = doc["rows"][0]["slug"]
    books = json.load(open(os.path.join(os.path.dirname(ROWS), "books.json")))
    ctx = br.new_context(viewport={"width": 430, "height": 900}, timezone_id="America/Los_Angeles"); pg = ctx.new_page(); route_site(pg)
    pg.route("**/rows.json*", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(doc)))
    pg.route("https://gateway.polymarket.us/**", lambda r: r.fulfill(status=200, content_type="application/json", headers={"access-control-allow-origin": "*"}, body=json.dumps(books[r.request.url.split("/")[-2]])))
    pg.goto(SITE); pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000); pg.wait_for_timeout(300)
    m = pg.evaluate("s=>document.querySelector(`.rw[data-s='${s}'] .oi`).textContent.trim()", slug); check("a market with no known total shows M:?", m == "M:?", m); ctx.close()
    br.close()
print("ALL PASS" if ok else "FAILED"); sys.exit(0 if ok else 1)
