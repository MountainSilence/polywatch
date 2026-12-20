"""Short-cycle markets are scanned only within 2 days; the main list keeps its 7-day window; sports markets are never scanned (removed 2026-12-20).
Reads the mock scan's output (dev/mock_scan.py: m11 is short-cycle inside 2 days and stays, m13 is short-cycle 3 days out and must be dropped; m9, m10, m12, m14, m15 are sports markets and must never appear).
Usage: python3 dev/window_test.py"""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); OUT = os.path.join(HERE, "out")
ok = True
def check(name, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, extra if not cond else "")
rows = {r["slug"]: r for r in json.load(open(os.path.join(OUT, "rows.json")))["rows"]}
cands = json.load(open(os.path.join(OUT, "candidates.json")))["slugs"]
check("short-cycle row inside 2 days stays", "m11" in rows)
check("short-cycle row 3 days out is dropped", "m13" not in rows)
check("no sports market reaches the rows or the relay's candidate list", not ({"m9", "m10", "m12", "m14", "m15"} & (set(rows) | set(cands))), sorted(rows))
check("main rows keep the wider window", {"m1", "m2", "m4"} <= set(rows) and all(r["end"] > 0 for r in rows.values()))
sys.path.insert(0, os.path.join(HERE, ".."))
import screen
check("main window is still 7 days", screen.DAYS_AHEAD == 7)
check("short-cycle window is 2 days and no other class has one", screen.CLASS_DAYS == {"short": 2}, screen.CLASS_DAYS)
check("only short-cycle can be let in", screen.include_from_env() == {"short"}, screen.include_from_env())
sys.exit(0 if ok else 1)
