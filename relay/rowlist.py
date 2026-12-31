"""rowlist.py: the relay's own screening, the shadow stage of the relay-screening plan.

The scan decides today which markets are candidates and what each row's numbers are (screen.py, run on a GitHub runner over REST). This module runs the SAME screen.py code inside the
relay, on books the relay already holds from the markets stream, and produces the same row list as the scan's rows.json. Nothing here touches the network or asyncio: the relay passes in
a fetcher (`get_json`, for the events pages) and the books it holds, so the whole thing is testable offline (relay/tests/test_rowlist.py runs it on the scan's mock data and expects the
scan's recorded rows.json back).

Pieces:
  Screener.refresh_events(now)      fetch the events pages, list candidates (screen.list_candidates: window, classes, the quote pre-filter); blocking, run it in a thread
  Screener.subscribe_set()          the markets whose books the relay should hold: candidates (not remembered as hopeless) plus siblings it still needs for the market open interest
  Screener.screen(books, now)       check_book on each candidate's stream book, then screen.finish with an open-interest source built from the same books; returns the row list
  compare(relay_doc, scan_doc)      counts-only comparison of two row lists (what the shadow run logs)

Memory of hard drops: a candidate whose book was dropped for a reason that stays true for a while (done, never traded, one-sided/empty, price outside the bands, no buy-side book, not open)
is remembered for `ttl` seconds and is neither subscribed nor re-checked, unless its listing quote changes. Rows (including Watching) are never remembered. The scan's measured numbers
(2026-12-20, 566 books): about 100 done and 52 never-traded books failed again on every scan.
"""
import os
import sys
import time
from collections import Counter
from datetime import datetime, timezone

try:
    import screen
except ImportError:  # in the repo the scan's module sits one folder up; in the Docker image it sits next to this file
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    import screen

HARD = ("done (best return under 1%)", "never traded", "one-sided/empty", "price outside bands", "no buy-side book", "not open")
FIXED = ("event", "title", "out", "side", "fee", "cls", "cat", "chip", "end", "grp", "start", "mo", "mt")   # a row's fixed fields (everything but its book summary "s")
LOOSE = {"mo": 0.05, "mt": 0.05}   # market open interest and turnover drift between the scan's clock and now: compared to within 5%
_quiet = lambda *a, **k: None


def _label(it, key):
    """A tally key looks like '[short] done (...)' or 'done (...)': the reason without the class prefix."""
    pre = f"[{it['cls']}] " if it.get("cls") else ""
    return key[len(pre):] if pre and key.startswith(pre) else key


def _qsig(market):
    return (screen.num(market.get("bestBidQuote")), screen.num(market.get("bestAskQuote")))


class Screener:
    def __init__(self, get_json, clock=time.monotonic, ttl=1200.0, book_wait=30.0):
        self.get_json, self.clock, self.ttl, self.book_wait = get_json, clock, ttl, book_wait
        self.events, self.cfg, self.candidates, self.raw, self.drop = [], None, [], {}, {}
        self.events_at = None            # clock() of the last successful events fetch
        self.known = {}                  # event slug -> (open interest, turnover) published by the scan: used when a sibling's book is missing here
        self.memory = {}                 # slug -> (reason, clock() when seen, listing quote when seen)
        self.why = {}                    # last screen(): slug -> why it is not a row
        self.need = set()                # every sibling slug whose open interest the last screen() asked for (held while it is used, with or without its book yet)
        self.since = {}                  # slug -> clock() when it first became wanted (a book missing for longer than book_wait is given up on)
        self.last = {}                   # the last screen()'s counts

    # ---- candidates
    def refresh_events(self, now=None):
        """Fetch and classify. `now` is a datetime (default: the real clock). Raises on a fetch failure; the previous list then stays."""
        cfg = screen.Config(now=now or datetime.now(timezone.utc))
        events = screen.fetch_events(self.get_json, cfg)
        candidates, drop, raw = screen.list_candidates(events, cfg)
        self.events, self.cfg, self.candidates, self.raw, self.drop = events, cfg, candidates, raw, dict(drop)
        self.events_at = self.clock()
        live = {it["slug"] for it in candidates}
        for slug in [s for s in self.memory if s not in live]:
            del self.memory[slug]
        for slug in [s for s in list(self.since) if s not in live and s not in self.need]:
            del self.since[slug]
        return {"events": len(events), "candidates": len(candidates), "remembered": len(self.memory)}

    def restart_waits(self):
        """A new stream connection has no books yet, so every wait for one starts over. Without this, a market first wanted before a reconnect counts as given up on at once, and a list built from a handful of books passes as ready."""
        self.since.clear()

    def _remembered(self, it):
        rec = self.memory.get(it["slug"])
        if rec is None:
            return False
        reason, at, qsig = rec
        if self.clock() - at >= self.ttl or qsig != _qsig(self.raw[it["slug"]]["market"]):
            return False
        return True

    def subscribe_set(self):
        """Slugs whose books the relay should hold: candidates that are not remembered as hopeless, plus every sibling the last screen() used (a sibling's book must stay subscribed and kept after it arrives, or its open interest is lost again)."""
        out = [it["slug"] for it in self.candidates if not self._remembered(it)]
        out += sorted(self.need - set(out))
        now = self.clock()
        for slug in out:
            self.since.setdefault(slug, now)
        return out

    def explain(self, slugs):
        """Counts only: why the given slugs (the scan's rows the relay lacks) are not rows here, by reason."""
        cand = {it["slug"] for it in self.candidates}
        return dict(Counter(self.why.get(x, "expired" if x in cand else "not a candidate") for x in slugs))

    # ---- screening
    def screen(self, books, now=None, never=frozenset()):
        """`books`: slug -> the book's marketData dict, as the stream delivers it. Returns {"doc": the row list (rows.json format) or None, "ready": bool, "counts": {...}}.
        `ready` is False while a candidate's book or a needed sibling's book has not arrived yet (and has not been given up on). `never`: slugs that were not subscribed (no room), so their books will not come and nothing waits for them."""
        if self.cfg is None:
            return {"doc": None, "ready": False, "counts": {"events": 0}}
        now_dt = now or datetime.now(timezone.utc)
        tally, results = screen.Tally(), []
        c = Counter()
        why = {}  # slug -> why it is not (or not yet) a row, for the compare log (labels only)
        clock_now = self.clock()
        for it in self.candidates:
            slug = it["slug"]
            if it["end_dt"] <= now_dt:
                c["expired"] += 1
                continue
            rec = self.memory.get(slug)
            stale = None   # remembered once, but the memory no longer holds: it is tested again now (counts for the log)
            if rec is not None and not self._remembered(it):
                stale = "ttl" if self.clock() - rec[1] >= self.ttl else "quote"
                c["retest_" + stale] += 1
            if self._remembered(it):
                c["remembered"] += 1
                why[slug] = "remembered: " + self.memory[slug][0]
                continue
            md = books.get(slug)
            if md is None:
                if clock_now - self.since.get(slug, clock_now) >= self.book_wait:
                    c["nobook"] += 1
                    why[slug] = "no stream book"
                else:
                    c["pending"] += 1
                    why[slug] = "book pending"
                continue
            self.raw[slug]["book"] = md
            t = screen.Tally()
            row = screen.check_book(dict(it), md, self.raw[slug]["market"], t)
            tally.book_drop.update(t.book_drop)
            tally.onesided.extend(t.onesided)
            c["checked"] += 1
            if row is not None:
                results.append(row)
                self.memory.pop(slug, None)
                if stale:
                    c["retest_row"] += 1   # it was remembered as hopeless and now is a row
                continue
            reason = next((_label(it, k) for k in t.book_drop), None)
            why[slug] = "book: " + str(reason)
            if reason in HARD:
                self.memory[slug] = (reason, clock_now, _qsig(self.raw[slug]["market"]))
                if stale:
                    c["retest_again"] += 1   # still hopeless: remembered for another ttl
        need, waiting = set(), set()  # need: all siblings asked for; waiting: those whose book has not arrived and is not given up on

        def oi_source(slugs):
            out = {}
            for s in slugs:
                md = books.get(s)
                need.add(s)
                if md is None:
                    if s not in never and clock_now - self.since.setdefault(s, clock_now) < self.book_wait:
                        waiting.add(s)
                    else:
                        c["sib_nobook"] += 1  # given up on: counts as a failed lookup
                    out[s] = (None, None)
                else:
                    st = md.get("stats") or {}
                    out[s] = (screen.num(st.get("openInterest")), screen.num(st.get("sharesTraded")))
                    c["sib_ok" if out[s][0] is not None else "sib_nooi"] += 1  # a book with no usable open interest
            return out

        pre = [r["slug"] for r in results]
        rows, near, _ = screen.finish(results, self.events, self.cfg, tally, oi_source, time.monotonic(), self.candidates, (), say=_quiet, known=self.known)
        self.need = need
        kept = {r["slug"] for r in rows + near}
        for sl in pre:
            if sl not in kept:
                why[sl] = "market floor"
        self.why = why
        stamp = now_dt.timestamp()
        doc = {"v": 1, "generated": int(stamp), "asof": stamp, "rows": [screen.row_json(m, self.raw) for m in rows + near]}
        c["m_unknown"] = sum(1 for r in rows + near if r["ev_n"] > 1 and r["ev_oi"] is None)  # rows kept only because a sibling lookup failed
        c["m_scan"] = sum(1 for r in rows + near if r.get("m_known"))  # rows whose market total is the scan's
        c.update({"rows": len(rows), "watching": len(near), "siblings_pending": len(waiting), "remembered_total": len(self.memory)})
        self.last = dict(c)
        return {"doc": doc, "ready": not (c["pending"] or waiting), "counts": dict(c)}


def _close(a, b, tol):
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= tol * max(abs(a), abs(b), 1e-9)


def compare(relay_doc, scan_doc):
    """Counts only: how the relay's row list differs from the scan's. Rows on only one side are expected at the edges (a book moved between the scan's clock and now);
    `fixed_diff` counts rows whose fixed fields differ (market open interest and turnover within 5% count as equal); `tier_disagree` = {win size: rows} where only one side's book can pay that win size (the page picks the floor, $5 to $1000, so every size counts; books moving within the scan's age cause a few)."""
    ra = {r["slug"]: r for r in (relay_doc or {}).get("rows", [])}
    rb = {r["slug"]: r for r in (scan_doc or {}).get("rows", [])}
    both = ra.keys() & rb.keys()
    diff, tiers = Counter(), Counter()
    rat = {"mo": [], "oi": []}  # relay / scan, where both exist: tells a stats difference from a sibling-sum difference
    for s in both:
        for k, x, y in (("mo", ra[s].get("mo"), rb[s].get("mo")), ("oi", ((ra[s].get("s") or {}).get("st") or {}).get("oi"), ((rb[s].get("s") or {}).get("st") or {}).get("oi"))):
            if x is not None and y:
                rat[k].append(x / y)
        for f in FIXED:
            x, y = ra[s].get(f), rb[s].get(f)
            same = _close(x, y, LOOSE[f]) if f in LOOSE else x == y
            if not same:
                diff[f] += 1
        lx, ly = (ra[s].get("s") or {}).get("L"), (rb[s].get("s") or {}).get("L")
        wx, wy = set((lx or {}).get("w") or {}), set((ly or {}).get("w") or {})
        for t in wx ^ wy:
            tiers[t] += 1
    return {"relay": len(ra), "scan": len(rb), "both": len(both), "relay_only": len(ra.keys() - rb.keys()), "scan_only": len(rb.keys() - ra.keys()),
            "fixed_diff": dict(diff), "tier_disagree": {k: tiers[k] for k in sorted(tiers, key=int)}, "scan_only_slugs": sorted(rb.keys() - ra.keys()),
            "ratios": {k: ((len(v), round(min(v), 2), round(sorted(v)[len(v) // 2], 2), round(max(v), 2)) if v else None) for k, v in rat.items()}}
