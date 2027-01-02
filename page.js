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
let lastJ=null;const HID={main:0,sports:0,short:0};  // the list last drawn; how many rows the filters hide per view (only to word an empty view)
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
// odds as the row shows them (whole points, the side we'd buy; null when unknown) and the key the rows are ordered by: unknown goes last
const oddsOf=(S,side)=>!S||S.p==null?null:Math.round((side==='YES'?S.p:1-S.p)*100),okey=o=>o===null?101:o;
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
  const odds=oddsOf(S,row.dataset.side);row.dataset.o=okey(odds);
  const off=odds!==null&&pts.length&&Math.round(pts[0][0]/(pts[0][0]+pts[0][1])*100)-odds>=MISMATCH;
  let prev=null;  // each line's average return, written only when it differs from the line above (same rule as the Python render)
  pl.innerHTML=pts.map(([st,wn,c],i)=>{const t=pct(wn,st),h=ln(c,st,wn,t===prev?'':t,!i&&off);prev=t;return h}).join('')+(pts.length?`<span class='pod' style='grid-row:1/span ${pts.length}'>${odds===null?'\u2013':odds}</span>`:'');
  return !!wf&&L.p0>=MINPX-1e-9;
}
const $=id=>document.getElementById(id),wrap=document.querySelector('.wrap');
// views: the normal list (main), Sports and Short-cycle, one container at a time; the chip at the left of the filter line switches
const VK='pw_view';let VIEW='main',viewBtn=()=>{};
function setView(v,save){
  if(![...document.querySelectorAll('.vw')].some(x=>x.dataset.v===v))v='main';
  VIEW=v;document.querySelectorAll('.vw').forEach(x=>{x.hidden=x.dataset.v!==v});
  viewBtn();
  if(save)try{sessionStorage.setItem(VK,v)}catch(e){}
  tidy();
}
// the Sports view's league line: which US leagues to show (none picked = all of them), remembered on this phone
const LK='pw_leagues',LEAGUES=['nfl','nba','nhl','cfb','cbb','mlb','wnba','mls'],LALWAYS=5;  // the first five always have a button; the rest only when they have rows
let LG=new Set();try{LG=new Set(JSON.parse(localStorage.getItem(LK)||'[]').filter(x=>LEAGUES.includes(x)))}catch(e){}
const leagueOff=r=>r.cls==='sports'&&LG.size>0&&!LG.has(String(r.cat).toLowerCase());
// ---- the page draws all its rows from rows.json ----
// rows.json (written by the scan) lists every candidate row with its fixed fields plus its book summary at scan time (same shape as the relay's /rows). Grouping, the listed/Watching split at THIS floor and the sorting are done here.
let srcNote='';
const JDN=['SUN','MON','TUE','WED','THU','FRI','SAT'],JMN=['JAN','FEB','MAR','APR','MAY','JUN','JUL','AUG','SEP','OCT','NOV','DEC'];
const jesc=s=>String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#x27;');
const jpad=n=>(n<10?'0':'')+n,jday=d=>d.getFullYear()+'-'+jpad(d.getMonth()+1)+'-'+jpad(d.getDate());
const jclock=d=>{const h=d.getHours();return (h%12||12)+':'+jpad(d.getMinutes())+' '+(h<12?'AM':'PM')};
const jspan=m=>m<60?m+'m':m<2880?Math.floor(m/60)+'h':Math.floor(m/1440)+'d';
const jmult=(t,cls)=>{const slow=t===null||Math.round(t)<10;return `<span class='${cls||''}${slow?' warn':''}'>(${t===null?'n/a':t<1?'<1x':Math.round(t)+'x'})</span>`};
const mcls=m=>m>1e5?' good':m<5e3?' warn':'';  // market open interest: over $100K purple (a potential good sign), under $5K yellow (watch out)
function jsub(r,nowS){  // the right side of a group's bar: "5:29 PM \u00b7 30h"
  const g=new Date(r.grp*1000);
  if(r.cls==='sports'&&r.start){const m=Math.floor((r.grp-nowS)/60);return jclock(g)+' \u00b7 '+(m>0?'kickoff in '+jspan(m):'started '+jspan(-m)+' ago')}  // sports group by kickoff
  return jclock(g)+' \u00b7 '+jspan(Math.max(0,Math.floor((r.grp-nowS)/60)));
}
function jhead(first,d){  // the left side: the date; TODAY / TONIGHT (first group at 5 PM or later) for today
  if(jday(new Date())===d)return first.getHours()>=17?'TONIGHT':'TODAY';
  return JDN[first.getDay()]+' '+JMN[first.getMonth()]+' '+first.getDate();
}
const jbar=(d,m,day,time)=>{const [clock,rest]=time.split(' \u00b7 ');return `<h3 data-d='${d}' data-m='${m}'><span><span>${day}</span> \u00b7 ${jesc(clock)}</span><span><b>${jesc(rest)}</b></span></h3>`};  // one bar per end time: the day (repeated when a day has several) and clock time at the left, time left at the right
function jrow(x,nowS){
  const r=x.r,S=x.S,st=S&&S.st,oi=st?st.oi:0,oi0=r.s&&r.s.st?r.s.st.oi:0,hasM=r.mo!=null,g=new Date(r.grp*1000);
  const eurl='https://polymarket.us/event/'+encodeURIComponent(r.event),ourl=eurl+'?marketSlug='+encodeURIComponent(r.slug);
  const t=oi?(st&&st.sh!=null?st.sh:0)/oi:null;
  const tail=r.out?`:<span class='out'> ${jesc(r.out)}</span>`:'';
  const chip=r.chip==='n'?"<span class='chip n'>NARROWS</span>":r.chip==='d'?"<span class='chip d'>BY DATE</span>":'';
  const left=hasM?`<span class='mv${mcls(r.mo)}'>M:${usd(r.mo)}</span> ${jmult(r.mt==null?null:r.mt)}`:r.mu?`<span class='mq warn'>M:?</span>`:`<span class='ov${mcls(oi)}'>M:${usd(oi)}</span> ${jmult(t,'ot')}`;  // one outcome: its open interest IS the market's; mu: several outcomes and no total could be made
  return `<div class='rw' data-s='${jesc(r.slug)}' data-side='${r.side}' data-f='${r.fee}'${x.near?' data-near=1':''} data-d='${jday(g)}' data-m='${Math.floor(r.grp/60)}' data-g='${jesc(jsub(r,nowS))}' data-c='${x.c.toFixed(6)}' data-o='${okey(oddsOf(S,r.side))}' data-p='0' data-k='0' data-e='${r.end}' data-oi='${oi0.toFixed(2)}' data-mi='${hasM?r.mo:''}'><div class='row'><a class='title' href='${jesc(eurl)}' target='_blank' rel='noopener noreferrer'><div><div>${jesc(r.title)}${tail} <span class='tg ${r.side.toLowerCase()}'>${r.side}</span> <span class='cat'>${jesc(r.cat)}</span>${chip}</div><div class='oi'><span class='l'>${left}</span></div></div></a><a class='pick' href='${jesc(ourl)}' target='_blank' rel='noopener noreferrer'><div class='b2'><div class=pl></div></div></a></div></div>`;
}
// the newest summary this page has seen per row, so a redraw never steps back to the list's older numbers
const liveS=new Map(),lkey=(slug,side,fee)=>slug+'|'+side+'|'+fee;
function jbuild(j){
  if(!j||!Array.isArray(j.rows))throw 0;
  const nowS=Date.now()/1000,V={main:[],sports:[],short:[]},SM=new Map();for(const k in HID)HID[k]=0;
  for(const r of j.rows){  // listed when its book can pay the floor, else Watching (near)
    const l=liveS.get(lkey(r.slug,r.side,r.fee)),S=(l&&Date.now()-l.at<90000?l.S:r.s)||null,wf=S&&S.L&&S.L.w[MIN],ok=!!(wf&&wf[1]>0);SM.set(r.slug,S);
    const vk=V[r.cls]?r.cls:'main';if(leagueOff(r)){HID[vk]++;continue}if(!passes(S,r.side,r.end,mktNow(S,r.mo,r.s&&r.s.st?r.s.st.oi:0,r.mu))){HID[vk]++;continue}
    V[vk].push({r,S,near:!ok,c:ok?wf[0]/wf[1]:(S&&S.L?cost(S.L.p0,r.fee):1),p:S&&S.L?S.L.T[1]:0});
  }
  for(const k in V){
    const days={};
    for(const x of V[k]){const d=jday(new Date(x.r.grp*1000)),m=Math.floor(x.r.grp/60),D=days[d]=days[d]||{},G=D[m]=D[m]||{l:[],w:[]};G[x.near?'w':'l'].push(x)}
    const out=[];
    for(const d of Object.keys(days).sort()){
      const D=days[d],ms=Object.keys(D).map(Number).sort((a,b)=>a-b),all=ms.flatMap(m=>[...D[m].l,...D[m].w]);
      const day=jhead(new Date(Math.min(...all.map(x=>x.r.grp))*1000),d);
      for(const m of ms){
        const G=D[m],any=G.l[0]||G.w[0];
        out.push(jbar(d,m,day,jsub(any.r,nowS)));
        G.l.sort((a,b)=>okey(oddsOf(a.S,a.r.side))-okey(oddsOf(b.S,b.r.side))||a.c-b.c||a.r.end-b.r.end||b.p-a.p).forEach(x=>out.push(jrow(x,nowS)));  // lowest odds first, then best return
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
  document.querySelectorAll('.rw[data-s]').forEach(row=>{update(row,SM.get(row.dataset.s))});  // lines, whole-book numbers and the sort key from the same summary the live refresh uses
}
// Which list to draw: the relay's own (/rowlist, screened from its live books) when a token is saved and the relay has a complete, fresh one; otherwise the scan's rows.json (the fallback, always there). ?list=scan forces the scan's.
async function relayList(){
  let t='';try{t=localStorage.getItem('pw_tok')||''}catch(e){}
  if(new URLSearchParams(location.search).get('list')!=='scan'&&t){
    const ctl=new AbortController(),to=setTimeout(()=>ctl.abort(),4000);
    try{
      const r=await fetch('__RELAY__/rowlist',{headers:{Authorization:'Bearer '+t},cache:'no-store',signal:ctl.signal});
      if(r.ok){const j=await r.json();if(j&&Array.isArray(j.rows)&&j.rows.length)return {j,src:'relay list'}}
      else if(r.status===503){const j=await r.json().catch(()=>null);if(j&&j.error==='starting')warm=true}  // the relay is warming up: look again soon
    }catch(e){}finally{clearTimeout(to)}
  }
  return null;
}
async function scanList(){
  const r=await fetch('rows.json?t='+Date.now(),{cache:'no-store'});if(!r.ok)throw 0;
  return {j:await r.json(),src:'scan list'};
}
// The list is redrawn in place: the page does not reload, so nothing flashes. A full reload happens only when a new version of the page has been published (version.txt).
const VER='__VER__',LIST=120000;
let introDone=Promise.resolve();  // settles when the opening animation that is playing has ended
const OK='pw_open',gk=d=>((d.closest('.vw')||{dataset:{}}).dataset.v||'')+'|'+d.dataset.d+'|'+d.dataset.m;
// each group's Watching drawer remembers whether it was left open; stale keys are dropped on the next toggle
function reopen(){try{const o=new Set(JSON.parse(localStorage.getItem(OK)||'[]'));document.querySelectorAll('.wd').forEach(d=>{if(o.has(gk(d)))d.open=true})}catch(e){}}
document.addEventListener('toggle',()=>{try{localStorage.setItem(OK,JSON.stringify([...document.querySelectorAll('.wd[open]')].map(gk)))}catch(e){}},true);
let warm=false,warms=0,drawn=false,drawnAt=0,drawing=0;
const DRAWMAX=30000;
// the relay said it is still starting: look again in 10 s for its list (at most 8 times in a row)
function rewarm(){if(warm&&warms<8){warms++;setTimeout(refresh,10000)}else if(!warm)warms=0}
function show(L){
  try{render(L.j,L.src);drawn=true}
  catch(e){if(!drawn){srcNote='rows.json failed';document.querySelector('.vw[data-v=main]').innerHTML="<p>Couldn't load the rows (rows.json). The page tries again within 2 minutes.</p>"}}
}
async function draw(){
  warm=false;drawnAt=Date.now();
  let L=null;try{L=await relayList()||await scanList()}catch(e){}
  show(L);
}
// The first draw does not wait for the relay (it can be slow, or still starting): both lists are asked for at once. The relay's is drawn if it is there within GRACE, so the rows usually appear once;
// otherwise the scan's is drawn and this returns the relay's answer still to come, which replaces it in place.
const GRACE=500;
async function firstDraw(){
  warm=false;drawnAt=Date.now();
  const relay=relayList(),scan=scanList().catch(()=>null);
  const best=relay.then(L=>L||scan),L=await Promise.race([best,Promise.all([scan,new Promise(r=>setTimeout(r,GRACE))]).then(([s])=>s||best)]);
  show(L);
  return {late:L&&L.src==='relay list'?null:relay};  // in an object: an async function would wait for a bare promise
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
  if(drawing&&Date.now()-drawing<DRAWMAX||document.hidden)return;const me=drawing=Date.now();  // drawing: when the redraw now running began; one that has hung is given up on
  try{
    try{const r=await fetch('version.txt?t='+Date.now(),{cache:'no-store'}),v=r.ok?(await r.text()).trim():'';
      if(/^[0-9a-f]{12}$/.test(v)&&v!==VER&&typeof go==='function'){await introDone;go();return}}catch(e){}  // a new version waits for the opening to finish
    await draw();rewarm();
  }finally{if(drawing===me)drawing=0}
}
// a Watching row whose book refilled moves out of its group's drawer into the listed rows of the same group, in its live odds order
function place(row){
  const W=row.closest('.vw')||wrap,d=row.dataset.d,m=+row.dataset.m,bars=[...W.children].filter(x=>x.tagName==='H3');
  const stop=x=>!x||x.tagName==='H3'||x.classList.contains('wd');  // a group's rows end at the next bar or its drawer
  W.querySelectorAll(':scope>p').forEach(p=>p.remove());
  let start=bars.find(x=>+x.dataset.m===m);
  if(!start){  // no bar for this end time yet: add it in time order
    const same=bars.find(x=>x.dataset.d===d),t=document.createElement('template');
    t.innerHTML=jbar(d,m,same?same.firstChild.firstChild.textContent:jhead(new Date(m*60000),d),row.dataset.g);start=t.content.firstChild;
    W.insertBefore(start,bars.find(x=>+x.dataset.m>m)||null);
  }
  let nx=start.nextElementSibling;
  while(!stop(nx)){
    if(nx.classList.contains('rw')&&rowCmp(nx,row)>0)break;
    nx=nx.nextElementSibling;
  }
  W.insertBefore(row,nx);
}
// the order inside a same-end-time group: lowest odds first, then the better floor-line return, then the earlier end
const rowCmp=(a,b)=>(+a.dataset.o-+b.dataset.o)||(+a.dataset.c-+b.dataset.c)||(+a.dataset.e-+b.dataset.e);
// after each refresh, re-sort every same-end-time group by the live odds (dimmed rows last)
function resort(){
  document.querySelectorAll('.vw').forEach(W=>{  // each view on its own
  const kids=[...W.children];let seg=[];
  const flush=()=>{if(seg.length>1){const s=[...seg].sort((a,b)=>(a.classList.contains('dim')-b.classList.contains('dim'))||rowCmp(a,b));
    if(s.some((r,i)=>r!==seg[i])){const after=seg[seg.length-1].nextSibling;s.forEach(r=>W.insertBefore(r,after))}}seg=[]};
  for(const x of kids){if(x.classList&&x.classList.contains('rw'))seg.push(x);else flush()}flush();
  });
}
// open interest and turnover come in the same book (summary st), so rewrite them live too; M moves by this outcome's change since the scan
function stats(row,s){
  if(!s)return;
  const oi=s.oi,hasM=row.dataset.mi!=='';
  const ov=row.querySelector('.ov');
  if(ov){ov.textContent='M:'+usd(oi);ov.className='ov'+mcls(oi)}
  const ot=row.querySelector('.ot');
  if(ot&&s.sh!=null){const t=oi?s.sh/oi:null,slow=t===null||Math.round(t)<10;
    ot.textContent='('+(t===null?'n/a':t<1?'<1x':Math.round(t)+'x')+')';ot.classList.toggle('warn',slow)}
  const mv=row.querySelector('.mv');
  if(mv&&hasM){const m=+row.dataset.mi+(oi-+row.dataset.oi);mv.textContent='M:'+usd(m);mv.className='mv'+mcls(m)}
}
// a row whose numbers did not change since it was last drawn is left alone; only the filter check runs again (it depends on the clock)
function update(row,S){
  const sig=JSON.stringify(S);
  if(row._sig!==sig){row._sig=sig;row._ok=paint(row,S);if(S)stats(row,S.st)}
  if(S)apply(row,row._ok,S);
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
    const wc=d.querySelector('.wc'),pl=d.querySelector('.wb .pl');if(wc.textContent!==''+cur.length)wc.textContent=cur.length;d.style.display=cur.length?'':'none';
    if(cur.length){const p=+s[0].dataset.p||0,k=+s[0].dataset.k||0;  // best row's whole-book line, same markup as a row's gray line
      const sig=k+'|'+p;if(pl._sig!==sig){pl._sig=sig;pl.innerHTML=k>0?bestLn(k,p):''}}
  });
  document.querySelectorAll('.vw').forEach(v=>{v.classList.toggle('empty',!v.querySelector('.rw,:scope>p'))});
}
// ---- held positions (private): fetched from the token-protected relay with a bearer token kept only in this phone's localStorage ----
const RELAY='__RELAY__',TK='pw_tok',HO='pw_held_open';
let stops=null,stopInfo=null;  // stops: slug -> the relay's record (owner's token only); null = the relay offers none
let pos=null,bal=null,hstate='off',trade=null,shut=[],shutOpen=false;  // shut: positions closed in the last 8 hours; its section starts folded on every opening  // trade: {max} when the relay will place real orders for this token (the owner's only)  // pos: slug -> {side, qty, cost, name}; null = none to show (no token, token refused, or no answer yet); a failed request keeps the last ones
// a failed request keeps the last positions (and cash, closed, trade): okAt = when the last good answer arrived, posAsOf = the time its figures are from, posFail = the latest request failed
let okAt=0,posAsOf=0,posFail=false;
let history_=false,lossOpen=false,lossData=null,lossAt=0,lossBusy=false,lossFail=false;  // all-time losses: asked of the relay only when its section is opened
const STALE_NOTE=30000;  // how long without a good answer before the bar says so
const forget=()=>{history_=false;lossData=null;lossOpen=false;lossFail=false;stops=null;stopInfo=null;shut=[];pos=null;bal=null;trade=null;posFail=false;okAt=0};
const tok=()=>{try{return localStorage.getItem(TK)||''}catch(e){return ''}};
async function pull(){
  const t=tok();if(!t||rrScope==='public'){forget();hstate='off';return}  // a public token (a view for someone else) has no positions to show
  const ctl=new AbortController(),to=setTimeout(()=>ctl.abort(),8000);
  try{
    const r=await fetch(RELAY+'/positions',{headers:{Authorization:'Bearer '+t},cache:'no-store',signal:ctl.signal});
    if(t!==tok())return;  // the token was changed while this was on its way
    if(r.status===401||r.status===403){forget();hstate='denied';return}  // only a refused token takes the positions away
    if(!r.ok)throw 0;
    const j=await r.json();
    if(!j||!j.positions||typeof j.positions!=='object'||Date.now()/1000-j.asOf>600)throw 0;
    shut=Array.isArray(j.closed)?j.closed:[];history_=j.history===true;pos=j.positions;bal=j.balance&&typeof j.balance==='object'?j.balance:null;hstate='ok';trade=j.trade&&+j.trade.max>0?{max:+j.trade.max}:null;stops=j.stops&&typeof j.stops==='object'?j.stops:null;stopInfo=j.stopInfo||null;okAt=Date.now();posAsOf=+j.asOf;posFail=false;  // bal: cash fields from the account balance (dollars)
  }catch(e){if(t!==tok())return;posFail=true;if(!pos)hstate='bad'}finally{clearTimeout(to)}
}
const el=(tag,cls,txt)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(txt!=null)e.textContent=txt;return e};
const money=n=>'$'+Math.round(n).toLocaleString('en-US'),kfmt=n=>n>=1000?'$'+(n/1000).toFixed(1)+'K':money(n);
// rows: one call to the relay returns every candidate's and held market's row summary (computed there from the live books); a row that is missing, older than staleAfter, or was summarized for a different side or fee is fetched directly and summarized here, as before
let rr=null,rrAsOf=0,rrStale=90,rrScope='';
// what the saved token may read, remembered from the last /rows: with 'full' the positions are asked for at once instead of after /rows (a public token must never ask)
const SK='pw_scope';
const keepScope=s=>{try{if(s!==localStorage.getItem(SK))localStorage.setItem(SK,s)}catch(e){}};
const mayPull=()=>{try{return !!tok()&&localStorage.getItem(SK)==='full'}catch(e){return false}};
async function pullRows(){
  const t=tok();rr=null;rrScope='';if(!t)return;
  const ctl=new AbortController(),to=setTimeout(()=>ctl.abort(),10000);
  try{
    const r=await fetch(RELAY+'/rows',{headers:{Authorization:'Bearer '+t},cache:'no-store',signal:ctl.signal});
    if(!r.ok)throw 0;
    const j=await r.json();
    if(j&&j.rows&&typeof j.rows==='object'){rr=j.rows;rrAsOf=+j.asOf||0;rrStale=+j.staleAfter||90;rrScope=j.scope||'';keepScope(rrScope)}
  }catch(e){rr=null}finally{clearTimeout(to)}
}
const dlast={};  // when this page last fetched a book directly, per row (key: slug) and per held market (slug|h)
// what the relay's last answer has for a row, or null when it has nothing usable
const served=(slug,side,fee)=>{const c=rr&&rr[slug];return c&&c.s&&rrAsOf-c.at<=rrStale&&(!side||(c.m&&c.m[0]===side&&Math.abs(c.m[1]-fee)<1e-9))?c.s:null};
// the buy box's own book read also goes to the row behind it, so the two agree. It stays there over a relay number that was
// last confirmed more than 30 s (the gateway's cache) before that read; the relay wins again once it has something newer.
const boxRead={};
const boxed=(slug,side,fee)=>{const b=boxRead[lkey(slug,side,fee)],age=b?(Date.now()-b.at)/1000:Infinity;return age<90&&rr&&rr[slug]&&rrAsOf-rr[slug].at>age+30?b.S:null};
function fromBox(slug,side,fee,md){
  const S=summarize(md,side,fee,WINS),k=lkey(slug,side,fee),at=Date.now();
  boxRead[k]={S,at};
  if(served(slug,side,fee)&&!boxed(slug,side,fee))return;  // the relay's number is as new: leave the row on it
  liveS.set(k,{S,at});
  for(const r of document.querySelectorAll('.rw[data-s]'))if(r.dataset.s===slug&&r.dataset.side===side&&Math.abs(parseFloat(r.dataset.f)-fee)<1e-9)update(r,S);
  resort();tidy();
}
async function getSum(slug,side,fee,throttle){
  const c=served(slug,side,fee);
  if(c)return {S:boxed(slug,side,fee)||c,via:'r'};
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
// until a held market's own numbers arrive, its odds are those its row on the page shows
function seedOdds(){
  if(!pos||!lastJ)return;
  for(const r of lastJ.rows){const h=pos[r.slug];if(!h||odds[r.slug]!=null)continue;
    const l=liveS.get(lkey(r.slug,r.side,r.fee)),S=l?l.S:r.s;if(S&&S.p!=null)odds[r.slug]=h.side==='YES'?S.p:1-S.p}
}
async function pullOdds(){
  const L=pos?Object.entries(pos):[];let i=0;
  await Promise.all(Array.from({length:6},async()=>{while(i<L.length){const [s,p]=L[i++];await oddsOne(s,p.side)}}));
}
const left=(e,grp)=>{const n=Date.now()/1000;return e<=n?'ended':grp-n<60?'<1m':jspan(Math.floor((grp-n)/60))};  // time to the end, counted to the group time and rounded down like the rows' time bars: <1m, 42m, 5h, 3d
// a held market's whole-market open interest and turnover as [oi, turnover]: the same figure as its row when the list has it, else the relay's; null = several outcomes and no total yet; undefined = the relay does not send it
function heldM(slug){
  const r=lastJ&&lastJ.rows.find(x=>x.slug===slug),pm=pos&&pos[slug]&&pos[slug].m;
  if(r&&!r.mu){const c=rr&&rr[slug],S=c&&c.s&&c.s.st?c.s:r.s,st=S&&S.st,m=mktNow(S,r.mo,r.s&&r.s.st?r.s.st.oi:0);
    if(m!=null)return [m,r.mo!=null?(r.mt==null?null:r.mt):(st&&st.oi?(st.sh||0)/st.oi:null)]}
  return Array.isArray(pm)?pm:r&&r.mu?null:pm;
}
const heldMEl=m=>{if(m===undefined)return '';const d=el('div','hm');d.innerHTML=m===null?"<span class='warn'>M:?</span>":`<span class='${mcls(m[0]).trim()}'>M:${usd(m[0])}</span> ${jmult(m[1]==null?null:m[1])}`;return d};
const nameEl=p=>{
  const d=el('div','nm'),chip=el('span','tg '+p.side.toLowerCase(),p.side);
  const tail=t=>{const i=t.lastIndexOf(' '),w=el('span','nw');w.append(t.slice(i+1),chip);return [t.slice(0,i+1),w]};  // the chip stays glued to the last word
  if(p.outcome){d.append(p.title+': ');const o=el('span','out'),[a,w]=tail(p.outcome);o.append(a,w);d.append(o)}
  else{const [a,w]=tail(p.title);d.append(a,w)}
  let m=heldMEl(heldM(p.slug));const st=stopTag(p.slug);
  if(st){if(!m)m=el('div','hm');m.append(' ',st)}
  d.append(m);
  return d;
};
// the at-risk sign, drawn so it is a filled triangle on every device (the character \u26a0 is an outline in some fonts); takes the text's color
const warnEl=label=>{const s=el('span','tri');s.innerHTML=`<svg viewBox='0 0 24 22' role='img' aria-label='${label}'><path fill='currentColor' fill-rule='evenodd' d='M10.3 1.2a2 2 0 0 1 3.4 0l9.9 17.4a2 2 0 0 1-1.7 3H2.1a2 2 0 0 1-1.7-3zM10.6 7.4l.5 6.9h1.8l.5-6.9zM12 16a1.5 1.5 0 1 0 0 3 1.5 1.5 0 0 0 0-3z'/></svg>`;return s};
// positions closed in the last 8 hours (settled or sold): a foldable gray block above the open ones
const signed=n=>(n<-0.5?'\u2212':'+')+money(Math.abs(n));
const shutWhen=t=>{const d=new Date(t*1000);return (d.toDateString()===new Date().toDateString()?'today ':'yesterday ')+jclock(d)};
function shutEl(){
  const box=el('div','cl'),total=shut.reduce((a,c)=>a+(+c.pnl||0),0),tone=n=>n>0.5?' w':n<-0.5?' l':'';
  const bar=el('button','cbar');bar.type='button';bar.setAttribute('aria-expanded',String(shutOpen));
  bar.append(el('span','ar',shutOpen?'\u25be':'\u25b8'),el('b',null,shut.length+' closed'),el('span','sub','last 8 hours'),el('span','cpl'+tone(total),signed(total)));
  bar.onclick=()=>{shutOpen=!shutOpen;heldRender()};box.append(bar);
  if(!shutOpen)return box;
  const h=el('div','g ch');h.append(el('span'),el('span'),el('span',null,'IN'),el('span',null,'P / L'));box.append(h);
  for(const c of shut){
    const r=el(c.event?'a':'div','g cr');if(c.event){r.href='https://polymarket.us/event/'+encodeURIComponent(c.event)+'?marketSlug='+encodeURIComponent(c.slug);r.target='_blank';r.rel='noopener noreferrer'}
    const nm=el('span','nm'),full=c.outcome?c.title+': '+c.outcome:c.title,cut=full.lastIndexOf(' ')+1;
    if(c.side){const w=el('span','nw',full.slice(cut));w.append(el('span','tg '+c.side.toLowerCase(),c.side));nm.append(full.slice(0,cut),w)}else nm.append(full);  // the side bought, as on the open positions
    nm.append(el('div','wh',shutWhen(c.at)));
    const res=el('span','res'+tone(+c.pnl));res.append(el('b',null,String(c.result).toUpperCase()));if(stops&&stops[c.slug]&&stops[c.slug].state==='sold'&&String(c.result).toLowerCase()==='sold')res.append(el('small','stm','STOP'));
    const iv=el('span','iv'),cost=c.cost===null?null:+c.cost;iv.append(el('span',null,cost===null?'\u2013':money(cost)));if(cost!==null)iv.append(el('small',null,money(Math.max(0,cost+(+c.pnl)))));
    r.append(nm,res,iv,el('span','pl'+tone(+c.pnl),signed(+c.pnl)));box.append(r);
  }
  return box;
}
// every past loss (settled, or sold at a loss), newest first under a line per month; folded on every opening of the page
async function pullLosses(){
  const t=tok();if(!t||lossBusy)return;lossBusy=true;lossFail=false;heldRender();
  const ctl=new AbortController(),to=setTimeout(()=>ctl.abort(),45000);
  try{
    const r=await fetch(RELAY+'/losses',{headers:{Authorization:'Bearer '+t},cache:'no-store',signal:ctl.signal});
    if(!r.ok)throw 0;
    const j=await r.json();
    if(!j||!Array.isArray(j.losses))throw 0;
    if(t===tok()){lossData=j;lossAt=Date.now()}
  }catch(e){lossFail=true}finally{clearTimeout(to);lossBusy=false;heldRender()}
}
const mday=t=>new Date(t*1000).toLocaleDateString('en-US',{month:'short',day:'numeric'});
const lossOdds=p=>String(Math.round(p*100));
function lossEl(){
  const box=el('div','cl ls'),rows=lossData?lossData.losses:null,sum=a=>a.reduce((n,c)=>n+(+c.loss||0),0);
  const bar=el('button','cbar lbar');bar.type='button';bar.setAttribute('aria-expanded',String(lossOpen));
  bar.append(el('span','ar',lossOpen?'\u25be':'\u25b8'),el('b',null,rows?rows.length+(rows.length===1?' loss':' losses'):'Losses'),
    el('span','sub',rows&&!lossData.complete&&lossData.since?'since '+mday(lossData.since):'all time'),el('span','cpl'+(rows&&rows.length?' l':''),rows&&rows.length?'\u2212'+money(sum(rows)):''));
  bar.onclick=()=>{lossOpen=!lossOpen;if(lossOpen&&(!lossData||Date.now()-lossAt>300000))pullLosses();else heldRender()};box.append(bar);
  if(!lossOpen)return box;
  if(!rows){const m=el('button','lmsg',lossFail?'Couldn\u2019t load the history. Tap to try again.':'Reading your history\u2026');m.type='button';if(lossFail)m.onclick=pullLosses;box.append(m);return box}
  if(!rows.length){box.append(el('div','lmsg','No losses in your history.'));return box}
  const h=el('div','g lg ch');h.append(el('span'),el('span',null,'BOUGHT'),el('span',null,'ODDS'),el('span',null,'LOSS'));box.append(h);
  const month=c=>new Date(c.at*1000).toLocaleDateString('en-US',{month:'long',year:'numeric'}).toUpperCase();
  let mk=null;
  for(const c of rows){
    if(month(c)!==mk){mk=month(c);const d=el('div','mo');d.append(el('span',null,mk),el('b',null,'\u2212'+money(sum(rows.filter(x=>month(x)===mk)))));box.append(d)}
    const r=el(c.event?'a':'div','g lg cr');if(c.event){r.href='https://polymarket.us/event/'+encodeURIComponent(c.event)+'?marketSlug='+encodeURIComponent(c.slug);r.target='_blank';r.rel='noopener noreferrer'}
    const nm=el('span','nm',c.outcome?c.title+': '+c.outcome:c.title);if(c.side)nm.append(' ',el('span','tg '+c.side.toLowerCase(),c.side));
    nm.append(el('div','wh',(c.how==='sold'?'Sold ':'Lost ')+mday(c.at)+(c.how==='sold'&&c.exit!=null?' at '+lossOdds(c.exit):'')));
    const lv=el('span','lv','\u2212'+money(+c.loss));if(c.cost!=null)lv.append(el('i',null,'of '+money(+c.cost)));
    r.append(nm,el('span','bd',c.bought?mday(c.bought):'\u2013'),el('span','od2',c.odds==null?'\u2013':lossOdds(c.odds)),lv);box.append(r);
  }
  if(lossData.since)box.append(el('div','lmsg','History goes back to '+new Date(lossData.since*1000).toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'})+'.'));
  return box;
}
const oldNote=()=>posFail&&!!pos&&Date.now()-okAt>STALE_NOTE;
const asOfText=()=>{const d=new Date(posAsOf*1000);return (d.toDateString()===new Date().toDateString()?'':d.toLocaleDateString('en-US',{month:'short',day:'numeric'})+', ')+d.toLocaleTimeString('en-US',{hour:'numeric',minute:'2-digit'})};
let heldSig='',shading=false;  // shading: the held panel is opening or closing
// after a refresh: redraw the held list only when a number changed, or the time-left labels may have (every 15 s); a redraw of the rows calls heldRender itself
function heldUpdate(){seedOdds();const s=JSON.stringify([hstate,oldNote(),bal,pos,shut,history_,stops,odds,pos&&Object.keys(pos).map(heldM),Math.floor(Date.now()/15000)]);if(s!==heldSig){heldSig=s;heldRender()}}
function heldRender(){
  if(shading)return;
  seedOdds();
  document.querySelectorAll('.mine').forEach(x=>x.remove());document.querySelectorAll('.rw.own').forEach(x=>x.classList.remove('own'));
  const box=$('held');if(!box)return;
  const L=pos?Object.entries(pos).map(([slug,p])=>({slug,side:p.side,title:p.title||slug,outcome:p.outcome||'',cost:+p.cost,win:(+p.qty)-(+p.cost),qty:+p.qty,event:typeof p.event==='string'?p.event:'',odds:odds[slug]==null?null:Math.round(odds[slug]*100),val:Number.isFinite(+p.value)&&p.value!==null?+p.value:(odds[slug]==null?null:(+p.qty)*odds[slug])})).filter(p=>(p.side==='YES'||p.side==='NO')&&p.win>0.005):[];  // win = profit if it settles our way: contracts x $1 minus what we paid
  if(!L.length&&!shut.length&&!history_){box.replaceChildren();if(hstate==='denied')box.append(el('div','hoff','positions unavailable \u00b7 check the token in the menu'));else if(hstate==='bad')box.append(el('div','hoff','positions unavailable \u00b7 reconnecting'));return}
  const wt=L.reduce((a,p)=>a+p.win,0),ct=L.reduce((a,p)=>a+p.cost,0);L.forEach(p=>p.pct=p.win/wt*100);
  const pc=p=>p.pct<1?'<1%':Math.round(p.pct)+'%',risk=p=>p.odds!==null&&p.odds<RISKPX*100;  // at risk: the side we hold has slipped below 70% (Rob's call; the scan's own window is still 75%)
  const rows={};document.querySelectorAll('.rw[data-s]').forEach(r=>rows[r.dataset.s]=r);
  for(const p of L){const r=rows[p.slug],e=r?+r.dataset.e:0;p.end=e>0?e:(+pos[p.slug].end>0?+pos[p.slug].end:null)}  // the scan's own end time when the row is on the page, else the relay's
  for(const p of L){const r=rows[p.slug],o=r&&r.querySelector('.oi');if(!o)continue;  // a row we own: tinted like this panel, with dollars in : dollars to win at the right of its M line; orange with our side in front when we hold the other side; in front, the move in odds since we bought
    const opp=p.side!==r.dataset.side,m=el('span','mine'+(opp?' opp':''));if(opp)m.append(el('b',null,p.side),' ');
    const was=Math.round(p.cost/p.qty*100),d=p.odds===null?null:p.odds-was;
    if(d!==null)m.append(el('em',d<-1?'dn':d>1?'up':'','('+(d>0?'+':d<0?'\u2212':'\u00b1')+Math.abs(d)+')'));
    if(d!==null)m.append(el('q',null,'|'));m.append(el('span','in',money(p.cost)),el('q',null,'|'),el('span','w',money(p.win)));o.append(m);r.classList.add('own')}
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
  if(nrisk){const k=el('span','rk');k.append(warnEl('warning'),' '+nrisk+' at risk');sm.append(k)}else sm.append(el('span','ok','\u2713 none at risk'));
  const iv=(cost,v)=>{const w=el('span','iv');w.append(el('span',null,kfmt(cost)));if(v!==null)w.append(el('small',v>cost+1?'up':v<cost-1?'dn':'',kfmt(v)));return w};  // amount in, with what it is worth now underneath
  const wn=(a,b)=>{const w=el('span','wn');w.append(el('span',null,a),el('span','sh',b));return w};  // win $ with its share of the total win underneath, small
  const list=el('div','hv2'),g=(cls,...kids)=>{const d=el('div','g '+cls);d.append(...kids);return d};
  const ga=(cls,href,...kids)=>{if(!href)return g(cls,...kids);const d=el('a','g '+cls);d.href=href;d.target='_blank';d.rel='noopener noreferrer';d.append(...kids);return d};  // a whole row as a link (opens in a new tab, like the rows below)
  const mkt=p=>{if(p.event)return 'https://polymarket.us/event/'+encodeURIComponent(p.event)+'?marketSlug='+encodeURIComponent(p.slug);const a=document.querySelector(`.rw[data-s="${CSS.escape(p.slug)}"] a.pick`);return a?a.href:null};  // the market's page: from the event slug the relay sends, else the link of the same row below
  if(shut.length)list.append(shutEl());
  if(history_)list.append(lossEl());
  if(L.length)list.append(g('hh2',el('span'),el('span',null,'ODDS'),el('span',null,'IN'),el('span',null,'WIN')));
  const gk=p=>{if(!p.end)return Infinity;return Math.floor(p.end/60)+(new Date(p.end*1000).getMinutes()===59?1:0)};  // end time to the minute, :59 snapped forward a minute: the same "group time" the rows use
  L.sort((a,b)=>gk(a)-gk(b)||a.win-b.win||a.cost-b.cost);  // soonest end first; if the same time, the least money to win first; no end time last
  const DN=['SUN','MON','TUE','WED','THU','FRI','SAT'],MN=['JAN','FEB','MAR','APR','MAY','JUN','JUL','AUG','SEP','OCT','NOV','DEC'];
  const dl=p=>{if(!p.end)return 'NO END TIME';const d=new Date((p.end+(new Date(p.end*1000).getMinutes()===59?60:0))*1000);return d.toDateString()===new Date().toDateString()?'TODAY':DN[d.getDay()]+' '+MN[d.getMonth()]+' '+d.getDate()};
  let pk=null;
  for(const p of L){
    if(gk(p)!==pk){pk=gk(p);const d=el('div','dv'),t=pk*60,s=el('span');d.append(el('span',null,dl(p)+(p.end?' \u00b7 '+jclock(new Date(t*1000)):'')));const lost=L.reduce((a,x)=>gk(x)===pk&&risk(x)?a+x.cost:a,0);if(lost)s.append(el('u',null,'\u2212'+kfmt(lost)),' \u00b7 ');s.append(el('i',null,kfmt(L.reduce((a,x)=>gk(x)===pk&&!risk(x)?a+x.cost+x.win:a,0))));if(p.end)s.append(' \u00b7 ',el('b',null,left(p.end,t)));d.append(s);list.append(d)}  // a bar per end time: the day and clock time at the left; at the right the cash the group's positions pay back if they win (put in plus winnings; at-risk ones left out), in front of that what was put into the at-risk ones (lost if they lose), then the time left; a day with several end times repeats
    const od=el('span','od'+(risk(p)?' lo':'')),ent=Math.round(p.cost/p.qty*100);
    od.append(el('span',null,p.odds===null?'\u2013':String(p.odds)));
    if(p.odds!==null){const d=p.odds-ent;od.append(el('em','dl'+(d<-1?' dn':d>1?' up':''),'('+(d>0?'+':d<0?'\u2212':'\u00b1')+Math.abs(d)+')'))}
    const hr=ga('hr'+(risk(p)?' risk':''),mkt(p),nameEl(p),od,iv(p.cost,p.val),wn(kfmt(p.win),pc(p)));hr.dataset.p=p.slug;list.append(hr);
  }
  if(L.length)list.append(ga('ht','https://polymarket.us/portfolio',el('span','nm','Total \u00b7 '+L.length+' position'+(L.length===1?'':'s')),el('span','od',wodds===null?'\u2013':String(wodds)),iv(ct,L.every(p=>p.val!==null)?L.reduce((a,p)=>a+p.val,0):null),wn(kfmt(wt),'100%')));
  if(oldNote())sum.append(el('span','old','Reconnecting \u00b7 positions as of '+asOfText()));  // inside the bar, so it shows with the list closed too
  stopBanners(sum);
  det.replaceChildren(sum);  // the list follows the bar instead of sitting inside it: the bar stays pinned, the list scrolls
  const old=det.nextElementSibling;old?old.replaceWith(list):det.after(list);
}
const refreshHeld=async p=>{await (p||pull());if(p&&rrScope==='public')await pull();heldUpdate();if(pos){await pullOdds();heldUpdate()}};
// the menu (three lines, top right): appearance and the relay token (typed on the phone only; blank clears it), in a card like the buy box
let mn=null;  // the open menu; null when closed
const themeNow=()=>{let t=window.pwTheme;if(!t)try{t=localStorage.getItem('pw_theme')}catch(e){}return t==='light'||t==='dark'?t:'auto'};
function menuClose(){
  if(!mn)return;mn.remove();mn=null;
  if(window.visualViewport){visualViewport.removeEventListener('resize',menuLift);visualViewport.removeEventListener('scroll',menuLift)}
}
function menuLift(){  // keep the card above the on-screen keyboard
  if(!mn||!window.visualViewport)return;const k=innerHeight-visualViewport.height-visualViewport.offsetTop;
  const s=mn.querySelector('.bx').style,up=k>80;s.bottom=up?(k+10)+'px':'';s.maxHeight=up?(visualViewport.height-20)+'px':'';
}
function menuOpen(){
  menuClose();
  const w=el('div');w.id='menu';
  w.innerHTML=`<div class='bx-bg'></div><div class='bx mn' role='dialog' aria-label='Menu'><div class='hdr'><div class='t'>Menu</div><button type='button' class='x' aria-label='Close'>\u2715</button></div><h5>Appearance</h5><div class='seg'><button type='button' data-t='light'>Light</button><button type='button' data-t='dark'>Dark</button><button type='button' data-t='auto'>Automatic</button></div><h5>Token</h5><div class='tk'><input type='text' autocomplete='off' autocapitalize='off' autocorrect='off' spellcheck='false' enterkeyhint='done' aria-label='Token' placeholder='Paste token'><button type='button' class='save'>Save</button></div><div class='st'></div></div>`;
  const q=s=>w.querySelector(s),input=q('input');
  const paint=()=>{for(const b of q('.seg').children)b.classList.toggle('on',b.dataset.t===themeNow());
    q('.st').textContent=tok()?'Linked on this phone. Clear the field and save to unlink.':'Not linked. Paste a token and save.'};
  const save=()=>{const v=input.value.trim();try{v?localStorage.setItem(TK,v):localStorage.removeItem(TK);localStorage.removeItem(SK)}catch(e){}input.blur();forget();hstate='off';paint();refreshHeld()};
  input.value=tok()||'';
  input.addEventListener('keydown',e=>{if(e.key==='Enter')save()});
  w.addEventListener('click',e=>{
    const hit=s=>e.target.closest(s);
    if(hit('.x')||hit('.bx-bg'))return menuClose();
    if(hit('.save'))return save();
    const t=hit('.seg button');
    if(t){const v=t.dataset.t;window.pwTheme=v;try{v==='auto'?localStorage.removeItem('pw_theme'):localStorage.setItem('pw_theme',v)}catch(x){}window.pwApply();paint()}
  });
  w.addEventListener('touchmove',e=>{const s=q('.bx');if(e.cancelable&&!(s.contains(e.target)&&s.scrollHeight>s.clientHeight))e.preventDefault()},{passive:false});
  mn=w;paint();document.body.append(w);
  if(window.visualViewport){visualViewport.addEventListener('resize',menuLift);visualViewport.addEventListener('scroll',menuLift)}
}
$('mbtn').addEventListener('click',menuOpen);
let last=0,busy=false,fails=0,total=0;
// a request that never settles (seen possible after the phone suspends the app; its time limit may not end it) must not stop the refreshing for good:
// a cycle with no step finished for STUCK ms is given up on and a new one starts; the old one does nothing more if it wakes
let beat=0,gen=0;
const STUCK=25000,stuck=()=>busy&&Date.now()-beat>=STUCK;
let nrel=0,ndir=0;  // this cycle: rows served from the relay's books vs rows the relay did not serve (fetched directly, or kept as they were until their next direct fetch is due)
async function one(row){
  try{
    if(row.closest('.vw').hidden&&!served(row.dataset.s,row.dataset.side,parseFloat(row.dataset.f)))return;  // a list that is not showing: its books are not fetched directly until it is (what the relay serves stays live in every list)
    total++;
    const {S,via}=await getSum(row.dataset.s,row.dataset.side,parseFloat(row.dataset.f),true);
    if(!S){ndir++;return}
    if(!row.isConnected)return;  // the list was redrawn while this book was on its way
    liveS.set(lkey(row.dataset.s,row.dataset.side,parseFloat(row.dataset.f)),{S,at:Date.now()});
    update(row,S);
    via==='r'?nrel++:ndir++;
  }catch(e){fails++}
}
let headStart=null;  // the positions asked for while the page was still drawing its first rows
let again=false;  // the list was switched while a refresh was running: do one more for the rows now showing
async function cycle(){
  if(busy&&!stuck())return;busy=true;const me=++gen;beat=Date.now();fails=0;nrel=0;ndir=0;const p=headStart||(mayPull()?pull():null);headStart=null;await pullRows();if(me!==gen)return;beat=Date.now();refreshHeld(p);
  if(rr&&lastJ&&(filtering()||LG.size))for(const r of lastJ.rows){const c=rr[r.slug];if(c&&c.s&&rrAsOf-c.at<=rrStale&&c.m&&c.m[0]===r.side&&Math.abs(c.m[1]-r.fee)<1e-9)liveS.set(lkey(r.slug,r.side,r.fee),{S:c.s,at:Date.now()})}  // rows the filters hide are not on the page: keep their numbers live too, so a redraw judges them on current prices
  const rows=[...document.querySelectorAll('.rw[data-s]')];total=0;let i=0;
  await Promise.all(Array.from({length:6},async()=>{while(me===gen&&i<rows.length){await one(rows[i++]);if(me===gen)beat=Date.now()}}));
  if(me!==gen)return;
  last=Date.now();busy=false;resort();tidy();stamp();
  if(again){again=false;setTimeout(cycle,0)}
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
 vt.id='vt';vt.type='button';vt.dataset.k='v';bar.append(pb);  // which list is shown: it names the current one and opens the two choices, like a filter
 const VIEWS={main:'Main',sports:'Sports',short:'Short-cycle'},arrow=k=>' <small>'+(k===open?'▴':'▾')+'</small>';
 viewBtn=()=>{vt.innerHTML=VIEWS[VIEW]+arrow('v');vt.classList.toggle('on',VIEW!=='main');vt.setAttribute('aria-expanded',open==='v');leagueLine()};
 const lgl=el('div','lg');lgl.id='lgl';bar.append(lgl);
 const leagueLine=()=>{
  lgl.hidden=VIEW!=='sports';if(lgl.hidden)return;
  const have=new Set((lastJ?lastJ.rows:[]).filter(r=>r.cls==='sports').map(r=>String(r.cat).toLowerCase()));
  const show=LEAGUES.filter((k,i)=>i<LALWAYS||have.has(k)||LG.has(k));
  lgl.innerHTML=['',...show].map(k=>{const on=k?LG.has(k):!LG.size;return "<button type='button' data-l='"+k+"' aria-pressed='"+on+"'"+(on?" class='on'":'')+">"+(k?k.toUpperCase():'All')+"</button>"}).join('')};
 lgl.onclick=e=>{const b=e.target.closest('button');if(!b)return;const k=b.dataset.l;
  if(!k)LG.clear();else if(!LG.delete(k))LG.add(k);
  try{localStorage.setItem(LK,JSON.stringify([...LG]))}catch(x){}
  if(lastJ)render(lastJ,srcNote);else leagueLine()};
 const pills=['e','s','o','f'].map(k=>{const b=el('button');b.type='button';b.id=k==='f'?'flb':'flt-'+k;b.dataset.k=k;pb.append(b);return b});pb.prepend(vt);  // the filters sit at the right, in thumb reach; the toggle at the left
 const show=()=>{
  for(const b of pills){const k=b.dataset.k,on=k!=='f'&&FT[k]!==FDEF[k];b.innerHTML=(k==='f'?'$'+FL+' floor':FO[k].pill(FT[k]))+arrow(k);b.classList.toggle('on',on);b.setAttribute('aria-expanded',k===open)}
  viewBtn();
  const old=$('flsheet');if(old)old.remove();if(!open)return;
  const d=el('div','flsheet'+(open==='f'?'':' s1'));d.id='flsheet';
  const c=(v,on,h)=>"<button type='button' class='c"+(on?" on":"")+"' data-f='"+v+"'><b>"+h+"</button>";
  d.innerHTML="<div class='t'>"+(open==='v'?'SHOW':open==='f'?'SHOW ROWS THAT CAN PAY AT LEAST':FO[open].t)+"</div><div class='r'>"+(open==='v'?Object.keys(VIEWS).map(v=>c(v,v===VIEW,VIEWS[v]+'</b>')):open==='f'?FV.map(f=>c(f,f===FL,'$'+f+'</b><i>'+tiersFor(f).map(fz).join('·')+'</i>')):FO[open].v.map(v=>c(v,v===FT[open],FO[open].chip(v)+'</b>'))).join('')+"</div>";
  pb.after(d)};
 const set=o=>{Object.assign(FT,o);try{localStorage.setItem(TK2,JSON.stringify(FT))}catch(e){}open='';show();if(lastJ)render(lastJ,srcNote);else tidy()};
 pb.onclick=e=>{const b=e.target.closest('button');if(b&&b.dataset.k){open=open===b.dataset.k?'':b.dataset.k;show()}};
 bar.addEventListener('click',e=>{const c=e.target.closest('.c');if(!c)return;
  if(open==='v'){open='';setView(c.dataset.f,true);show();if(busy)again=true;else cycle();return}  // the rows now showing get their numbers at once
  const v=+c.dataset.f;
  if(open!=='f'){set({[open]:v});return}
  try{localStorage.setItem(FK,String(v))}catch(x){}
  const q=new URLSearchParams(location.search);q.delete('floor');q.set('t',Date.now());try{sessionStorage.setItem('pw_still','1')}catch(x){}location.replace(location.pathname+'?'+q)});
 show()}
try{VIEW=sessionStorage.getItem(VK)||'main'}catch(e){}  // kept across reloads, forgotten when the app is closed: it always opens on the normal list
// ---- motion (Rob, 2026-12-27) ----
const calm=()=>matchMedia('(prefers-reduced-motion:reduce)').matches;
// opening: logo and name hold in the middle, move to their corner, then the rest of the page is drawn down like a window shade. A tap or scroll skips it.
// It plays on every open or refresh, and once a day on coming back to a page that stayed open, if it has not played yet that day (Rob, 2026-12-28).
{const root=document.documentElement,h1=document.querySelector('h1'),below=$('below');
 const DK='pw_intro_day';
 const play=()=>{
  try{localStorage.setItem(DK,jday(new Date()))}catch(e){}
  const HOLD=500,run=[];let over=false,end;introDone=new Promise(ok=>end=ok);
  const A=(el,frames,o)=>{const a=el.animate(frames,{fill:'both',...o});run.push(a);return a.finished};
  const done=()=>{if(over)return;over=true;end();root.classList.remove('intro');run.forEach(a=>a.cancel());removeEventListener('pointerdown',skip,true);removeEventListener('wheel',done)};
  const skip=()=>{done();  // the tap that skips must not also open the row that appears under the finger
    const eat=e=>{e.preventDefault();e.stopPropagation()};addEventListener('click',eat,{capture:true,once:true});setTimeout(()=>removeEventListener('click',eat,true),600)};
  addEventListener('pointerdown',skip,true);addEventListener('wheel',done);
  (async()=>{
    const r=h1.getBoundingClientRect(),s=Math.min(2,(innerWidth-48)/r.width);
    const big=`translate(${innerWidth/2-(r.left+r.width/2)}px,${innerHeight*.44-(r.top+r.height/2)}px) scale(${s})`;
    await A(h1,[{opacity:0,transform:big},{opacity:1,transform:big}],{duration:150});
    await A(h1,[{opacity:1,transform:big},{opacity:1,transform:big}],{duration:HOLD});
    await A(h1,[{opacity:1,transform:big},{opacity:1,transform:'none'}],{duration:520,easing:'cubic-bezier(.65,0,.25,1)'});
    for(let i=0;!over&&!root.classList.contains('built')&&i<40;i++)await new Promise(ok=>setTimeout(ok,50));  // rows still on their way: give them 2 s, so the shade has something to draw
    if(over)return;
    const H=below.offsetHeight,see=Math.max(0,Math.min(H,innerHeight-below.getBoundingClientRect().top));
    const shade=A(below,[{clipPath:`inset(0 0 ${H}px 0)`},{clipPath:`inset(0 0 ${H-see}px 0)`}],{duration:600,easing:'cubic-bezier(.22,.8,.24,1)'});
    A($('live'),[{opacity:0},{opacity:1}],{duration:400}).catch(()=>{});
    A(h1,[{opacity:1},{opacity:1}],{duration:1}).catch(()=>{});root.classList.remove('intro');
    await shade;done();
  })().catch(done);
  setTimeout(done,5000);  // whatever happens to the animations, the page must not stay hidden
 };
 if(h1&&root.classList.contains('intro'))play();
 document.addEventListener('visibilitychange',()=>{
  if(document.hidden||!h1||!h1.animate||calm()||root.classList.contains('intro')||document.querySelector('.bx'))return;  // not over an open buy box: it plays on a later return
  let day=null;try{day=localStorage.getItem(DK)}catch(e){return}  // no storage, no way to keep it to once a day
  if(day===jday(new Date()))return;
  scrollTo(0,0);root.classList.add('intro');play();
 });
}
// the positions bar pins right under the header, whatever height the header comes out at
{const h=document.querySelector('header');new ResizeObserver(()=>document.documentElement.style.setProperty('--hh',h.offsetHeight+'px')).observe(h)}
// held positions: the panel is a window shade, and everything under it slides as one layer (no re-layout per frame)
document.addEventListener('click',async e=>{
  const sm=e.target.closest&&e.target.closest('.hd2>summary');if(!sm)return;
  if(!shading&&scrollY>0)scrollTo(0,0);  // the list is at the top of the page: tapping the pinned bar further down goes there
  if(calm()||!sm.animate)return;
  e.preventDefault();if(shading)return;shading=true;
  const det=sm.parentNode,opening=!det.open,run=[];
  try{
    if(opening)det.open=true;
    const list=det.nextElementSibling;
    const H=list.offsetHeight,after=[];
    for(let n=$('held').nextElementSibling;n;n=n.nextElementSibling)after.push(n);
    const o={duration:Math.min(420,240+H*.4),easing:'cubic-bezier(.22,.8,.24,1)',fill:'both'};
    const go2=(el,shut,open)=>run.push(el.animate(opening?[shut,open]:[open,shut],o));
    go2(list,{clipPath:`inset(0 0 ${H}px 0)`},{clipPath:'inset(0 0 0 0)'});
    after.forEach(n=>go2(n,{transform:`translateY(${-H}px)`},{transform:'translateY(0)'}));
    await Promise.all(run.map(a=>a.finished));
  }catch(x){}
  if(!opening)det.open=false;
  run.forEach(a=>a.cancel());shading=false;heldRender();
});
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
  document.addEventListener('touchstart',e=>{on=false;from=!running&&!bk&&!mn&&e.touches.length===1&&scrollY<=0?[e.touches[0].clientX,e.touches[0].clientY]:null},{passive:true});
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
// ---- buy box (Rob, 2026-12-28) ----
// With a relay token saved, tapping a row's numbers opens a box over the page instead of the Polymarket link (the title side keeps its link).
// PAPER unless the relay said this token may trade (`trade`): paper sends nothing. Live: one POST /order per slide, a fill-or-kill limit order, never retried.
let bk=null;  // the open box's state; null when closed
function buyWalk(lad,stake){let s=0,w=0,lim=null;for(const [p,q,f] of lad){const c=cost(p,f);if(c>=1||stake-s<1e-9)break;const take=Math.min(q,(stake-s)/c);s+=c*take;w+=(1-c)*take;lim=p}return {stake:s,win:w,lim}}  // spend up to `stake` from the best price up: what it wins, and the worst price it takes
function buyOptions(lad){  // the row's lines: the floor's three win sizes as far as the book goes; when it can't pay all three, also the whole book
  const [sT,pT]=walk(lad,Infinity),o=[];
  for(const t of WINS)if(t<=pT+1e-6)o.push({k:'w'+t,stake:walk(lad,t)[0]});
  if(o.length<WINS.length&&sT>0&&!(o.length&&pT-WINS[o.length-1]<1))o.push({k:'all',stake:sT});
  return {o,max:sT};
}
// cash available (Rob, 2026-12-31): an amount over it is greyed and the slider stops at it, like the trade limit; with no cash figure nothing is held back
const cashNow=()=>bal&&Number.isFinite(+bal.buyingPower)?Math.max(0,+bal.buyingPower):null;
const buyCap=()=>Math.min(bk.live?bk.live.max:Infinity,cashNow()??Infinity);  // the most that can be spent
// the amount slider (Rob, 2026-12-31): it picks what to WIN, from $5 to all the book offers, on a log scale so small amounts get room; the live limit stops the thumb short (striped)
const SMIN=5;
function buyRange(){const [sT,pT]=walk(bk.lad,Infinity),cap=buyCap(),top=cap<sT?buyWalk(bk.lad,cap).win:pT,lo=Math.min(SMIN,top);return top>0?{lo,top,hi:pT}:null}  // null: not even a cent to spend
function sellRange(h){  // selling: from 1 contract to all that is held (or all the book takes, the rest striped)
  const T=bk.lad.reduce((a,x)=>a+x[1],0),top=T<h.qty?Math.floor(T):h.qty,lo=Math.min(1,top);return {lo,top,hi:h.qty,lin:true};
}
const slidePos=(R,w)=>R.hi>R.lo&&w>R.lo?Math.min(1,R.lin?(w-R.lo)/(R.hi-R.lo):Math.log(w/R.lo)/Math.log(R.hi/R.lo)):0;
function slideSnap(R,f){  // a track position to a round amount; the far end is exactly the most there is
  const w=R.lin?R.lo+f*(R.hi-R.lo):R.lo*Math.pow(R.hi/R.lo,f),n=R.lin?R.hi:w,s=n<(R.lin?201:20)?1:n<(R.lin?1001:100)?5:n<(R.lin?5001:200)?(R.lin?25:10):R.lin?(n<20001?100:500):n<1000?25:n<5000?100:500;
  return w>=R.top-s/2?R.top:Math.max(R.lo,Math.round(w/s)*s);
}
const buyWant=()=>{if(bk.sel!=='c'||!(bk.custom>0))return 0;const [s,p]=walk(bk.lad,bk.custom);return bk.custom>p+1e-6?0:s};  // what the slider's win costs now; 0 once the book can't pay it
function buyPick(){  // the chosen amount with what it wins on the current book; null when nothing usable is chosen
  if(!bk||!bk.lad||!bk.sel)return null;
  const stake=bk.sel==='c'?buyWant():(buyOptions(bk.lad).o.find(x=>x.k===bk.sel)||{}).stake;
  if(!stake||stake>walk(bk.lad,Infinity)[0]+0.005)return null;
  if(stake>buyCap()+0.005||bk.live&&buyOpposite())return null;
  return buyOrder(stake);
}
const buyOpposite=()=>{const h=pos&&pos[bk.slug];return !!h&&+h.qty>0&&h.side!==bk.side};
function buyOrder(stake){  // live orders are in whole contracts, so what is paid rounds down a little
  const v=buyWalk(bk.lad,stake);if(!bk.live)return v;
  let qty=Math.floor(v.stake+v.win+1e-6);
  while(qty>=1){
    let left=qty,s=0,lim=null,top=0;for(const [p,q,f] of bk.lad){if(left<=1e-9)break;const c=cost(p,f);if(c>=1)break;const t=Math.min(q,left);s+=c*t;left-=t;lim=p;top=c}
    const most=Math.floor(buyCap()/top+1e-9);   // the relay caps every contract priced at the limit (and cash must cover them), so size to that
    if(qty<=most||left>1e-9)return {stake:s,win:qty-left-s,lim,qty};
    qty=most;
  }
  return null;
}
const buyRate=x=>x.win/x.stake;
const whole=v=>'$'+Math.round(v).toLocaleString('en-US');
// the return cell: yellow whenever the return shown is under the one the odds would give, with the shortfall (Rob, 2026-12-31; the rows in the list keep their MISMATCH rule)
function buyRet(cell,v){
  const o=bk.odds,short=v&&o>0?Math.round((100-o)/o*100)-Math.round(v.win/v.stake*100):0;
  cell.textContent=v?pct(v.win,v.stake):'';cell.classList.toggle('off',short>0);
  if(short>0)cell.append(el('small',null,'(\u2212'+short+')'));
}
// what he already holds on this market (the relay's /positions), and after an amount is picked what he would hold once it is added
function buyPos(P){
  const box=bk.el.querySelector('.pos'),h=pos&&pos[bk.slug],qty=h?+h.qty:0,paid=h?+h.cost:0;
  if(!h||(h.side!=='YES'&&h.side!=='NO')||!(qty>0)||!(paid>0)){box.hidden=true;return}
  const opp=h.side!==bk.side,line=(k,c,w,cls,x)=>`<div class='g3 ${cls}'><span><span class='k'>${k}</span>${c===null?'\u2013':whole(c)}</span><span class='w'>${c===null?'\u2013':'+'+whole(w)}</span><span class='r'>${c===null?'':pct(w,c)}</span><span>${x||''}</span></div>`;
  box.hidden=false;box.classList.toggle('opp',opp);
  const st=stopOf(bk.slug),sell=`<button type='button' class='sx'>Sell \u203a</button>`,stopChip=st||(stops&&!opp&&qty>1)?`<button type='button' class='sx stp'>${st?'Stop '+cents(st.price):'Stop'} \u203a</button>`:'';
  box.innerHTML=`<div class='ph'>Your position \u00b7 ${h.side}${opp?' (other side)':''}</div>`+line('Now',paid,qty-paid,'now',stopChip?'':sell)+(stopChip?`<div class='acts'>${stopChip}${sell}</div>`:'')+(opp?`<div class='note'>You\u2019d be buying against what you hold.</div>`:line('After',P?paid+P.stake:null,P?qty-paid+P.win:null,'new'));
}
// selling a held position: what the held side's bids pay for a number of contracts, after the fee; null when the book can't take them all
function sellLadder(md,side,fee){
  if(md.state&&md.state!=='MARKET_STATE_OPEN')return null;
  const src=((side==='YES'?md.bids:md.offers)||[]).map(x=>[pxv(x&&x.px),num(x&&x.qty)]).filter(x=>x[0]&&x[1]>0);
  return src.map(x=>[side==='YES'?x[0]:rd(1-x[0]),x[1],fee]).sort((a,b)=>b[0]-a[0]);
}
function sellWalk(L,q){
  let left=q,get=0,lim=0;
  for(const [p,n,f] of L){const t=Math.min(n,left);get+=t*(p-f*p*(1-p));left-=t;lim=p;if(left<=1e-9)break}
  lim=Math.min(0.99,Math.floor(lim*1e4+1e-6)/1e4);
  return q>0&&left<=1e-9&&lim>=0.01?{qty:q,get,lim}:null;
}
const held=()=>{const h=pos&&pos[bk.slug];return h&&h.side===bk.side&&+h.qty>0?{qty:+h.qty,paid:+h.cost||0}:null};
const nq=q=>(Math.round(q*100)/100).toLocaleString('en-US');
const pl=v=>(Math.round(v)<0?'\u2212':'+')+whole(Math.abs(v));
function sellOptions(q){
  const half=Math.floor(q/2),o=[{k:'all',n:'All',q}];
  if(half>=1)o.push({k:'half',n:'Half',q:half});
  if(q-1>=1&&Math.abs(q-1-half)>1e-9)o.push({k:'but1',n:'All but 1',q:rd(q-1)});
  return o;
}
const sellQty=h=>{if(!h||!bk.sel)return 0;if(bk.sel==='c')return bk.custom>0?bk.custom:0;const x=sellOptions(h.qty).find(o=>o.k===bk.sel);return x?x.q:0};
function sellPick(){const h=held(),q=sellQty(h),v=h&&bk.lad&&q&&q<=h.qty+1e-9?sellWalk(bk.lad,q):null;if(v)v.pl=v.get-h.paid*q/h.qty;return v}
function sellPaint(){
  const q=s=>bk.el.querySelector(s),lad=bk.lad,h=held(),P=sellPick(),typed=bk.sel==='c';
  q('.odds').textContent=bk.odds==null?'\u2013':bk.odds;
  const O=h?sellOptions(h.qty):[],list=q('.opts'),sig=O.map(x=>x.k).join();
  if(list.dataset.sig!==sig){list.dataset.sig=sig;list.innerHTML=O.map(x=>`<button type='button' class='opt' data-k='${x.k}'><span class='w'></span><span class='w g'></span><span class='r'></span></button>`).join('')}
  const plCell=(c,v,cost)=>{c.textContent=v?pl(v.get-cost):'';c.classList.toggle('off',!!v&&Math.round(v.get-cost)<0)};
  for(const b of list.children){const x=O.find(o=>o.k===b.dataset.k),v=lad&&sellWalk(lad,x.q);
    b.disabled=!!lad&&!v;if(b.disabled&&bk.sel===x.k)bk.sel=null;
    b.children[0].innerHTML=`${x.n}<small>${nq(x.q)}${x.k==='all'?' contracts':''}</small>`;b.children[1].textContent=v?usd(v.get):'\u2013';plCell(b.children[2],v,h.paid*x.q/h.qty);b.classList.toggle('on',bk.sel===x.k)}
  const cur=q('.cur'),v=typed&&lad&&P?P:null;
  cur.classList.toggle('on',typed);cur.classList.toggle('empty',!v);
  cur.children[0].innerHTML=v?`${nq(v.qty)}<small>contracts</small>`:'Slide for any number';cur.children[1].textContent=v?whole(v.get):'';plCell(cur.children[2],v,v?v.get-v.pl:0);
  const R=h&&lad&&lad.length?sellRange(h):null,pick=O.find(x=>x.k===bk.sel);
  let sum=0,level=null;const ends=[];
  if(R)for(const [p,n] of lad){sum+=n;if(p===level)ends[ends.length-1]=sum;else{ends.push(sum);level=p}}
  trackPaint(R,ends,!R?0:typed?bk.custom:pick?pick.q:R.lo);
  const det=q('.det'),win=h?whole(h.qty-h.paid):'';
  if(!pos)det.textContent='Positions unavailable.';
  else if(!h)det.textContent='You no longer hold this.';
  else if(!lad)det.textContent=bk.fail?'Couldn\u2019t read the order book. Trying again.':bk.closed?'This market is not open.':'Reading the order book\u2026';
  else if(P)det.innerHTML=`${bk.moved?"<span class='warn'>Price changed.</span> ":''}All or nothing at <b>no less than ${(P.lim*100).toFixed(1)}\u00a2</b> \u00b7 fee included \u00b7 holding would win <b>${win}</b>`;
  else det.innerHTML=bk.moved?"<span class='warn'>Price changed. Pick again.</span>":`Pick how many to arm the slider \u00b7 holding would win <b>${win}</b>`;
  const box=q('.pos');box.hidden=!h;
  if(h){const line=(k,c,w,cls)=>`<div class='g3 ${cls}'><span><span class='k'>${k}</span>${c===null?'\u2013':whole(c)}</span><span class='w'>${c===null?'\u2013':'+'+whole(w)}</span><span class='r'>${c===null||c<0.005?'':pct(w,c)}</span></div>`;
    const left=P?h.qty-P.qty:0,cost=P?h.paid*left/h.qty:null;
    box.innerHTML=`<div class='ph'>Your position \u00b7 ${bk.side}</div>`+line('Now',h.paid,h.qty-h.paid,'now')+line('After',cost,P?left-cost:null,'new')}
  const sl=q('.sl');sl.classList.toggle('on',!!P);
  sl.querySelector('span').textContent=P?`Slide to sell ${nq(P.qty)} ${bk.side} \u00b7 get ${whole(P.get)}`:'Slide to sell';
}
function buyPaint(){
  if(!bk||bk.done)return;
  if(bk.selling)return sellPaint();
  const q=s=>bk.el.querySelector(s),lad=bk.lad,B=buyOptions(lad||[]),P=buyPick();
  q('.odds').textContent=bk.odds==null?'\u2013':bk.odds;
  const list=q('.opts'),sig=B.o.map(x=>x.k).join();
  if(list.dataset.sig!==sig){list.dataset.sig=sig;list.innerHTML=B.o.map(x=>`<button type='button' class='opt' data-k='${x.k}'><span class='w'></span><span class='w g'></span><span class='r'></span></button>`).join('')}
  for(const b of list.children){const x=B.o.find(o=>o.k===b.dataset.k),v=buyWalk(lad,x.stake),tag=x.k==='w'+MIN?'your floor':x.k==='all'?'whole book':'';
    const big=x.stake>buyCap()+0.005,cash=cashNow(),why=!big?'':cash!==null&&cash<=(bk.live?bk.live.max:Infinity)?`${whole(Math.ceil(x.stake-cash))} short`:`over ${whole(bk.live.max)} limit`;b.disabled=big;if(big&&bk.sel===x.k)bk.sel=null;
    b.children[0].innerHTML=usd(v.stake)+(big?`<small>${why}</small>`:tag?`<small>${tag}</small>`:'');b.children[1].textContent='+'+usd(v.win);buyRet(b.children[2],v);b.classList.toggle('on',bk.sel===x.k)}
  slidePaint(B,P);
  const det=q('.det'),cash=cashNow();q('.cash').hidden=cash===null;if(cash!==null)q('.cash b').textContent=whole(Math.floor(cash));
  if(!lad)det.textContent=bk.fail?'Couldn\u2019t read the order book. Trying again.':bk.closed?'This market is not open.':'Reading the order book\u2026';
  else if(!B.max)det.textContent='Nothing to buy up to '+Math.round(CAP*100)+'\u00a2 right now.';
  else if(bk.live&&buyOpposite())det.innerHTML="<span class='warn'>Buying against a side you hold is off here.</span> Use Polymarket.";
  else if(P)det.innerHTML=`${bk.moved?"<span class='warn'>Price changed.</span> ":''}All or nothing at <b>no worse than ${(P.lim*100).toFixed(1)}\u00a2</b> \u00b7 fee included`;
  else if(bk.sel==='c'&&cash!==null&&buyWant()>cash+0.005)det.innerHTML="<span class='warn'>More than your cash.</span> Pick a smaller amount.";
  else det.innerHTML=bk.moved?"<span class='warn'>Price changed. Pick an amount again.</span>":'Pick an amount to arm the slider.';
  buyPos(P);
  const sl=q('.sl');sl.classList.toggle('on',!!P);
  sl.querySelector('span').textContent=P?`Slide to buy ${bk.side} \u00b7 ${bk.sel==='c'?whole(P.stake):usd(P.stake)}`:'Slide to buy';
}
function slidePaint(B,P){  // the slider's own row (same columns as the amounts above) and its track, split where the price steps
  const q=s=>bk.el.querySelector(s),cur=q('.cur'),own=bk.sel==='c',want=own&&bk.lad?buyWant():0,v=own?P||(want?buyWalk(bk.lad,want):null):null;
  cur.classList.toggle('on',own);cur.classList.toggle('empty',!v);
  cur.children[0].textContent=v?whole(v.stake):'Slide for any amount';cur.children[1].textContent=v?'+'+whole(v.win):'';buyRet(cur.children[2],v);
  const R=bk.lad&&B.max?buyRange():null,pick=B.o.find(x=>x.k===bk.sel);
  let sum=0,level=null;const ends=[];
  if(R)for(const [p,n,f] of bk.lad){const c=cost(p,f);if(c>=1)break;sum+=(1-c)*n;if(p===level)ends[ends.length-1]=sum;else{ends.push(sum);level=p}}
  trackPaint(R,ends,!R?0:own?bk.custom:pick?buyWalk(bk.lad,pick.stake).win:R.lo);
}
function trackPaint(R,ends,at){  // the track split where the price level changes (`ends`, running totals in the slider's unit), and the thumb
  const q=s=>bk.el.querySelector(s),trk=q('.trk');let h='',prev=R?R.lo:0;
  q('.rng').classList.toggle('dead',!R);
  if(R){
    for(const e of ends){const a=slidePos(R,prev),b=slidePos(R,e);if(b>a){h+=`<i style='left:${(a*100).toFixed(2)}%;width:calc(${((b-a)*100).toFixed(2)}% - 2px)'></i>`;prev=e}}
    if(R.top<R.hi-0.5)h+=`<i class='cap' style='left:${(slidePos(R,R.top)*100).toFixed(2)}%;right:0'></i>`;
  }
  if(trk.innerHTML!==h)trk.innerHTML=h;
  q('.thumb').style.left=(R?slidePos(R,Math.min(at,R.top))*100:0)+'%';
}
async function buyBook(){  // the row's public book, on opening and every 5 s while the box is open
  const b=bk;if(!b||b.done||b.reading)return;b.reading=true;
  const ctl=new AbortController(),to=setTimeout(()=>ctl.abort(),8000);
  try{
    const r=await fetch(BASE+'/markets/'+encodeURIComponent(b.slug)+'/book',{cache:'no-store',signal:ctl.signal});if(!r.ok)throw 0;
    const j=await r.json(),md=j.marketData||j;if(bk!==b||b.done)return;
    const pick=b.selling?sellPick:buyPick,rate=b.selling?v=>v.get/v.qty:buyRate,was=pick(),p=probOf(md);
    b.lad=(b.selling?sellLadder:ladderFor)(md,b.side,b.fee);b.closed=!b.lad&&!!md.state&&md.state!=='MARKET_STATE_OPEN';b.fail=false;if(!b.lad&&!b.closed)b.lad=[];
    b.odds=p==null?null:Math.round((b.side==='YES'?p:1-p)*100);
    const now=pick();
    fromBox(b.slug,b.side,b.fee,md);
    if(was&&(!now||rate(now)<rate(was)*0.995)){b.sel=null;b.moved=true;b.reset()}  // the chosen amount got worse: disarm, and say so
    buyPaint();
  }catch(e){if(bk===b&&!b.lad){b.fail=true;buyPaint()}}finally{clearTimeout(to);b.reading=false}
}
function buyClose(){
  if(!bk)return;clearInterval(bk.timer);bk.el.remove();
  bk=null;
}
function buyDone(){
  const P=bk.selling?sellPick():buyPick();if(!P){bk.reset();return}
  bk.done=true;clearInterval(bk.timer);
  if(bk.live)return bk.selling?sellSend(P):buySend(P);
  if(bk.selling){
    bk.el.querySelector('.body').innerHTML=`<div class='done'><div class='paper'>PAPER TRADE</div><h4>No trade was made</h4><p>Nothing was sent to Polymarket and no money moved.</p><div class='would'><span>Would have sold</span><b class='wa'></b><span>For</span><b class='wf'></b><span>P / L</span><b class='ww'></b><span>No less than</span><b class='wl'></b></div><button type='button' class='btn'>Done</button></div>`;
    const q=s=>bk.el.querySelector(s);q('.wa').textContent=nq(P.qty)+' '+bk.side;q('.wf').textContent=whole(P.get);q('.ww').textContent=pl(P.pl);q('.wl').textContent=(P.lim*100).toFixed(1)+'\u00a2';return;
  }
  bk.el.querySelector('.body').innerHTML=`<div class='done'><div class='paper'>PAPER TRADE</div><h4>No trade was made</h4><p>Nothing was sent to Polymarket and no money moved.</p><div class='would'><span>Would have bought</span><b class='wa'></b><span>For</span><b class='wf'></b><span>To win</span><b class='ww'></b><span>No worse than</span><b class='wl'></b></div><button type='button' class='btn'>Done</button></div>`;
  const q=s=>bk.el.querySelector(s);q('.wa').textContent=bk.side;q('.wf').textContent=whole(P.stake);q('.ww').textContent='+'+whole(P.win);q('.wl').textContent=(P.lim*100).toFixed(1)+'\u00a2';
}
function buyShow(tag,cls,head,text,rows){
  if(!bk)return;
  bk.el.querySelector('.body').innerHTML=`<div class='done'><div class='paper ${cls}'></div><h4></h4><p></p><div class='would'></div><a class='lk' href='https://polymarket.us/portfolio' target='_blank' rel='noopener noreferrer'>Check in Polymarket \u2197</a><button type='button' class='btn'>Done</button></div>`;
  const q=s=>bk.el.querySelector(s);q('.paper').textContent=tag;q('.done h4').textContent=head;q('.done p').textContent=text;
  if(!rows)q('.would').remove();else for(const [k,v] of rows)q('.would').append(el('span',null,k),el('b',null,v));
}
async function orderSend(path,P,head){  // one POST, never repeated: with no answer we don't know whether it went through, and say that
  const b=bk;b.sending=true;
  buyShow('SENDING','wait','Placing the order\u2026',head);
  b.el.querySelector('.btn').hidden=true;
  const ctl=new AbortController(),to=setTimeout(()=>ctl.abort(),25000);let j=null;
  try{
    const r=await fetch(RELAY+path,{method:'POST',headers:{Authorization:'Bearer '+tok(),'Content-Type':'application/json'},signal:ctl.signal,
      body:JSON.stringify({id:crypto.randomUUID(),slug:b.slug,side:b.side,qty:P.qty,limit:+P.lim.toFixed(4)})});
    j=await r.json();
    if(!j.result)j=r.status>=400&&r.status<500?{result:'rejected',why:'The relay refused it ('+r.status+').'}:null;
  }catch(e){j=null}finally{clearTimeout(to);b.sending=false}
  if(j&&(j.result==='filled'||j.result==='partial'))for(const ms of [3000,12000])setTimeout(()=>refreshHeld(),ms);
  return bk===b?{j}:null;
}
async function buySend(P){
  const out=await orderSend('/order',P,`Buy ${P.qty} ${bk.side} at no worse than ${(P.lim*100).toFixed(1)}\u00a2.`);if(!out)return;
  const j=out.j,res=j&&j.result,all=[['Bought',`${P.qty} ${bk.side}`],['No worse than',(P.lim*100).toFixed(1)+'\u00a2'],['Paid at most',whole(P.stake)],['To win at least','+'+whole(P.win)]];
  if(res==='filled')buyShow('BOUGHT','ok','Order filled','Real money. Your position updates shortly.',all);
  else if(res==='none')buyShow('NOT FILLED','',"Nothing was bought",'The price or size was gone, so the whole order was canceled.');
  else if(res==='rejected')buyShow('NOT PLACED','','Nothing was bought',String(j.why||'The order was refused.'));
  else if(res==='partial')buyShow('PARTLY FILLED','wait','Only part was bought',`${j.filled} of ${P.qty} contracts. Check Polymarket.`);
  else buyShow('UNKNOWN','wait','It may or may not have gone through','Check Polymarket before trying again.');
}
async function sellSend(P){
  const out=await orderSend('/sell',P,`Sell ${nq(P.qty)} ${bk.side} at no less than ${(P.lim*100).toFixed(1)}\u00a2.`);if(!out)return;
  const j=out.j,res=j&&j.result,all=[['Sold',`${nq(P.qty)} ${bk.side}`],['No less than',(P.lim*100).toFixed(1)+'\u00a2'],['For about',whole(P.get)],['P / L about',pl(P.pl)]];
  if(res==='filled')buyShow('SOLD','ok','Order filled','Real money. Your position updates shortly.',all);
  else if(res==='none')buyShow('NOT FILLED','',"Nothing was sold",'The price or size was gone, so the whole order was canceled.');
  else if(res==='rejected')buyShow('NOT PLACED','','Nothing was sold',String(j.why||'The order was refused.'));
  else if(res==='partial')buyShow('PARTLY FILLED','wait','Only part was sold',`${j.filled} of ${nq(P.qty)} contracts. Check Polymarket.`);
  else buyShow('UNKNOWN','wait','It may or may not have gone through','Check Polymarket before trying again.');
}
// what the box needs to know about a market: from a row of the list, or from a held position
function rowSpec(row){
  const a=row.querySelector('a.pick'),t=row.querySelector('.title>div>div'),name=el('span'),pod=row.querySelector('.pod');
  for(const n of t.childNodes){if(n.classList&&n.classList.contains('tg'))break;name.append(n.cloneNode(true))}
  return {slug:row.dataset.s,side:row.dataset.side,fee:parseFloat(row.dataset.f),odds:pod&&/^\d+$/.test(pod.textContent)?+pod.textContent:null,name,href:a.href};
}
function heldSpec(slug,href){
  const h=pos[slug],name=el('span'),row=document.querySelector(`.rw[data-s="${CSS.escape(slug)}"]`);
  name.append(h.title||slug);if(h.outcome)name.append(': ',el('span','out',h.outcome));
  const fee=Number.isFinite(+h.fee)&&h.fee!==null?+h.fee:row?parseFloat(row.dataset.f):0.11;  // 0.11: the highest fee seen, the relay's own assumption
  return {slug,side:h.side,fee,odds:odds[slug]==null?null:Math.round(odds[slug]*100),name,href:href||'https://polymarket.us/portfolio'};
}
function buyOpen(m,selling){
  buyClose();
  const w=el('div');w.id='buy';
  w.innerHTML=`<div class='bx-bg'></div><div class='bx' role='dialog' aria-label='${selling?'Sell':'Buy'}'><div class='hdr'><div class='t'></div><button type='button' class='x' aria-label='Close'>\u2715</button></div><div class='sub'><span>Odds <b class='odds'></b> \u00b7 live \u00b7 <em class='mode'></em></span><a class='lk' target='_blank' rel='noopener noreferrer'>Open in Polymarket \u2197</a>${selling?'':"<div class='cash' hidden><span>Cash</span><b></b></div>"}</div><div class='body'><div class='colh'><span>${selling?'Sell':'You pay'}</span><span>${selling?'You get':'To win'}</span><span>${selling?'P / L':'Return'}</span></div><div class='opts'></div><div class='opt cur'><span class='w'></span><span class='w g'></span><span class='r'></span></div><div class='rng'><div class='trk'></div><div class='thumb'></div></div><div class='det'></div><div class='pos' hidden></div><div class='sl'><i>\u00bb</i><span></span></div>${selling?`<button type='button' class='back'>\u2039 Back to buy</button>`:''}</div></div>`;
  const q=s=>w.querySelector(s),live=trade;
  q('.mode').textContent=live?'real money':'paper only';q('.mode').classList.toggle('real',!!live);
  if(!selling)q('.sub').classList.add('buying');
  if(selling){q('.bx').classList.add('sell');q('.t').append(el('span','sv','Selling'))}
  q('.t').append(m.name.cloneNode(true),' ',el('span','tg '+m.side.toLowerCase(),m.side));q('.lk').href=m.href;
  const sl=q('.sl'),knob=sl.querySelector('i');
  let from=null,dx=0;
  const move=(x,ease)=>{knob.style.transition=ease?'transform .2s ease-out':'';knob.style.transform=x?`translateX(${x}px)`:''};
  const reset=()=>{from=null;dx=0;move(0,true)};
  bk={el:w,selling:!!selling,spec:m,slug:m.slug,side:m.side,fee:m.fee,odds:m.odds,lad:null,sel:null,custom:0,moved:false,done:false,sending:false,live,reset};
  const travel=()=>sl.clientWidth-knob.offsetWidth-8;
  knob.addEventListener('pointerdown',e=>{if(!sl.classList.contains('on'))return;e.preventDefault();from=e.clientX;dx=0;try{knob.setPointerCapture(e.pointerId)}catch(x){}});
  knob.addEventListener('pointermove',e=>{if(from===null)return;dx=Math.max(0,Math.min(travel(),e.clientX-from));move(dx)});
  knob.addEventListener('pointerup',()=>{if(from===null)return;from=null;if(dx>=travel()*0.92){move(travel());buyDone()}else reset()});
  knob.addEventListener('pointercancel',reset);
  const rng=q('.rng');
  {  // the amount slider: drag or tap anywhere on the track
    let on=false;
    const slide=e=>{if(bk.done||!bk.lad||rng.classList.contains('dead'))return;const h=bk.selling?held():null;if(bk.selling&&!h)return;const r=q('.trk').getBoundingClientRect(),R=bk.selling?sellRange(h):buyRange();if(!R)return;const v=slideSnap(R,Math.max(0,Math.min(1,(e.clientX-r.left)/r.width)));
      if(bk.sel==='c'&&bk.custom===v)return;bk.sel='c';bk.custom=v;bk.moved=false;reset();buyPaint()};
    rng.addEventListener('pointerdown',e=>{e.preventDefault();on=true;rng.classList.add('drag');try{rng.setPointerCapture(e.pointerId)}catch(x){}slide(e)});
    rng.addEventListener('pointermove',e=>{if(on)slide(e)});
    for(const t of ['pointerup','pointercancel'])rng.addEventListener(t,()=>{on=false;rng.classList.remove('drag')});
  }
  w.addEventListener('click',e=>{
    const hit=s=>e.target.closest(s);
    if(hit('.x')||hit('.btn')||hit('.bx-bg'))return bk.sending?undefined:buyClose();  // not while an order is on its way: its answer has to be seen
    if(bk.done)return;
    if(hit('.stp')){const h=pos&&pos[bk.slug];if(h)stopOpen({...bk.spec,side:h.side});return}
    if(hit('.sx')){const h=pos&&pos[bk.slug];if(h)buyOpen({...bk.spec,side:h.side},true);return}
    if(hit('.back'))return buyOpen(bk.spec);
    const b=hit('.opts .opt');
    if(b){bk.sel=b.dataset.k;bk.moved=false;reset();buyPaint()}
  });
  w.addEventListener('touchmove',e=>{const s=q('.bx');if(e.cancelable&&!(s.contains(e.target)&&!sl.contains(e.target)&&!rng.contains(e.target)&&s.scrollHeight>s.clientHeight))e.preventDefault()},{passive:false});  // the page behind stays put; a box too tall for the screen can still scroll
  document.body.append(w);
  bk.timer=setInterval(()=>{if(!document.hidden)buyBook()},5000);
  buyPaint();buyBook();
}
// ---- stops (Rob, 2026-12-31): a stop on a held position, watched by the relay. TEST MODE: the relay sells nothing, it records what it would have sold. ----
const SS='pw_stop_seen';
const stopKey=(slug,r)=>slug+'@'+(r.fired?r.fired.at:r.set);
const stopSeen=()=>{try{return JSON.parse(localStorage.getItem(SS)||'[]')}catch(e){return []}};
const markSeen=(slug,r)=>{try{localStorage.setItem(SS,JSON.stringify([...stopSeen().filter(k=>k!==stopKey(slug,r)),stopKey(slug,r)].slice(-30)))}catch(e){}};
const stopOf=slug=>{const r=stops&&stops[slug],h=pos&&pos[slug];return r&&h&&r.side===h.side?r:null};
const cents=v=>Math.round(v*100);
const hms=t=>new Date(t*1000).toLocaleTimeString('en-US',{hour:'numeric',minute:'2-digit',second:'2-digit'});
const posName=slug=>{const h=pos[slug];return h.outcome||h.title||slug};
function stopTag(slug){
  const r=stopOf(slug);if(!r)return null;
  const at=cents(r.price),blind=r.state==='armed'&&(!r.watching||oldNote());
  const [cls,txt]=r.state==='armed'?(blind?['blind',`STOP ${at} \u00b7 NOT WATCHING`]:['',`STOP ${at}`]):r.state==='sold'?['done','STOP DONE']:r.state==='failed'?['','STOP \u00b7 NOT SOLD']:['done',`STOP ${at} \u00b7 FIRED (TEST)`];
  const t=el('span','stg'+(cls?' '+cls:''),txt);t.dataset.stop=slug;return t;
}
// under the held bar: a stop that has fired and has not been looked at yet
function stopBanners(sum){
  if(!stops||!pos)return;
  const seen=stopSeen();
  for(const slug in stops){
    const r=stopOf(slug);if(!r||r.state==='armed'||seen.includes(stopKey(slug,r)))continue;
    const f=r.fired||{},line=r.state==='failed'?`Stop could not sell ${posName(slug)}`:`Stop ${r.state==='sold'?'sold':'would have sold'} ${nq(f.qty||0)} ${posName(slug)} at ${cents(f.avg||0)}`;
    const b=el('span','stpb');b.append(line+' \u00b7 ',el('u',null,'View \u203a'));
    b.onclick=e=>{e.preventDefault();e.stopPropagation();stopOpen(heldSpec(slug))};sum.append(b);
  }
}
// a slide that runs one way: left to right to set, right to left to take away, so neither can be pressed by accident
function armSlide(sl,back,done){
  const knob=sl.querySelector('i');let from=null,dx=0;
  const travel=()=>sl.clientWidth-knob.offsetWidth-8,move=(x,ease)=>{knob.style.transition=ease?'transform .2s ease-out':'';knob.style.transform=x?`translateX(${back?-x:x}px)`:''};
  const reset=()=>{from=null;dx=0;move(0,true)};
  knob.addEventListener('pointerdown',e=>{if(!sl.classList.contains('on')||(bk&&bk.sending))return;e.preventDefault();from=e.clientX;dx=0;try{knob.setPointerCapture(e.pointerId)}catch(x){}});
  knob.addEventListener('pointermove',e=>{if(from===null)return;dx=Math.max(0,Math.min(travel(),(e.clientX-from)*(back?-1:1)));move(dx)});
  knob.addEventListener('pointerup',()=>{if(from===null)return;from=null;if(dx>=travel()*0.92){move(travel());done()}else reset()});
  knob.addEventListener('pointercancel',reset);
  return reset;
}
function stopBox(spec,tag){  // the red card's frame
  buyClose();
  const w=el('div');w.id='buy';
  w.innerHTML=`<div class='bx-bg'></div><div class='bx stop' role='dialog' aria-label='Stop'><div class='hdr'><div class='t'><span class='sv'></span></div><button type='button' class='x' aria-label='Close'>\u2715</button></div><div class='sub'><span class='lead'></span><a class='lk' target='_blank' rel='noopener noreferrer'>Open in Polymarket \u2197</a></div><div class='body'></div></div>`;
  const q=s=>w.querySelector(s);q('.sv').textContent=tag;q('.t').append(spec.name.cloneNode(true),' ',el('span','tg '+spec.side.toLowerCase(),spec.side));q('.lk').href=spec.href;
  bk={el:w,kind:'stop',selling:true,spec,slug:spec.slug,side:spec.side,fee:spec.fee,lad:null,px:null,done:false,sending:false,live:trade,reset:()=>{}};
  w.addEventListener('click',e=>{if(e.target.closest('.x')||e.target.closest('.btn')||e.target.closest('.bx-bg'))return bk.sending?undefined:buyClose()});
  w.addEventListener('touchmove',e=>{const s=q('.bx');if(e.cancelable&&!(s.contains(e.target)&&!e.target.closest('.sl,.rng')&&s.scrollHeight>s.clientHeight))e.preventDefault()},{passive:false});
  document.body.append(w);
  return bk;
}
async function stopBook(){  // the market's public book, on opening and every 5 s
  const b=bk;if(!b||b.kind!=='stop'||b.done||b.reading)return;b.reading=true;
  const ctl=new AbortController(),to=setTimeout(()=>ctl.abort(),8000);
  try{
    const r=await fetch(BASE+'/markets/'+encodeURIComponent(b.slug)+'/book',{cache:'no-store',signal:ctl.signal});if(!r.ok)throw 0;
    const j=await r.json();if(bk!==b||b.done)return;
    b.lad=sellLadder(j.marketData||j,b.side,b.fee)||[];b.paint();
  }catch(e){}finally{clearTimeout(to);b.reading=false}
}
function stopNotice(head,text){
  if(!bk)return;
  const body=bk.el.querySelector('.body');body.innerHTML=`<div class='done'><h4></h4><p></p><button type='button' class='btn'>Done</button></div>`;
  body.querySelector('h4').textContent=head;body.querySelector('p').textContent=text;bk.done=true;
}
// one POST to the relay; {result:'set'|'removed'|'rejected', why} or null when there was no answer
async function stopPost(path,body){
  const b=bk;b.sending=true;
  const ctl=new AbortController(),to=setTimeout(()=>ctl.abort(),20000);let j=null;
  try{
    const r=await fetch(RELAY+path,{method:'POST',headers:{Authorization:'Bearer '+tok(),'Content-Type':'application/json'},signal:ctl.signal,body:JSON.stringify(body)});
    j=await r.json();if(!j.result)j=r.status<500?{result:'rejected',why:'The relay refused it ('+r.status+').'}:null;
  }catch(e){j=null}finally{clearTimeout(to);b.sending=false}
  return j;
}
async function stopRemove(head){
  const b=bk,slug=b.slug,j=await stopPost('/stop/remove',{slug});
  if(j&&j.result==='removed'){if(stops)delete stops[slug];heldSig='';heldRender()}
  refreshHeld();
  if(bk!==b)return;
  if(j&&j.result==='removed')stopNotice(head||'Stop removed','The relay is no longer watching this position.');
  else stopNotice('Not confirmed',(j&&j.why)||'No answer from the relay. Check the tag on the position.');
}
function stopOpen(spec){
  const rec=stopOf(spec.slug);
  if(rec&&rec.state==='failed')return stopFailed(spec,rec);
  if(rec&&rec.state!=='armed')return stopCard(spec,rec);
  stopSheet(spec,rec);
}
function stopSheet(spec,rec){
  const b=stopBox(spec,rec?`Stop \u00b7 armed at ${cents(rec.price)}`:'Stop'),q=s=>b.el.querySelector(s),was=rec?cents(rec.price):null;
  q('.lead').textContent=stopInfo&&stopInfo.test?'TEST MODE \u00b7 nothing will be sold':'';
  q('.body').innerHTML=`<div class='set'></div><div class='say'></div><div class='big'></div><div class='now'></div><div class='rng dead'><div class='trk'><i style='left:0;width:100%'></i></div><div class='thumb'></div></div><div class='colh'><span></span><span>You get</span><span>P / L</span></div><div class='tbl'></div><div class='det'></div><div class='sl go'><i>\u00bb</i><span></span></div>${rec?`<div class='sl undo on'><i>\u00ab</i><span>Slide to remove stop</span></div>`:''}`;
  if(rec)q('.set').textContent=`Set ${shutWhen(rec.set)} \u00b7 ${rec.watching&&!oldNote()?'relay is watching':'relay is NOT watching'}`;
  let lo=1,hi=0;
  const go=q('.sl.go');
  b.paint=()=>{
    const h=pos&&pos[b.slug],held=h&&h.side===b.side?+h.qty:0,qty=rd(held-1),paid=held?(+h.cost||0)*qty/held:0;
    const bid=b.lad&&b.lad.length?b.lad[0][0]:null;
    hi=bid===null?0:Math.ceil(bid*100-1e-6)-1;lo=Math.max(1,Math.min(5,hi));
    if(b.px===null)b.px=was!==null?was:hi>0?Math.max(lo,Math.min(hi,Math.round(bid*80))):null;
    const ok=qty>0&&hi>=1&&b.px!==null&&b.px<=hi&&b.px!==was;
    q('.say').textContent=`Sell ${nq(Math.max(0,qty))} of ${nq(held)} ${b.side} at market if the bid falls to`;
    q('.big').textContent=b.px===null?'\u2013':String(b.px);
    q('.now').textContent=(bid===null?(b.lad?'nobody is bidding':'reading the book\u2026'):`bid now ${cents(bid)}`)+(held?` \u00b7 you paid ${cents((+h.cost||0)/held)} \u00b7 keeps 1`:'');
    q('.rng').classList.toggle('dead',!(hi>=1));
    q('.thumb').style.left=(hi>lo&&b.px!==null?Math.max(0,Math.min(1,(b.px-lo)/(hi-lo))):0)*100+'%';
    const row=(k,get,cls)=>{const d=el('div','tr'+(cls?' '+cls:''));d.append(el('span',null,k),el('span',null,get===null?'\u2013':(cls==='at'?'~':'')+whole(get)),el('span',get===null?'':get-paid<-0.5?'l':'w',get===null?'':pl(get-paid)));return d};
    const now=bid===null||!(qty>0)?null:sellWalk(b.lad,qty),x=b.px===null?null:b.px/100;
    q('.tbl').replaceChildren(row(`Sell now${bid===null?'':` (${cents(bid)})`}`,now?now.get:null),row(`Stop fires at ${b.px===null?'\u2013':b.px}`,x===null||!(qty>0)?null:qty*(x-b.fee*x*(1-x)),'at'),row('Hold and win',qty>0?qty:null));
    q('.det').textContent=!(qty>0)?'A stop keeps 1 contract, so it needs more than 1.':b.px!==null&&hi>0&&b.px>hi?'The bid is already at or under this.':`Fires after the bid stays at ${b.px===null?'it':b.px} or lower for ${stopInfo?stopInfo.hold:20} seconds. Then it takes whatever the book pays, which can be far below ${b.px===null?'it':b.px}.${stopInfo&&!stopInfo.durable?' Not yet saved across a relay restart.':''}`;
    go.classList.toggle('on',!!ok);
    go.querySelector('span').textContent=b.px===null?'Slide to set stop':was===null?`Slide to set stop at ${b.px}`:b.px===was?'Drag above to move the stop':`Slide to move stop to ${b.px}`;
  };
  const reset=armSlide(go,false,async()=>{
    const slug=b.slug,j=await stopPost('/stop',{slug,side:b.side,price:b.px/100});
    if(j&&j.result==='set'){if(!stops)stops={};stops[slug]=j.stop;heldSig='';heldRender()}
    refreshHeld();
    if(bk!==b)return;
    if(j&&j.result==='set')return stopSheet(spec,j.stop);
    reset();
    if(j)q('.det').textContent='Not set: '+(j.why||'refused')+'.';else stopNotice('Not confirmed','No answer from the relay. Check the tag on the position.');
  });
  if(rec)armSlide(q('.sl.undo'),true,()=>stopRemove());
  const rng=q('.rng');let on=false;
  const slide=e=>{if(b.done||b.sending||!(hi>=1))return;const r=q('.trk').getBoundingClientRect();b.px=Math.round(lo+Math.max(0,Math.min(1,(e.clientX-r.left)/r.width))*(hi-lo));reset();b.paint()};
  rng.addEventListener('pointerdown',e=>{e.preventDefault();on=true;rng.classList.add('drag');try{rng.setPointerCapture(e.pointerId)}catch(x){}slide(e)});
  rng.addEventListener('pointermove',e=>{if(on)slide(e)});
  for(const t of ['pointerup','pointercancel'])rng.addEventListener(t,()=>{on=false;rng.classList.remove('drag')});
  b.timer=setInterval(()=>{if(document.hidden||b.sending)return;const r=stopOf(b.slug);if(rec&&r&&r.state!=='armed'&&!b.done)return stopOpen(spec);stopBook()},5000);
  b.paint();stopBook();
}
// after it fired: what was sold, or in test mode what would have been
function stopCard(spec,rec){
  const sold=rec.state==='sold',f=rec.fired||{},b=stopBox(spec,sold?'Stop fired':'Stop fired \u00b7 test'),q=s=>b.el.querySelector(s);
  q('.body').innerHTML=`<div class='done'><h4></h4><div class='would'></div><p></p><button type='button' class='btn again'>Done</button>${sold?'':`<button type='button' class='new'>Set a new stop \u203a</button><div class='sl undo on'><i>\u00ab</i><span>Slide to clear this stop</span></div>`}</div>`;
  q('h4').textContent=sold?`Sold ${nq(f.qty)} at ${cents(f.avg)}`:'Nothing was sold';
  const gain=f.paid===null||f.paid===undefined?null:f.get-f.paid;
  for(const [k,v] of [[sold?'Sold':'Would have sold',`${nq(f.qty)} ${rec.side}`],['Average price',f.sold?cents(f.avg)+'\u00a2':'\u2013'],['Stop was',cents(rec.price)],['Fired',hms(f.at)],[sold?'You got':'You\u2019d get',whole(f.get)],['You paid',gain===null?'\u2013':whole(f.paid)],['P / L',gain===null?'\u2013':pl(gain)],[sold?'Still held':'It would keep',nq(f.kept)]])q('.would').append(el('span',null,k),el('b',null,v));
  q('p').textContent=`The bid reached ${cents(rec.price)} at ${hms(f.crossed)} and stayed there. At ${hms(f.at)} it ${sold?'sold':'would have sold'}.${f.sold<f.qty-1e-9?` The book only had buyers for ${nq(f.sold)}.`:''}`;
  markSeen(spec.slug,rec);heldSig='';heldRender();
  if(!sold){
    q('.new').onclick=e=>{e.stopPropagation();stopSheet(spec,null)};
    armSlide(q('.sl.undo'),true,()=>stopRemove('Stop cleared'));
  }
}
// a real sale the exchange would not fill (cannot happen while stops are in test mode)
function stopFailed(spec,rec){
  const b=stopBox(spec,'Stop fired \u00b7 not sold'),q=s=>b.el.querySelector(s);
  q('.body').innerHTML=`<div class='done'><h4></h4><p class='bidn'></p><p>The exchange did not fill the sale. The relay is still trying.</p><div class='sl go'><i>\u00bb</i><span></span></div><div class='sl undo on'><i>\u00ab</i><span>Slide to stop trying</span></div></div>`;
  let v=null;const go=q('.sl.go');
  b.paint=()=>{
    const h=held(),qty=h?rd(h.qty-1):0;v=h&&b.lad&&qty>0&&b.live?sellWalk(b.lad,qty):null;if(v)v.pl=v.get-h.paid*qty/h.qty;
    q('h4').textContent=h?`Still holding ${nq(h.qty)}`:'No longer held';
    q('.bidn').textContent=b.lad&&b.lad.length?`Bid now ${cents(b.lad[0][0])}`:'Nobody is bidding';
    go.classList.toggle('on',!!v);go.querySelector('span').textContent=qty>0?`Slide to sell ${nq(qty)} now`:'Slide to sell';
  };
  armSlide(go,false,()=>{if(!v)return;markSeen(b.slug,rec);b.done=true;clearInterval(b.timer);sellSend(v)});
  armSlide(q('.sl.undo'),true,()=>stopRemove('Stopped trying'));
  b.timer=setInterval(()=>{if(!document.hidden)stopBook()},5000);
  b.paint();stopBook();
}
document.addEventListener('click',e=>{  // a stop tag in the list opens its card (the name around it is a link)
  const t=e.target.closest&&e.target.closest('.hv2 .stg[data-stop]');
  if(!t||!tok()||!pos||!pos[t.dataset.stop])return;
  e.preventDefault();stopOpen(heldSpec(t.dataset.stop,t.closest('a')?t.closest('a').href:null));
});
document.addEventListener('click',e=>{
  const a=e.target.closest&&e.target.closest('.rw[data-s] a.pick');
  if(!a||e.defaultPrevented||!tok()||e.metaKey||e.ctrlKey||e.shiftKey)return;  // no token: the numbers stay a link
  e.preventDefault();buyOpen(rowSpec(a.closest('.rw')));
});
// a position row: the name keeps its link, the numbers (from the odds column rightward) open the trade box
document.addEventListener('click',e=>{
  const r=e.target.closest&&e.target.closest('.hv2 .hr[data-p]');
  if(!r||e.defaultPrevented||!tok()||!pos||!pos[r.dataset.p]||e.metaKey||e.ctrlKey||e.shiftKey)return;
  const od=r.querySelector('.od');if(!od||e.clientX<od.getBoundingClientRect().left-4)return;
  e.preventDefault();buyOpen(heldSpec(r.dataset.p,r.href));
});
if(mayPull())(headStart=pull()).then(()=>{if(document.documentElement.classList.contains('built'))heldUpdate()});
drawing=Date.now();const {late}=await firstDraw();setView(VIEW);document.documentElement.classList.add('built');
Promise.resolve(late).then(L=>{if(L)show(L)}).finally(()=>{drawing=0;rewarm()});
setInterval(refresh,LIST);
setInterval(stamp,1000);
setInterval(()=>{if(!document.hidden&&(stuck()||!busy&&Date.now()-last>=every))cycle()},1000);
document.addEventListener('visibilitychange',()=>{if(document.hidden)return;if(Date.now()-drawnAt>60000)refresh();if(Date.now()-last>every)cycle()});
cycle();
})();
