"""Short-cycle markets are scanned only within 2 days; the main list keeps its 7-day window; only US-league sports are scanned, within 2 days.
Reads the mock scan's output (dev/mock_scan.py: m11 is short-cycle inside 2 days and stays, m13 is short-cycle 3 days out and must be dropped; m9, m10 (soccer) and m12 (3 days out) must never appear; m14, m15 (NBA, college football) must).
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
check("other leagues and far-out games reach neither the rows nor the relay's candidate list", not ({"m9", "m10", "m12"} & (set(rows) | set(cands))), sorted(rows))
check("US-league games inside 2 days are rows and candidates", {"m14", "m15"} <= set(rows) & set(cands), sorted(rows))
check("main rows keep the wider window", {"m1", "m2", "m4"} <= set(rows) and all(r["end"] > 0 for r in rows.values()))
sys.path.insert(0, os.path.join(HERE, ".."))
import screen
check("league from the series slug", [screen.league(x) for x in ("nfl-2025", "cfb-2026", "nba", "sea-2026", "wcbb-2025", "ufc-2025", "")] == ["nfl", "cfb", "nba", "", "", "", ""])
check("main window is still 7 days", screen.DAYS_AHEAD == 7)
check("sports and short-cycle windows are 2 days", screen.CLASS_DAYS == {"sports": 2, "short": 2}, screen.CLASS_DAYS)
check("sports and short-cycle are let in by default", screen.include_from_env() == {"sports", "short"}, screen.include_from_env())
sys.exit(0 if ok else 1)
