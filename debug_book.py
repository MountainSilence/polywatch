import json, sys, urllib.parse as up, urllib.request as ur, gzip
BASE = "https://gateway.polymarket.us/v1"
H = {"User-Agent": "Mozilla/5.0", "Accept": "application/json", "Accept-Encoding": "gzip"}
def get(url):
    with ur.urlopen(ur.Request(url, headers=H), timeout=20) as r:
        b = r.read()
        if r.headers.get("Content-Encoding") == "gzip": b = gzip.decompress(b)
        return json.loads(b.decode())
want = sys.argv[1].lower().split("|")
hits = []
for off in range(0, 3000, 100):
    d = get(f"{BASE}/events?" + up.urlencode({"active": "true", "closed": "false", "limit": 100, "offset": off}))
    evs = d if isinstance(d, list) else d.get("events", [])
    if not evs: break
    for e in evs:
        for m in e.get("markets") or []:
            t = " ".join(str(x) for x in (e.get("title"), m.get("title"), m.get("subtitle"), m.get("question")) if x).lower()
            if all(w in t for w in want): hits.append((e, m))
print("matches:", [(m.get("slug"), m.get("title"), m.get("subtitle")) for e, m in hits])
for e, m in hits[:3]:
    print("=" * 70)
    print("MARKET FIELDS:", json.dumps({k: v for k, v in m.items() if k not in ("description", "marketSides", "image")}, indent=1)[:3000])
    b = get(f"{BASE}/markets/{up.quote(m['slug'])}/book")
    md = b.get("marketData") or b
    print("BOOK:", json.dumps(md, indent=1)[:6000])
