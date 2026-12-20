"""Build dev/fixtures/rows.json: sample public books with the per-row summary each must produce.

The expected numbers come from the SCAN's own Python (walk_ladder / cost, read straight out of polymarket_scan_v2.py), with the ladder built the way
check_book builds it. The relay's rowmath.py and the page's JavaScript summarize() must both reproduce them (dev/rows_parity_test.py runs the page's
JS against this file; the relay's tests run rowmath.py against its copy at polywatch-relay/tests/fixtures/rows.json).

Usage (repo root):  python3 dev/make_fixtures.py            # rewrite dev/fixtures/rows.json
                    python3 dev/make_fixtures.py --check    # fail if the file on disk differs from a fresh build
After a change, copy dev/fixtures/rows.json to polywatch-relay/tests/fixtures/rows.json.
"""
import json, os, random, sys

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
OUTFILE = os.path.join(HERE, "fixtures", "rows.json")
TIERS = [5, 10, 20, 50, 100, 200, 500, 1000]
CAP = 0.99
ND = 6

# the scan's own constants and walk_ladder, without running the scan: everything above MIN_MARKET_OI is plain definitions
src = open(os.path.join(ROOT, "polymarket_scan_v2.py"), encoding="utf-8").read()
head = src[:src.index("MIN_MARKET_OI = ")]
ns = {}
exec(head, ns)
walk_ladder, cost = ns["walk_ladder"], ns["cost"]


def num(v):
    if isinstance(v, dict): v = v.get("value")
    try: x = float(v)
    except (TypeError, ValueError): return 0.0
    return x if x == x else 0.0


def pxv(v):
    p = num(v); return p if 0 < p < 1 else None


def levels(arr):
    return [(p, q) for x in (arr or []) for p, q in [(pxv(x.get("px")), num(x.get("qty")))] if p and q > 0]


def expect(md, side, fee):
    """What the page/relay should produce, built from the scan's walk_ladder."""
    st = md.get("stats")
    is_open = 0 if (md.get("state") and md.get("state") != "MARKET_STATE_OPEN") else 1
    prob = None
    if is_open:
        bids = [p for p in (pxv(x.get("px")) for x in md.get("bids") or []) if p]
        offs = [p for p in (pxv(x.get("px")) for x in md.get("offers") or []) if p]
        lp = pxv((st or {}).get("lastTradePx"))
        bb, ba = (max(bids) if bids else None), (min(offs) if offs else None)
        if bb is not None and ba is not None: prob = lp if (ba - bb > 0.10 and lp is not None and bb <= lp <= ba) else (bb + ba) / 2
        else: prob = lp if lp is not None else (bb if bb is not None else ba)
    L = None
    bids, asks = levels(md.get("bids")), levels(md.get("offers"))
    if is_open and bids and asks and side in ("YES", "NO") and fee is not None:
        book = asks if side == "YES" else [(1 - p, q) for p, q in bids]
        ladder = sorted((px, q, fee) for px, q in book if px <= CAP + 1e-9)
        if ladder:
            sT, pT, _ = walk_ladder(ladder, float("inf"))
            w = {}
            for t in TIERS:
                if t <= pT + 1e-6:
                    s, _, n = walk_ladder(ladder, t); w[str(t)] = [round(s, ND), round(n, ND)]
            L = {"p0": round(ladder[0][0], ND), "w": w, "T": [round(sT, ND), round(pT, ND)]}
    stats = None
    if isinstance(st, dict) and st.get("openInterest") is not None:
        lt = st.get("lastTradeSetTime"); sh = st.get("sharesTraded")
        stats = {"oi": round(num(st.get("openInterest")), ND), "sh": None if sh is None else round(num(sh), ND), "lt": lt if isinstance(lt, str) else None}
    return {"o": is_open, "p": None if prob is None else round(prob, ND), "L": L, "st": stats}


def px(v): return {"value": "%.4f" % v, "currency": "USD"}


def book(bids, offers, state="MARKET_STATE_OPEN", stats=None, qty_str=True):
    md = {"state": state,
          "bids": [{"px": px(p), "qty": str(q) if qty_str else q} for p, q in bids],
          "offers": [{"px": px(p), "qty": str(q) if qty_str else q} for p, q in offers]}
    if stats is not None: md["stats"] = stats
    return md


def main():
    STATS = {"openInterest": "5200", "sharesTraded": "61000", "lastTradePx": {"value": "0.9100", "currency": "USD"}, "lastTradeSetTime": "2026-12-19T22:41:07.123456Z"}
    cases = []
    def add(name, md, side, fee=0.10): cases.append({"name": name, "md": md, "side": side, "fee": fee})

    # hand-made shapes the page really sees
    add("yes deep book", book([(0.90, 400), (0.89, 900), (0.85, 3000)], [(0.92, 300), (0.93, 700), (0.95, 2500), (0.98, 6000)], stats=STATS), "YES")
    add("yes thin book pays 10 to 49", book([(0.90, 50)], [(0.92, 300), (0.95, 200)], stats=STATS), "YES")
    add("yes very thin pays under 10", book([(0.90, 5)], [(0.97, 8)], stats=STATS), "YES")
    add("no side buys against the bids", book([(0.08, 500), (0.07, 900), (0.05, 4000)], [(0.10, 200), (0.12, 600)], stats=STATS), "NO", 0.11)
    add("no side deep", book([(0.12, 5000), (0.10, 9000), (0.04, 20000)], [(0.14, 100)], stats=STATS), "NO")
    add("offers above the 99c cap are ignored", book([(0.95, 100)], [(0.985, 400), (0.995, 90000)], stats=STATS), "YES")
    add("every offer above the cap", book([(0.95, 100)], [(0.995, 9000)], stats=STATS), "YES")
    add("wide spread uses the last trade", book([(0.70, 100)], [(0.90, 400), (0.95, 4000)], stats={**STATS, "lastTradePx": px(0.85)}), "YES")
    add("wide spread, last trade outside the spread", book([(0.70, 100)], [(0.90, 400)], stats={**STATS, "lastTradePx": px(0.95)}), "YES")
    add("zero fee", book([(0.90, 400)], [(0.92, 900), (0.96, 9000)], stats=STATS), "YES", 0.0)
    add("fee 0.25", book([(0.90, 400)], [(0.92, 900), (0.96, 9000)], stats=STATS), "YES", 0.25)
    add("one-sided: bids only", book([(0.90, 400)], [], stats=STATS), "YES")
    add("one-sided: offers only", book([], [(0.92, 400)], stats=STATS), "YES")
    add("empty book", book([], [], stats=STATS), "YES")
    add("closed market", book([(0.90, 400)], [(0.92, 900)], state="MARKET_STATE_CLOSED", stats=STATS), "YES")
    add("no state field", {"bids": [{"px": px(0.9), "qty": "400"}], "offers": [{"px": px(0.92), "qty": "900"}]}, "YES")
    add("no stats", book([(0.90, 400)], [(0.92, 900)]), "YES")
    add("stats without shares or last trade", book([(0.90, 400)], [(0.92, 900)], stats={"openInterest": "10"}), "YES")
    add("numeric quantities and bare price values", {"state": "MARKET_STATE_OPEN", "bids": [{"px": 0.9, "qty": 400}], "offers": [{"px": 0.92, "qty": 900.5}], "stats": STATS}, "YES")
    add("zero and junk levels are skipped", {"state": "MARKET_STATE_OPEN", "bids": [{"px": px(0.9), "qty": "400"}, {"px": px(0), "qty": "5"}, {"px": px(1), "qty": "5"}, {"px": px(0.8), "qty": "0"}],
                                           "offers": [{"px": px(0.92), "qty": "0"}, {"px": px(0.93), "qty": "900"}, {"px": {"value": "x"}, "qty": "4"}], "stats": STATS}, "YES")
    add("unsorted levels", book([(0.80, 100), (0.90, 400), (0.85, 300)], [(0.97, 100), (0.92, 300), (0.94, 900)], stats=STATS), "YES")
    add("no side, no summary lines asked (held market)", book([(0.90, 400)], [(0.92, 900)], stats=STATS), None, None)
    add("price at 99c exactly", book([(0.97, 100)], [(0.99, 90000)], stats=STATS), "YES")
    add("tiny profit per contract at 98c", book([(0.97, 100)], [(0.98, 90000)], stats=STATS), "YES")

    # seeded random books across the bands
    rnd = random.Random(20261219)
    for i in range(60):
        mid = rnd.choice([rnd.uniform(0.76, 0.985), rnd.uniform(0.015, 0.24)])
        side = "YES" if mid >= 0.5 else "NO"
        sp = rnd.choice([0.01, 0.01, 0.02, 0.04, 0.12])
        nb, na = rnd.randint(1, 9), rnd.randint(1, 9)
        bids, offs, p = [], [], max(0.01, mid - sp / 2)
        for _ in range(nb):
            bids.append((round(p, 4), rnd.choice([5, 20, 80, 300, 1200, 5000, 20000]))); p = max(0.005, p - rnd.choice([0.005, 0.01, 0.02, 0.05]))
        p = min(0.995, mid + sp / 2)
        for _ in range(na):
            offs.append((round(p, 4), rnd.choice([5, 20, 80, 300, 1200, 5000, 20000]))); p = min(0.999, p + rnd.choice([0.005, 0.01, 0.02, 0.05]))
        st = {"openInterest": str(rnd.randint(100, 90000)), "sharesTraded": str(rnd.randint(0, 900000)),
              "lastTradePx": px(min(0.99, max(0.01, mid + rnd.uniform(-0.03, 0.03)))), "lastTradeSetTime": "2026-12-19T%02d:%02d:%02d.000000Z" % (rnd.randint(0, 23), rnd.randint(0, 59), rnd.randint(0, 59))}
        add("random %02d %s" % (i, side), book(bids, offs, stats=st), side, rnd.choice([0.0, 0.10, 0.11, 0.07]))

    for c in cases: c["expected"] = expect(c["md"], c["side"], c["fee"])
    out = {"cap": CAP, "tiers": TIERS, "cases": cases}
    text = json.dumps(out, indent=1, sort_keys=True) + "\n"

    if "--check" in sys.argv:
        cur = open(OUTFILE, encoding="utf-8").read() if os.path.exists(OUTFILE) else ""
        print("fixtures up to date" if cur == text else "FIXTURES DIFFER from a fresh build: rerun dev/make_fixtures.py"); sys.exit(0 if cur == text else 1)
    os.makedirs(os.path.dirname(OUTFILE), exist_ok=True)
    open(OUTFILE, "w", encoding="utf-8").write(text)
    print(f"wrote {OUTFILE}: {len(cases)} cases, tiers {TIERS}")


if __name__ == "__main__":
    main()
