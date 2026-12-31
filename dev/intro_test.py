"""The opening animation and the held panel's shade. Run dev/mock_scan.py first."""
from playwright.sync_api import sync_playwright
from pwsite import route_site, SITE
ok = True
def check(name, cond):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name)
intro = "document.documentElement.classList.contains('intro')"
with sync_playwright() as p:
    b = p.chromium.launch()
    def open_page(**kw):
        pg = b.new_context(viewport={"width": 390, "height": 780}, **kw).new_page(); errs = []
        pg.on("pageerror", lambda e: errs.append(str(e))); route_site(pg, intro=True); pg.goto(SITE); return pg, errs
    pg, errs = open_page()
    check("opening starts hidden", pg.evaluate(intro) and not pg.is_visible(".vw[data-v=main]"))
    pg.wait_for_timeout(2600)
    check("opening ends with the page shown", not pg.evaluate(intro) and pg.is_visible(".vw[data-v=main]") and not pg.evaluate("document.getAnimations().length"))
    pg.evaluate("sessionStorage.setItem('pw_still','1')"); pg.reload()
    check("the page's own reload skips it", not pg.evaluate(intro))
    pg.reload()
    check("a refresh plays it again", pg.evaluate(intro))
    url = pg.url; pg.wait_for_selector(".rw", state="attached"); pg.mouse.click(120, 200)
    check("a tap skips it and opens nothing", not pg.evaluate(intro) and pg.url == url and len(pg.context.pages) == 1)
    check("no errors", not errs)
    back = "document.dispatchEvent(new Event('visibilitychange'))"
    pg, errs = open_page()
    pg.wait_for_timeout(2600); pg.evaluate(back)
    check("coming back the same day: no opening", not pg.evaluate(intro))
    pg.evaluate("localStorage.setItem('pw_intro_day','2000-01-01')"); pg.evaluate(back)
    check("coming back on a new day plays it", pg.evaluate(intro))
    pg.wait_for_timeout(2600); pg.evaluate(back)
    check("and only once", not pg.evaluate(intro) and pg.is_visible(".vw[data-v=main]") and not errs)
    pg, errs = open_page(reduced_motion="reduce")
    check("reduced motion: no opening", not pg.evaluate(intro))
    pg.wait_for_selector(".rw")
    pg, errs = open_page()
    pg.wait_for_timeout(2600)
    pg.evaluate("""()=>{const d=document.createElement('details');d.className='hd2';d.innerHTML="<summary>held</summary>";const l=document.createElement('div');l.className='hv2';l.style.height='600px';document.getElementById('held').replaceChildren(d,l)}""")
    pg.click(".hd2>summary"); pg.wait_for_timeout(100)
    check("opening the panel moves what is below it", pg.evaluate("document.getAnimations().length") >= 2)
    pg.wait_for_timeout(600)
    pg.evaluate("""()=>{const d=document.createElement('details');d.className='hd2';d.open=true;d.innerHTML="<summary>held</summary>";const l=document.createElement('div');l.className='hv2';l.style.height='600px';document.getElementById('held').replaceChildren(d,l)}""")  # the redraw after the animation dropped the stand-in
    tops="()=>[document.querySelector('header').getBoundingClientRect().top,document.querySelector('.hd2').getBoundingClientRect().top-document.querySelector('header').offsetHeight,scrollY]"
    pg.evaluate("scrollTo(0,500)"); pg.wait_for_timeout(100)
    h, s, y = pg.evaluate(tops)
    check("scrolled past the list: header and positions bar stay at the top", y > 300 and abs(h) < 1 and abs(s) < 1)
    pg.click(".hd2>summary"); pg.wait_for_timeout(700)
    check("closing it from down the page goes to the top", pg.evaluate("scrollY") == 0 and not pg.is_visible(".hv2") and not errs)
    b.close()
raise SystemExit(0 if ok else 1)
