"""Render the real Polywatch page (mock data) at phone size and apply a design variant, so chats can show Rob a *rendered* mockup.

Usage (from the repo root):
    python3 dev/mockup.py dev/mockups/held-dot-C-second-line.json            # one variant -> dev/out/mockups/<name>.png
    python3 dev/mockup.py dev/mockups/*.json                                 # several
    python3 dev/mockup.py --rows                                             # list mock row slugs, sides, positions
    python3 dev/mockup.py --baseline                                         # the page with no variant
Options: --rebuild (re-run dev/mock_scan.py), --out DIR, --height PX (clip height; default 650, 0 = full page).

A variant is a small JSON file:
    {"name": "...", "description": "...",
     "css": "extra CSS injected into <head>",
     "js": "(marks) => { ... }",            # runs after the page's live refresh has settled; marks is the object below
     "marks": {"m3": "same", "m2": "opp"},  # free-form per-row flags the JS can use (slugs from --rows)
     "height": 650}                         # optional clip height
The page is loaded the way the browser tests load it (pwsite.route_site: the real https origin, rows.json from dev/out), with gateway book requests answered from
dev/out/books.json, viewport 430 px wide at device scale factor 2 (Rob's iPhone). Nothing touches the network.
Setup if missing:  pip install playwright && playwright install chromium
"""
import argparse, glob, json, os, subprocess, sys
from pwsite import SITE, route_site

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); OUT = os.path.join(HERE, "out")
PAGE = os.path.join(OUT, "watchlist.html"); BOOKS = os.path.join(OUT, "books.json")
W = 430


def build(force):
    if force or not (os.path.exists(PAGE) and os.path.exists(BOOKS)):
        env = dict(os.environ, TZ="America/Los_Angeles")
        subprocess.run([sys.executable, os.path.join(HERE, "mock_scan.py")], cwd=ROOT, env=env, check=True,
                       stdout=subprocess.DEVNULL)


def load(br, books):
    def handler(route):
        u = route.request.url
        if u.endswith("/book"):
            route.fulfill(status=200, content_type="application/json", headers={"access-control-allow-origin": "*"},
                          body=json.dumps(books[u.split("/")[-2]]))
        else:
            route.fulfill(status=404, body="")
    ctx = br.new_context(viewport={"width": W, "height": 900}, device_scale_factor=2)
    pg = ctx.new_page()
    pg.route("https://gateway.polymarket.us/**", handler)
    route_site(pg)  # the https origin: a file:// page cannot fetch rows.json
    pg.goto(SITE)
    pg.wait_for_function("document.getElementById('live').textContent.includes('ago')", timeout=15000)
    return ctx, pg


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("variants", nargs="*", help="variant JSON files")
    ap.add_argument("--rows", action="store_true", help="list mock rows and exit")
    ap.add_argument("--baseline", action="store_true", help="render the page with no variant")
    ap.add_argument("--rebuild", action="store_true", help="re-run dev/mock_scan.py first")
    ap.add_argument("--out", default=os.path.join(OUT, "mockups"))
    ap.add_argument("--height", type=int, default=None, help="clip height in CSS px; 0 = full page")
    a = ap.parse_args()
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        sys.exit("playwright missing: pip install playwright && playwright install chromium")
    build(a.rebuild)
    books = json.load(open(BOOKS))
    os.makedirs(a.out, exist_ok=True)
    jobs = [None] if a.baseline else []
    for pat in a.variants:
        jobs += [json.load(open(f)) | {"_file": f} for f in sorted(glob.glob(pat))]
    if not jobs and not a.rows:
        ap.error("give variant files, --baseline, or --rows")
    with sync_playwright() as p:
        br = p.chromium.launch()
        if a.rows:
            ctx, pg = load(br, books)
            for r in pg.evaluate("""()=>[...document.querySelectorAll('.rw[data-s]')].map(r=>({s:r.dataset.s,side:r.dataset.side,
                watching:!!r.closest('.wd'),title:r.querySelector('.title').textContent.slice(0,50)}))"""):
                print(r["s"], r["side"], "watching" if r["watching"] else "listed", r["title"])
            ctx.close()
        for v in jobs:
            ctx, pg = load(br, books)
            name = "baseline" if v is None else v["name"]
            h = a.height if a.height is not None else (0 if v is None else v.get("height", 650))
            if v:
                if v.get("css"):
                    pg.add_style_tag(content=v["css"])
                if v.get("js"):
                    pg.evaluate(v["js"], v.get("marks", {}))
                pg.wait_for_timeout(300)
            path = os.path.join(a.out, name + ".png")
            if h:
                pg.screenshot(path=path, clip={"x": 0, "y": 0, "width": W, "height": h})
            else:
                pg.screenshot(path=path, full_page=True)
            print("wrote", path)
            ctx.close()
        br.close()


if __name__ == "__main__":
    main()
