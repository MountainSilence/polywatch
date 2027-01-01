"""The buy box: opens from a row's numbers when a token is saved, picks and the amount slider, slide to buy, the paper result (nothing sent), and the live path when the relay allows trading.
python3 dev/mock_scan.py first (TZ=America/Los_Angeles). Usage: python3 dev/buy_test.py"""
import copy, json, os, sys
from playwright.sync_api import sync_playwright
from pwsite import route_site, SITE, OUT
BOOKS = json.load(open(os.path.join(OUT, "books.json"))); ok = True
def check(name, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, extra if not cond else "")
books = {"b": BOOKS}; sent = []; scope = {"s": "full"}; held = {"p": {}, "trade": None, "reply": {"result": "filled"}}; orders = []; sales = []
with sync_playwright() as p:
    br = p.chromium.launch(); ctx = br.new_context(viewport={"width": 430, "height": 900}, device_scale_factor=2, has_touch=True); pg = ctx.new_page(); errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    ctx.on("request", lambda r: sent.append((r.method, r.url)))
    ctx.route("https://polymarket.us/**", lambda r: r.fulfill(status=200, content_type="text/html", body="x"))
    pg.route("https://gateway.polymarket.us/**", lambda r: r.fulfill(status=200, content_type="application/json", headers={"access-control-allow-origin": "*"}, body=json.dumps(books["b"][r.request.url.split("/")[-2]])))
    H = {"access-control-allow-origin": "*", "access-control-allow-headers": "authorization"}
    def relay(r):
        u = r.request.url
        if r.request.method == "OPTIONS": return r.fulfill(status=204, headers=dict(H, **{"access-control-allow-headers": "authorization, content-type", "access-control-allow-methods": "GET, POST"}))
        if u.endswith(("/order", "/sell")):
            (orders if u.endswith("/order") else sales).append(r.request.post_data_json)
            return r.abort() if held["reply"] is None else r.fulfill(status=200, content_type="application/json", headers=H, body=json.dumps(held["reply"]))
        if u.endswith("/rows"): return r.fulfill(status=200, content_type="application/json", headers=H, body=json.dumps({"asOf": 1000, "staleAfter": 90, "scope": scope["s"], "rows": scope.get("rows", {})}))
        if u.endswith("/positions"): return r.fulfill(status=200, content_type="application/json", headers=H, body=json.dumps({"asOf": 4e9, "balance": held.get("bal", {"buyingPower": 30000}), "positions": held["p"], **({"trade": held["trade"]} if held["trade"] else {})}))
        r.fulfill(status=404, headers=H, body="")
    pg.route("https://polywatch-relay-production.up.railway.app/**", relay)
    route_site(pg)
    def ready():
        pg.goto(SITE); pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=20000); pg.wait_for_timeout(400)
    ready()
    with ctx.expect_page() as np: pg.click(".rw[data-s=m2] a.pick")
    np.value.close(); check("no token: the numbers are still a link, no box", pg.locator("#buy").count() == 0)
    pg.evaluate("localStorage.setItem('pw_tok','x'.repeat(30))"); ready()
    openbox = lambda: (pg.click(".rw[data-s=m2] a.pick"), pg.wait_for_selector("#buy .opts .opt"))
    T = lambda s: pg.inner_text(s)
    openbox()
    opts = pg.eval_on_selector_all("#buy .opts .opt", "e=>e.map(x=>x.innerText.replace(/\\s+/g,' ').trim())")
    row = pg.eval_on_selector_all(".rw[data-s=m2] .pl>.ln", "e=>e.map(x=>x.children[0].textContent)")
    check("the amounts are the row's lines", [o.split()[0].replace("your","") for o in opts] == row[:3] and "your floor" in opts[0], (opts, row))
    check("slider dead until an amount is picked", "on" not in pg.get_attribute("#buy .sl", "class") and T("#buy .sl span") == "Slide to buy")
    def slide(frac):
        k = pg.locator("#buy .sl i").bounding_box(); s = pg.locator("#buy .sl").bounding_box(); y = k["y"] + k["height"] / 2; x = k["x"] + k["width"] / 2
        pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x + (s["width"] - k["width"] - 8) * frac, y, steps=8); pg.mouse.up(); pg.wait_for_timeout(300)
    slide(1); check("sliding a dead slider does nothing", pg.locator("#buy .done").count() == 0)
    pg.click("#buy .opts .opt >> nth=1")
    check("picking arms it", "on" in pg.get_attribute("#buy .sl", "class") and T("#buy .sl span") == f"Slide to buy NO · {row[1]}", T("#buy .sl span"))
    check("shows the limit price and cash", "no worse than" in T("#buy .det") and T("#buy .cash b") == "$30,000", (T("#buy .det"), T("#buy .cash")))
    pg.screenshot(path=os.path.join(OUT, "buy-picked.png"))
    pg.click("#buy .sl"); slide(0.5); check("a tap or half a slide does not execute", pg.locator("#buy .done").count() == 0)
    def drag(frac):
        r = pg.locator("#buy .trk").bounding_box(); y = r["y"] + r["height"] / 2
        pg.mouse.move(r["x"] + r["width"] * 0.3, y); pg.mouse.down(); pg.mouse.move(r["x"] + r["width"] * frac, y, steps=8); pg.mouse.up(); pg.wait_for_timeout(200)
    num = lambda t: float(t.strip("+$").replace(",", ""))
    check("no typed amount on the buy box", pg.locator("#buy input").count() == 0)
    drag(-0.1); w = T("#buy .cur .g"); check("far left wins $5 and arms the slider", w == "+$5" and T("#buy .sl span") == f"Slide to buy NO · {T('#buy .cur .w >> nth=0')}", (w, T("#buy .sl span")))
    check("only the slider's row is lit", pg.locator("#buy .opts .opt.on").count() == 0 and "on" in pg.get_attribute("#buy .cur", "class"))
    drag(0.5); mid = num(T("#buy .cur .g")); check("the middle is in between", 5 < mid, mid)
    pg.screenshot(path=os.path.join(OUT, "buy-slider.png"))
    drag(1.1); most = num(T("#buy .cur .g")); check("far right takes all the book offers, still armed", most > mid and "on" in pg.get_attribute("#buy .sl", "class") and pg.locator("#buy .trk .cap").count() == 0, (mid, most))
    pg.click("#buy .opts .opt >> nth=0"); check("a preset takes over from the slider", "empty" in pg.get_attribute("#buy .cur", "class") and pg.locator("#buy .opts .opt.on").count() == 1)
    pg.click("#buy .opts .opt >> nth=0"); n = len(sent); slide(1)
    check("a full slide shows the paper result", "PAPER TRADE" in T("#buy .done") and "No trade was made" in T("#buy .done"), "")
    pg.screenshot(path=os.path.join(OUT, "buy-paper.png"))
    pg.click("#buy .btn"); check("Done closes", pg.locator("#buy").count() == 0)
    openbox(); pg.click("#buy .opts .opt >> nth=0")
    d = copy.deepcopy(BOOKS)
    for side, step in (("bids", -0.03), ("offers", 0.03)):
        for x in d["m2"]["marketData"].get(side, []): x["px"]["value"] = str(round(float(x["px"]["value"]) + step * (-1 if d else 1), 3))
    for x in d["m2"]["marketData"]["bids"]: x["px"]["value"] = str(round(float(BOOKS["m2"]["marketData"]["bids"][0]["px"]["value"]) - 0.04, 3))
    books["b"] = d; pg.wait_for_timeout(6500)
    check("a worse price disarms the slider and says so", "on" not in pg.get_attribute("#buy .sl", "class") and "Price changed" in T("#buy .det"), T("#buy .det"))
    books["b"] = BOOKS; pg.click("#buy .x"); check("the X closes", pg.locator("#buy").count() == 0)
    openbox(); pg.mouse.click(10, 10); check("tapping outside closes", pg.locator("#buy").count() == 0)
    # the box's book read also goes to the row behind it, when the relay's number for that row was confirmed long before
    import importlib.util, time
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "relay")); import rowmath
    side, fee = pg.get_attribute(".rw[data-s=m2]", "data-side"), float(pg.get_attribute(".rw[data-s=m2]", "data-f"))
    summ = rowmath.summarize(BOOKS["m2"]["marketData"], side, fee, [5, 10, 20, 50, 100, 200, 500, 1000])
    cheap = copy.deepcopy(BOOKS)
    for k in ("bids", "offers"):
        for x in cheap["m2"]["marketData"][k]: x["px"]["value"] = str(round(float(x["px"]["value"]) - 0.03, 3))
    odds = lambda: pg.inner_text(".rw[data-s=m2] .pod")
    for age, label, moves in ((60, "an old relay number gives way to the box's read, and stays that way", True), (0, "a fresh relay number stays on the row", False)):
        scope["rows"] = {"m2": {"at": 1000 - age, "s": summ, "m": [side, fee]}}; books["b"] = BOOKS; ready()
        pg.wait_for_function("document.getElementById('live').textContent.includes('relay')", timeout=20000)
        before = odds(); books["b"] = cheap; openbox(); pg.wait_for_timeout(6500)  # through at least one relay refresh
        after = odds(); check(label, (after != before and after == T("#buy .odds")) if moves else after == before, (before, after, T("#buy .odds")))
        pg.click("#buy .x")
    scope.pop("rows"); books["b"] = BOOKS
    bad = [x for x in sent if x[0] not in ("GET", "OPTIONS")]
    check("nothing but reads ever left the page", not bad, bad)
    pg.click(".rw[data-s=m1] a.pick"); pg.wait_for_selector("#buy .opts .opt"); r = pg.locator("#buy .opts .opt .r").first
    check("a return short of the odds is yellow, with the shortfall", "off" in r.get_attribute("class") and "\u2212" in r.inner_text(), (r.get_attribute("class"), r.inner_text()))
    pg.screenshot(path=os.path.join(OUT, "buy-off.png")); pg.click("#buy .x"); openbox()
    # yellow whenever the whole-number return is under what the odds would give, and only then
    cells = pg.eval_on_selector_all("#buy .opts .opt .r", "e=>e.map(x=>[x.className,x.childNodes[0].textContent,x.innerText])"); odds = int(T("#buy .odds"))
    want = [round((100 - odds) / odds * 100) - int(c[1].rstrip("%")) for c in cells]
    check("the flag follows the odds' return exactly", all(("off" in c[0]) == (d > 0) and (d <= 0 or f"\u2212{d})" in c[2]) for c, d in zip(cells, want)), (odds, cells)); pg.click("#buy .x")
    check("no position: no position block", pg.evaluate("!document.querySelector('#buy')")); openbox(); check("nothing held: block hidden", not pg.locator("#buy .pos").is_visible()); pg.click("#buy .x")
    held["p"] = {"m2": {"side": "NO", "qty": 346, "cost": 310, "title": "t"}}; ready(); pg.wait_for_selector(".rw[data-s=m2].own")
    openbox(); t = T("#buy .pos"); check("held: now, and a dash for after", "$310" in t and "+$36" in t and "\u2013" in t, t)
    pg.click("#buy .opts .opt >> nth=0"); a = pg.inner_text("#buy .pos .new"); first = float(row[0].strip("$").replace(",", ""))
    check("after = position plus the pick", f"${310 + first:,.0f}" in a and "+$86" in a, a)
    pg.screenshot(path=os.path.join(OUT, "buy-position.png")); pg.click("#buy .x")
    held["p"] = {"m2": {"side": "YES", "qty": 330, "cost": 302, "title": "t"}}; ready(); pg.wait_for_selector(".rw[data-s=m2].own")
    openbox(); pg.click("#buy .opts .opt >> nth=0"); t = T("#buy .pos")
    check("other side held: said so, no combined total", "other side" in t.lower() and pg.locator("#buy .pos .new").count() == 0, t)
    pg.click("#buy .x"); held["p"] = {}
    # live: only when the relay says this token may trade
    held["trade"] = {"max": 1000}; ready(); pg.wait_for_timeout(800)
    openbox(); check("live box says real money", T("#buy .mode") == "real money", T("#buy .sub"))
    third = pg.locator("#buy .opts .opt").nth(2)
    check("an amount over the limit is off", third.is_disabled() and "over $1,000 limit" in third.inner_text(), third.inner_text())
    drag(1.1); check("the slider stops at the trade limit, the rest striped", T("#buy .cur .w >> nth=0") == "$1,000" and pg.locator("#buy .trk .cap").count() == 1 and "on" in pg.get_attribute("#buy .sl", "class"), T("#buy .cur"))
    pg.screenshot(path=os.path.join(OUT, "buy-limit.png"))
    slide(1); pg.wait_for_selector("#buy .paper.ok"); o = orders.pop(); pg.click("#buy .btn"); openbox()
    check("at the limit: every contract at the limit price still fits $1,000", o["qty"] * o["limit"] <= 1000, o)
    pg.click("#buy .opts .opt >> nth=0"); pg.screenshot(path=os.path.join(OUT, "buy-live.png"))
    check("nothing sent before the slide", not orders)
    slide(1); pg.wait_for_selector("#buy .paper.ok"); o = orders[-1]
    check("one order, whole contracts under the cap", len(orders) == 1 and o["slug"] == "m2" and o["side"] == "NO" and isinstance(o["qty"], int) and 0.01 <= o["limit"] <= 0.99 and o["qty"] * o["limit"] <= 1000 and len(o["id"]) == 36, orders)
    check("filled screen", "BOUGHT" in T("#buy .done"), T("#buy .done")); pg.screenshot(path=os.path.join(OUT, "buy-filled.png")); pg.click("#buy .btn")
    for reply, word in (({"result": "none"}, "NOT FILLED"), ({"result": "rejected", "why": "nope"}, "NOT PLACED"), ({"result": "unknown"}, "UNKNOWN"), (None, "UNKNOWN")):
        held["reply"] = reply; n = len(orders); openbox(); pg.click("#buy .opts .opt >> nth=0"); slide(1); pg.wait_for_function("document.querySelector('#buy .done .paper') && !document.querySelector('#buy .paper.wait') || document.querySelector('#buy .done h4').textContent.startsWith('It may')")
        check(f"{word}: shown, and sent once", word in T("#buy .done") and len(orders) == n + 1, T("#buy .done")); pg.click("#buy .btn")
    held["p"] = {"m2": {"side": "YES", "qty": 330, "cost": 302, "title": "t"}}; ready(); pg.wait_for_selector(".rw[data-s=m2].own")
    openbox(); pg.click("#buy .opts .opt >> nth=0"); check("live, other side held: slider dead", "on" not in pg.get_attribute("#buy .sl", "class") and "off here" in T("#buy .det"), T("#buy .det"))
    pg.click("#buy .x"); held["p"] = {}
    # selling: from a position row's numbers, then the Sell chip
    held["reply"] = {"result": "filled"}; held["p"] = {"m2": {"side": "NO", "qty": 346, "cost": 297, "value": 308, "title": "t", "outcome": "o"}}
    pg.evaluate("localStorage.setItem('pw_held_open','1')")
    def tosell():
        ready(); pg.wait_for_selector(".hv2 .hr"); pg.wait_for_timeout(500)
        pg.click(".hv2 .hr .od"); pg.wait_for_selector("#buy .opts .opt"); pg.click("#buy .sx"); pg.wait_for_selector("#buy .sl")
    for trade in ({"max": 100}, None):
        held["trade"] = trade; ready(); pg.wait_for_selector(".hv2 .hr")
        with ctx.expect_page() as np: pg.click(".hv2 .hr .nm", position={"x": 5, "y": 5})
        np.value.close(); check("a position's name is still a link", pg.locator("#buy").count() == 0)
        pg.click(".hv2 .hr .wn"); pg.wait_for_selector("#buy .opts .opt"); check("a position's numbers open the buy box", "Slide to buy" in T("#buy .sl span") and "Sell" in T("#buy .pos .now"), T("#buy .pos"))
        pg.screenshot(path=os.path.join(OUT, "sell-chip.png")); pg.click("#buy .sx")
        names = [x.split()[0] for x in pg.locator("#buy .opts .opt").all_inner_texts()]
        opts = " | ".join(x.replace("\n", " ") for x in pg.locator("#buy .opts .opt").all_inner_texts())
        check("sell presets: all, half, all but 1", len(names) == 3 and "346" in opts and "173" in opts and "345" in opts and "All but 1" in opts, opts)
        check("sell slider dead until picked", "on" not in pg.get_attribute("#buy .sl", "class"))
        pg.click("#buy .opts .opt >> nth=2")
        check("armed with the count", "Slide to sell 345 NO · get $" in T("#buy .sl span") and "no less than" in T("#buy .det"), (T("#buy .sl span"), T("#buy .det")))
        pg.screenshot(path=os.path.join(OUT, "sell-picked.png"))
        check("no typed amount on the sell dialog either", pg.locator("#buy input").count() == 0)
        drag(-0.1); check("far left sells 1", "Slide to sell 1 NO" in T("#buy .sl span") and "1" in T("#buy .cur .w >> nth=0"), T("#buy .sl span"))
        drag(0.35); n1 = int(T("#buy .sl span").split()[3]); check("the slider sells by count, with get and P / L", 90 < n1 < 160 and "$" in T("#buy .cur .g") and "$" in T("#buy .cur .r") and pg.locator("#buy .opts .opt.on").count() == 0, T("#buy .cur"))
        pg.screenshot(path=os.path.join(OUT, "sell-slider.png"))
        drag(1.1); check("far right takes all that is held", "Slide to sell 346 NO" in T("#buy .sl span"), T("#buy .sl span"))
        n = len(sales); no = len(orders); slide(1)
        if trade:
            pg.wait_for_selector("#buy .paper.ok"); o = sales[-1]
            check("one sale, not capped by the buy limit, nothing bought", len(sales) == n + 1 and len(orders) == no and o["qty"] == 346 and o["side"] == "NO" and o["slug"] == "m2" and 0.01 <= o["limit"] <= 0.99 and "SOLD" in T("#buy .done"), sales)
            pg.screenshot(path=os.path.join(OUT, "sell-filled.png"))
        else:
            check("trading off: a paper sale, nothing sent", "PAPER TRADE" in T("#buy .done") and "Would have sold" in T("#buy .done") and len(sales) == n and len(orders) == no, T("#buy .done"))
        pg.click("#buy .btn")
    tosell(); pg.click("#buy .back"); check("back to buy", "Slide to buy" in T("#buy .sl span")); pg.click("#buy .x")
    held["p"] = {}; held["trade"] = {"max": 1000}
    scope["s"] = "public"; ready(); pg.wait_for_timeout(500); n = len(orders); openbox()
    check("a view-only token: paper box", T("#buy .mode") == "paper only")
    pg.click("#buy .opts .opt >> nth=0"); slide(1); check("and sliding sends nothing", "PAPER TRADE" in T("#buy .done") and len(orders) == n)
    # cash available: an amount over it is greyed with the shortfall, the slider stops there, paper or live
    import re
    def money(t):
        m = re.match(r"\$([\d.,]+)(K?)", t); return float(m[1].replace(",", "")) * (1000 if m[2] else 1)
    held["p"] = {}; scope["s"] = "full"
    for trade in ({"max": 100000}, None):
        held["trade"] = trade; held["bal"] = {"buyingPower": 3100}; ready(); pg.wait_for_timeout(500); openbox()
        stakes = [money(x) for x in pg.locator("#buy .opts .opt .w:first-child").all_inner_texts()]; cash = int((stakes[1] + stakes[2]) / 2); pg.click("#buy .x")
        held["bal"] = {"buyingPower": cash}; ready(); pg.wait_for_timeout(500); openbox(); third = pg.locator("#buy .opts .opt").nth(2)
        check("cash is shown at the top", T("#buy .cash b") == f"${cash:,}" and "cash" not in T("#buy .det").lower(), (T("#buy .cash"), T("#buy .det")))
        check("an amount over the cash is off, with the shortfall", third.is_disabled() and " short" in third.inner_text() and pg.locator("#buy .opts .opt").nth(1).is_enabled(), third.inner_text())
        drag(1.1); got = money(T("#buy .cur .w >> nth=0")); check("the slider stops at the cash, the rest striped", got <= cash and got > cash * (0.95 if trade else 0.98) and pg.locator("#buy .trk .cap").count() == 1 and "on" in pg.get_attribute("#buy .sl", "class"), (got, cash))
        pg.screenshot(path=os.path.join(OUT, "buy-cash.png"))
        if not trade:
            pg.evaluate("localStorage.setItem('pw_theme','light')"); ready(); openbox(); pg.screenshot(path=os.path.join(OUT, "buy-cash-light.png")); pg.evaluate("localStorage.removeItem('pw_theme')")
        pg.click("#buy .x")
    held["bal"] = {"buyingPower": 0}; ready(); pg.wait_for_timeout(500); openbox(); drag(0.5)
    check("no cash: every amount and the slider are off", all(pg.locator("#buy .opts .opt").nth(i).is_disabled() for i in range(3)) and "dead" in pg.get_attribute("#buy .rng", "class") and "on" not in pg.get_attribute("#buy .sl", "class"))
    pg.click("#buy .x"); held["bal"] = None; ready(); pg.wait_for_timeout(500); openbox()
    check("no cash figure: nothing shown, nothing greyed", not pg.locator("#buy .cash").is_visible() and pg.locator("#buy .opts .opt:disabled").count() == 0)
    pg.click("#buy .x"); del held["bal"]
    check("no page errors", not errs, errs); br.close()
print("ALL PASS" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
