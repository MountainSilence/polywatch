"""A two-team game market (marketType moneyline) has no outcome of its own: the row's outcome is the team behind the side we'd buy, not the game's name again.
Reads the mock scan's rows.json (dev/mock_scan.py: m14 is a NO favorite, long team Utah Jazz at 23-24% so we'd back Cleveland; m15 a YES favorite on UTSA vs Air Force).
Other markets must keep the outcome they always had. Usage: python3 dev/outcome_test.py"""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); OUT = os.path.join(HERE, "out")
ok = True
def check(name, cond, extra=""):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name, extra if not cond else "")
rows = {r["slug"]: r for r in json.load(open(os.path.join(OUT, "rows.json")))["rows"]}
a, b = rows.get("m14"), rows.get("m15")
check("both game rows are in the row list", bool(a and b), sorted(rows))
check("NO favorite: the outcome is the other team (the one we back)", a and a["side"] == "NO" and a["out"] == "Cleveland Cavaliers", a)
check("YES favorite: the outcome is the long side's team, even though the event title names it", b and b["side"] == "YES" and b["out"] == "UTSA", b)
check("the outcome is never the game's name again", all(r and "vs" not in r["out"].lower() for r in (a, b)))
check("other markets keep their outcomes (soccer 'Tie', a plain market)", rows["m9"]["out"] == "Tie (Reg. Time)" and rows["m4"]["out"] == "Movie A", (rows["m9"]["out"], rows["m4"]["out"]))
sys.exit(0 if ok else 1)
