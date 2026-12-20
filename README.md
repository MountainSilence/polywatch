# polywatch

Polymarket US watchlist: `polymarket_scan_v2.py` scans the public API, filters, and writes one static HTML page that GitHub Actions publishes to GitHub Pages
(https://mountainsilence.github.io/polywatch/). The page also refreshes the order books itself in the browser every 30 seconds.

The full handbook (working agreements, filter rules, design decisions, gotchas, open items) lives in the claude.ai Project "Polymarket" as `polywatch-handbook.md`. Read that first.

## Develop / test (no network needed)
```
TZ=America/Los_Angeles python3 dev/mock_scan.py   # runs the real scan on mock data -> dev/out/watchlist.html
python3 dev/browser_test.py                       # headless-browser check of the live-refresh JS (pip install playwright; playwright install chromium)
python3 dev/held_test.py                          # held-positions feature on mock data (fake relay responses; run mock_scan.py first)
python3 dev/mockup.py dev/mockups/*.json          # rendered phone-size mockups (430px, 2x) -> dev/out/mockups/*.png; --rows lists mock rows, --baseline renders the page as is
```
Saved design variants live in `dev/mockups/` (JSON: css + js + marks); see the docstring in `dev/mockup.py`.
Workflows: `scan.yml` (build + deploy, every ~5 min and on push), `timer.yml` (keeps scans re-triggering), `debug-book.yml` (prints one market's raw fields and book to the Actions log), `cors-check.yml` (one-off).
