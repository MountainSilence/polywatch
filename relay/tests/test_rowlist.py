"""Offline tests for rowlist.py (the relay's own screening).

The main check: run the scan on the mock data (dev/mock_scan.py, clock frozen, the extra cases: multi-outcome events and the market floor, a failed sibling lookup, a failed book request,
every drop reason), then feed the same events and books to the relay's Screener the way the stream would deliver them, and expect the scan's rows.json back, row for row.

Run from the relay/ folder:  python3 -m unittest discover -s tests
"""
import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.parse as up
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
RELAY = os.path.dirname(HERE)
ROOT = os.path.dirname(RELAY)
sys.path.insert(0, RELAY)

import rowlist
import screen

NOW = datetime(2026, 12, 20, 20, 0, tzinfo=timezone.utc)   # the mock scan's frozen clock


def _run_mock():
    tmp = tempfile.mkdtemp()
    env = dict(os.environ, TZ="America/Los_Angeles", MOCK_NOW="2026-12-20T20:00:00Z", MOCK_EXTRA="1", MOCK_OUT=tmp)
    for k in ("DIAG", "INCLUDE", "GITHUB_ACTIONS", "HTML_FILE"):
        env.pop(k, None)
    r = subprocess.run([sys.executable, os.path.join(ROOT, "dev", "mock_scan.py")], env=env, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError("the mock scan failed:\n" + r.stdout[-1500:] + r.stderr[-1500:])
    def load(n):
        with open(os.path.join(tmp, n), encoding="utf-8") as f:
            return json.load(f)
    return load("events.json"), load("books.json"), load("rows.json"), load("candidates.json")


EVENTS, BOOKS, SCAN_ROWS, SCAN_CANDS = _run_mock()


def fake_get_json(url, timeout=0):
    return {"events": copy.deepcopy(EVENTS) if dict(up.parse_qsl(up.urlsplit(url).query)).get("offset") == "0" else []}


def stream_books():
    """What the stream would hold: each slug's marketData."""
    return {slug: (b.get("marketData") or b) for slug, b in BOOKS.items()}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make(clock=None, **kw):
    s = rowlist.Screener(fake_get_json, clock=clock or Clock(), book_wait=kw.pop("book_wait", 0.0), **kw)
    s.refresh_events(NOW)
    return s


class SameAsScan(unittest.TestCase):
    def test_rows_equal_the_scans_rows_json(self):
        s = make()
        out = s.screen(stream_books(), NOW)
        self.assertEqual(out["doc"]["rows"], SCAN_ROWS["rows"])
        self.assertEqual(out["doc"]["v"], 1)
        self.assertEqual(out["doc"]["asof"], NOW.timestamp())

    def test_candidate_slugs_and_ends_equal_the_scans_candidates_json(self):
        s = make()
        out = s.screen(stream_books(), NOW)
        self.assertEqual([r["slug"] for r in out["doc"]["rows"]], SCAN_CANDS["slugs"])
        self.assertEqual({r["slug"]: r["end"] for r in out["doc"]["rows"]}, SCAN_CANDS["ends"])

    def test_the_scans_own_comparison_finds_no_difference(self):
        s = make()
        c = rowlist.compare(s.screen(stream_books(), NOW)["doc"], SCAN_ROWS)
        self.assertEqual((c["relay_only"], c["scan_only"], c["fixed_diff"], c["tier_disagree"]), (0, 0, {}, {}))
        self.assertEqual(c["relay"], c["both"])

    def test_events_fetch_failure_keeps_the_previous_list(self):
        s = make()
        n = len(s.candidates)
        s.get_json = lambda url, timeout=0: (_ for _ in ()).throw(OSError("down"))
        with self.assertRaises(OSError):
            s.refresh_events(NOW)
        self.assertEqual(len(s.candidates), n)
        self.assertEqual(s.screen(stream_books(), NOW)["doc"]["rows"], SCAN_ROWS["rows"])


class Readiness(unittest.TestCase):
    def test_a_sibling_that_is_not_subscribed_is_not_waited_for(self):
        s = make(Clock(), book_wait=30.0)
        books = stream_books()
        s.screen(books, NOW)
        sib = sorted(x for x in s.need if x in books)[0]
        s.since.pop(sib, None)
        del books[sib]
        waits = s.screen(books, NOW)["counts"]["siblings_pending"]
        self.assertEqual(s.screen(books, NOW, frozenset([sib]))["counts"]["siblings_pending"], waits - 1)

    def test_a_missing_book_is_pending_until_it_is_given_up_on(self):
        clock = Clock()
        s = make(clock, book_wait=30.0)
        s.subscribe_set()
        books = stream_books()
        base = s.screen(books, NOW)["counts"]       # the mock already has one candidate whose book request fails
        slug = SCAN_ROWS["rows"][0]["slug"]
        del books[slug]
        out = s.screen(books, NOW)
        self.assertFalse(out["ready"])
        self.assertEqual(out["counts"]["pending"], base.get("pending", 0) + 1)
        clock.t += 31
        out = s.screen(books, NOW)
        self.assertEqual(out["counts"].get("pending", 0), 0)
        self.assertEqual(out["counts"]["nobook"], base.get("pending", 0) + base.get("nobook", 0) + 1)
        self.assertNotIn(slug, [r["slug"] for r in out["doc"]["rows"]])

    def test_a_reconnect_starts_the_waits_over(self):
        """Seen live 2026-12-31: right after a reconnect the books were all gone and every wait was long over, so a list from a handful of books was served as ready."""
        clock = Clock()
        s = make(clock, book_wait=30.0)
        s.subscribe_set()
        s.screen(stream_books(), NOW)
        clock.t += 31                   # the mock has a candidate whose book never comes: given up on
        self.assertTrue(s.screen(stream_books(), NOW)["ready"])
        clock.t += 300                  # idle: the stream closed and its books were dropped
        s.restart_waits()
        out = s.screen({}, NOW)         # just connected, nothing in yet
        self.assertFalse(out["ready"])
        self.assertEqual(out["counts"].get("nobook", 0), 0)
        s.subscribe_set()               # the relay calls this after every pass: the new waits start here
        clock.t += 31
        self.assertTrue(s.screen({}, NOW)["ready"])   # a book that never comes is still given up on

    def test_siblings_without_books_are_asked_for_then_given_up_on(self):
        clock = Clock()
        s = make(clock, book_wait=30.0)
        s.subscribe_set()
        books = stream_books()
        siblings = {m["slug"] for e in EVENTS for m in e.get("markets", [])} - {it["slug"] for it in s.candidates}
        gone = sorted(siblings & set(books))
        self.assertTrue(gone, "the mock needs a sibling market that is not a candidate")
        for g in gone:
            del books[g]
        out = s.screen(books, NOW)
        self.assertFalse(out["ready"])
        self.assertTrue(set(s.subscribe_set()) & set(gone))      # the relay would subscribe to them
        clock.t += 31
        self.assertTrue(s.screen(books, NOW)["ready"])

    def _without_siblings(self, known):
        """A relay that never got the books of the outcomes that are not candidates themselves."""
        clock = Clock()
        s = make(clock, book_wait=30.0)
        s.known = known
        s.subscribe_set()
        books = stream_books()
        for x in {m["slug"] for e in EVENTS for m in e.get("markets", [])} - {it["slug"] for it in s.candidates}:
            books.pop(x, None)
        s.screen(books, NOW)
        clock.t += 31
        return s.screen(books, NOW)

    def test_a_missing_siblings_total_comes_from_the_scan_and_the_market_floor_holds(self):
        # found live 2026-12-25: up to 100 of 145 rows had no market total here, slipped past the $1K floor and showed the outcome's own open interest as M
        scan = {r["slug"]: r for r in SCAN_ROWS["rows"]}
        leak = self._without_siblings({})
        self.assertGreater(leak["counts"]["m_unknown"], sum(1 for r in scan.values() if r.get("mu")))
        known = {k: tuple(v) for k, v in SCAN_CANDS["mkts"].items()}
        out = self._without_siblings(known)
        rows = {r["slug"]: r for r in out["doc"]["rows"]}
        self.assertEqual(set(rows), set(scan))
        self.assertGreater(out["counts"]["m_scan"], 0)
        for k, r in rows.items():
            self.assertEqual(r.get("mu"), scan[k].get("mu"))
            self.assertAlmostEqual(r["mo"] or 0, scan[k]["mo"] or 0, places=1)

    def test_a_scan_total_under_the_floor_hides_the_row_and_no_total_marks_it(self):
        leak = self._without_siblings({})
        r = next(r for r in leak["doc"]["rows"] if r.get("mu"))
        self.assertIsNone(r["mo"])
        out = self._without_siblings({r["event"]: (999.0, 3.0)})
        self.assertNotIn(r["slug"], [x["slug"] for x in out["doc"]["rows"]])

    def test_siblings_that_have_books_stay_subscribed(self):
        # the first live run lost them: a sibling was kept only while its book was missing, so its book was dropped as soon as it arrived and the market's open interest was unknown again
        s = make(Clock())
        s.subscribe_set()
        books = stream_books()
        siblings = {m["slug"] for e in EVENTS for m in e.get("markets", [])} - {it["slug"] for it in s.candidates}
        have = sorted(siblings & set(books))
        self.assertTrue(have)
        out = s.screen(books, NOW)
        self.assertTrue(out["ready"])
        self.assertTrue(set(have) & set(s.subscribe_set()), "siblings used for M must stay in the set the relay holds")
        self.assertEqual(out["counts"].get("siblings_pending", 0), 0)

    def test_explain_says_why_a_scan_row_is_missing_here(self):
        clock = Clock()
        s = make(clock, book_wait=30.0)
        s.subscribe_set()
        books = stream_books()
        one = next(it["slug"] for it in s.candidates)
        del books[one]
        s.screen(books, NOW)
        self.assertEqual(s.explain([one]), {"book pending": 1})
        clock.t += 31
        s.screen(books, NOW)
        out = s.explain([one, "nope"])
        self.assertEqual(out, {"no stream book": 1, "not a candidate": 1})
        hard = [k for k in s.memory if k != one]
        self.assertTrue(hard)
        self.assertTrue(all(s.explain([k]).keys() <= {"remembered: " + s.memory[k][0]} for k in hard))


class Memory(unittest.TestCase):
    def test_hard_drops_are_remembered_and_rows_never(self):
        s = make()
        out = s.screen(stream_books(), NOW)
        row_slugs = {r["slug"] for r in out["doc"]["rows"]}
        self.assertTrue(s.memory, "the mock has done / never-traded / one-sided books")
        self.assertFalse(set(s.memory) & row_slugs)
        self.assertTrue({r for r, _, _ in s.memory.values()} <= set(rowlist.HARD))
        sub = set(s.subscribe_set())
        self.assertTrue(sub & set(s.memory) <= s.need)       # a remembered market stays subscribed only as a row's sibling, for its open interest
        self.assertTrue(row_slugs <= sub)

    def test_a_remembered_market_is_not_checked_again_and_the_list_is_the_same(self):
        s = make()
        first = s.screen(stream_books(), NOW)
        second = s.screen(stream_books(), NOW)
        self.assertEqual(first["doc"]["rows"], second["doc"]["rows"])
        self.assertEqual(second["counts"]["remembered"], len(s.memory))
        self.assertLess(second["counts"]["checked"], first["counts"]["checked"])

    def test_the_memory_expires(self):
        clock = Clock()
        s = make(clock, ttl=100.0)
        s.screen(stream_books(), NOW)
        remembered = set(s.memory)
        clock.t += 101
        self.assertTrue(remembered <= set(s.subscribe_set()))

    def test_the_log_counts_what_the_memory_does_when_it_expires(self):
        clock = Clock()
        s = make(clock, ttl=100.0)
        first = s.screen(stream_books(), NOW)["counts"]
        self.assertEqual(first["remembered_total"], len(s.memory))
        self.assertFalse(first.get("retest_ttl") or first.get("retest_again") or first.get("retest_row"))
        n = len(s.memory)
        clock.t += 101
        c = s.screen(stream_books(), NOW)["counts"]                  # same books: every remembered market is tested again and is still hopeless
        self.assertEqual((c["retest_ttl"], c["retest_again"], c.get("retest_row", 0), c.get("remembered", 0)), (n, n, 0, 0))
        self.assertEqual(s.screen(stream_books(), NOW)["counts"].get("retest_ttl", 0), 0)   # remembered again for another ttl: not counted twice
        # one of them gets a qualifying book while remembered and expired: counted as a retest that became a row
        slug = next(iter(s.memory)); clock.t += 101
        books = stream_books(); books[slug] = stream_books()[SCAN_ROWS["rows"][0]["slug"]]
        c = s.screen(books, NOW)["counts"]
        self.assertEqual(c["retest_row"], 1)
        self.assertEqual(c["retest_again"], n - 1)

    def test_a_changed_quote_is_counted_as_its_own_kind_of_retest(self):
        s = make(Clock())
        s.screen(stream_books(), NOW)
        slug = next(iter(s.memory))
        s.raw[slug]["market"]["bestBidQuote"] = {"value": "0.5"}
        c = s.screen(stream_books(), NOW)["counts"]
        self.assertEqual((c["retest_quote"], c.get("retest_ttl", 0)), (1, 0))

    def test_a_changed_listing_quote_ends_the_memory(self):
        s = make()
        s.screen(stream_books(), NOW)
        slug = next(iter(s.memory))
        self.assertNotIn(slug, s.subscribe_set())
        s.raw[slug]["market"]["bestBidQuote"] = {"value": "0.5"}
        self.assertIn(slug, s.subscribe_set())

    def test_a_market_that_became_a_row_is_forgotten(self):
        s = make()
        s.screen(stream_books(), NOW)
        slug = next(iter(s.memory))
        s.memory[slug] = ("done (best return under 1%)", s.clock() - 10_000, s.memory[slug][2])   # expired
        books = stream_books()
        books[slug] = stream_books()[SCAN_ROWS["rows"][0]["slug"]]    # a book that qualifies
        out = s.screen(books, NOW)
        self.assertIn(slug, [r["slug"] for r in out["doc"]["rows"]])
        self.assertNotIn(slug, s.memory)

    def test_candidates_that_left_the_list_leave_the_memory(self):
        s = make()
        s.screen(stream_books(), NOW)
        s.memory["not-a-market"] = ("never traded", s.clock(), (None, None))
        s.refresh_events(NOW)
        self.assertNotIn("not-a-market", s.memory)


class Compare(unittest.TestCase):
    def test_counts(self):
        a = copy.deepcopy(SCAN_ROWS)
        b = copy.deepcopy(SCAN_ROWS)
        b["rows"] = b["rows"][1:]
        a["rows"][1]["side"] = "NO" if a["rows"][1]["side"] == "YES" else "YES"
        c = rowlist.compare(a, b)
        self.assertEqual(c["relay_only"], 1)
        self.assertEqual(c["scan_only"], 0)
        self.assertEqual(c["fixed_diff"], {"side": 1})

    def test_market_open_interest_within_five_percent_is_equal(self):
        a = copy.deepcopy(SCAN_ROWS)
        b = copy.deepcopy(SCAN_ROWS)
        r = next(x for x in a["rows"] if x["mo"])
        r["mo"] = r["mo"] * 1.03
        self.assertEqual(rowlist.compare(a, b)["fixed_diff"], {})
        r["mo"] = r["mo"] * 1.5
        self.assertEqual(rowlist.compare(a, b)["fixed_diff"], {"mo": 1})


if __name__ == "__main__":
    unittest.main()


class Tiers(unittest.TestCase):
    def test_every_win_size_counts_not_just_one(self):
        s = make(Clock())
        s.subscribe_set()
        doc = s.screen(stream_books(), NOW)["doc"]
        other = json.loads(json.dumps(doc))
        hit = [r for r in other["rows"] if (r["s"].get("L") or {}).get("w")]
        self.assertTrue(hit)
        w = hit[0]["s"]["L"]["w"]
        gone = sorted(w, key=int)[-1]
        del w[gone]
        self.assertEqual(rowlist.compare(doc, other)["tier_disagree"], {gone: 1})
        self.assertEqual(rowlist.compare(doc, doc)["tier_disagree"], {})


class Ratios(unittest.TestCase):
    def test_compare_reports_open_interest_ratios_and_the_scan_only_slugs(self):
        s = make(Clock())
        s.subscribe_set()
        doc = s.screen(stream_books(), NOW)["doc"]
        scan = json.loads(json.dumps(doc))
        for r in scan["rows"]:
            if r.get("mo"):
                r["mo"] *= 2
        gone = scan["rows"].pop()["slug"]
        c = rowlist.compare(doc, scan)
        self.assertEqual(c["scan_only"], 0)
        self.assertEqual(c["relay_only"], 1)
        n, lo, med, hi = c["ratios"]["mo"]
        self.assertEqual((lo, med, hi), (0.5, 0.5, 0.5))
        self.assertEqual(rowlist.compare(scan, doc)["scan_only_slugs"], [gone])
