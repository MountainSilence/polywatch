"""Headless-browser check of the page's live-refresh JavaScript against fake gateway books (needs: pip install playwright && playwright install chromium).
Run dev/mock_scan.py first. Checks (1) parity: JS-recomputed numbers equal Python's for the same books, (2) a thin-book watched row promotes in place (its own day, return order, lime edge)
when its book refills, (3) a listed row dims when its book thins. Writes dev/out/live.png."""
import json, copy
from playwright.sync_api import sync_playwright
import os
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
    return pg.evaluate("""()=>[...document.querySelectorAll('.rw[data-s]')].map(r=>({s:r.dataset.s,cls:r.className,hot:r.classList.contains('hot'),day:(()=>{let e=r;while(e&&e.tagName!=='H2')e=e.previousElementSibling;return e?e.textContent:''})(),inWatch:!!r.closest('#watch'),rt:r.querySelector('.rt').textContent,pl:[...r.querySelectorAll('.ln')].map(l=>l.textContent.trim()).join(' / ')}))""")
with sync_playwright() as p:
    br=p.chromium.launch()
    # 1) no JS: what Python rendered
    ctx=br.new_context(java_script_enabled=False,viewport={'width':430,'height':800}); pg=ctx.new_page(); pg.goto('file://'+os.path.join(OUT,'watchlist.html'))
    py=pg.evaluate("""()=>[...document.querySelectorAll('.rw[data-s]')].map(r=>({s:r.dataset.s,rt:r.querySelector('.rt').textContent,pl:[...r.querySelectorAll('.ln')].map(l=>l.textContent.trim()).join('|')}))"""); ctx.close()
    # 2) JS with same books: should reproduce Python numbers
    def run(state,shot=None,open_watch=False):
        ctx=br.new_context(viewport={'width':430,'height':800},device_scale_factor=2); pg=ctx.new_page()
        pg.route("https://gateway.polymarket.us/**",serve(state))
        pg.goto('file://'+os.path.join(OUT,'watchlist.html')); pg.wait_for_function("document.getElementById('live').textContent.includes('ago')",timeout=15000)
        if open_watch: pg.evaluate("document.getElementById('watch') && (document.getElementById('watch').open=true)")
        r=rows(pg); head=pg.evaluate("[document.getElementById('cnt').textContent+' outcome'+document.getElementById('cs').textContent, document.getElementById('live').textContent, document.getElementById('wn')&&document.getElementById('wn').textContent]")
        if shot: pg.screenshot(path=shot,full_page=True)
        ctx.close(); return r,head
    same,head=run(books)
    print("PARITY (python vs JS, same books):")
    for a in py:
        b=next(x for x in same if x['s']==a['s']); jl=b['pl'].replace(' / ','|').replace(' ',''); pl=a['pl'].replace(' ','')
        print("  ",a['s'],"OK" if (a['rt']==b['rt'] and pl==jl) else f"DIFF py={a} js={b}")
    print("header:",head)
    # 3) near-miss m6 gets deep books -> should move into the main list under its own day with the hot edge; m4 (qualifying) gets thin -> dim
    st=copy.deepcopy(books)
    st['m6']['marketData']['offers']=[{"px":amt(.90),"qty":"5000"},{"px":amt(.92),"qty":"5000"}]
    st['m4']['marketData']['offers']=[{"px":amt(.83),"qty":"50"}]
    r2,head2=run(st,os.path.join(OUT,"live.png"),open_watch=True)
    print("AFTER BOOK CHANGES:",head2)
    for x in r2: print("  ",x['s'],("watch" if x['inWatch'] else "main"),x['day'],x['cls'],x['rt'],x['pl'])
    br.close()
