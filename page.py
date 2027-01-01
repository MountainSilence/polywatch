"""The page itself: page.css and page.js wrapped in the HTML shell. It holds no market data (the rows come from rows.json or the relay when it is opened), so it can be built and published without a scan.
polymarket_scan_v2.py calls build() after a scan; a push that only touches page files runs `python3 page.py` instead, which builds the page next to the row list that is already online (see .github/workflows/scan.yml)."""
import hashlib, json, os, sys, time
import urllib.request as ur
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
from screen import BASE, DAYS_AHEAD, MIN_PROFIT, PRICE_CAP

SITE = "https://mountainsilence.github.io/polywatch/"
RELAY_URL = os.environ.get("RELAY_URL", "https://polywatch-relay-production.up.railway.app")  # public address; the bearer token lives only on Rob's phone
DESC = "A new way to look at Polymarket."  # the link preview's second line (Rob, 2027-01-01)
WINS = (50, 100, 200)  # every row shows the stake needed to win each of these (as far as its book goes)
VIEWS = (("main", "Main", ""), ("sports", "Sports", "sports"), ("short", "Short-cycle", "short"))  # key, name, candidate class

# light or dark, decided before first paint: the saved choice (pw_theme), else the phone's own setting (Automatic)
THEME = "<script>(()=>{const m=matchMedia('(prefers-color-scheme: light)'),apply=()=>{let t=null;try{t=localStorage.getItem('pw_theme')}catch(e){}t=window.pwTheme||t;document.documentElement.classList.toggle('lt',t==='light'||(t!=='dark'&&m.matches))};apply();m.addEventListener('change',apply);window.pwApply=apply})();</script>"

def read(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f: return f.read()

# the opening animation plays on an opened or refreshed page, not on the page's own reloads (they set pw_still)
BOOT = "<script>(()=>{let still=0;try{still=sessionStorage.getItem('pw_still');sessionStorage.removeItem('pw_still')}catch(e){}if(still||document.hidden||matchMedia('(prefers-reduced-motion:reduce)').matches)return;const c=document.documentElement.classList;c.add('intro');setTimeout(()=>c.remove('intro'),4000)})();</script>"

def html(on_github):
    """The page and its version: a hash of the finished page, so it changes exactly when the page does; an open page reloads itself in full only then."""
    css, js = read("page.css"), read("page.js")
    for k, v in {"__RELAY__": RELAY_URL, "__BASE__": BASE, "__CAP__": str(PRICE_CAP), "__MIN__": str(MIN_PROFIT), "__WINS__": json.dumps(list(WINS)), "__DAYS__": str(DAYS_AHEAD)}.items(): js = js.replace(k, v)
    live_js = "<script>" + js + "</script>"
    # go() is the full reload, used only for a new page version; the timestamp in the URL dodges the cached copy
    reload_js = ("<script>const go=()=>{try{sessionStorage.setItem('pw_still','1')}catch(e){}const q=new URLSearchParams(location.search);q.set('t',Date.now());location.replace(location.pathname+'?'+q)};</script>"
                 if on_github else "")
    page = (f"<!doctype html><html class='jsrc'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><link rel='apple-touch-icon' href='apple-touch-icon.png'><link rel='icon' type='image/png' sizes='32x32' href='favicon-32.png'><meta name='apple-mobile-web-app-title' content='Polywatch'><title>Polywatch</title><meta name='description' content='{DESC}'><meta property='og:type' content='website'><meta property='og:url' content='{SITE}'><meta property='og:title' content='Polywatch'><meta property='og:description' content='{DESC}'><meta property='og:image' content='{SITE}og-icon.png'><meta name='twitter:card' content='summary'><style>{css}</style>{THEME}{BOOT}</head><body><div class='wrap'>"
            f"<header><h1><svg viewBox='0 0 32 32' aria-hidden='true'><rect width='32' height='32' fill='#0f1626'/><g transform='translate(16 16) scale(1.18) translate(-16 -16)'><circle class='trk' cx='16' cy='16' r='10.2' fill='none' stroke='#2a3a55' stroke-width='3.2'/><circle class='arc' cx='16' cy='16' r='10.2' fill='none' stroke='#bef264' stroke-width='3.2' stroke-linecap='round' stroke-dasharray='57.7 64.1' transform='rotate(-90 16 16)'/><path class='pct' d='M18.8 12.9L13.2 19.1' stroke='#fff' stroke-width='1.4'/><circle class='pct' cx='13.9' cy='13.9' r='1.1' fill='none' stroke='#fff' stroke-width='1.1'/><circle class='pct' cx='18.1' cy='18.1' r='1.1' fill='none' stroke='#fff' stroke-width='1.1'/></g></svg>Polywatch</h1><span id='live' class='livestamp'></span><button type='button' id='mbtn' aria-label='Menu'><i></i><i></i><i></i></button></header><div id='below'><div id='held'></div>"
            # the filter line (with the view chip) sits under the positions bar (and its list); one view shows at a time, each its own container so day bars, sub-bars and drawers never mix
            "<div id='fbar'></div>"
            f"{''.join(f'<div class=vw data-v={k}' + ('' if k == 'main' else ' hidden') + '></div>' for k, _, _ in VIEWS)}"
            + f"</div></div>{live_js}{reload_js}</body></html>")
    ver = hashlib.sha1(page.encode()).hexdigest()[:12]
    return page.replace("__VER__", ver), ver

def build(html_file, on_github=False):
    """Write the page to html_file and version.txt next to it."""
    page, ver = html(on_github)
    with open(html_file, "w", encoding="utf-8") as f: f.write(page)
    with open(os.path.join(os.path.dirname(os.path.abspath(html_file)), "version.txt"), "w", encoding="utf-8") as f: f.write(ver)

def keep_data(folder, fetch=None):
    """Copy the row list and the relay's candidate list that are online now into folder. Raises when either is missing or malformed."""
    fetch = fetch or (lambda name: ur.urlopen(f"{SITE}{name}?t={int(time.time())}", timeout=15).read())
    got = {name: fetch(name) for name in ("rows.json", "candidates.json")}
    if not json.loads(got["rows.json"])["rows"] or not json.loads(got["candidates.json"])["slugs"]: raise ValueError("the list online is empty")
    for name, body in got.items():
        with open(os.path.join(folder, name), "wb") as f: f.write(body)

if __name__ == "__main__":  # page only, no scan: exits with an error when the list online cannot be read, and the workflow then runs the scan
    out = os.environ.get("HTML_FILE", "watchlist.html")
    keep_data(os.path.dirname(os.path.abspath(out)))
    build(out, bool(os.environ.get("GITHUB_ACTIONS")))
    print("page built, row list kept from the last scan")
