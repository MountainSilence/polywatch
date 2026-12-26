"""Run the scan and write what gets published. The screening itself (which markets are candidates, how each row's numbers are worked out) is in screen.py, which the relay will share;
this file writes the row list (rows.json) and the relay's candidate list (candidates.json) from what it returns, and has page.py build the page itself (page.css and page.js in an HTML shell). GitHub Actions runs it on a timer."""
import json, os, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # screen.py and page.py sit next to this file (dev/mock_scan.py runs this file by path, which does not add its folder)
import page, screen
from screen import TAKER_FEE

HTML_FILE = os.environ.get("HTML_FILE", "watchlist.html")
ON_GITHUB = bool(os.environ.get("GITHUB_ACTIONS"))

S = screen.run(cfg=screen.Config(full="--full" in sys.argv))  # --full: download every event, to check the date filter isn't losing anything
events, shortlist, raw, results, near, now, book_drop = S.events, S.shortlist, S.raw, S.results, S.near, S.cfg.now, S.tally.book_drop
if ON_GITHUB:
    # fail the run, keeping the last good page online, rather than publish a broken list
    failed = sum(n for k, n in book_drop.items() if k.startswith("ERROR"))
    if not events or failed > len(shortlist) * 0.1:
        sys.exit(f"Not publishing: {len(events)} events, {failed} failed book requests")
for kind in ("n", "d"):
    hit = [r for r in results if r.get("kind") == kind]
    print(f"Flag {kind}: {len(hit)} of {len(results)} rows;", "; ".join(f"{r['ev']} | {r['opt']}" for r in hit[:12]))
print("Unflagged sample:", "; ".join(f"{r['ev']}" for r in [r for r in results if not r.get("kind")][:12]))
print("assetPriceTerms seen:", [raw[r["slug"]]["market"].get("assetPriceTerms") for r in results if raw[r["slug"]]["market"].get("assetPriceTerms")][:3])
for r in results[:5]:
    print(f"- {r['q']} | {r['opt']} | {r['dates']}")
sample = [r["slug"] for r in results[:2]] or [c["slug"] for c in shortlist[:2]]
with open("sample.json", "w", encoding="utf-8") as f: json.dump([raw[x] for x in sample], f, indent=1)

page.build(HTML_FILE, ON_GITHUB)
# the relay reads this (public: slugs and end times only) to know which books to keep fresh: every row on the page, watching ones included
with open(os.path.join(os.path.dirname(os.path.abspath(HTML_FILE)), "candidates.json"), "w", encoding="utf-8") as f:
    json.dump({"generated": int(time.time()), "slugs": [m["slug"] for m in results + near],
               "mkts": {k: [round(oi, 2), None if t is None else round(t, 3)] for k, (oi, t) in S.mkts.items()},  # whole-market open interest and turnover by event, markets under the floor included: the relay uses them when it cannot total a market itself
               "ends": {m["slug"]: int(m["end_dt"].timestamp()) for m in results + near},  # ends: when each market ends (epoch s), the same time the rows carry as data-e
               "meta": {m["slug"]: [m["side"], m.get("fee") or TAKER_FEE] for m in results + near}}, f, separators=(",", ":"))  # meta: the side and fee each row uses, so the relay can read a book the way the page does
# the row list (rows.json): everything about each row that does not change second to second, plus the book summary at scan time ("s", the same shape the relay's /rows serves). The page draws all its rows from it.
with open(os.path.join(os.path.dirname(os.path.abspath(HTML_FILE)), "rows.json"), "w", encoding="utf-8") as f:
    json.dump({"v": 1, "generated": int(time.time()), "asof": now.timestamp(), "rows": [screen.row_json(m, raw) for m in results + near]}, f, separators=(",", ":"))  # asof: the scan's clock, which the countdowns and ages in the HTML are measured from
if not ON_GITHUB:
    subprocess.run(["view", os.path.abspath(HTML_FILE)], check=False)
