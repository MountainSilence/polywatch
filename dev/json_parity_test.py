"""Compares the page drawn from rows.json (?src=json) with the page drawn from the scan's own HTML rows (?src=html), on the mock scan: python3 dev/mock_scan.py first
(TZ=America/Los_Angeles). Both load on the real https origin through Playwright routes, the clock is fixed to the scan's own clock so countdowns and ages match, and the
gateway and relay are blocked so no live refresh changes anything. The DOM of the strip and the three view containers must be identical, apart from the sort key
(data-c) of Watching rows, which the HTML path writes from the whole book and the JSON path from the best price (it is rewritten as soon as a row qualifies).
Usage: TZ=America/Los_Angeles python3 dev/json_parity_test.py"""
import json, os, re, sys
from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__)); OUT = os.path.join(HERE, "out")
PAGE = open(os.path.join(OUT, "watchlist.html"), encoding="utf-8").read(); ROWS = open(os.path.join(OUT, "rows.json"), encoding="utf-8").read()
ASOF = json.loads(ROWS)["asof"]  # the scan's clock, in seconds (Playwright's Python clock takes seconds)
SITE = "https://mountainsilence.github.io/polywatch/"
fails = []

CANON = """()=>{
  const num=/^-?\\d+(\\.\\d+)?$/;
  const c=(n,skipC)=>{
    if(n.nodeType===3)return n.textContent.replace(/\\s+/g,' ').trim();
    if(n.nodeType!==1)return '';
    const near=n.hasAttribute&&n.hasAttribute('data-near')||(n.closest&&n.closest('.wd')&&n.classList.contains('rw'));
    const at=[...n.attributes].filter(a=>!(a.name==='data-c'&&near)).map(a=>a.name+'='+(num.test(a.value)?(+a.value).toFixed(3):a.value)).sort().join(' ');
    return '<'+n.tagName.toLowerCase()+(at?' '+at:'')+'>'+[...n.childNodes].map(x=>c(x)).filter(Boolean).join('|')+'</'+n.tagName.toLowerCase()+'>';
  };
  const o={};
  for(const v of document.querySelectorAll('.vw'))o['view '+v.dataset.v]=[...v.children].map(x=>c(x));
  o.strip=[...document.querySelectorAll('#vs button')].map(b=>b.dataset.v+':'+b.textContent+':'+b.className);
  return o;
}"""


BOOKS = json.load(open(os.path.join(OUT, "books.json")))


def load(br, src, floor=None, live=False):
    ctx = br.new_context(viewport={"width": 430, "height": 900}, timezone_id="America/Los_Angeles")
    pg = ctx.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.clock.set_fixed_time(ASOF)
    pg.route("https://gateway.polymarket.us/**", (lambda r: r.fulfill(status=200, content_type="application/json", headers={"access-control-allow-origin": "*"}, body=json.dumps(BOOKS[r.request.url.split("/")[-2]]))) if live else (lambda r: r.abort()))
    pg.route("https://polywatch-relay-production.up.railway.app/**", lambda r: r.abort())
    pg.route(SITE + "rows.json*", lambda r: r.fulfill(status=200, content_type="application/json", body=ROWS))
    pg.route(SITE + "?*", lambda r: r.fulfill(status=200, content_type="text/html", body=PAGE)); pg.route(SITE, lambda r: r.fulfill(status=200, content_type="text/html", body=PAGE))
    pg.goto(SITE + "?src=" + src + (f"&floor={floor}" if floor else ""))
    pg.wait_for_function("document.documentElement.classList.contains('built')", timeout=15000)
    pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000); pg.wait_for_timeout(500)
    return ctx, pg, errs


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name, "" if cond else extra)
    if not cond: fails.append(name)


with sync_playwright() as p:
    br = p.chromium.launch()
    ch, ph, eh = load(br, "html"); a = ph.evaluate(CANON); ch.close()
    cj, pj, ej = load(br, "json"); b = pj.evaluate(CANON); note = pj.evaluate("()=>document.getElementById('live').textContent")
    check("json page: no page errors", not ej, ej); check("html page: no page errors", not eh, eh)
    check("json page says where its rows came from", "rows.json" in note and "rows.json failed" not in note, note)
    for k in a:
        if a[k] == b[k]:
            check(f"{k}: same DOM from rows.json and from the scan's HTML ({len(a[k])} top-level nodes)", True); continue
        check(f"{k}: same DOM from rows.json and from the scan's HTML", False)
        for i, (x, y) in enumerate(zip(a[k], b[k])):
            if x != y:
                print(f"  first difference at node {i}:\n  html: {x[:900]}\n  json: {y[:900]}"); break
        else:
            print(f"  length differs: html {len(a[k])} json {len(b[k])}")
    cj.close()

    # and after one live refresh from the same books (direct fetches, no relay): the refresh paints both pages the same way
    ch, ph, eh = load(br, "html", live=True); a = ph.evaluate(CANON); ch.close()
    cj, pj, ej = load(br, "json", live=True); b = pj.evaluate(CANON); cj.close()
    for k in a:
        check(f"{k}: same DOM after a live refresh", a[k] == b[k], next(((i, x[:500], y[:500]) for i, (x, y) in enumerate(zip(a[k], b[k])) if x != y), (len(a[k]), len(b[k]))))
    check("live refresh: no page errors", not eh and not ej, (eh, ej))

    # the JSON page is right from first paint at another floor: a row that pays $10-$49 is listed, not in a Watching drawer
    c10, p10, e10 = load(br, "json", floor=10)
    listed10 = p10.evaluate("()=>[...document.querySelectorAll('.rw[data-s]')].filter(r=>!r.closest('.wd')).length")
    c50, p50, e50 = load(br, "json")
    listed50 = p50.evaluate("()=>[...document.querySelectorAll('.rw[data-s]')].filter(r=>!r.closest('.wd')).length")
    check("floor 10 lists at least as many rows as floor 50 from first paint, with no refresh needed", listed10 >= listed50 and not e10, (listed10, listed50))
    c10.close(); c50.close()

    # a missing rows.json leaves the scan's own rows in place
    ctx = br.new_context(viewport={"width": 430, "height": 900}, timezone_id="America/Los_Angeles"); pg = ctx.new_page()
    pg.clock.set_fixed_time(ASOF)
    pg.route("https://gateway.polymarket.us/**", lambda r: r.abort()); pg.route("https://polywatch-relay-production.up.railway.app/**", lambda r: r.abort())
    pg.route(SITE + "rows.json*", lambda r: r.fulfill(status=404, body=""))
    pg.route(SITE + "?*", lambda r: r.fulfill(status=200, content_type="text/html", body=PAGE))
    pg.goto(SITE + "?src=json"); pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000)
    n = pg.evaluate("()=>document.querySelectorAll('.rw[data-s]').length"); note = pg.evaluate("()=>document.getElementById('live').textContent")
    check("rows.json missing: the scan's own rows stay and the header says so", n > 0 and "rows.json failed" in note, (n, note))
    # the choice is remembered, ?src=html goes back
    pg.goto(SITE + "?x=1"); pg.wait_for_function("document.documentElement.classList.contains('built')")
    try: pg.wait_for_function("document.getElementById('live').textContent.includes('rows.json')", timeout=5000)
    except Exception: pass
    check("the JSON source is remembered on this device (no ?src= next time)", "rows.json" in pg.evaluate("()=>document.getElementById('live').textContent"))
    pg.goto(SITE + "?src=html"); pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000)
    check("?src=html goes back to the scan's own rows", "rows.json" not in pg.evaluate("()=>document.getElementById('live').textContent"))
    ctx.close(); br.close()

print("ALL PASS" if not fails else "FAILED: " + "; ".join(fails)); sys.exit(1 if fails else 0)
