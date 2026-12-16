import json, urllib.parse as up, urllib.request as ur, urllib.error, gzip, time
BASE = "https://gateway.polymarket.us/v1"
ORIGIN = "https://mountainsilence.github.io"
H = {"User-Agent": "Mozilla/5.0", "Accept": "application/json", "Accept-Encoding": "gzip"}
def call(url, method="GET", extra=None):
    h = dict(H); h.update(extra or {})
    try:
        with ur.urlopen(ur.Request(url, headers=h, method=method), timeout=20) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()
st, hd, b = call(f"{BASE}/events?" + up.urlencode({"active": "true", "closed": "false", "limit": 1}))
if hd.get("Content-Encoding") == "gzip": b = gzip.decompress(b)
d = json.loads(b.decode()); evs = d if isinstance(d, list) else d.get("events", [])
slug = next(m["slug"] for e in evs for m in e.get("markets") or [] if m.get("slug"))
print("slug:", slug)
url = f"{BASE}/markets/{up.quote(slug)}/book"
print("--- GET with Origin:", ORIGIN)
st, hd, b = call(url, extra={"Origin": ORIGIN})
print("status", st); [print(f"  {k}: {v}") for k, v in hd.items()]
print("--- Preflight OPTIONS (what a browser sends for non-simple requests)")
st, hd, b = call(url, "OPTIONS", {"Origin": ORIGIN, "Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "content-type"})
print("status", st); [print(f"  {k}: {v}") for k, v in hd.items()]
print("--- 30 quick sequential book GETs: timing and any throttling")
t0 = time.time(); codes = {}
for _ in range(30):
    s, h, _b = call(url); codes[s] = codes.get(s, 0) + 1
print(codes, f"{time.time()-t0:.1f}s total")
rl = {k: v for k, v in h.items() if "limit" in k.lower() or "retry" in k.lower()}
print("rate-limit headers on last response:", rl)
