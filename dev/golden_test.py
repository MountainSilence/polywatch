"""The screening's whole output on mock data must not change by accident. Runs the real scan (dev/mock_scan.py, clock frozen, with the MOCK_EXTRA cases: multi-outcome events and
the market floor, sibling lookups that fail, every kind of drop, both chips) and compares rows.json, candidates.json and the scan's log (timings and dict order ignored) with the
copies recorded in dev/golden/. The page's HTML is not compared (it changes with every page edit; the other tests cover it).
When a change to the screening is MEANT to change the output, run `python3 dev/golden_test.py --update`, look at `git diff dev/golden`, and commit the new copies with the change.
Usage: python3 dev/golden_test.py"""
import ast, json, os, re, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); GOLD = os.path.join(HERE, "golden")
def norm_log(text):
    out = []
    for line in text.split("\n"):
        if line.startswith("wrote "): continue
        line = re.sub(r"(in|total) \d+s\b", r"\1 Ns", line)  # timings
        if line.startswith(("Candidates:", "Found ", "One-sided")):  # drop counts: the order they were first hit in depends on thread timing
            def srt(m):
                try: d = ast.literal_eval(m.group(0))
                except Exception: return m.group(0)
                return repr(dict(sorted(d.items()))) if isinstance(d, dict) else m.group(0)
            line = re.sub(r"\{'[^}]*\}|\{\"[^}]*\}", srt, line)
        out.append(line)
    return "\n".join(out).rstrip("\n") + "\n"
tmp = tempfile.mkdtemp()
env = dict(os.environ, TZ="America/Los_Angeles", MOCK_NOW="2026-12-20T20:00:00Z", MOCK_EXTRA="1", MOCK_OUT=tmp)
for k in ("DIAG", "INCLUDE", "GITHUB_ACTIONS", "HTML_FILE"): env.pop(k, None)
r = subprocess.run([sys.executable, os.path.join(HERE, "mock_scan.py")], env=env, capture_output=True, text=True)
if r.returncode: sys.exit("the mock scan failed:\n" + r.stdout[-1500:] + r.stderr[-1500:])
got = {"rows.json": open(os.path.join(tmp, "rows.json"), encoding="utf-8").read(), "candidates.json": open(os.path.join(tmp, "candidates.json"), encoding="utf-8").read(), "scan.log": norm_log(r.stdout)}
if "--update" in sys.argv:
    os.makedirs(GOLD, exist_ok=True)
    for k, v in got.items(): open(os.path.join(GOLD, k), "w", encoding="utf-8").write(v)
    print("updated", sorted(got)); sys.exit(0)
ok = True
for k, v in got.items():
    want = open(os.path.join(GOLD, k), encoding="utf-8").read()
    same = (json.loads(v) == json.loads(want)) if k.endswith(".json") else v == want
    ok &= same; print(("PASS " if same else "FAIL ") + k + " matches the recorded copy")
    if not same and k == "scan.log":
        import difflib; print("\n".join(list(difflib.unified_diff(want.split("\n"), v.split("\n"), "recorded", "now", lineterm=""))[:20]))
sys.exit(0 if ok else 1)
