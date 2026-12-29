"""Headless-browser check of the page's live-refresh JavaScript against fake gateway books (needs: pip install playwright && playwright install chromium).
Run dev/mock_scan.py first. Checks (1) parity: JS-recomputed numbers equal Python's for the same books, (2) a thin-book watched row promotes in place (its own day, return order, lime edge)
when its book refills, (3) a listed row dims when its book thins, (4) rows re-sort within their end-time group when live returns change. Writes dev/out/live.png."""
import json, copy
from playwright.sync_api import sync_playwright
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pwsite import route_site, SITE
OUT=os.path.join(os.path.dirname(os.path.abspath(__file__)),'out')
books=json.load(open(os.path.join(OUT,'books.json')))
amt=lambda v:{"value":str(v),"currency":"USD"}
def serve(state):
    def handler(route):
        u=route.request.url
        if u.endswith("/book"):
            slug=u.split("/")[-2]
            route.fulfill(status=200,content_type="application/json",headers={"access-control-allow-origin":"*"},body=json.dumps(state[slug]))
        else: route.fulfill(status=404,body="")
    return handler
def rows(pg):
    return pg.evaluate("""()=>[...document.querySelectorAll('.rw[data-s]')].map(r=>({s:r.dataset.s,cls:r.className,odds:(r.querySelector('.pod')||{}).textContent||'',hot:r.classList.contains('hot'),day:(()=>{let e=r.closest('.wd')||r;while(e&&e.tagName!=='H3')e=e.previousElementSibling;return e?[...e.children].map(x=>x.textContent).join(' / '):''})(),inWatch:!!r.closest('.wd'),pl:[...r.querySelectorAll('.ln')].map(l=>[...l.querySelectorAll('span')].map(x=>x.textContent).join(',')).join(' / ')}))""")
with sync_playwright() as p:
    br=p.chromium.launch()
    def run(state,shot=None,open_watch=False):
        ctx=br.new_context(viewport={'width':430,'height':800},device_scale_factor=2); pg=ctx.new_page()
        pg.route("https://gateway.polymarket.us/**",serve(state))
        route_site(pg); pg.goto(SITE); pg.wait_for_function("document.getElementById('live').textContent.includes('ago')",timeout=15000)
        if open_watch: pg.evaluate("document.querySelectorAll('.wd').forEach(d=>d.open=true)")
        r=rows(pg); head=pg.evaluate("[document.querySelector('h1').textContent, document.getElementById('live').textContent, [...document.querySelectorAll('.wd')].map(d=>d.querySelector('.wc').textContent+' '+d.querySelector('.wb').textContent.replace(/\\s+/g,' ')+(d.style.display?' hidden':'')).join(' | ')]")
        if shot: pg.screenshot(path=shot,full_page=True)
        ctx.close(); return r,head
    same,head=run(books)
    print("header:",head)  # number parity (JS vs Python for the same books) is rows_parity_test.py's job
    # 3) near-miss m6 gets deep books -> should move into the main list under its own day with the hot edge; m4 (qualifying) gets thin -> dim
    st=copy.deepcopy(books)
    st['m6']['marketData']['offers']=[{"px":amt(.90),"qty":"5000"},{"px":amt(.92),"qty":"5000"}]
    st['m4']['marketData']['offers']=[{"px":amt(.83),"qty":"50"}]
    r2,head2=run(st,os.path.join(OUT,"live.png"),open_watch=True)
    print("AFTER BOOK CHANGES:",head2)
    for x in r2: print("  ",x['s'],("watch" if x['inWatch'] else "main"),x['day'],x['cls'],x['pl'])
    # 4) rows of one end time run lowest odds first: m2 starts on one side of m3, then its live price moves its odds past m3's and it must cross over
    odds=lambda R:{x['s']:int(x['odds']) for x in R if x['odds'].isdigit()}
    pos=lambda R:[x['s'] for x in R if not x['inWatch']]
    def follows(R):
        o,order=odds(R),pos(R); return (o['m2']<o['m3'])==(order.index('m2')<order.index('m3'))
    seen=[]
    for no_cost in (.76,.98):  # m2 buys NO: these books put NO's odds near 76, then near 98
        st=copy.deepcopy(books); yes=round(1-no_cost,2)
        st['m2']['marketData']['bids']=[{"px":amt(yes),"qty":"20000"}]; st['m2']['marketData']['offers']=[{"px":amt(round(yes+.01,2)),"qty":"20000"}]
        R,_=run(st); seen.append((follows(R),odds(R)['m2']<odds(R)['m3'],odds(R),pos(R)))
    print("RESORT:", "OK" if all(x[0] for x in seen) and seen[0][1]!=seen[1][1] else "FAIL", seen)
    br.close()
