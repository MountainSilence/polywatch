# polywatch

Polymarket US watchlist: `polymarket_scan_v2.py` calls `screen.py` (which markets are candidates and how each row's numbers are worked out; no page, no files, so the relay can share it later), then writes `rows.json` and `candidates.json`; `page.py` wraps `page.css` and `page.js` in the static HTML page. GitHub Actions publishes them to GitHub Pages
(https://mountainsilence.github.io/polywatch/). The page also refreshes the order books itself in the browser every 30 seconds.

The private relay service (Railway; holds the Polymarket key, serves positions and per-row numbers) is in `relay/`; see `relay/README.md` (the old separate repo `polywatch-relay` is archived; its history ends where this folder starts).

Project notes (working agreements, design decisions, open items) live in the claude.ai Project "Polymarket". Start with `CTX_hub.md`.

## Develop / test (no network needed)
```
python3 dev/run_tests.py                          # everything at once, about a minute; `page`, `relay` or test names (`held filters`) run a part
TZ=America/Los_Angeles python3 dev/mock_scan.py   # runs the real scan on mock data -> dev/out/watchlist.html
python3 dev/golden_test.py                        # the screening's output on mock data must match dev/golden/ (--update after a MEANT change; needs no browser)
python3 dev/browser_test.py                       # headless-browser check of the live-refresh JS (pip install playwright; playwright install chromium)
python3 dev/held_test.py                          # held-positions feature on mock data (fake relay responses; run mock_scan.py first)
(cd relay && python3 -m unittest discover -s tests)    # the relay's tests (needs aiohttp and cryptography)
python3 dev/mockup.py dev/mockups/*.json          # rendered phone-size mockups (430px, 2x) -> dev/out/mockups/*.png; --rows lists mock rows, --baseline renders the page as is
```
Saved design variants live in `dev/mockups/` (JSON: css + js + marks); see the docstring in `dev/mockup.py`.
Workflows: `scan.yml` (build + deploy, on a timer and on push; a push that changed only page files publishes them with the row list already online and then starts a scan; a push that changed only `relay/`, `dev/` or notes does nothing), `timer.yml` (keeps scans re-triggering), `debug-book.yml` (prints one market's raw fields and book to the Actions log), `cors-check.yml` (one-off).
