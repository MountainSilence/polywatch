"""Serves the mock page the way GitHub Pages does, for the browser tests: the page is on the real https origin (so localStorage persists and the
page's fetch of rows.json works; file:// pages cannot fetch it), and rows.json comes from dev/out/rows.json (written by dev/mock_scan.py).
    route_site(pg)                      # normal
    route_site(pg, rows_status=404)     # rows.json missing
    route_site(pg, rows_body='...')     # a different rows.json
    route_site(pg, intro=True)          # keep the opening animation (off by default, so tests can read the page at once)"""
import os
HERE = os.path.dirname(os.path.abspath(__file__)); OUT = os.path.join(HERE, "out")
PAGE = os.path.join(OUT, "watchlist.html"); ROWS = os.path.join(OUT, "rows.json")
SITE = "https://mountainsilence.github.io/polywatch/"


def route_site(pg, rows_status=200, rows_body=None, intro=False, scheme="dark"):
    if scheme: pg.emulate_media(color_scheme=scheme)  # the page follows the phone by default, and a headless browser says light
    if not intro: pg.add_init_script("try{sessionStorage.setItem('pw_still','1')}catch(e){}")
    page = open(PAGE, encoding="utf-8").read(); rows = rows_body if rows_body is not None else open(ROWS, encoding="utf-8").read()
    def h(r):
        if r.request.url.split("?")[0].endswith("rows.json"):
            return r.fulfill(status=rows_status, content_type="application/json", body=rows if rows_status == 200 else "")
        r.fulfill(status=200, content_type="text/html", body=page)
    pg.route(SITE + "**", h)
