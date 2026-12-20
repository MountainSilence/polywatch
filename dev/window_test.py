"""Sports and short-cycle markets are scanned only within 2 days (end of the game day); the main list keeps its 7-day window.
Reads the mock scan's output (dev/mock_scan.py puts sports/short rows m12/m13 3 days out, which must be dropped, and m9/m10/m11 inside 2 days, which stay).
Usage: python3 dev/window_test.py"""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); OUT = os.path.join(HERE, "out")
ok = True
def check(name, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, extra if not cond else "")
rows = {r["slug"]: r for r in json.load(open(os.path.join(OUT, "rows.json")))["rows"]}
check("sports rows inside 2 days stay", {"m9", "m10"} <= set(rows), sorted(rows))
check("short-cycle row inside 2 days stays", "m11" in rows)
check("sports row 3 days out is dropped", "m12" not in rows)
check("short-cycle row 3 days out is dropped", "m13" not in rows)
check("main rows keep the wider window", {"m1", "m2", "m4"} <= set(rows) and all(r["end"] > 0 for r in rows.values()))
sys.path.insert(0, os.path.join(HERE, ".."))
import screen
check("main window is still 7 days", screen.DAYS_AHEAD == 7)
check("sports and short-cycle windows are 2 days", screen.CLASS_DAYS == {"sports": 2, "short": 2}, screen.CLASS_DAYS)
sys.exit(0 if ok else 1)
