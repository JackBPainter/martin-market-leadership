"""Sector Rotation Map (a Relative Rotation Graph) for the 11 SPDR sector ETFs vs SPY.

build.py calls fetch_closes() + rotation_data() once per daily build, saves the
result as rotation.json next to the page, and puts the same numbers inside the
page so the map works with no extra download. section() returns the HTML.
"""
import json
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests
import yfinance as yf

BENCH = "SPY"
SECTORS = [                     # (ticker, short label, full name)
    ("XLK", "Tech", "Technology"),
    ("XLC", "Comms", "Communication Services"),
    ("XLY", "Disc", "Consumer Discretionary"),
    ("XLI", "Indus", "Industrials"),
    ("XLB", "Mats", "Materials"),
    ("XLE", "Energy", "Energy"),
    ("XLF", "Fins", "Financials"),
    ("XLRE", "REITs", "Real Estate"),
    ("XLV", "Health", "Health Care"),
    ("XLP", "Staples", "Consumer Staples"),
    ("XLU", "Utes", "Utilities"),
]
SMA_N = 50                      # RS-Ratio compares RS with its 50-session average
MOM_N = 10                      # RS-Momentum compares RS-Ratio with 10 sessions ago
TRAIL = 10                      # sessions drawn in each trail
SHOW = 252                      # most sessions the slider can reach (1Y)
KEEP = SHOW + TRAIL - 1         # sessions saved: 1Y plus the start of the oldest trail
# 252 + 9 shown sessions + 59 warm-up sessions = 320 trading days, about 465
# calendar days. 500 leaves room for holidays.
FETCH_DAYS = 500
ROTATION_FILE = "rotation.json"


def quadrant(x, y):
    """Which corner of the map a point sits in. Exactly 100 counts as the upper/right side."""
    if x >= 100:
        return "LEADING" if y >= 100 else "WEAKENING"
    return "IMPROVING" if y >= 100 else "LAGGING"


def _pick(df, sym):
    """One ticker's columns from a multi-ticker yFinance download."""
    if getattr(df.columns, "nlevels", 1) < 2:
        return df
    for level in (0, 1):
        if sym in df.columns.get_level_values(level):
            return df.xs(sym, axis=1, level=level)
    return None


def fetch_closes(now=None):
    """Daily closes (split-adjusted) for SPY and the 11 sector ETFs: {ticker: Series}.
    Missing tickers are left out. Raises if Yahoo fails completely."""
    now = now or datetime.now(timezone.utc)
    start = (now - timedelta(days=FETCH_DAYS)).strftime("%Y-%m-%d")
    syms = [BENCH] + [t for t, _, _ in SECTORS]
    df = yf.download(syms, start=start, interval="1d", group_by="ticker",
                     auto_adjust=False, threads=True, progress=False)
    out = {}
    if df is None or df.empty:
        return out
    for s in syms:
        frame = _pick(df, s)
        if frame is None or "Close" not in frame.columns:
            continue
        col = pd.to_numeric(frame["Close"], errors="coerce").dropna()
        if len(col):
            out[s] = col
    return out


def rotation_data(closes, asof=None):
    """Turn closes into the map's numbers, or None if there isn't enough history.

    For every sector and session:
      RS          = sector close / SPY close
      RS-Ratio  x = 100 * RS / (50-session average of RS)
      RS-Mom    y = 100 * RS-Ratio / RS-Ratio 10 sessions earlier
      change    c = % change in RS over the last 10 sessions
    Only sessions where SPY and every available sector traded are used.
    """
    if BENCH not in closes:
        return None
    have = [s for s in SECTORS if s[0] in closes]
    if not have:
        return None
    frame = pd.DataFrame({k: closes[k] for k in [BENCH] + [s[0] for s in have]})
    frame = frame[(frame > 0).all(axis=1)].dropna()
    frame = frame[~frame.index.duplicated(keep="last")].sort_index()
    first = SMA_N - 1 + MOM_N                            # first session with both numbers
    if len(frame) < first + TRAIL:
        return None
    keep = frame.index[first:][-KEEP:]
    sectors = []
    for t, label, name in have:
        rs = frame[t] / frame[BENCH]
        x = 100 * rs / rs.rolling(SMA_N).mean()
        y = 100 * x / x.shift(MOM_N)
        c = 100 * (rs / rs.shift(MOM_N) - 1)
        sectors.append({
            "t": t, "label": label, "name": name,
            "x": [round(v, 3) for v in x.loc[keep].tolist()],
            "y": [round(v, 3) for v in y.loc[keep].tolist()],
            "c": [round(v, 2) for v in c.loc[keep].tolist()],
        })
    sessions = [d.strftime("%Y-%m-%d") for d in pd.DatetimeIndex(keep)]
    return {"asof": asof or sessions[-1], "live": False, "bench": BENCH,
            "sessions": sessions, "sectors": sectors}


def fetch_prev(site_url):
    """The rotation.json the live page published last time, or None."""
    if not site_url:
        return None
    try:
        r = requests.get(site_url.rstrip("/") + "/" + ROTATION_FILE, timeout=30)
        data = r.json() if r.status_code == 200 else None
    except Exception as e:                                # noqa: BLE001
        print(f"Could not read earlier rotation data: {e}")
        return None
    ok = isinstance(data, dict) and data.get("sessions") and data.get("sectors")
    return data if ok else None


def build_data(site_url=None, now=None):
    """Fresh numbers from Yahoo; if that fails, yesterday's from the live site; else None.
    A failure here never stops the page from publishing."""
    try:
        data = rotation_data(fetch_closes(now))
        if data:
            return data
        print("Rotation map: not enough Yahoo history today")
    except Exception as e:                                # noqa: BLE001
        print(f"Rotation map: Yahoo failed: {e}")
    prev = fetch_prev(site_url)
    if prev:
        print("Rotation map: using the last published numbers")
    return prev


def section(data):
    """The map's HTML, data and code. Empty when there is no data."""
    if not data:
        return ""
    blob = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    return (f'<style>{CSS}</style><section class="rrg-wrap" id="rotation">'
            f'<script type="application/json" id="rrg-data">{blob}</script>'
            f'<rotation-map data-src="rrg-data"></rotation-map></section>'
            f'<script>{JS}</script>')


CSS = """
.rrg-wrap{margin:28px 0 8px}
rotation-map{display:block}
.rrg{background:#131732;border:1px solid #2d3a57;border-radius:14px;padding:16px 16px 12px;color:#e6e9f5;
 font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
 box-shadow:0 0 0 6px #0e1422}
.rrg-head{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.rrg-badge{width:36px;height:36px;border-radius:10px;background:#4f46e5;display:grid;place-items:center;flex:none}
.rrg-titles{flex:1;min-width:180px}
.rrg-title{font-size:16px;font-weight:700;letter-spacing:.01em}
.rrg-sub{font-size:12px;color:#8a93b2;margin-top:2px}
.rrg-tfs{display:flex;background:#0e1422;border:1px solid #2d3a57;border-radius:9px;padding:2px}
.rrg-tfs button{background:none;border:0;color:#8a93b2;font-weight:600;font-size:12px;font-family:inherit;padding:5px 9px;border-radius:7px;cursor:pointer}
.rrg-tfs button:hover{color:#e6e9f5}
.rrg-tfs button.on{background:#4f46e5;color:#fff}
.rrg-help{position:relative;width:26px;height:26px;border-radius:50%;border:1px solid #2d3a57;background:#0e1422;
 color:#8a93b2;font-weight:700;font-size:13px;font-family:inherit;cursor:help;flex:none}
.rrg-help:hover,.rrg-help:focus{color:#e6e9f5;border-color:#7d76ff;outline:none}
.rrg-tip{display:none;position:absolute;right:0;top:32px;width:290px;z-index:20;text-align:left;cursor:default;
 background:#0e1422;border:1px solid #2d3a57;border-radius:10px;padding:10px 12px;font-weight:400;font-size:12px;line-height:1.5;font-family:inherit;color:#c7cce0;box-shadow:0 8px 24px rgba(0,0,0,.45)}
.rrg-help:hover .rrg-tip,.rrg-help:focus .rrg-tip{display:block}
.rrg-tip b{color:#e6e9f5}
.rrg-replay{display:flex;align-items:center;gap:12px;margin:14px 0 8px}
.rrg-play{background:#0e1422;border:1px solid #2d3a57;color:#e6e9f5;border-radius:8px;padding:5px 11px;
 font-weight:600;font-size:12px;font-family:inherit;cursor:pointer;min-width:78px}
.rrg-play:hover:not(:disabled){border-color:#7d76ff}
.rrg-play:disabled,.rrg-slider:disabled{opacity:.4;cursor:not-allowed}
.rrg-slider{flex:1;accent-color:#7d76ff;cursor:pointer;min-width:60px}
.rrg-date{font-weight:600;font-size:12px;font-family:inherit;color:#c7cce0;min-width:52px;text-align:right;white-space:nowrap}
.rrg-live{display:inline-block;margin-left:6px;padding:1px 6px;border-radius:999px;background:#fb2c36;color:#fff;font-size:10px;letter-spacing:.05em}
.rrg-plot{position:relative}
.rrg-plot svg{display:block;width:100%;touch-action:manipulation}
.rrg-s{transition:opacity .15s}
.rrg-hl .rrg-s{opacity:.15}
.rrg-hl .rrg-s.on{opacity:1}
.rrg-tt{position:absolute;pointer-events:none;display:none;background:#0e1422;border:1px solid #2d3a57;border-radius:9px;
 padding:8px 10px;font-size:12px;line-height:1.55;color:#c7cce0;white-space:nowrap;z-index:10;box-shadow:0 8px 24px rgba(0,0,0,.45)}
.rrg-tt b{color:#e6e9f5}
.rrg-tt .q{font-weight:700}
.rrg-foot{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;font-size:11px;color:#8a93b2;margin-top:6px}
"""

JS = r"""
(function(){
if(!window.customElements||customElements.get('rotation-map'))return;
var NS='http://www.w3.org/2000/svg';
var TFS=[['1D',1],['1W',5],['1M',21],['3M',63],['6M',126],['1Y',252]];
var COL={LEADING:'#00d294',WEAKENING:'#f59e0b',LAGGING:'#fb2c36',IMPROVING:'#7d76ff'};
var MON=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
var TRAIL=10,PAD=0.08,EDGE=0.18;
function quad(x,y){return x>=100?(y>=100?'LEADING':'WEAKENING'):(y>=100?'IMPROVING':'LAGGING');}
function el(tag,attrs,parent){var e=document.createElementNS(NS,tag);for(var k in attrs)e.setAttribute(k,attrs[k]);if(parent)parent.appendChild(e);return e;}
function niceDate(s){var p=s.split('-');return MON[+p[1]-1]+' '+(+p[2]);}
function fmt(v,d){return v.toFixed(d);}
function sign(v){return (v>0?'+':'')+v.toFixed(2)+'%';}
// Fit one axis: include 100, pad 8%, then keep 100 at least 18% from each edge.
function fitAxis(lo,hi){
  lo=Math.min(lo,100);hi=Math.max(hi,100);
  var span=Math.max(hi-lo,0.4),mid=(lo+hi)/2;lo=mid-span/2;hi=mid+span/2;
  lo-=span*PAD;hi+=span*PAD;
  for(var i=0;i<4;i++){
    if(100-lo<EDGE*(hi-lo))lo=(100-EDGE*hi)/(1-EDGE);
    if(hi-100<EDGE*(hi-lo))hi=(100-EDGE*lo)/(1-EDGE);
  }
  return [lo,hi];
}
function niceStep(span,n){var raw=span/n,p=Math.pow(10,Math.floor(Math.log10(raw))),m=raw/p;
  return (m<1.5?1:m<3?2:m<7?5:10)*p;}
function overlap(a,b){return a.x<b.x+b.w&&b.x<a.x+a.w&&a.y<b.y+b.h&&b.y<a.y+a.h;}

class RotationMap extends HTMLElement{
  connectedCallback(){
    if(this._ready)return;
    var src=document.getElementById(this.getAttribute('data-src'));
    if(!src)return;
    try{this.d=JSON.parse(src.textContent);}catch(e){return;}
    if(!this.d.sessions||!this.d.sessions.length)return;
    this._ready=true;
    this.L=this.d.sessions.length-1;
    this.tf=63;this.idx=this.L;this.playing=false;this.scrubbing=false;this.hover=null;this.timer=null;
    this.render();
    var self=this;
    if(window.ResizeObserver){this.ro=new ResizeObserver(function(){self.draw();});this.ro.observe(this.plot);}
    else window.addEventListener('resize',function(){self.draw();});
    this.draw();
  }
  disconnectedCallback(){this.stop();if(this.ro)this.ro.disconnect();}
  render(){
    var self=this;
    this.innerHTML='<div class="rrg">'+
      '<div class="rrg-head"><div class="rrg-badge" aria-hidden="true"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="8.5"/><path d="M12 3.5v17M3.5 12h17"/><circle cx="16" cy="8" r="1.6" fill="#fff"/></svg></div>'+
      '<div class="rrg-titles"><div class="rrg-title">Rotation Map</div><div class="rrg-sub">Trend and momentum of each sector ETF vs SPY · 10-session trail</div></div>'+
      '<div class="rrg-tfs" role="group" aria-label="Timeframe"></div>'+
      '<button type="button" class="rrg-help" aria-label="How to read the rotation map">?<span class="rrg-tip" role="tooltip">'+
      '<b>Across (RS-Ratio):</b> how strong the sector is against SPY, compared with its own 50-session average. Right of 100 = beating its average.<br>'+
      '<b>Up (RS-Momentum):</b> whether that strength is speeding up. Above 100 = RS-Ratio higher than 10 sessions ago.<br>'+
      '<b style="color:#00d294">Leading</b> strong and rising · <b style="color:#f59e0b">Weakening</b> strong but fading · '+
      '<b style="color:#fb2c36">Lagging</b> weak and falling · <b style="color:#7d76ff">Improving</b> weak but recovering.<br>'+
      'Sectors usually rotate clockwise. Each trail shows the last 10 sessions; the dot is the latest.</span></button></div>'+
      '<div class="rrg-replay"><button type="button" class="rrg-play">▶ Play</button>'+
      '<input type="range" class="rrg-slider" aria-label="Session" step="1"><span class="rrg-date" aria-live="polite"></span></div>'+
      '<div class="rrg-plot"><svg role="img"></svg><div class="rrg-tt"></div></div>'+
      '<div class="rrg-foot"><span>→ Relative strength vs SPY, against its 50-session average</span><span>↑ Change over 10 sessions</span></div></div>';
    this.tfBox=this.querySelector('.rrg-tfs');this.playBtn=this.querySelector('.rrg-play');
    this.slider=this.querySelector('.rrg-slider');this.dateEl=this.querySelector('.rrg-date');
    this.plot=this.querySelector('.rrg-plot');this.svg=this.querySelector('.rrg-plot svg');this.tt=this.querySelector('.rrg-tt');
    TFS.forEach(function(t){
      var b=document.createElement('button');b.type='button';b.textContent=t[0];b.dataset.n=t[1];
      b.setAttribute('aria-pressed',t[1]===self.tf?'true':'false');
      b.addEventListener('click',function(){self.setTf(t[1]);});
      self.tfBox.appendChild(b);
    });
    this.playBtn.addEventListener('click',function(){self.playing?self.stop():self.play();});
    this.slider.addEventListener('input',function(){self.stop();self.scrubbing=true;self.idx=+self.slider.value;self.draw();});
    this.slider.addEventListener('change',function(){self.scrubbing=false;self.draw();});
    this.svg.addEventListener('pointerdown',function(e){if(!e.target.closest('.rrg-s'))self.setHover(null);});
    this.svg.addEventListener('pointerleave',function(e){if(e.pointerType==='mouse')self.setHover(null);});
  }
  windowStart(){return Math.max(0,this.L-Math.min(this.tf,this.L+1)+1);}
  setTf(n){this.stop();this.tf=n;this.idx=this.L;this.draw();}
  play(){
    if(this.tf<=1)return;
    var self=this;
    if(this.idx>=this.L)this.idx=this.windowStart();
    this.playing=true;this.draw();
    this.timer=setInterval(function(){
      if(self.idx>=self.L){self.stop();return;}
      self.idx++;self.draw();
    },Math.max(60,Math.min(250,9000/self.tf)));
  }
  stop(){if(this.timer){clearInterval(this.timer);this.timer=null;}if(this.playing){this.playing=false;this.draw();}}
  locked(){return this.playing||this.scrubbing||this.idx!==this.L;}
  trail(s,i){var pts=[];for(var j=Math.max(0,i-TRAIL+1);j<=i;j++){var x=s.x[j],y=s.y[j];if(x!=null&&y!=null)pts.push([x,y,j]);}return pts;}
  domain(){
    var xs=[],ys=[],self=this,d=this.d;
    if(this.locked()){
      var a=Math.max(0,this.windowStart()-TRAIL+1);
      d.sectors.forEach(function(s){for(var j=a;j<=self.L;j++){if(s.x[j]!=null&&s.y[j]!=null){xs.push(s.x[j]);ys.push(s.y[j]);}}});
    }else{
      d.sectors.forEach(function(s){self.trail(s,self.idx).forEach(function(p){xs.push(p[0]);ys.push(p[1]);});});
    }
    if(!xs.length){xs=[100];ys=[100];}
    return {x:fitAxis(Math.min.apply(null,xs),Math.max.apply(null,xs)),y:fitAxis(Math.min.apply(null,ys),Math.max.apply(null,ys))};
  }
  setHover(t){
    this.hover=t;
    var svg=this.svg;svg.classList.toggle('rrg-hl',!!t);
    svg.querySelectorAll('.rrg-s').forEach(function(g){g.classList.toggle('on',g.dataset.t===t);});
    if(!t){this.tt.style.display='none';return;}
    var s=this.d.sectors.find(function(s){return s.t===t;}),i=this.idx;
    var x=s.x[i],y=s.y[i],q=quad(x,y),c=s.c[i];
    this.tt.innerHTML='<b>'+s.name+'</b> · '+s.t+'<br><span class="q" style="color:'+COL[q]+'">'+q.charAt(0)+q.slice(1).toLowerCase()+'</span><br>'+
      'RS-Ratio <b>'+fmt(x,2)+'</b><br>RS-Momentum <b>'+fmt(y,2)+'</b><br>10-session change vs SPY <b>'+(c==null?'–':sign(c))+'</b>';
    var g=svg.querySelector('.rrg-s[data-t="'+t+'"] .rrg-dot');
    this.tt.style.display='block';
    var cx=+g.getAttribute('cx'),cy=+g.getAttribute('cy'),w=this.tt.offsetWidth,h=this.tt.offsetHeight,W=this.plot.clientWidth;
    var left=cx+14;if(left+w>W-4)left=cx-14-w;if(left<4)left=4;
    var top=cy-h/2;if(top<4)top=4;var H=this.plot.clientHeight;if(top+h>H-4)top=H-4-h;
    this.tt.style.left=left+'px';this.tt.style.top=top+'px';
  }
  draw(){
    if(!this.plot)return;
    var d=this.d,self=this,i=this.idx,W=this.plot.clientWidth;
    if(!W)return;
    // controls
    var ws=this.windowStart(),one=this.tf<=1;
    this.slider.min=ws;this.slider.max=this.L;this.slider.value=i;this.slider.disabled=one;this.playBtn.disabled=one;
    this.playBtn.textContent=this.playing?'⏸ Pause':'▶ Play';
    this.playBtn.setAttribute('aria-pressed',this.playing?'true':'false');
    this.tfBox.querySelectorAll('button').forEach(function(b){var on=+b.dataset.n===self.tf;b.classList.toggle('on',on);b.setAttribute('aria-pressed',on?'true':'false');});
    this.dateEl.innerHTML=niceDate(d.sessions[i])+(d.live&&i===this.L?'<span class="rrg-live">LIVE</span>':'');
    // geometry
    var H=Math.round(Math.max(330,Math.min(580,W*0.62)));
    var m={l:38,r:10,t:10,b:24},pw=W-m.l-m.r,ph=H-m.t-m.b;
    var dom=this.domain();
    function sx(v){return m.l+(v-dom.x[0])/(dom.x[1]-dom.x[0])*pw;}
    function sy(v){return m.t+(1-(v-dom.y[0])/(dom.y[1]-dom.y[0]))*ph;}
    var svg=this.svg;while(svg.firstChild)svg.removeChild(svg.firstChild);
    svg.setAttribute('viewBox','0 0 '+W+' '+H);svg.setAttribute('width',W);svg.setAttribute('height',H);
    var cx=Math.round(sx(100))+0.5,cy=Math.round(sy(100))+0.5,R=m.l+pw,B=m.t+ph;
    // quadrant tints
    [['IMPROVING',m.l,m.t,cx-m.l,cy-m.t],['LEADING',cx,m.t,R-cx,cy-m.t],['LAGGING',m.l,cy,cx-m.l,B-cy],['WEAKENING',cx,cy,R-cx,B-cy]].forEach(function(q){
      el('rect',{x:q[1],y:q[2],width:Math.max(0,q[3]),height:Math.max(0,q[4]),fill:COL[q[0]],'fill-opacity':0.07},svg);
    });
    // grid + ticks
    var grid=el('g',{'shape-rendering':'crispEdges'},svg),tick={fill:'#6b7493','font-size':10,'font-family':'inherit'};
    var stx=niceStep(dom.x[1]-dom.x[0],Math.max(3,Math.round(pw/90))),sty=niceStep(dom.y[1]-dom.y[0],Math.max(3,Math.round(ph/60)));
    var dx=Math.max(0,-Math.floor(Math.log10(stx)+1e-9)),dy=Math.max(0,-Math.floor(Math.log10(sty)+1e-9));
    for(var v=Math.ceil(dom.x[0]/stx)*stx;v<=dom.x[1]+1e-9;v+=stx){var px=Math.round(sx(v))+0.5;
      if(Math.abs(px-cx)>1)el('line',{x1:px,x2:px,y1:m.t,y2:B,stroke:'#2d3a57','stroke-opacity':0.45},grid);
      var tx=el('text',Object.assign({x:px,y:B+15,'text-anchor':'middle'},tick),svg);tx.textContent=v.toFixed(dx);}
    for(var u=Math.ceil(dom.y[0]/sty)*sty;u<=dom.y[1]+1e-9;u+=sty){var py=Math.round(sy(u))+0.5;
      if(Math.abs(py-cy)>1)el('line',{x1:m.l,x2:R,y1:py,y2:py,stroke:'#2d3a57','stroke-opacity':0.45},grid);
      var ty=el('text',Object.assign({x:m.l-6,y:py+3,'text-anchor':'end'},tick),svg);ty.textContent=u.toFixed(dy);}
    el('rect',{x:m.l+0.5,y:m.t+0.5,width:pw-1,height:ph-1,fill:'none',stroke:'#2d3a57'},grid);
    el('line',{x1:cx,x2:cx,y1:m.t,y2:B,stroke:'#55627f','stroke-width':1},grid);
    el('line',{x1:m.l,x2:R,y1:cy,y2:cy,stroke:'#55627f','stroke-width':1},grid);
    // corner labels
    var corners=[],lab={'font-size':11,'font-weight':700,'letter-spacing':'.06em','font-family':'inherit'};
    [['IMPROVING',m.l+8,m.t+16,'start'],['LEADING',R-8,m.t+16,'end'],['LAGGING',m.l+8,B-8,'start'],['WEAKENING',R-8,B-8,'end']].forEach(function(q){
      var t=el('text',Object.assign({x:q[1],y:q[2],'text-anchor':q[3],fill:COL[q[0]],'fill-opacity':0.85},lab),svg);t.textContent='■ '+q[0];
      var bb={x:q[1],y:q[2]-11,w:96,h:14};try{var r=t.getBBox();if(r.width)bb={x:r.x-2,y:r.y-1,w:r.width+4,h:r.height+2};}catch(e){}
      corners.push(bb);
    });
    // trails, coloured by each sector's quadrant at the shown session
    var heads=[],layer=el('g',{},svg);
    d.sectors.forEach(function(s){
      var pts=self.trail(s,i);if(!pts.length)return;
      var last=pts[pts.length-1],q=quad(last[0],last[1]),col=COL[q];
      var g=el('g',{'class':'rrg-s','data-t':s.t,cursor:'pointer'},layer);
      var path=pts.map(function(p){return sx(p[0]).toFixed(1)+','+sy(p[1]).toFixed(1);}).join(' ');
      el('polyline',{points:path,fill:'none',stroke:'transparent','stroke-width':12,'stroke-linejoin':'round'},g);
      el('polyline',{points:path,fill:'none',stroke:col,'stroke-width':1.75,'stroke-opacity':0.8,'stroke-linejoin':'round','stroke-linecap':'round'},g);
      pts.slice(0,-1).forEach(function(p,k){el('circle',{cx:sx(p[0]),cy:sy(p[1]),r:2,fill:col,'fill-opacity':0.3+0.5*k/TRAIL},g);});
      var hx=sx(last[0]),hy=sy(last[1]);
      el('circle',{'class':'rrg-dot',cx:hx,cy:hy,r:5,fill:col,stroke:'#131732','stroke-width':1.5},g);
      var ttl=el('title',{},g);ttl.textContent=s.name+' ('+s.t+')';
      heads.push({s:s,g:g,x:hx,y:hy});
      g.addEventListener('pointerenter',function(e){if(e.pointerType==='mouse')self.setHover(s.t);});
      g.addEventListener('pointerdown',function(){self.setHover(self.hover===s.t?null:s.t);});
    });
    // labels: first free slot of right, left, above, below; else slide down with a leader line
    var placed=corners.slice(),dots=heads.map(function(h){return {x:h.x-6,y:h.y-6,w:12,h:12};}),LH=13;
    function free(b){if(b.x<m.l+2||b.x+b.w>R-2||b.y<m.t+2||b.y+b.h>B-2)return false;
      for(var k=0;k<placed.length;k++)if(overlap(b,placed[k]))return false;
      for(var k2=0;k2<dots.length;k2++)if(overlap(b,dots[k2]))return false;return true;}
    heads.slice().sort(function(a,b){return a.y-b.y;}).forEach(function(h){
      var w=h.s.label.length*6.4+4,slots=[{x:h.x+8,y:h.y-LH/2},{x:h.x-8-w,y:h.y-LH/2},{x:h.x-w/2,y:h.y-8-LH},{x:h.x-w/2,y:h.y+8}];
      var box=null,lead=false;
      for(var k=0;k<slots.length&&!box;k++){var b={x:slots[k].x,y:slots[k].y,w:w,h:LH};if(free(b))box=b;}
      if(!box){lead=true;
        for(var dy2=2;dy2<ph&&!box;dy2+=2){
          var bd={x:h.x-w/2,y:h.y+8+dy2,w:w,h:LH};if(free(bd)){box=bd;break;}
          var bu={x:h.x-w/2,y:h.y-8-LH-dy2,w:w,h:LH};if(free(bu))box=bu;}
        if(!box)box={x:Math.min(Math.max(h.x-w/2,m.l+2),R-2-w),y:Math.min(h.y+8,B-2-LH),w:w,h:LH};
      }
      placed.push(box);
      if(lead){var ly=box.y>h.y?box.y:box.y+box.h;
        el('line',{x1:h.x,y1:h.y,x2:box.x+box.w/2,y2:ly,stroke:'#8a93b2','stroke-opacity':0.5,'stroke-width':1,'class':'rrg-lead'},h.g);}
      var t=el('text',{x:box.x+2,y:box.y+LH-3,fill:'#e6e9f5','font-size':11,'font-weight':600,'font-family':'inherit','class':'rrg-label',
        'paint-order':'stroke',stroke:'#131732','stroke-width':3,'stroke-linejoin':'round'},h.g);
      t.textContent=h.s.label;
      h.g.dataset.box=[box.x,box.y,box.w,box.h].map(function(n){return n.toFixed(1);}).join(',');
    });
    svg.setAttribute('aria-label','Rotation map for '+niceDate(d.sessions[i])+': '+heads.map(function(h){var s=h.s;return s.label+' '+quad(s.x[i],s.y[i]).toLowerCase();}).join(', '));
    svg.dataset.domain=[dom.x[0],dom.x[1],dom.y[0],dom.y[1]].map(function(n){return n.toFixed(4);}).join(',');
    if(this.hover)this.setHover(this.hover);
  }
}
customElements.define('rotation-map',RotationMap);
})();
"""
