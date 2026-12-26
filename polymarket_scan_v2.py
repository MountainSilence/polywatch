"""Build the watchlist page. The screening itself (which markets are candidates, how each row's numbers are worked out) is in screen.py, which the relay will share;
this file turns what it returns into the static page (watchlist.html), the row list (rows.json) and the relay's candidate list (candidates.json). GitHub Actions runs it about every 5 minutes."""
import hashlib
import json, os, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # screen.py sits next to this file (dev/mock_scan.py runs this file by path, which does not add its folder)
import screen
from screen import BASE, DAYS_AHEAD, MIN_PROFIT, PRICE_CAP, TAKER_FEE

HTML_FILE = os.environ.get("HTML_FILE", "watchlist.html")
ON_GITHUB = bool(os.environ.get("GITHUB_ACTIONS"))
WINS = (50, 100, 200)  # every row shows the stake needed to win each of these (as far as its book goes)

S = screen.run(cfg=screen.Config(full="--full" in sys.argv))  # --full: download every event, to check the date filter isn't losing anything
events, shortlist, raw, results, near, now, book_drop = S.events, S.shortlist, S.raw, S.results, S.near, S.cfg.now, S.tally.book_drop
if ON_GITHUB:
    # fail the run, keeping the last good page online, rather than publish a broken list
    failed = sum(n for k, n in book_drop.items() if k.startswith("ERROR"))
    if not events or failed > len(shortlist) * 0.1:
        sys.exit(f"Not publishing: {len(events)} events, {failed} failed book requests")
for kind in ("n", "d"):
    hit = [r for r in results if r.get("kind") == kind]
    print(f"Flag {kind}: {len(hit)} of {len(results)} rows;", "; ".join(f"{r['ev']} | {r['opt']}" for r in hit[:12]))
print("Unflagged sample:", "; ".join(f"{r['ev']}" for r in [r for r in results if not r.get("kind")][:12]))
print("assetPriceTerms seen:", [raw[r["slug"]]["market"].get("assetPriceTerms") for r in results if raw[r["slug"]]["market"].get("assetPriceTerms")][:3])
for r in results[:5]:
    print(f"- {r['q']} | {r['opt']} | {r['dates']}")
sample = [r["slug"] for r in results[:2]] or [c["slug"] for c in shortlist[:2]]
with open("sample.json", "w", encoding="utf-8") as f: json.dump([raw[x] for x in sample], f, indent=1)

fmt_usd = lambda v: f"${v/1e6:.2f}M" if v >= 1e6 else (f"${v/1e3:.{0 if v >= 1e5 else 1}f}K" if v >= 1e3 else f"${v:,.0f}")
clock = lambda d: d.strftime("%I:%M %p").lstrip("0")

VIEWS = (("main", "Main", ""), ("short", "Short-cycle", "short"))  # key, name, candidate class
css = """
body{margin:0;background:#0b0f19;color:#f1f5f9;font-family:-apple-system,system-ui,sans-serif;font-variant-numeric:tabular-nums}
.wrap{max-width:540px;margin:auto;padding-bottom:calc(140px + env(safe-area-inset-bottom))}
header{display:flex;align-items:center;gap:6px;padding:12px 10px 8px}
h1{margin:0;font-size:18px;display:flex;align-items:center;gap:7px}
h1 svg{width:24px;height:24px;flex:none;border-radius:6px}
#live{flex:1;margin-left:6px;min-width:0;overflow:hidden;text-overflow:ellipsis}  /* one dot-separated status line (live age, relay, rows source) left-justified right after the title */
.cols{width:142px;display:flex;justify-content:space-between;box-sizing:border-box;padding-left:14px;font-size:10px;font-weight:700;color:#94a3b8}
h2{margin:0;height:26px;line-height:26px;padding:0 10px;background:#2f3a4d;font-size:12px;font-weight:500;color:#cbd5e1}
p{padding:0 10px}
.rw{border-bottom:1px solid #1e293b}
.row{display:flex;align-items:stretch;min-height:49px}
.row a{display:flex;align-items:center;padding:4px 0;color:inherit;text-decoration:none}
.pick{flex:none;gap:6px;padding:4px 10px 4px 6px!important}
.title{flex:1;padding-left:10px!important;min-width:0;font-size:13.5px;line-height:17px;font-weight:600;overflow-wrap:anywhere}
.out{color:#b8c4d6}
.oi{display:flex;flex-wrap:wrap;column-gap:10px;font-size:10.5px;font-weight:500;color:#8290a8;margin-top:2px}
.oi span{white-space:nowrap}
.oi .warn{color:#facc15}
.title>div{flex:1;min-width:0}
.cat{font-size:9.5px;font-weight:600;letter-spacing:.04em;color:#8290a8;margin-left:2px;white-space:nowrap}
.chip{display:inline-block;font-size:9px;font-weight:800;letter-spacing:.4px;padding:1px 5px;border-radius:4px;margin-left:5px;vertical-align:1px}
.chip.n{color:#fb923c;background:#3a2410}
.chip.d{color:#f472b6;background:#3b1530}
.tg{display:inline-block;font-size:9px;font-weight:800;letter-spacing:.4px;padding:1px 5px;border-radius:4px;margin-left:3px;vertical-align:1px}
.tg.yes{background:#172b4d;color:#93c5fd}
.tg.no{background:#43161c;color:#fca5a5}
h3{margin:0;height:18px;line-height:18px;padding:0 10px;background:#17233b;border-bottom:1px solid #26385a;font-size:10px;font-weight:700;letter-spacing:.04em;color:#8fb0dc}
.b2{flex:none;display:flex;align-items:center;gap:10px;box-sizing:border-box;padding:3px 6px;border-radius:7px;background:#131a2a;font-weight:700}
.pl{display:grid;grid-template-columns:22px 40px 34px 31px;column-gap:4px;row-gap:1px;align-items:center}
.ln{display:contents;font-size:12px;line-height:16px}
.pl span{text-align:right;white-space:nowrap}
.pl span.pc{font-weight:700;color:#a9b6ca!important}
.pl>.ln:first-child span.pc{color:#fff!important}
.pl>.ln:first-child span.pc.off{color:#facc15!important}  /* the return does not match the odds: same yellow as the open-interest warnings */
.pl span.pod{grid-column:1;align-self:center;justify-self:center;font-size:13.5px;font-weight:600;color:#f1f5f9}  /* odds: one cell spanning the row's lines */
.livestamp{font-size:10px;color:#64748b;white-space:nowrap}
.livestamp.bad{color:#facc15}
#ptr{height:0;overflow:hidden;display:flex;align-items:center;justify-content:center}
#ptr.ease{transition:height .2s ease-out}
#ptr svg{width:24px;height:24px;flex:none;transform:rotate(-90deg)}
#ptr circle{fill:none;stroke-width:3;stroke:#2a3a55}
#ptr circle+circle{stroke:#bef264;stroke-linecap:round;stroke-dasharray:56.5;stroke-dashoffset:56.5}
#ptr.spin svg{animation:ptr .8s linear infinite}
@keyframes ptr{from{transform:rotate(-90deg)}to{transform:rotate(270deg)}}
.pb{display:flex;align-items:center;justify-content:flex-end;gap:16px;padding:3px 12px 4px}
.pb button i{font-style:normal;opacity:.7}
.pb button{font:inherit;font-size:12px;font-weight:500;white-space:nowrap;border:0;padding:5px 0;color:#a9b6ca;background:none;cursor:pointer;-webkit-tap-highlight-color:transparent}
.pb button.on{color:#bef264}
.pb small{font-size:9px;opacity:.7}
.pb .vt{margin-right:auto;width:104px}
.vt .in{display:block;position:relative;height:22px;transform-style:preserve-3d;transform:perspective(260px) rotateX(0deg);transition:transform .9s cubic-bezier(.45,.1,.3,1.1)}
.vt.on .in{transform:perspective(260px) rotateX(180deg)}
.vt b{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;gap:5px;border-radius:5px;font-size:10px;font-weight:800;letter-spacing:.5px;background:#141d2f;color:#7f8da6;backface-visibility:hidden;-webkit-backface-visibility:hidden}
.vt b+b{background:#2b4418;color:#bef264;transform:rotateX(180deg)}
.vt svg{width:11px;height:11px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
@media (max-width:401px){.pb{gap:10px}.pb .vt{width:98px}}  /* four filters and the chip on a narrower phone */
@media (max-width:374px){.pb{gap:8px;padding:3px 8px 4px}.pb .vt{width:92px}.vt b{letter-spacing:.2px;gap:3px}}
@media (prefers-reduced-motion:reduce){.vt .in{transition:none}}
.flsheet{background:#0f1626;border-top:1px solid #26385a;border-bottom:1px solid #26385a;padding:8px 10px 10px;margin-bottom:8px}
.flsheet .t{font-size:10px;font-weight:700;letter-spacing:.06em;color:#64748b;margin:0 0 6px}
.flsheet .r{display:flex;gap:6px}
.flsheet .c{flex:1;text-align:center;border:1px solid #26385a;border-radius:8px;padding:6px 0 5px;color:#cbd5e1;background:#17233b;font:inherit;cursor:pointer}
.flsheet .c b{display:block;font-size:15px;font-weight:700}
.flsheet .c i{display:block;font-style:normal;font-size:9px;color:#64748b;margin-top:2px}
.flsheet.s1 .c{padding:8px 0}.flsheet.s1 .c b{font-size:13px}
.flsheet .c.on{border-color:#bef264;background:#1c2b1a}.flsheet .c.on b{color:#bef264}
.rw.dim{opacity:.4}
.rw.hot{box-shadow:inset 3px 0 0 #bef264}
details.wd{border-bottom:1px solid #1e293b;background:#0d1320}
.wd>summary{list-style:none;display:flex;align-items:center;gap:5px;height:32px;padding:0 10px;font-size:11px;color:#8290a8;cursor:pointer;-webkit-tap-highlight-color:transparent}
.wd>summary::-webkit-details-marker{display:none}
.wd .cv::before{content:'\\25B8';display:inline-block;width:10px}
.wd[open] .cv::before{content:'\\25BE'}
.wd[open] .tt{display:none}
.wd b{color:#cbd5e1;font-weight:600}
.wd .wb{margin-left:auto;display:flex;align-items:center;gap:8px;padding-right:8px;color:#64748b}
.wd .wb .pl span.pod{justify-self:end;font-size:10px;color:#64748b}  /* "best:" sits in the odds column, right next to its figures */
.wd .wb .pl>.ln:first-child span{color:#a9b6ca!important}  /* best: line, % / stake / win all one color */
.wd .rw{border-left:2px dashed #334155;opacity:.7}
.ln.c1 span{color:#bef264}.ln.c2 span{color:#22c55e}.ln.c3 span{color:#14b8a6}.ln.c4 span{color:#a9b6ca}.ln.c4{font-size:10px;line-height:13px}
.hoff{padding:5px 10px;font-size:11px;color:#facc15;background:#0d1320;border-bottom:1px solid #1e293b}
.hp{color:#22c55e;font-weight:700;font-size:10.5px;margin-right:7px}
.hp.opp{color:#f59e0b}
.hd2{border-bottom:1px solid #24402e;background:#0f1a14}
.hd2>summary{list-style:none;display:flex;align-items:center;gap:8px;height:34px;padding:0 10px;font-size:11px;color:#8fb09c;cursor:pointer;-webkit-tap-highlight-color:transparent}
.hd2>summary::-webkit-details-marker{display:none}
.hd2 .cv::before{content:'\\25B8';display:inline-block;width:10px;color:#bef264}
.hd2[open] .cv::before{content:'\\25BE'}
.hd2 b{color:#bef264;font-weight:700}
.hd2 .sm{margin-left:auto;font-size:11px;font-weight:700;color:#c8dccf;white-space:nowrap}
.hd2 .sm s{text-decoration:none;color:#4d8a63;font-weight:600;margin:0 4px}
.hd2 .sm .rk{color:#f59e0b}
.hd2 .sm .ok{color:#4ade80}
.hv2{background:#0f1a14}
.hv2 .nm{color:#f2faf5}
.hv2 .g{display:grid;grid-template-columns:1fr 34px 50px 46px;column-gap:6px;align-items:center;padding:0 10px}
.hv2 .hh2{height:20px;font-size:9px;font-weight:700;letter-spacing:.05em;color:#8fb09c;border-bottom:1px solid #24402e}
.hv2 .hh2 span{text-align:right}
.hv2 .hr{padding-top:6px;padding-bottom:6px;border-bottom:1px solid #24402e}
.hv2 .hr.risk{box-shadow:inset 3px 0 0 #f59e0b}
.hv2 a.g{color:inherit;text-decoration:none;-webkit-tap-highlight-color:rgba(148,163,184,.18)}
.hv2 a.hr:active,.hv2 a.ht:active{background:#17291f}
.hv2 .nm{font-size:13.5px;line-height:17px;font-weight:600;overflow-wrap:anywhere}
.hv2 .nm .tg{font-size:8px;padding:0 4px;margin-left:4px;vertical-align:1px}
.hv2 .nw{white-space:nowrap}
.hv2 .nm .tl{float:right;font-size:10px;font-weight:700;color:#8fb09c;margin:0 0 0 6px;line-height:17px}
.hv2 .dv{position:relative;height:17px;background:#0a120e;border-bottom:1px solid #24402e}
.hv2 .dv:before{content:'';position:absolute;left:10px;right:10px;top:8px;height:1px;background:#2f5a3f}
.hv2 .dv span{position:relative;grid-column:1;justify-self:end;font-size:9px;font-weight:700;letter-spacing:.06em;color:#bef264;background:#0a120e;padding-left:7px;box-shadow:5px 0 0 #0a120e;line-height:17px}
.hv2 .od{display:flex;flex-direction:column;align-items:flex-end;font-size:12px;font-weight:700;color:#f2faf5}
.hv2 .od.lo{color:#f59e0b}
.hv2 .dl{font-style:normal;font-size:10px;font-weight:700;line-height:11px;color:#8fb09c}
.hv2 .dl.dn{color:#f59e0b}
.hv2 .dl.up{color:#4ade80}
.hv2 .iv{text-align:right;font-size:12px;font-weight:600;color:#c8dccf;display:flex;flex-direction:column;align-items:flex-end;line-height:1.15}
.hv2 .iv small{font-size:10.5px;font-weight:600;color:#8fb09c}.hv2 .iv small.up{color:#22c55e}.hv2 .iv small.dn{color:#f59e0b}
.hv2 .wn{display:flex;flex-direction:column;align-items:flex-end;font-size:12px;font-weight:700;color:#d9f99d}
.hv2 .sh{font-size:10px;line-height:11px;font-weight:700;color:#22c55e}
.hv2 .ht{padding-top:7px;padding-bottom:7px;background:#17291f;border-top:1px solid #2f5a3f;border-bottom:1px solid #24402e}
.hv2 .ht .nm{font-size:12px;color:#f2faf5}
.hv2 .ht .od{color:#8fb09c}
.hv2 .ht .iv{color:#f2faf5;font-weight:700}
.hv2 .ht .wn{color:#e2e8f0}
.vw[hidden]{display:none}
.jsrc:not(.built) #fbar,.jsrc:not(.built) .vw{visibility:hidden}
.vw.empty:not([data-v=main])::before{content:'Nothing here right now.';display:block;padding:22px 10px;color:#64748b;font-size:13px}
"""
RELAY_URL = os.environ.get("RELAY_URL", "https://polywatch-relay-production.up.railway.app")  # public address; the bearer token lives only on Rob's phone
LIVE_JS = r"""
(async()=>{
const BASE='__BASE__',CAP=__CAP__,MINPX=0.75,RISKPX=0.70,SLOW=30000,FAST=5000,DIRECT=25000;
// the view: a floor picks three consecutive win sizes out of 5, 10, 20, 50, 100, 200, 500, 1000 (floor 5: $5/$10/$20; 20: $20/$50/$100; default 50: $50/$100/$200). A row is listed when its book can pay the floor.
// Only floors that leave three lines exist (5, 10, 20, 50, 100, 200). The "$N floor" pill picks one; ?floor=N does the same, and any number snaps to the nearest size (below 5 -> 5, above 200 -> 200, in between by ratio, ties go up).
// Saved on this device so the home-screen icon keeps it.
const ALL=[5,10,20,50,100,200,500,1000],FK='pw_floor',DEFLOOR=__MIN__;
const tiersFor=f=>{const i=ALL.indexOf(+f);return i>=0&&i+3<=ALL.length?ALL.slice(i,i+3):null};
const FV=ALL.filter(tiersFor);
const snap=t=>{const x=Number(String(t==null?'':t).trim().replace(/^\$/,''));if(!(x>0)||!isFinite(x))return null;if(x<=FV[0])return FV[0];if(x>=FV[FV.length-1])return FV[FV.length-1];let b=null,bd=0;for(const v of FV){const d=Math.abs(Math.log(x/v));if(b===null||d<bd-1e-9||(d<=bd+1e-9&&v>b)){b=v;bd=d}}return b};
let FL=DEFLOOR;
try{const q=new URLSearchParams(location.search).get('floor'),n=snap(q);if(n){FL=n;localStorage.setItem(FK,String(n))}else{const v=snap(localStorage.getItem(FK));if(v)FL=v}}catch(e){}
const WINS=tiersFor(FL)||__WINS__,MIN=WINS[0];
let every=SLOW;
// Filters (the pills above the rows): each phone's own, saved here; they only narrow what the list already holds. Off = FDEF.
// odds = the chance of the side we'd buy (the row's own probability, as the scan judges it); s = the market's size, the M figure on the row (Rob 2026-12-25; the scan's own $1K floor is the lowest); ends = the row's end time from now, in days.
const TK2='pw_filters',FDEF={o:75,s:1000,e:7},FO={
  o:{v:[75,80,85,90,95],t:'ODDS AT LEAST',pill:x=>x+'%+',chip:x=>x+'%+'},
  s:{v:[1000,5000,25000,100000],t:'MARKET OPEN INTEREST AT LEAST',pill:x=>'<i>M</i> $'+x/1000+'K+',chip:x=>'$'+x/1000+'K+'},
  e:{v:[1,2,3,5,7],t:'ENDS WITHIN',pill:x=>x===1?'24h':x+'d',chip:x=>x===1?'24h':x+'d'}};
const FT={...FDEF};
try{const o=JSON.parse(localStorage.getItem(TK2)||'{}');for(const k in FO)if(FO[k].v.includes(o[k]))FT[k]=o[k]}catch(e){}
const filtering=()=>Object.keys(FO).some(k=>FT[k]!==FDEF[k]);
// M now: the list's figure moved by this outcome's change since; one outcome is its own market; null when no total is known
const mktNow=(S,mo,oi0,mu)=>mu||!S||!S.st||S.st.oi==null?(mo==null?null:mo):mo==null?S.st.oi:mo+S.st.oi-oi0;
function passes(S,side,end,mkt){  // an unknown number never hides a row
  if(FT.s!==FDEF.s&&mkt!=null&&mkt<FT.s)return false;
  if(FT.e!==FDEF.e&&end>Date.now()/1000+FT.e*86400)return false;
  if(FT.o!==FDEF.o&&S&&S.p!=null&&(side==='YES'?S.p:1-S.p)*100<FT.o-1e-6)return false;
  return true;
}
let lastJ=null;const HID={main:0,short:0};  // the list last drawn; how many rows the filters hide per view (only to word an empty view)
const num=v=>{if(v&&typeof v==='object')v=v.value;v=parseFloat(v);return isNaN(v)?0:v};
const pxv=v=>{const p=num(v);return p>0&&p<1?p:null};
const cost=(p,f)=>p+f*p*(1-p);
function walk(L,t){let s=0,pr=0,n=0;for(const [p,q,f] of L){const c=cost(p,f),per=1-c;if(per<=0)break;const take=pr+per*q<t?q:(t-pr)/per;s+=c*take;pr+=per*take;n+=take;if(pr>=t-1e-9)break}return [s,pr,n]}
const usd=v=>v>=1e6?'$'+(v/1e6).toFixed(2)+'M':v>=1e3?'$'+(v/1e3).toFixed(v>=1e5?0:1)+'K':'$'+Math.round(v).toLocaleString('en-US');
// One row's numbers from its public book. The relay computes the same thing (rowmath.py) and serves it from /rows; this copy is used when the relay isn't available.
// Both must reproduce dev/fixtures/rows.json (dev/rows_parity_test.py runs this one against it). Shape: {o: open, p: YES probability, L: null|{p0, w:{size:[stake,contracts]}, T:[stake,profit]}, st: null|{oi,sh,lt}}
const rd=x=>Math.round(x*1e6)/1e6;
function ladderFor(md,side,fee){
  if(md.state&&md.state!=='MARKET_STATE_OPEN')return null;
  const lv=a=>(a||[]).map(x=>[pxv(x&&x.px),num(x&&x.qty)]).filter(x=>x[0]&&x[1]>0);
  const bids=lv(md.bids),asks=lv(md.offers);
  if(!bids.length||!asks.length)return null;
  const src=side==='YES'?asks:bids.map(x=>[1-x[0],x[1]]);
  return src.filter(x=>x[0]<=CAP+1e-9).sort((a,b)=>a[0]-b[0]).map(x=>[x[0],x[1],fee]);
}
function probOf(md){
  if(md.state&&md.state!=='MARKET_STATE_OPEN')return null;
  const lv=a=>(a||[]).map(x=>pxv(x&&x.px)).filter(Boolean),b=lv(md.bids),o=lv(md.offers),lp=pxv(md.stats&&md.stats.lastTradePx);
  const bb=b.length?Math.max(...b):null,ba=o.length?Math.min(...o):null;
  if(bb!==null&&ba!==null)return (ba-bb>0.10&&lp!==null&&bb<=lp&&lp<=ba)?lp:(bb+ba)/2;
  return lp!==null?lp:(bb!==null?bb:ba);
}
function summarize(md,side,fee,tiers){
  const open=md.state&&md.state!=='MARKET_STATE_OPEN'?0:1,p=probOf(md);
  let L=null;const lad=(side==='YES'||side==='NO')&&fee!=null?ladderFor(md,side,fee):null;
  if(lad&&lad.length){
    const [sT,pT]=walk(lad,Infinity),w={};
    for(const t of tiers)if(t<=pT+1e-6){const [s,,n]=walk(lad,t);w[t]=[rd(s),rd(n)]}
    L={p0:rd(lad[0][0]),w,T:[rd(sT),rd(pT)]};
  }
  const s=md.stats;let st=null;
  if(s&&typeof s==='object'&&s.openInterest!=null)st={oi:rd(num(s.openInterest)),sh:s.sharesTraded==null?null:rd(num(s.sharesTraded)),lt:typeof s.lastTradeSetTime==='string'?s.lastTradeSetTime:null};
  return {o:open,p:p===null?null:rd(p),L,st};
}
const MISMATCH=3;
const pct=(win,stake)=>Math.round(win/stake*100)+'%';  // returns are shown as whole numbers (sorting uses the exact cost)
const ln=(c,st,wn,t,off)=>`<div class='ln ${c}'><span>${usd(st)}</span><span>${usd(wn)}</span><span class='pc${off?' off':''}'>${t}</span></div>`;
// the drawer's "best:" line: a whole-book line with the label in the odds cell, so its columns line up with the rows'
const bestLn=(k,p)=>"<span class='pod'>best:</span>"+ln('c4',k,p,pct(p,k));
function paint(row,S){
  const pl=row.querySelector('.pl'),L=S&&S.L;
  if(!L){pl.innerHTML='';row.dataset.p='0';row.dataset.k='0';return false}
  const [sT,pT]=L.T,wf=L.w[MIN];
  row.dataset.p=pT.toFixed(2);row.dataset.k=sT.toFixed(2);  // the whole book (profit, stake): the drawer's "best:" line
  if(wf&&wf[1]>0)row.dataset.c=(wf[0]/wf[1]).toFixed(6);  // live cost per contract of the floor line ($50, or $10 in that view): the sort key (lower cost = higher return)
  const shown=WINS.filter(w=>L.w[w]);
  const pts=shown.map((w,i)=>[L.w[w][0],w,'c'+(i+1)]);
  if(!shown.length||pT-shown[shown.length-1]>=1)pts.push([sT,pT,'c4']);
  // odds = the chance of the side we'd buy. The return is flagged when the all-in cost of the first line is MISMATCH points or more above the odds (the book is too thin, or too wide, for the odds to mean that return)
  const side=row.dataset.side,odds=S.p==null?null:Math.round((side==='YES'?S.p:1-S.p)*100);
  const off=odds!==null&&pts.length&&Math.round(pts[0][0]/(pts[0][0]+pts[0][1])*100)-odds>=MISMATCH;
  let prev=null;  // each line's average return, written only when it differs from the line above (same rule as the Python render)
  pl.innerHTML=pts.map(([st,wn,c],i)=>{const t=pct(wn,st),h=ln(c,st,wn,t===prev?'':t,!i&&off);prev=t;return h}).join('')+(pts.length?`<span class='pod' style='grid-row:1/span ${pts.length}'>${odds===null?'\u2013':odds}</span>`:'');
  return !!wf&&L.p0>=MINPX-1e-9;
}
const $=id=>document.getElementById(id),wrap=document.querySelector('.wrap');
// views: the normal list (main) and Short-cycle, one container at a time; the chip at the left of the filter line switches
const VK='pw_view';let VIEW='main';
function setView(v,save){
  if(![...document.querySelectorAll('.vw')].some(x=>x.dataset.v===v))v='main';
  VIEW=v;document.querySelectorAll('.vw').forEach(x=>{x.hidden=x.dataset.v!==v});
  const t=$('vt');if(t){t.classList.toggle('on',v==='short');t.setAttribute('aria-label',v==='short'?'Switch to the main list':'Switch to short-cycle markets')}
  if(save)try{sessionStorage.setItem(VK,v)}catch(e){}
  tidy();
}
// ---- the page draws all its rows from rows.json ----
// rows.json (written by the scan) lists every candidate row with its fixed fields plus its book summary at scan time (same shape as the relay's /rows). Grouping, the listed/Watching split at THIS floor and the sorting are done here.
let srcNote='';
const JDN=['SUN','MON','TUE','WED','THU','FRI','SAT'],JMN=['JAN','FEB','MAR','APR','MAY','JUN','JUL','AUG','SEP','OCT','NOV','DEC'];
const jesc=s=>String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#x27;');
const jpad=n=>(n<10?'0':'')+n,jday=d=>d.getFullYear()+'-'+jpad(d.getMonth()+1)+'-'+jpad(d.getDate());
const jclock=d=>{const h=d.getHours();return (h%12||12)+':'+jpad(d.getMinutes())+' '+(h<12?'AM':'PM')};
const jspan=m=>m<60?m+'m':m<2880?Math.floor(m/60)+'h':Math.floor(m/1440)+'d';
const jmult=(t,cls)=>{const slow=t===null||Math.round(t)<10;return `<span class='${cls||''}${slow?' warn':''}'>(${t===null?'n/a':t<1?'<1x':Math.round(t)+'x'})</span>`};
function jsub(r,nowS){  // a group's sub-bar text: "5:29 PM \u00b7 30h"
  const g=new Date(r.grp*1000);
  return jclock(g)+' \u00b7 '+jspan(Math.max(0,Math.floor((r.grp-nowS)/60)));
}
function jhead(first,d){  // a day bar: the date only; TODAY / TONIGHT (first group at 5 PM or later) for today
  if(jday(new Date())===d)return first.getHours()>=17?'TONIGHT':'TODAY';
  return JDN[first.getDay()]+' '+JMN[first.getMonth()]+' '+first.getDate();
}
function jrow(x,nowS){
  const r=x.r,S=x.S,st=S&&S.st,oi=st?st.oi:0,oi0=r.s&&r.s.st?r.s.st.oi:0,hasM=r.mo!=null,g=new Date(r.grp*1000);
  const eurl='https://polymarket.us/event/'+encodeURIComponent(r.event),ourl=eurl+'?marketSlug='+encodeURIComponent(r.slug);
  const t=oi?(st&&st.sh!=null?st.sh:0)/oi:null;
  const tail=r.out?`:<span class='out'> ${jesc(r.out)}</span>`:'';
  const chip=r.chip==='n'?"<span class='chip n'>NARROWS</span>":r.chip==='d'?"<span class='chip d'>BY DATE</span>":'';
  const left=hasM?`<span class='mv${r.mo>1e5||r.mo<5e3?' warn':''}'>M:${usd(r.mo)}</span> ${jmult(r.mt==null?null:r.mt)}`:r.mu?`<span class='mq warn'>M:?</span>`:`<span class='ov${oi<5000?' warn':''}'>M:${usd(oi)}</span> ${jmult(t,'ot')}`;  // one outcome: its open interest IS the market's; mu: several outcomes and no total could be made
  return `<div class='rw' data-s='${jesc(r.slug)}' data-side='${r.side}' data-f='${r.fee}'${x.near?' data-near=1':''} data-d='${jday(g)}' data-m='${Math.floor(r.grp/60)}' data-g='${jesc(jsub(r,nowS))}' data-c='${x.c.toFixed(6)}' data-p='0' data-k='0' data-e='${r.end}' data-oi='${oi0.toFixed(2)}' data-mi='${hasM?r.mo:''}'><div class='row'><a class='title' href='${jesc(eurl)}' target='_blank' rel='noopener noreferrer'><div><div>${jesc(r.title)}${tail} <span class='tg ${r.side.toLowerCase()}'>${r.side}</span> <span class='cat'>${jesc(r.cat)}</span>${chip}</div><div class='oi'><span class='l'>${left}</span></div></div></a><a class='pick' href='${jesc(ourl)}' target='_blank' rel='noopener noreferrer'><div class='b2'><div class=pl></div></div></a></div></div>`;
}
// the newest summary this page has seen per row, so a redraw never steps back to the list's older numbers
const liveS=new Map(),lkey=(slug,side,fee)=>slug+'|'+side+'|'+fee;
function jbuild(j){
  if(!j||!Array.isArray(j.rows))throw 0;
  const nowS=Date.now()/1000,V={main:[],short:[]},SM=new Map();for(const k in HID)HID[k]=0;
  for(const r of j.rows){  // listed when its book can pay the floor, else Watching (near)
    const l=liveS.get(lkey(r.slug,r.side,r.fee)),S=(l&&Date.now()-l.at<90000?l.S:r.s)||null,wf=S&&S.L&&S.L.w[MIN],ok=!!(wf&&wf[1]>0);SM.set(r.slug,S);
    const vk=V[r.cls]?r.cls:'main';if(!passes(S,r.side,r.end,mktNow(S,r.mo,r.s&&r.s.st?r.s.st.oi:0,r.mu))){HID[vk]++;continue}
    V[vk].push({r,S,near:!ok,c:ok?wf[0]/wf[1]:(S&&S.L?cost(S.L.p0,r.fee):1),p:S&&S.L?S.L.T[1]:0});
  }
  for(const k in V){
    const days={};
    for(const x of V[k]){const d=jday(new Date(x.r.grp*1000)),m=Math.floor(x.r.grp/60),D=days[d]=days[d]||{},G=D[m]=D[m]||{l:[],w:[]};G[x.near?'w':'l'].push(x)}
    const out=[];
    for(const d of Object.keys(days).sort()){
      const D=days[d],ms=Object.keys(D).map(Number).sort((a,b)=>a-b),all=ms.flatMap(m=>[...D[m].l,...D[m].w]);
      out.push(`<h2 data-d='${d}'>${jhead(new Date(Math.min(...all.map(x=>x.r.grp))*1000),d)}</h2>`);
      for(const m of ms){
        const G=D[m],any=G.l[0]||G.w[0];
        out.push(`<h3 data-d='${d}' data-m='${m}'>${jsub(any.r,nowS)}</h3>`);
        G.l.sort((a,b)=>a.c-b.c||a.r.end-b.r.end||b.p-a.p).forEach(x=>out.push(jrow(x,nowS)));  // best return first, as the scan sorts
        if(G.w.length){
          G.w.sort((a,b)=>b.p-a.p);const T=G.w[0].S&&G.w[0].S.L?G.w[0].S.L.T:null;  // nearest to qualifying first; the bar shows the best one's whole-book line
          const best=T&&T[0]>0?bestLn(T[0],T[1]):'';
          out.push(`<details class='wd' data-d='${d}' data-m='${m}'><summary><span class='cv'></span><b class='wc'>${G.w.length}</b> watching<span class='tt'> \u00b7 books too thin</span><span class='wb'><div class='pl'>${best}</div></span></summary>${G.w.map(x=>jrow(x,nowS)).join('')}</details>`);
        }
      }
    }
    if(!out.length&&(HID[k]||k==='main'))out.push(HID[k]?'<p>No rows pass your filters.</p>':`<p>No markets matched $${MIN} of profit by ${Math.round(CAP*100)}c in 1-25% or 75-99% over __DAYS__ days.</p>`);
    document.querySelector(`.vw[data-v=${k}]`).innerHTML=out.join('');
  }
  document.querySelectorAll('.rw[data-s]').forEach(row=>{const S=SM.get(row.dataset.s),ok=paint(row,S);if(S){stats(row,S.st);apply(row,ok,S)}});  // lines, whole-book numbers and the sort key from the same summary the live refresh uses
}
// Which list to draw: the relay's own (/rowlist, screened from its live books) when a token is saved and the relay has a complete, fresh one; otherwise the scan's rows.json (the fallback, always there). ?list=scan forces the scan's.
async function pickList(){
  let t='';try{t=localStorage.getItem('pw_tok')||''}catch(e){}
  if(new URLSearchParams(location.search).get('list')!=='scan'&&t){
    const ctl=new AbortController(),to=setTimeout(()=>ctl.abort(),4000);
    try{
      const r=await fetch('__RELAY__/rowlist',{headers:{Authorization:'Bearer '+t},cache:'no-store',signal:ctl.signal});
      if(r.ok){const j=await r.json();if(j&&Array.isArray(j.rows)&&j.rows.length)return {j,src:'relay list'}}
      else if(r.status===503){const j=await r.json().catch(()=>null);if(j&&j.error==='starting')warm=true}  // the relay is warming up: look again soon
    }catch(e){}finally{clearTimeout(to)}
  }
  const r=await fetch('rows.json?t='+Date.now(),{cache:'no-store'});if(!r.ok)throw 0;
  return {j:await r.json(),src:'scan list'};
}
// The list is redrawn in place: the page does not reload, so nothing flashes. A full reload happens only when a new version of the page has been published (version.txt).
const VER='__VER__',LIST=120000;
const OK='pw_open',gk=d=>((d.closest('.vw')||{dataset:{}}).dataset.v||'')+'|'+d.dataset.d+'|'+d.dataset.m;
// each group's Watching drawer remembers whether it was left open; stale keys are dropped on the next toggle
function reopen(){try{const o=new Set(JSON.parse(localStorage.getItem(OK)||'[]'));document.querySelectorAll('.wd').forEach(d=>{if(o.has(gk(d)))d.open=true})}catch(e){}}
document.addEventListener('toggle',()=>{try{localStorage.setItem(OK,JSON.stringify([...document.querySelectorAll('.wd[open]')].map(gk)))}catch(e){}},true);
let warm=false,warms=0,drawn=false,drawnAt=0,drawing=false;
// the relay said it is still starting: look again once in 30 s for its list (at most 3 times in a row)
function rewarm(){if(warm&&warms<3){warms++;setTimeout(refresh,30000)}else if(!warm)warms=0}
async function draw(){
  warm=false;drawnAt=Date.now();
  try{
    const L=await pickList();
    render(L.j,L.src);drawn=true;
  }catch(e){
    if(!drawn){srcNote='rows.json failed';document.querySelector('.vw[data-v=main]').innerHTML="<p>Couldn't load the rows (rows.json). The page tries again within 2 minutes.</p>"}
  }
}
// draw a list (a fresh one, or the same one again after a filter changed)
function render(j,src){
    // hold the reader's place: note the first row on screen, redraw, and put that row back where it was
    const at=[...document.querySelectorAll('.rw[data-s]')].map(r=>[r.dataset.s,r.getBoundingClientRect()]).filter(x=>x[1].height&&x[1].bottom>0),y=scrollY;
    const hot=new Set([...document.querySelectorAll('.rw.hot')].map(r=>r.dataset.s));
    jbuild(j);lastJ=j;srcNote=src;
    document.querySelectorAll('.rw[data-s]').forEach(r=>{if(hot.has(r.dataset.s)&&!r.closest('.wd'))r.classList.add('hot')});
    reopen();setView(VIEW);resort();tidy();heldRender();
    if(y>0)for(const [s,was] of at){const r=document.querySelector(`.rw[data-s="${CSS.escape(s)}"]`),now=r&&r.getBoundingClientRect();if(now&&now.height){scrollBy(0,now.top-was.top);break}}
}
async function refresh(){
  if(drawing||document.hidden)return;drawing=true;
  try{
    try{const r=await fetch('version.txt?t='+Date.now(),{cache:'no-store'}),v=r.ok?(await r.text()).trim():'';
      if(/^[0-9a-f]{12}$/.test(v)&&v!==VER&&typeof go==='function'){go();return}}catch(e){}
    await draw();rewarm();
  }finally{drawing=false}
}
// a Watching row whose book refilled moves out of its group's drawer into the listed rows of the same group, in its live return order, with the lime edge
function place(row){
  const W=row.closest('.vw')||wrap,d=row.dataset.d,m=+row.dataset.m,c=+row.dataset.c,e=+row.dataset.e,top=()=>[...W.children].filter(x=>['H2','H3'].includes(x.tagName)||x.classList.contains('rw'));
  const endDay=x=>!x||x.tagName==='H2',stop=x=>endDay(x)||x.classList.contains('wd');  // a group's rows end at the next sub-bar, its drawer or the next day
  W.querySelectorAll(':scope>p').forEach(p=>p.remove());
  let h=top().find(x=>x.tagName==='H2'&&x.dataset.d===d);
  if(!h){
    h=document.createElement('h2');h.dataset.d=d;h.textContent=d;
    W.insertBefore(h,top().find(x=>x.tagName==='H2'&&x.dataset.d>d)||null);
  }
  let start=h;
  if(row.dataset.g){  // a day with different end times: the row belongs under its own same-end-time sub-bar
    let g=top().find(x=>x.tagName==='H3'&&x.dataset.d===d&&+x.dataset.m===m);
    if(!g){
      g=document.createElement('h3');g.dataset.d=d;g.dataset.m=m;g.textContent=row.dataset.g;
      let nx=h.nextElementSibling;while(!endDay(nx)&&!(nx.tagName==='H3'&&+nx.dataset.m>m))nx=nx.nextElementSibling;
      W.insertBefore(g,nx);
    }
    start=g;
  }
  let nx=start.nextElementSibling;
  while(!stop(nx)&&nx.tagName!=='H3'){
    if(nx.classList.contains('rw')&&(+nx.dataset.c>c||(+nx.dataset.c===c&&+nx.dataset.e>e)))break;
    nx=nx.nextElementSibling;
  }
  W.insertBefore(row,nx);
}
// after each refresh, re-sort every same-end-time group in the main list by live $50-line return (dimmed rows last), as the scan does
function resort(){
  document.querySelectorAll('.vw').forEach(W=>{  // each view on its own
  const kids=[...W.children];let seg=[];
  const flush=()=>{if(seg.length>1){const s=[...seg].sort((a,b)=>(a.classList.contains('dim')-b.classList.contains('dim'))||(+a.dataset.c-+b.dataset.c)||(+a.dataset.e-+b.dataset.e));
    if(s.some((r,i)=>r!==seg[i])){const after=seg[seg.length-1].nextSibling;s.forEach(r=>W.insertBefore(r,after))}}seg=[]};
  for(const x of kids){if(x.classList&&x.classList.contains('rw'))seg.push(x);else flush()}flush();
  });
}
// open interest and turnover come in the same book (summary st), so rewrite them live too; M moves by this outcome's change since the scan
function stats(row,s){
  if(!s)return;
  const oi=s.oi,hasM=row.dataset.mi!=='';
  const ov=row.querySelector('.ov');
  if(ov){ov.textContent='M:'+usd(oi);ov.classList.toggle('warn',oi<5000)}
  const ot=row.querySelector('.ot');
  if(ot&&s.sh!=null){const t=oi?s.sh/oi:null,slow=t===null||Math.round(t)<10;
    ot.textContent='('+(t===null?'n/a':t<1?'<1x':Math.round(t)+'x')+')';ot.classList.toggle('warn',slow)}
  const mv=row.querySelector('.mv');
  if(mv&&hasM){const m=+row.dataset.mi+(oi-+row.dataset.oi);mv.textContent='M:'+usd(m);mv.classList.toggle('warn',m>100000||m<5000)}
}
function apply(row,ok,S){
  const d=row.dataset;ok=ok&&passes(S,d.side,+d.e,mktNow(S,d.mi===''?null:+d.mi,+d.oi,!!row.querySelector('.mq')));  // a listed row that drifts past a filter dims here and goes at the next redraw
  const near=row.hasAttribute('data-near'),hot=row.classList.contains('hot');
  if(near&&!hot){if(ok){row.classList.add('hot');row.classList.remove('dim');place(row)}}
  else row.classList.toggle('dim',!ok);
}
function tidy(){
  document.querySelectorAll('.wd').forEach(d=>{  // each drawer: count, best row's line, nearest-to-qualifying first; hidden when empty
    const cur=[...d.children].filter(e=>e.classList.contains('rw')),s=[...cur].sort((a,b)=>(+b.dataset.p||0)-(+a.dataset.p||0));
    if(s.some((r,i)=>r!==cur[i]))s.forEach(r=>d.appendChild(r));
    d.querySelector('.wc').textContent=cur.length;d.style.display=cur.length?'':'none';
    if(cur.length){const p=+s[0].dataset.p||0,k=+s[0].dataset.k||0;  // best row's whole-book line, same markup as a row's gray line
      d.querySelector('.wb .pl').innerHTML=k>0?bestLn(k,p):''}
  });
  document.querySelectorAll('.vw').forEach(v=>{v.classList.toggle('empty',!v.querySelector('.rw,:scope>p'))});
}
// ---- held positions (private): fetched from the token-protected relay with a bearer token kept only in this phone's localStorage ----
const RELAY='__RELAY__',TK='pw_tok',HO='pw_held_open';
let pos=null,bal=null,hstate='off';  // pos: slug -> {side, qty, cost, name}; null = hide every marker (no token, relay stale, or failing)
const tok=()=>{try{return localStorage.getItem(TK)||''}catch(e){return ''}};
async function pull(){
  const t=tok();if(!t||rrScope==='public'){pos=null;bal=null;hstate='off';return}  // a public token (a view for someone else) has no positions to show
  const ctl=new AbortController(),to=setTimeout(()=>ctl.abort(),8000);
  try{
    const r=await fetch(RELAY+'/positions',{headers:{Authorization:'Bearer '+t},cache:'no-store',signal:ctl.signal});
    if(!r.ok)throw 0;
    const j=await r.json();
    if(!j||!j.positions||typeof j.positions!=='object'||Date.now()/1000-j.asOf>600)throw 0;
    pos=j.positions;bal=j.balance&&typeof j.balance==='object'?j.balance:null;hstate='ok';  // bal: cash fields from the account balance (dollars)
  }catch(e){pos=null;bal=null;hstate='bad'}finally{clearTimeout(to)}
}
const el=(tag,cls,txt)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(txt!=null)e.textContent=txt;return e};
const money=n=>'$'+Math.round(n).toLocaleString('en-US'),kfmt=n=>n>=1000?'$'+(n/1000).toFixed(1)+'K':money(n);
// rows: one call to the relay returns every candidate's and held market's row summary (computed there from the live books); a row that is missing, older than staleAfter, or was summarized for a different side or fee is fetched directly and summarized here, as before
let rr=null,rrAsOf=0,rrStale=90,rrScope='';
async function pullRows(){
  const t=tok();rr=null;rrScope='';if(!t)return;
  const ctl=new AbortController(),to=setTimeout(()=>ctl.abort(),10000);
  try{
    const r=await fetch(RELAY+'/rows',{headers:{Authorization:'Bearer '+t},cache:'no-store',signal:ctl.signal});
    if(!r.ok)throw 0;
    const j=await r.json();
    if(j&&j.rows&&typeof j.rows==='object'){rr=j.rows;rrAsOf=+j.asOf||0;rrStale=+j.staleAfter||90;rrScope=j.scope||''}
  }catch(e){rr=null}finally{clearTimeout(to)}
}
const dlast={};  // when this page last fetched a book directly, per row (key: slug) and per held market (slug|h)
async function getSum(slug,side,fee,throttle){
  const c=rr&&rr[slug];
  if(c&&c.s&&rrAsOf-c.at<=rrStale&&(!side||(c.m&&c.m[0]===side&&Math.abs(c.m[1]-fee)<1e-9)))return {S:c.s,via:'r'};
  if(throttle){const k=side?slug:slug+'|h';if(Date.now()-(dlast[k]||0)<DIRECT)return {S:null,via:'s'};dlast[k]=Date.now()}  // not served by the relay: fetch it directly at most about every 25 s (the gateway caches a book for 30 s), whatever the cycle rate; until then the row keeps what it shows
  const ctl=new AbortController(),to=setTimeout(()=>ctl.abort(),8000);
  try{
    const r=await fetch(BASE+'/markets/'+encodeURIComponent(slug)+'/book',{cache:'no-store',signal:ctl.signal});
    if(!r.ok)throw 0;
    const j=await r.json();return {S:summarize(j.marketData||j,side||null,side?fee:null,WINS),via:'d'};
  }finally{clearTimeout(to)}
}
// current odds of the side we hold (0..1), from the row summary's probability (the book's mid price, or the last trade when the spread is over 10c: same rule as the scan); null when unknown
const odds={};
async function oddsOne(slug,side){
  try{
    const {S}=await getSum(slug,null,null,true);
    if(!S)return;
    odds[slug]=S.p==null?null:(side==='YES'?S.p:1-S.p);
  }catch(e){}
}
async function pullOdds(){
  const L=pos?Object.entries(pos):[];let i=0;
  await Promise.all(Array.from({length:6},async()=>{while(i<L.length){const [s,p]=L[i++];await oddsOne(s,p.side)}}));
}
const left=e=>{const s=e-Date.now()/1000;return s<=0?'ended':s<60?'<1m':s<3600?Math.floor(s/60)+'m':s<48*3600?Math.round(s/3600)+'h':Math.round(s/86400)+'d'};  // time to the end, abbreviated: <1m, 42m, 5h, 3d
const nameEl=p=>{
  const d=el('div','nm'),chip=el('span','tg '+p.side.toLowerCase(),p.side);
  const tail=t=>{const i=t.lastIndexOf(' '),w=el('span','nw');w.append(t.slice(i+1),chip);return [t.slice(0,i+1),w]};  // the chip stays glued to the last word
  if(p.outcome){d.append(p.title+': ');const o=el('span','out'),[a,w]=tail(p.outcome);o.append(a,w);d.append(o)}
  else{const [a,w]=tail(p.title);d.append(a,w)}
  if(p.end)d.append(el('span','tl',left(p.end)));  // time left, floated to the right edge of the name column (last line, like the last-trade age below)
  return d;
};
function heldRender(){
  document.querySelectorAll('.hp').forEach(x=>x.remove());
  const box=$('held');if(!box)return;
  const L=pos?Object.entries(pos).map(([slug,p])=>({slug,side:p.side,title:p.title||slug,outcome:p.outcome||'',cost:+p.cost,win:(+p.qty)-(+p.cost),qty:+p.qty,event:typeof p.event==='string'?p.event:'',odds:odds[slug]==null?null:Math.round(odds[slug]*100),val:Number.isFinite(+p.value)&&p.value!==null?+p.value:(odds[slug]==null?null:(+p.qty)*odds[slug])})).filter(p=>(p.side==='YES'||p.side==='NO')&&p.win>0.005):[];  // win = profit if it settles our way: contracts x $1 minus what we paid
  if(!L.length){box.replaceChildren();if(hstate==='bad')box.append(el('div','hoff','positions unavailable \u00b7 tap the title to relink'));return}
  const wt=L.reduce((a,p)=>a+p.win,0),ct=L.reduce((a,p)=>a+p.cost,0);L.forEach(p=>p.pct=p.win/wt*100);
  const pc=p=>p.pct<1?'<1%':Math.round(p.pct)+'%',risk=p=>p.odds!==null&&p.odds<RISKPX*100;  // at risk: the side we hold has slipped below 70% (Rob's call; the scan's own window is still 75%)
  const rows={};document.querySelectorAll('.rw[data-s]').forEach(r=>rows[r.dataset.s]=r);
  for(const p of L){const r=rows[p.slug],e=r?+r.dataset.e:0;p.end=e>0?e:(+pos[p.slug].end>0?+pos[p.slug].end:null)}  // the scan's own end time when the row is on the page, else the relay's
  for(const p of L){const r=rows[p.slug],l=r&&r.querySelector('.oi .l');if(l)l.prepend(el('span','hp'+(p.side!==r.dataset.side?' opp':''),pc(p)))}
  const known=L.filter(p=>p.odds!==null),kc=known.reduce((a,p)=>a+p.cost,0),wodds=kc?Math.round(known.reduce((a,p)=>a+p.cost*p.odds,0)/kc):null;
  const nrisk=L.filter(risk).length;
  let det=box.querySelector('details.hd2');
  if(!det){det=el('details','hd2');try{det.open=localStorage.getItem(HO)==='1'}catch(e){}
    det.addEventListener('toggle',()=>{try{localStorage.setItem(HO,det.open?'1':'0')}catch(e){}});box.replaceChildren(det)}
  const sum=el('summary'),sm=el('span','sm');sum.append(el('span','cv'),el('b',null,L.length+' held'),sm);
  const dot=()=>el('s',null,'\u00b7');
  const cash=bal&&Number.isFinite(+bal.buyingPower)?+bal.buyingPower:null;  // cash available to invest (the account's buying power)
  const pv=cash!==null&&L.every(p=>p.val!==null)?L.reduce((a,p)=>a+p.val,0)+cash:null;  // portfolio value: what the positions are worth now plus cash (needs every position's value and the cash figure)
  if(pv!==null)sm.append(money(pv)+' value',dot());
  if(cash!==null)sm.append(money(cash)+' cash',dot());
  sm.append(nrisk?el('span','rk','\u26a0 '+nrisk+' at risk'):el('span','ok','\u2713 none at risk'));
  const iv=(cost,v)=>{const w=el('span','iv');w.append(el('span',null,money(cost)));if(v!==null)w.append(el('small',v>cost+1?'up':v<cost-1?'dn':'',money(v)));return w};  // amount in, with what it is worth now underneath
  const wn=(a,b)=>{const w=el('span','wn');w.append(el('span',null,a),el('span','sh',b));return w};  // win $ with its share of the total win underneath, small
  const list=el('div','hv2'),g=(cls,...kids)=>{const d=el('div','g '+cls);d.append(...kids);return d};
  const ga=(cls,href,...kids)=>{if(!href)return g(cls,...kids);const d=el('a','g '+cls);d.href=href;d.target='_blank';d.rel='noopener noreferrer';d.append(...kids);return d};  // a whole row as a link (opens in a new tab, like the rows below)
  const mkt=p=>{if(p.event)return 'https://polymarket.us/event/'+encodeURIComponent(p.event)+'?marketSlug='+encodeURIComponent(p.slug);const a=document.querySelector(`.rw[data-s="${CSS.escape(p.slug)}"] a.pick`);return a?a.href:null};  // the market's page: from the event slug the relay sends, else the link of the same row below
  list.append(g('hh2',el('span'),el('span',null,'ODDS'),el('span',null,'IN'),el('span',null,'WIN')));
  const gk=p=>{if(!p.end)return Infinity;return Math.floor(p.end/60)+(new Date(p.end*1000).getMinutes()===59?1:0)};  // end time to the minute, :59 snapped forward a minute: the same "group time" the rows use
  L.sort((a,b)=>gk(a)-gk(b)||a.win-b.win||a.cost-b.cost);  // soonest end first; if the same time, the least money to win first; no end time last
  const DN=['SUN','MON','TUE','WED','THU','FRI','SAT'],MN=['JAN','FEB','MAR','APR','MAY','JUN','JUL','AUG','SEP','OCT','NOV','DEC'];
  const dk=p=>{if(!p.end)return 'none';const d=new Date((p.end+(new Date(p.end*1000).getMinutes()===59?60:0))*1000);return d.getFullYear()+'-'+d.getMonth()+'-'+d.getDate()};  // the day it ends (local), :59 snapped forward like the sort
  const dl=p=>{if(!p.end)return 'NO END TIME';const d=new Date((p.end+(new Date(p.end*1000).getMinutes()===59?60:0))*1000);return d.toDateString()===new Date().toDateString()?'TODAY':DN[d.getDay()]+' '+MN[d.getMonth()]+' '+d.getDate()};
  let pk=null;
  for(const p of L){
    if(dk(p)!==pk){pk=dk(p);list.append(g('dv',el('span',null,dl(p))))}  // a day divider: the label sits under the time-left column, the line runs the full width
    const od=el('span','od'+(risk(p)?' lo':'')),ent=Math.round(p.cost/p.qty*100);
    od.append(el('span',null,p.odds===null?'\u2013':p.odds+'%'));
    if(p.odds!==null){const d=p.odds-ent;od.append(el('em','dl'+(d<-1?' dn':d>1?' up':''),(d>0?'+':d<0?'\u2212':'\u00b1')+Math.abs(d)+'%'))}
    list.append(ga('hr'+(risk(p)?' risk':''),mkt(p),nameEl(p),od,iv(p.cost,p.val),wn(money(p.win),pc(p))));
  }
  list.append(ga('ht','https://polymarket.us/portfolio',el('span','nm','Total \u00b7 '+L.length+' position'+(L.length===1?'':'s')),el('span','od',wodds===null?'\u2013':wodds+'%'),iv(ct,L.every(p=>p.val!==null)?L.reduce((a,p)=>a+p.val,0):null),wn(money(wt),'100%')));
  det.replaceChildren(sum,list);
}
const refreshHeld=async()=>{await pull();heldRender();if(pos){await pullOdds();heldRender()}};
// tap the title to paste or clear the relay token (typed on the phone only; blank clears it)
const h1=document.querySelector('h1');
if(h1)h1.addEventListener('click',()=>{const v=prompt('Relay token (leave blank to unlink)','');if(v===null)return;
  try{v.trim()?localStorage.setItem(TK,v.trim()):localStorage.removeItem(TK)}catch(e){}refreshHeld()});
let last=0,busy=false,fails=0,total=0;
let nrel=0,ndir=0;  // this cycle: rows served from the relay's books vs rows the relay did not serve (fetched directly, or kept as they were until their next direct fetch is due)
async function one(row){
  try{
    const {S,via}=await getSum(row.dataset.s,row.dataset.side,parseFloat(row.dataset.f),true);
    if(!S){ndir++;return}
    if(!row.isConnected)return;  // the list was redrawn while this book was on its way
    liveS.set(lkey(row.dataset.s,row.dataset.side,parseFloat(row.dataset.f)),{S,at:Date.now()});
    apply(row,paint(row,S),S);
    stats(row,S.st);
    via==='r'?nrel++:ndir++;
  }catch(e){fails++}
}
async function cycle(){
  if(busy)return;busy=true;fails=0;nrel=0;ndir=0;await pullRows();refreshHeld();
  if(rr&&lastJ&&filtering())for(const r of lastJ.rows){const c=rr[r.slug];if(c&&c.s&&rrAsOf-c.at<=rrStale&&c.m&&c.m[0]===r.side&&Math.abs(c.m[1]-r.fee)<1e-9)liveS.set(lkey(r.slug,r.side,r.fee),{S:c.s,at:Date.now()})}  // rows the filters hide are not on the page: keep their numbers live too, so a redraw judges them on current prices
  const rows=[...document.querySelectorAll('.rw[data-s]')];total=rows.length;let i=0;
  await Promise.all(Array.from({length:6},async()=>{while(i<rows.length)await one(rows[i++])}));
  last=Date.now();busy=false;resort();tidy();
  every=rr?FAST:SLOW;  // while the relay answers, ask it every 5 s (cheap); rows it does not serve are fetched directly on their own slower schedule (DIRECT), so a few of them no longer slow every row down; with no relay at all everything is direct, every 30 s
}
function stamp(){
  const el=$('live');if(!el)return;
  if(!last){el.textContent=['live · loading',srcNote].filter(Boolean).join(' · ');return}
  el.textContent=['live · '+Math.round((Date.now()-last)/1000)+'s ago',nrel?(ndir?'relay+direct':'relay'):'',srcNote].filter(Boolean).join(' · ');
  el.className='livestamp'+(fails>total*0.2?' bad':'');
}
// the pills above the rows: the floor and the three filters. Tapping one opens its choices under the pills, again closes them. A filter redraws the rows in place; the floor reloads the page in that view.
{const bar=$('fbar');const pb=el('div','pb'),vt=el('button','vt'),fz=n=>n>=1000?(n/1000)+'K':''+n;let open='';
 vt.id='vt';vt.type='button';vt.onclick=()=>setView(VIEW==='short'?'main':'short',true);bar.append(pb);  // a two-sided chip that names the view a tap switches to, and flips over when tapped
 {const sw="<svg viewBox='0 0 16 16'><path d='M11 1.5l3 3-3 3M14 4.5H3M5 8.5l-3 3 3 3M2 11.5h11'/></svg>";vt.innerHTML=`<span class='in' aria-hidden='true'><b>${sw}SHORT-CYCLE</b><b>${sw}MAIN</b></span>`}
 const pills=['e','s','o','f'].map(k=>{const b=el('button');b.type='button';b.id=k==='f'?'flb':'flt-'+k;b.dataset.k=k;pb.append(b);return b});pb.prepend(vt);  // the filters sit at the right, in thumb reach; the toggle at the left
 const show=()=>{
  for(const b of pills){const k=b.dataset.k,on=k!=='f'&&FT[k]!==FDEF[k];b.innerHTML=(k==='f'?'$'+FL+' floor':FO[k].pill(FT[k]))+' <small>'+(k===open?'▴':'▾')+'</small>';b.classList.toggle('on',on);b.setAttribute('aria-expanded',k===open)}
  const old=$('flsheet');if(old)old.remove();if(!open)return;
  const d=el('div','flsheet'+(open==='f'?'':' s1'));d.id='flsheet';
  const c=(v,on,h)=>"<button type='button' class='c"+(on?" on":"")+"' data-f='"+v+"'><b>"+h+"</button>";
  d.innerHTML="<div class='t'>"+(open==='f'?'SHOW ROWS THAT CAN PAY AT LEAST':FO[open].t)+"</div><div class='r'>"+(open==='f'?FV.map(f=>c(f,f===FL,'$'+f+'</b><i>'+tiersFor(f).map(fz).join('·')+'</i>')):FO[open].v.map(v=>c(v,v===FT[open],FO[open].chip(v)+'</b>'))).join('')+"</div>";
  pb.after(d)};
 const set=o=>{Object.assign(FT,o);try{localStorage.setItem(TK2,JSON.stringify(FT))}catch(e){}open='';show();if(lastJ)render(lastJ,srcNote);else tidy()};
 pb.onclick=e=>{const b=e.target.closest('button');if(b&&b.dataset.k){open=open===b.dataset.k?'':b.dataset.k;show()}};
 bar.addEventListener('click',e=>{const c=e.target.closest('.c');if(!c)return;const v=+c.dataset.f;
  if(open!=='f'){set({[open]:v});return}
  try{localStorage.setItem(FK,String(v))}catch(x){}
  const q=new URLSearchParams(location.search);q.delete('floor');q.set('t',Date.now());location.replace(location.pathname+'?'+q)});
 show()}
try{if(sessionStorage.getItem(VK)==='short')VIEW='short'}catch(e){}  // kept across reloads, forgotten when the app is closed: it always opens on the normal list
// pull down to refresh, only in the iOS home-screen app: it has no refresh button and iOS gives web apps no pull gesture of their own (Safari has one, so there this stays off)
if(navigator.standalone===true){
  const box=el('div'),TH=56,HOLD=46;box.id='ptr';box.setAttribute('aria-hidden','true');
  box.innerHTML="<svg viewBox='0 0 24 24'><circle cx='12' cy='12' r='9'/><circle cx='12' cy='12' r='9'/></svg>";document.querySelector('header').after(box);
  const ring=box.querySelectorAll('circle')[1],wait=ms=>new Promise(r=>setTimeout(r,ms));
  let from=null,h=0,on=false,running=false;  // from: where the finger went down (null = not a pull); on: this touch is a pull
  const size=(v,ease)=>{h=v;box.classList.toggle('ease',!!ease);box.style.height=v+'px'};
  const close=()=>{if(scrollY>0&&h){const d=h;size(0);scrollBy(0,-d)}else size(0,true)};
  const fresh=async()=>{  // a new page version, then the list, then the live numbers
    for(let i=0;drawing&&i<100;i++)await wait(100);
    if(drawing){if(navigator.onLine!==false)typeof go==='function'?go():location.reload();return}  // an earlier refresh has hung for 10 s: start over
    await refresh();
    for(let i=0;busy&&i<100;i++)await wait(100);
    await cycle();
  };
  document.addEventListener('touchstart',e=>{on=false;from=!running&&e.touches.length===1&&scrollY<=0?[e.touches[0].clientX,e.touches[0].clientY]:null},{passive:true});
  document.addEventListener('touchmove',e=>{
    if(!from)return;
    if(e.touches.length>1){from=null;if(on)close();on=false;return}
    const dx=e.touches[0].clientX-from[0],dy=e.touches[0].clientY-from[1];
    if(!on){if(!dx&&!dy)return;if(dy<=Math.abs(dx)||scrollY>0){from=null;return}on=true}  // sideways or upwards: an ordinary scroll
    if(e.cancelable)e.preventDefault();  // no page bounce on top of ours
    size(Math.max(0,Math.min(80,dy*.5)));ring.style.strokeDashoffset=56.5*(1-Math.min(1,h/TH));
  },{passive:false});
  const end=async e=>{
    if(!from||!on)return;from=null;on=false;
    if(e.type==='touchcancel'||h<TH){close();return}
    running=true;size(HOLD,true);ring.style.strokeDashoffset=42;box.classList.add('spin');
    try{await Promise.race([Promise.all([fresh(),wait(500)]),wait(15000)])}catch(x){}  // at least half a second so it is seen, at most 15
    box.classList.remove('spin');close();running=false;
  };
  document.addEventListener('touchend',end);document.addEventListener('touchcancel',end);
}
drawing=true;await draw();drawing=false;setView(VIEW);document.documentElement.classList.add('built');rewarm();
setInterval(refresh,LIST);
setInterval(stamp,1000);
setInterval(()=>{if(!document.hidden&&!busy&&Date.now()-last>=every)cycle()},1000);
document.addEventListener('visibilitychange',()=>{if(document.hidden)return;if(Date.now()-drawnAt>60000)refresh();if(Date.now()-last>every)cycle()});
cycle();
})();
"""
# the page's version: changes when this file changes; an open page reloads itself in full only then
with open(__file__, "rb") as f: VER = hashlib.sha1(f.read()).hexdigest()[:12]
live_js = "<script>" + LIVE_JS.replace("__RELAY__", RELAY_URL).replace("__BASE__", BASE).replace("__CAP__", str(PRICE_CAP)).replace("__MIN__", str(MIN_PROFIT)).replace("__WINS__", json.dumps(list(WINS))).replace("__DAYS__", str(DAYS_AHEAD)).replace("__VER__", VER) + "</script>"
# go() is the full reload, used only for a new page version; the timestamp in the URL dodges the cached copy
reload_js = ("<script>const go=()=>{const q=new URLSearchParams(location.search);q.set('t',Date.now());location.replace(location.pathname+'?'+q)};</script>"
             if ON_GITHUB else "")
page = (f"<!doctype html><html class='jsrc'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><link rel='apple-touch-icon' href='apple-touch-icon.png'><link rel='icon' type='image/png' sizes='32x32' href='favicon-32.png'><meta name='apple-mobile-web-app-title' content='Polywatch'><title>Polywatch</title><style>{css}</style></head><body><div class='wrap'>"
        f"<header><h1><svg viewBox='0 0 32 32' aria-hidden='true'><rect width='32' height='32' fill='#0f1626'/><g transform='translate(16 16) scale(1.18) translate(-16 -16)'><circle cx='16' cy='16' r='10.2' fill='none' stroke='#2a3a55' stroke-width='3.2'/><circle cx='16' cy='16' r='10.2' fill='none' stroke='#bef264' stroke-width='3.2' stroke-linecap='round' stroke-dasharray='57.7 64.1' transform='rotate(-90 16 16)'/><path d='M18.8 12.9L13.2 19.1' stroke='#fff' stroke-width='1.4'/><circle cx='13.9' cy='13.9' r='1.1' fill='none' stroke='#fff' stroke-width='1.1'/><circle cx='18.1' cy='18.1' r='1.1' fill='none' stroke='#fff' stroke-width='1.1'/></g></svg>Polywatch</h1><span id='live' class='livestamp'></span></header><div id='held'></div>"
        # the filter line (with the view chip) sits under the positions bar (and its list); one view shows at a time, each its own container so day bars, sub-bars and drawers never mix
        "<div id='fbar'></div>"
        f"{''.join(f'<div class=vw data-v={k}' + ('' if k == 'main' else ' hidden') + '></div>' for k, _, _ in VIEWS)}"
        + f"</div>{live_js}{reload_js}</body></html>")

with open(HTML_FILE, "w", encoding="utf-8") as f: f.write(page)
with open(os.path.join(os.path.dirname(os.path.abspath(HTML_FILE)), "version.txt"), "w", encoding="utf-8") as f: f.write(VER)
# the relay reads this (public: slugs and end times only) to know which books to keep fresh: every row on the page, watching ones included
with open(os.path.join(os.path.dirname(os.path.abspath(HTML_FILE)), "candidates.json"), "w", encoding="utf-8") as f:
    json.dump({"generated": int(time.time()), "slugs": [m["slug"] for m in results + near],
               "mkts": {k: [round(oi, 2), None if t is None else round(t, 3)] for k, (oi, t) in S.mkts.items()},  # whole-market open interest and turnover by event, markets under the floor included: the relay uses them when it cannot total a market itself
               "ends": {m["slug"]: int(m["end_dt"].timestamp()) for m in results + near},  # ends: when each market ends (epoch s), the same time the rows carry as data-e
               "meta": {m["slug"]: [m["side"], m.get("fee") or TAKER_FEE] for m in results + near}}, f, separators=(",", ":"))  # meta: the side and fee each row uses, so the relay can read a book the way the page does
# the row list (rows.json): everything about each row that does not change second to second, plus the book summary at scan time ("s", the same shape the relay's /rows serves). The page draws all its rows from it.
with open(os.path.join(os.path.dirname(os.path.abspath(HTML_FILE)), "rows.json"), "w", encoding="utf-8") as f:
    json.dump({"v": 1, "generated": int(time.time()), "asof": now.timestamp(), "rows": [screen.row_json(m, raw) for m in results + near]}, f, separators=(",", ":"))  # asof: the scan's clock, which the countdowns and ages in the HTML are measured from
if not ON_GITHUB:
    subprocess.run(["view", os.path.abspath(HTML_FILE)], check=False)
