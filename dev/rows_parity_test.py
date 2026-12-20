"""The page's own row math (summarize, used when the relay isn't available) must reproduce dev/fixtures/rows.json, which is generated from the scan's
Python (dev/make_fixtures.py) and is also what the relay's rowmath.py is tested against. Needs dev/mock_scan.py output (the page source) and playwright.
Usage: python3 dev/rows_parity_test.py"""
import json, os, subprocess, sys
from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__)); PAGE = os.path.join(HERE, "out", "watchlist.html")
fx = json.load(open(os.path.join(HERE, "fixtures", "rows.json")))
ok = True
def check(name, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, extra if not cond else "")

r = subprocess.run([sys.executable, os.path.join(HERE, "make_fixtures.py"), "--check"], capture_output=True, text=True)
check("fixtures are what the scan's Python builds now", r.returncode == 0, r.stdout.strip())
html = open(PAGE, encoding="utf-8").read()
a, b = html.index("const num=v=>"), html.index("function paint(")
block = html[a:b]
with sync_playwright() as p:
    br = p.chromium.launch(); pg = br.new_page(); pg.set_content("<html></html>")
    got = pg.evaluate("""([block,cap,cases,tiers])=>{const f=new Function('CAP',block+';return summarize')(cap);return cases.map(c=>f(c.md,c.side,c.fee,tiers))}""", [block, fx["cap"], fx["cases"], fx["tiers"]])
    br.close()
def close(a, b):
    if isinstance(a, dict): return isinstance(b, dict) and set(a) == set(b) and all(close(a[k], b[k]) for k in a)
    if isinstance(a, list): return isinstance(b, list) and len(a) == len(b) and all(close(x, y) for x, y in zip(a, b))
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool): return abs(a - b) <= 2e-6
    return a == b
bad = [c["name"] for c, g in zip(fx["cases"], got) if not close(g, c["expected"])]
check(f"page summarize() reproduces all {len(fx['cases'])} fixture cases", not bad, bad)
# the scan's own row_summary (written into rows.json for every row) must reproduce them too: its source is cut out of the scan script, which cannot be imported (it runs on import)
src = open(os.path.join(HERE, "..", "polymarket_scan_v2.py"), encoding="utf-8").read()
ns = {}
exec(src[:src.index("MIN_MARKET_OI = ")], ns)  # constants, cost, walk_ladder
exec(src[src.index("def num(v):"):src.index("\n\n", src.index("def num(v):"))], ns)
exec(src[src.index("def norm_px"):src.index("book_drop = Counter()")], ns)  # norm_px, parse_levels, ROW_TIERS, row_summary
assert list(ns["ROW_TIERS"]) == fx["tiers"], (ns["ROW_TIERS"], fx["tiers"])
bad = [c["name"] for c in fx["cases"] if not close(ns["row_summary"](c["md"], c["side"], c["fee"]), c["expected"])]
check(f"scan row_summary() reproduces all {len(fx['cases'])} fixture cases", not bad, bad)
sys.exit(0 if ok else 1)
