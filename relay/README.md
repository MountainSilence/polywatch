# polywatch relay

Small always-on service for [Polywatch](https://github.com/MountainSilence/polywatch). It lives in the `relay/` folder of that repo (it used to be the separate repo `polywatch-relay`), so it can share code with the scan (`screen.py`) instead of copying it. It holds the
Polymarket US API key server-side, polls the account's positions while a page is asking, and serves a minimal,
token-protected `GET /positions` to the Polywatch page so rows can show a HELD marker.
Positions never go into the public page or repo.

This is the seed of a larger relay: later the same process can own a WebSocket connection for
live order books. Today it only does REST polling.

## Endpoints

- `GET /health` — no auth; `{ok, lastSuccessAgeSec, lastError}`. No position data.
- `GET /positions` — requires `Authorization: Bearer <RELAY_TOKEN>`. Returns
  `{"asOf": <epoch s>, "positions": {"<market slug>": {"side": "YES"|"NO", "qty": <contracts>, "cost": <dollars paid or null>, "value": <dollars it is worth now (API cashValue) or null>, "title": "<market title>", "outcome": "<outcome, empty for plain Yes/No markets>", "event": "<the event's slug, when known; the page builds the market link from it>"}}}`. Returns 503 if the last
  successful poll is older than `STALE_SECONDS`, so the page never shows stale markers as current.
  `balance` is the numeric fields of the account's USD entry from `GET /v1/account/balances` (e.g. buying power), or null if that call is failing or stale. Expired (settled) positions are left out; only live ones count as held.
- `GET /books` — requires the same bearer token. Returns `{"asOf": <epoch s>, "staleAfter": <s>, "books": {"<slug>": {"at": <epoch s fetched>, "d": <the gateway book JSON as fetched>}}}`, gzip-compressed when the client accepts it. The books are public data: the scan's candidate markets (read from `CANDIDATES_URL`, the `candidates.json` the scan publishes next to the page) plus the held markets. A book that failed to fetch is absent; the page treats a book older than `staleAfter` seconds as missing and fetches that one directly.
- **Closed positions in `/positions`:** `closed` lists what closed in the last 8 hours, newest first (a market still held is listed only when the side sold is the opposite of the side held): `{slug, title, outcome, result: "won"|"lost"|"sold"|"settled", cost|null, pnl, at, side?: "YES"|"NO", event?}`. Read from `GET /v1/portfolio/activities` (at most every 60 s, and when the set of held markets changes): position resolutions, plus trades that carry a non-zero `realizedPnl` (early sales). A failed read keeps the last list and leaves positions alone. Log lines (no values): `closed: positions=`, `closed unavailable:`, `activity shape`.
- `GET /losses` — every past loss of the account whose full token this is (the public token gets 401). `{losses: [{slug, title, outcome, side|null, how: "lost"|"sold", bought|null, at, odds|null, exit|null, loss, cost|null, event?}], since, complete}`, newest close first. Read from all pages of `GET /v1/portfolio/activities` (at most 200 pages of 100; `complete` false if cut off), kept 5 minutes or until the held set changes. One row per stay in a market: a losing settlement and/or sales at a loss; sales at a gain are not netted in. `/positions` carries `history: true`. Log line (counts only): `losses: rows= activities= complete= no_odds= no_bought=`.
- **Market totals in `/positions`:** each position's `m` is `[open interest, turnover|null]` of its whole market, or null while unknown (never the outcome's own figure in its place). Source: the scan's total (`mkts` in `candidates.json`); for a lone outcome its own book; otherwise the event's live outcomes added up (books already held first, the rest over paced REST, refreshed every 10 minutes while a page asks). Log line (counts only): `held totals: markets= from_scan= unknown=`.
- **End times in `/positions`:** each position's `end` (epoch seconds) comes from, in order: the end time the scan publishes for that market in `candidates.json` (`ends`); otherwise the earliest of the market record's `endDate`, a deadline written in its title or slug (11:59 PM Eastern), and the event's own `endDate` (`GET {gateway}/events?slug=<eventSlug>`, cached 1 h; log line `event end lookup: resolved= unresolved=`). Market `endDate`s are padded about two weeks past the real end, which is why the event's date is looked up.

- `POST /order` — a real buy. `Authorization: Bearer <RELAY_TOKEN>` only (the public and second-account tokens get 401), and only when `MAX_TRADE` is above 0 (else 403). Body `{"id": "<uuid, once>", "slug", "side": "YES"|"NO", "qty": <whole contracts>, "limit": <worst price for that side, 0.01-0.99>}`. Sends one fill-or-kill limit order to `POST /v1/orders` (`price.value` is the YES price, so NO sends `1 - limit`) and **never retries**. Refused: more than `MAX_TRADE` (`qty` x limit plus fee), a repeated `id`, a second order while one is in flight, or buying against a held side. Answers `{"result": "filled"|"partial"|"none"|"rejected"|"unknown", "filled", "why"}`; `unknown` means check Polymarket. Logs the result only. `/positions` carries `"trade": {"max": <MAX_TRADE>}` when the token may trade; the page is paper only otherwise.
- `POST /sell` — a real sale of a held position, same token and `MAX_TRADE` switch as `/order` (0 = 403), but **not capped** by it. Body `{"id", "slug", "side": held side, "qty": <contracts, up to what is held>, "limit": <lowest price for that side, 0.01-0.99>}`. The positions are read afresh before sending; refused if the side isn't held, `qty` is more than held, or that read fails. Sends one fill-or-kill limit order with intent `SELL_LONG`/`SELL_SHORT` (NO sends `1 - limit`), never retried; same answers, `id` and one-at-a-time rules as `/order`. Each position in `/positions` also carries `fee` (the market's coefficient) when the market is on a list.
- **Stops (log-only)**, `stops.py`: `POST /stop` `{"slug", "side": held side, "price": <of that side, 0.01-0.98, under the best bid>}` sets or moves a stop on a held position of more than 1 contract; `POST /stop/remove` `{"slug"}`. `RELAY_TOKEN` only; `MAX_TRADE` does not matter. **Nothing places an order.** A stop fires when the side's best bid has stayed at or under the price for `STOP_HOLD_SECONDS` while the market is open (no bids at all counts); it then records what selling everything but 1 contract into the book would have brought. Watching runs with no page open: its own markets-stream connection for the watched markets, with the public REST book for anything it has not delivered. Stops on positions that are gone are dropped. `/positions` (owner's token) carries `stops: {slug: {side, price, set, state: "armed"|"fired", watching?, fired?}}` and `stopInfo: {test, hold, durable}`. Logs are counts only (`stops:`).
- `GET /rows` — requires `Authorization: Bearer <RELAY_TOKEN>` or, if set, `<PUBLIC_TOKEN>`. Per-row summaries computed here (`rowmath.py`) from the same books, so the page doesn't have to: `{"asOf", "staleAfter", "scope": "full"|"public", "tiers": [5,10,20,50,100,200,500,1000], "rows": {"<slug>": {"at": <epoch s>, "m": [side, fee] (present only when the scan published them for that slug; the page uses the lines only if they match its own row), "s": {"o": 1|0 open, "p": YES probability, "L": null | {"p0": best buy price, "w": {"<win size>": [stake, contracts]} for each size the book can pay, "T": [stake, profit] for the whole book up to 99c}, "st": null | {"oi", "sh", "lt"}}}}}`. `L` needs the side and fee the scan publishes per candidate (`meta` in `candidates.json`); held markets that are not candidates carry the probability only. `scope: "public"` (the public token) means the page must not ask for `/positions`; the public token is rejected by `/positions` and `/books`. The same numbers are computed by the scan and the page's own JavaScript: `tests/fixtures/rows.json` (a copy of `polywatch/dev/fixtures/rows.json`, generated from the scan's Python) is the shared reference.
- `GET /rowlist` — same tokens as `/rows`. The relay's own screened row list in the scan's `rows.json` format (`{v, generated, asof, rows:[...], src:"relay", scope, age}`), built by `rowlist.py` from the stream books; only while `RELAY_SCREEN=1` (the old name `SCREEN_SHADOW` works until `RELAY_SCREEN` is set). `503 {"error":"off"}` when screening is off, `503 {"error":"starting"}` until the first complete pass is in or when the last one is older than `ROWLIST_STALE_SECONDS`; the page then draws the scan's list instead. A request wakes the stream and the screening.
  **Books come from the markets WebSocket** (`wss://api.polymarket.us/v1/ws/markets`, same `X-PM-*` signature as REST, signed path `/v1/ws/markets`), when `WS_BOOKS` is not `0` and the key is loaded. On first demand the relay connects, subscribes to every wanted market (full books, at most 100 per subscribe message), and replaces a book whenever a message arrives (each message is a complete book, verified by the probe; subscribing answers with one for every market within about 10 s, so no REST loading is done). While the stream is up there is no REST polling pass. The `at` served for a book is when it was last heard on the stream or confirmed over REST, never just "now": a market can go silent because nothing changed or because an update was missed. New candidates and newly held markets are subscribed on the same connection; markets that drop out are forgotten (the stream has no unsubscribe we rely on). If the stream is refused, fails or closes, the relay polls REST as before and reconnects with backoff (`WS_BACKOFF_SECONDS`, doubling to 60 s). Each pass (`BOOK_SECONDS`) it re-reads over REST the books not heard from or confirmed for `RECHECK_SECONDS` (45, longer than the edge cache), oldest first, up to `RECHECK_MAX` (110): the same book counts as confirmed, a different one replaces it. A book older than `BOOK_STALE_SECONDS` is read by the page itself. Log lines: `stream: connected, subscribed=N`, `stream: closed/failed/handshake refused ...`, `stream stats: msgs=N (+N) distinct=N subscribed=N books=N wanted=N cap=N` (counts only), `stream recheck: due=N same=N replaced=N failed=N throttled=N` (when something was replaced or throttled, else every 5 minutes).
  **On demand only:** the relay polls books (every `BOOK_SECONDS`, 6 at a time) only while `/books` or `/positions` has been requested within `DEMAND_SECONDS`; otherwise it makes no book requests at all. A 429 from the gateway stops the pass and backs off 30 s, doubling to 300 s.
- CORS allows only `ALLOWED_ORIGIN`.

## Configuration (environment variables; set in Railway, never in the repo)

| Name | Required | Notes |
|---|---|---|
| `PM_KEY_ID` | yes | Polymarket US API key ID |
| `PM_SECRET` | yes | base64 Ed25519 secret (32 or 64 bytes). Seal it in Railway |
| `RELAY_TOKEN` | yes | Long random string (24+ chars) the page sends as a bearer token. Seal it |
| `MAX_TRADE` | no | Dollars: the most one real buy may cost, fee included (`3000`). `0`, unset or unreadable = no real orders, buys or sales; the trade box is paper. Sales are not capped. No ceiling in code |
| `PUBLIC_TOKEN` | no | A second long random string (24+ chars) that may read `/rows` (public market data) but never `/positions` or `/books`; for a phone that should not see your positions. Seal it |
| `PM_KEY_ID_RYAN`, `PM_SECRET_RYAN` | no | A second account's API key ID and secret. Seal the secret |
| `RYAN_TOKEN` | no | The second account's page token (24+ chars, different from the other two): `/positions` and `/rows` then serve that account only, never the first one's positions or held markets (and the reverse). `/books` stays with `RELAY_TOKEN`. `/health` reports the first account only. Seal it |
| `TIERS` | no | Default `5,10,20,50,100,200,500,1000`: the win sizes ($) every row summary carries |
| `PM_API_BASE` | no | Default `https://api.polymarket.us` |
| `ALLOWED_ORIGIN` | no | Default `https://mountainsilence.github.io` |
| `POLL_SECONDS` | no | Default 20. Positions and balances are polled only while a request with `RELAY_TOKEN` (`/positions`, `/books`, `/rows`) has arrived within `DEMAND_SECONDS` (the public token does not count); the first `/positions` after that waits (up to 6 s) for a fresh poll |
| `STALE_SECONDS` | no | Default 300 |
| `GATEWAY_BASE` | no | Default `https://gateway.polymarket.us/v1`; the public API used once per held market (cached) to get its outcome name, since the position metadata only has the shared question and a Yes/No flag |
| `CANDIDATES_URL` | no | Default `https://mountainsilence.github.io/polywatch/candidates.json` (public; slugs only). The scan's candidate list: what `/rows` serves (with held markets) when the relay's own list (`RELAY_SCREEN`) is off, not ready yet or older than `ROWLIST_STALE_SECONDS`; while the relay's list is fresh it decides instead |
| `BOOK_SECONDS` | no | Default 30: book refresh interval while the page is asking |
| `DEMAND_SECONDS` | no | Default 120: keep refreshing this long after the last request |
| `CANDIDATE_SECONDS` | no | Default 60: re-read the candidate list at most this often |
| `BOOK_STALE_SECONDS` | no | Default 90: sent to the page as `staleAfter` |
| `BOOK_WORKERS` / `BOOKS_MAX` | no | Defaults 6 / 600 |
| `WS_BOOKS` | no | Default on; `0` forces REST polling only |
| `WS_BACKOFF_SECONDS` / `RECHECK_SECONDS` | no | Defaults 2 / 45 |
| `RELAY_SCREEN` | no | Default off. `1` turns on the relay's own screening and serving its list at `/rowlist`. The old name `SCREEN_SHADOW` still works when `RELAY_SCREEN` is not set (`RELAY_SCREEN` wins when both are). On, it starts the screening (`rowlist.py`): while a page is asking, the relay fetches the events pages itself (`EVENTS_SECONDS`, 300), subscribes to the candidates' books (plus the siblings it needs for the market open interest; at most `SCREEN_MAX`, 900), runs `screen.py` on them every `SCREEN_SECONDS` (20) and compares its row list with the scan's `rows.json` (`ROWS_URL`, every `COMPARE_SECONDS`, 60). It serves nothing yet; it logs counts only (`shadow events:`, `shadow screen:`, `shadow compare:`). A hard drop (done, never traded, one-sided) is remembered for `SCREEN_TTL_SECONDS` (1200) |
| `ROWLIST_STALE_SECONDS` | no | Default 120: `/rowlist` refuses (503) a list whose last complete pass is older than this |
| `REST_GAP_SECONDS` | no | Default 0.25: minimum spacing between the relay's own REST book requests (the gateway throttles bursts of about 10 with a 429). A 429 stops the pass and pauses REST book requests (fallback polling, recheck) for 30 s |
| `RECHECK_MAX` | no | Default 110: most quiet books re-read per pass |
| `STREAM_STATS_SECONDS` | no | Default 60: how often `stream stats:` is logged (first one 10 s after connecting) |
| `WS_PROBE` | no | Default OFF now (it has done its job); `1` enables it. Once per start, 30 s (`WS_PROBE_DELAY`) after boot, the relay opens one read-only connection to `wss://api.polymarket.us/v1/ws/markets` for `WS_PROBE_SECONDS` (90), subscribes to 3 markets x 3 subscription types, and logs only message kinds, counts, timings, field names and types, level counts and protocol constants (never slugs, prices, quantities or times). It exists to learn the stream's shapes before building on it |
| `RAILWAY_VOLUME_MOUNT_PATH` / `STOPS_FILE` | no | Where stops are saved (`stops.json` on the volume; Railway sets the mount path when a volume is attached; `STOPS_FILE` overrides). With neither, stops are kept in memory and a restart loses them |
| `STOP_HOLD_SECONDS` | no | Default 20: how long the bid must stay at or under a stop before it fires |
| `PORT` | no | Railway sets this |

## Privacy rules

Logs contain only counts, status codes, byte totals, timings and field names (never market slugs or sizes). No access log.

## Signing (unverified against the live API until the first deploy)

`X-PM-Access-Key` = key ID; `X-PM-Timestamp` = ms epoch; `X-PM-Signature` = base64 Ed25519 over
`<timestamp><METHOD><path without query>`. The first deploy logs the response field names so the
parser can be confirmed.

## Tests

From this folder: `python3 -m unittest discover -s tests` (needs `aiohttp` and `cryptography`; the row-math fixtures are the repo's `dev/fixtures/rows.json`).

## Deploying (Railway)

The service builds from the REPO ROOT, not from this folder: no Root Directory is set, the Dockerfile path is `relay/Dockerfile` (its `COPY` paths start at the repo root), and the watch pattern is `/relay/**`, so pushes that only touch the page or the scan do not redeploy it. When the relay starts importing `screen.py`, add that file to the Dockerfile's `COPY` line and to the watch patterns.
