"""Run every test at once: the mock scan, then all browser tests and the relay's tests side by side (they mostly wait on timers, so they overlap well). One line per test, the output of what failed, exit 1 on any failure.
Usage: python3 dev/run_tests.py            everything (needs playwright + chromium, aiohttp, cryptography)
       python3 dev/run_tests.py page       only the page's tests;  `relay` only the relay's;  or names, e.g. `held filters`
A test that fails here is run once more by itself, because a timer can slip on a busy machine: "passed alone" means look at its timing, not at your change."""
import ast, concurrent.futures as cf, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); RT = os.path.join(ROOT, "relay", "tests")
ENV = dict(os.environ, TZ="America/Los_Angeles")
want = sys.argv[1:]
jobs = {}
for f in sorted(os.listdir(HERE)):
    if f.endswith("_test.py"): jobs[f[:-8]] = ("page", [sys.executable, os.path.join(HERE, f)], ROOT, ENV)
renv = dict(ENV, PYTHONPATH=os.pathsep.join([os.path.join(ROOT, "relay"), RT, ROOT]))
for f in sorted(os.listdir(RT)):
    if not (f.startswith("test_") and f.endswith(".py")): continue
    for c in ast.parse(open(os.path.join(RT, f), encoding="utf-8").read()).body:
        if not isinstance(c, ast.ClassDef): continue
        ts = [t.name for t in c.body if isinstance(t, (ast.FunctionDef, ast.AsyncFunctionDef)) and t.name.startswith("test")]
        for i in range(0, len(ts), 6):  # big classes in parts of 6 tests
            jobs[f"relay {c.name}" + (f" {i // 6 + 1}" if len(ts) > 6 else "")] = ("relay", [sys.executable, "-W", "ignore", "-m", "unittest"] + [f"{f[:-3]}.{c.name}.{t}" for t in ts[i:i + 6]], os.path.join(ROOT, "relay"), renv)
if want: jobs = {k: v for k, v in jobs.items() if v[0] in want or k in want}
if not jobs: sys.exit("no such test")
t0 = time.time()
r = subprocess.run([sys.executable, os.path.join(HERE, "mock_scan.py")], cwd=ROOT, env=ENV, capture_output=True, text=True)
if r.returncode: sys.exit("the mock scan failed:\n" + r.stdout[-1500:] + r.stderr[-3000:])
def go(name):
    _, cmd, cwd, env = jobs[name]; s = time.time()
    p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    out = p.stdout + p.stderr
    return name, p.returncode != 0 or "\nFAIL " in "\n" + out or "RESORT: FAIL" in out, out, time.time() - s  # some tests print FAIL without an exit code
order = sorted(jobs, key=lambda k: k not in ("held", "rowlist_page", "cadence", "filters"))  # the long ones first
bad = []
with cf.ThreadPoolExecutor(max_workers=10) as pool:
    for f in cf.as_completed([pool.submit(go, n) for n in order]):
        n, failed, out, s = f.result(); print(f"{'FAIL' if failed else 'ok  '} {s:5.1f}s  {n}", flush=True)
        if failed: bad.append((n, out))
real = []
for n, out in bad:
    if go(n)[1]: real.append(n); print(f"\n==== {n}\n" + "\n".join(x for x in out.split("\n") if not x.startswith("PASS "))[-3500:])
    else: print(f"passed alone, failed under load: {n}\n" + "\n".join([x for x in out.split("\n") if x.startswith("FAIL")] or out.split("\n")[-6:])[:1500])
print(f"\n{'FAILED: ' + ', '.join(real) if real else 'ALL PASS'} ({len(jobs)} jobs, {time.time() - t0:.0f}s)"); sys.exit(1 if real else 0)
