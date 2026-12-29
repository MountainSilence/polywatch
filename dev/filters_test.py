"""Checks the filter pills (ends within, market size, odds, floor) above the rows on the mock page: python3 dev/mock_scan.py first (TZ=America/Los_Angeles).
Mock Main rows, chance of our side / $50-line return / hours to the end: m1 94.5% 2.0% 7h, m2 88.5% 11.1% 31h, m3 77.5% 25.4% 31h, m4 82.5% 18.5% 55h, m5 80.5% 21.2% 53h; Watching m6 (40h), m8 (55h), whole-book returns 8.9% and 11.1%.
Usage: python3 dev/filters_test.py"""
import copy, json, os, sys
from playwright.sync_api import sync_playwright
from pwsite import route_site, SITE, OUT
BOOKS = json.load(open(os.path.join(OUT, "books.json"))); ok = True
def check(name, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, extra if not cond else "")
def ready(pg):
    pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000); pg.wait_for_timeout(300)
STATE = """()=>{const v=document.querySelector('.vw:not([hidden])'),q=s=>[...v.querySelectorAll(s)];return {
  listed:q('.rw[data-s]').filter(r=>!r.closest('.wd')).map(r=>r.dataset.s).sort(),dim:q('.rw.dim').map(r=>r.dataset.s),watch:q('.wd .rw').map(r=>r.dataset.s).sort(),
  days:new Set(q('h3').map(x=>x.dataset.d)).size,subs:q('h3').length,p:q(':scope>p').map(x=>x.textContent),
  pills:[...document.querySelectorAll('.pb button[data-k]:not(#vt)')].map(b=>b.textContent),on:[...document.querySelectorAll('.pb .on')].map(b=>b.id),
  main:q('.rw[data-s]').filter(r=>!r.closest('.wd')&&!r.classList.contains('dim')).length,same:window.__same||0,over:document.documentElement.scrollWidth-innerWidth}}"""
with sync_playwright() as p:
    br = p.chromium.launch(); ctx = br.new_context(viewport={"width": 430, "height": 900}); pg = ctx.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    books = {"b": BOOKS}
    pg.route("https://gateway.polymarket.us/**", lambda r: r.fulfill(status=200, content_type="application/json", headers={"access-control-allow-origin": "*"}, body=json.dumps(books["b"][r.request.url.split("/")[-2]])))
    route_site(pg); pg.goto(SITE); ready(pg); pg.evaluate("window.__same=1")
    S = lambda: pg.evaluate(STATE)
    def pick(k, v): pg.click(f"#flt-{k}"); pg.click(f"#flsheet .c[data-f='{v}']")
    s = S(); ALL = ["m1", "m2", "m3", "m4", "m5"]
    check("nothing filtered by default: all rows, gray pills, no hidden count or Clear", s["listed"] == ALL and s["watch"] == ["m6", "m8"] and not s["on"], s)
    check("the pills say what applies", s["pills"] == ["7d ▾", "M $1K+ ▾", "75%+ ▾", "$50 floor ▾"], s["pills"])
    check("the filters are at the right, the view choice at the left", pg.evaluate("()=>{const b=document.querySelector('.pb').getBoundingClientRect(),f=document.getElementById('flb').getBoundingClientRect(),h=document.getElementById('vt').getBoundingClientRect();return [Math.round(b.right-f.right),h.width?Math.round(h.left-b.left):null]}") == [12, 12])
    pick("o", 80); s = S()
    check("and they stay there with a filter on", pg.evaluate("()=>{const b=document.querySelector('.pb').getBoundingClientRect(),f=document.getElementById('flb').getBoundingClientRect(),h=document.getElementById('vt').getBoundingClientRect();return [Math.round(b.right-f.right),h.width?Math.round(h.left-b.left):null]}") == [12, 12])
    check("odds 80%+ hides m3 only (NO rows use the NO side's chance)", s["listed"] == ["m1", "m2", "m4", "m5"] and s["on"] == ["flt-o"], s)
    check("picking closes the choices and does not reload", pg.locator("#flsheet").count() == 0 and s["same"] == 1)
    pick("e", 2); s = S()
    check("ends within 2 days hides m4, m5 and the Watching m8, and their empty day group goes", s["listed"] == ["m1", "m2"] and s["subs"] == 3 and s["days"] <= 3 and s["watch"] == ["m6"], s)
    pg.goto(SITE); ready(pg); s = S()
    check("the filters survive a reload", s["listed"] == ["m1", "m2"] and s["pills"] == ["2d ▾", "M $1K+ ▾", "80%+ ▾", "$50 floor ▾"], s)
    pick("e", 1); s = S(); check("within 24 hours leaves m1 (7h)", s["listed"] == ["m1"] and s["watch"] == [], s)
    pick("o", 95); s = S(); check("nothing left: says so", not s["listed"] and s["p"] == ["No rows pass your filters."], s)
    pg.click("#vt"); pg.click("#flsheet .c[data-f=short]"); s = S(); check("an empty Short-cycle view says it is the filters", s["p"] == ["No rows pass your filters."], s); pg.click("#vt"); pg.click("#flsheet .c[data-f=main]")
    pick("o", 75); pick("e", 7); s = S(); check("picking 75%+ and 7 days brings everything back", s["listed"] == ALL and s["watch"] == ["m6", "m8"] and not s["on"], s)
    pick("s", 5000); s = S(); check("market size $5K+ hides m1 ($3K) and the Watching rows ($4K), keeps m2 ($5,044)", s["listed"] == ["m2", "m3", "m4", "m5"] and s["watch"] == [] and s["on"] == ["flt-s"], s)
    pick("s", 25000); s = S(); check("$25K+ leaves m4 ($40K)", s["listed"] == ["m4"], s)
    pick("s", 100000); s = S(); check("$100K+ leaves nothing", s["listed"] == [] and s["p"] == ["No rows pass your filters."], s)
    # a market with several outcomes is judged by its total, not the outcome's own figure; an unknown total (M:?) is never hidden
    doc = json.load(open(os.path.join(OUT, "rows.json")))
    for r in doc["rows"]:
        if r["slug"] == "m1": r.update(mo=250000.0, mt=5.0)
        if r["slug"] == "m2": r.update(mu=1)
    pg.route("**/rows.json*", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(doc))); pg.goto(SITE); ready(pg); s = S()
    check("a multi-outcome market counts its total; M:? stays", s["listed"] == ["m1", "m2"] and not s["dim"], s); pg.unroute("**/rows.json*")
    pick("s", 1000); pg.goto(SITE); ready(pg)
    pg.click("#flt-o"); a = pg.locator("#flsheet .c").count(); pg.click("#flb"); b = pg.locator("#flsheet .c").count(); pg.click("#flb")
    check("one set of choices at a time; tapping again closes it", (a, b, pg.locator("#flsheet").count()) == (5, 6, 0), (a, b))
    pg.evaluate("localStorage.setItem('pw_filters','{\"o\":42,\"m\":10,\"e\":3}')"); pg.goto(SITE); ready(pg); s = S()
    check("a bad saved value and a leftover return filter (m) are ignored, a good one kept", s["pills"][:3] == ["3d ▾", "M $1K+ ▾", "75%+ ▾"], s["pills"])
    pick("o", 75); pick("e", 7)
    # live drift: m4 (YES, offers) falls from 82.5% to about 78% while odds 80%+ is on
    d = copy.deepcopy(BOOKS); md = d["m4"]["marketData"]
    for side, top in (("bids", 0.77), ("offers", 0.79)): md[side] = [{"px": {"value": str(top), "currency": "USD"}, "qty": "5000"}]
    pick("o", 80); before = S(); books["b"] = d; pg.goto(SITE); ready(pg); s = S()
    check("a row that drifts past a filter dims in place and leaves the count", "m4" in before["listed"] and "m4" in s["listed"] and s["dim"] == ["m4"] and s["main"] == 3, s)
    pick("e", 5); s = S(); check("and it is gone at the next redraw", "m4" not in s["listed"], s)
    pick("e", 1); pick("s", 100000); pg.evaluate("document.getElementById('flb').firstChild.textContent='$100 floor '")  # the widest labels
    for w in (430, 402, 393, 390, 375, 360):
        pg.set_viewport_size({"width": w, "height": 800}); g = pg.evaluate("()=>{document.getElementById('vt').firstChild.textContent='Short-cycle ';const r=x=>document.getElementById(x).getBoundingClientRect(),v=r('vt'),h=document.getElementById('vt');return [v.left,r('flt-e').left-v.right,innerWidth-r('flb').right,v.height-r('flb').height,h.scrollWidth-h.clientWidth].map(Math.round)}")
        check(f"view choice and widest filters fit a {w} px phone", S()["over"] <= 0 and g[0] >= 7 and g[1] >= 7 and g[2] >= 7 and 0 <= g[3] <= 6 and g[4] <= 0, g)
    pick("s", 1000)
    pg.set_viewport_size({"width": 430, "height": 620}); books["b"] = BOOKS; pick("o", 75); pick("e", 7); pick("s", 5000); pg.click("#flt-s"); pg.screenshot(path=os.path.join(OUT, "filters.png")); pg.click("#flb"); pg.screenshot(path=os.path.join(OUT, "filters-floor.png"))
    check("no page errors", not errs, errs); br.close()
print("ALL PASS" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
