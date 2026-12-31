"""The menu (top right) and light mode: python3 dev/mock_scan.py first. Automatic by default and following the phone's setting, the choice kept across a reload, the token saved and cleared from the menu. No network."""
import os, sys
from playwright.sync_api import sync_playwright
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pwsite import route_site, SITE

bad = 0
def check(name, ok, got=""):
    global bad
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {got}"))
    bad += not ok

LT = "document.documentElement.classList.contains('lt')"
ON = "[...document.querySelectorAll('.mn .seg button.on')].map(b=>b.dataset.t).join()"
with sync_playwright() as p:
    br = p.chromium.launch()
    ctx = br.new_context(viewport={"width": 430, "height": 860}, color_scheme="light")
    pg = ctx.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.route("https://gateway.polymarket.us/**", lambda r: r.fulfill(status=404, body=""))
    pg.route("https://polywatch-relay-production.up.railway.app/**", lambda r: r.fulfill(status=404, headers={"access-control-allow-origin": "*", "access-control-allow-headers": "authorization"}, body=""))
    route_site(pg, scheme=None); pg.goto(SITE); pg.wait_for_function("document.documentElement.classList.contains('built')")
    bg = lambda: pg.evaluate("getComputedStyle(document.body).backgroundColor")
    check("nothing saved: a light phone gets light mode", pg.evaluate(LT) and bg() == "rgb(243, 245, 249)", bg())
    pg.emulate_media(color_scheme="dark"); pg.wait_for_timeout(100)
    check("automatic follows the phone to dark", not pg.evaluate(LT) and bg() == "rgb(11, 15, 25)", bg())
    pg.click("#mbtn")
    check("the menu opens with Automatic chosen", pg.evaluate(ON) == "auto", pg.evaluate(ON))
    pg.click(".mn [data-t=light]")
    check("Light applies at once on a dark phone", pg.evaluate(LT) and pg.evaluate(ON) == "light")
    pg.reload(); pg.wait_for_function("document.documentElement.classList.contains('built')")
    check("Light is kept across a reload", pg.evaluate(LT))
    pg.click("#mbtn"); pg.click(".mn [data-t=auto]")
    check("Automatic drops the saved choice", not pg.evaluate(LT) and pg.evaluate("localStorage.getItem('pw_theme')") is None)
    pg.fill(".mn input", "  " + "t" * 30 + " "); pg.click(".mn .save")
    check("Save keeps the token, trimmed", pg.evaluate("localStorage.getItem('pw_tok')") == "t" * 30)
    check("the menu says it is linked", "Linked on this phone" in pg.inner_text(".mn .st"))
    pg.fill(".mn input", ""); pg.click(".mn .save")
    check("saving an empty field unlinks", pg.evaluate("localStorage.getItem('pw_tok')") is None and "Not linked" in pg.inner_text(".mn .st"))
    pg.click("#menu .x")
    check("the close button removes the menu", pg.query_selector("#menu") is None)
    check("no page errors", not errs, errs)
    br.close()
sys.exit(1 if bad else 0)
