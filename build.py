"""Daily market leadership page.

Pulls US stocks from the TradingView screener, downloads a year of daily
prices from Yahoo Finance, ranks each stock the way Martin Luk does
(9 / 21 / 50 EMA alignment) into Leading / Mediocre / Lagging, groups
them by industry, and writes site/index.html.

Run:  python build.py
"""
import html
import json
import os
import re
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests
import yfinance as yf

# ---------- Settings you can change ----------
MIN_MARKET_CAP = 2_000_000_000      # $2B and up
MIN_PRICE = 5                       # $5 and up
MIN_DOLLAR_VOLUME = 20_000_000      # 30-day avg volume x price
MIN_STOCKS_PER_INDUSTRY = 10        # smaller industries are hidden
TOP_LEADERS = 20                    # how many stocks the "Top leaders" list shows
OUTPUT = Path("site/index.html")
CHART_DIR = "charts"                # daily price files go in site/charts/
CHART_PERIOD = "1y"                 # how much daily history each chart shows
CHART_BATCH = 100                   # tickers per yFinance download
STATE_FILE = "state.json"           # today's industry labels, read back tomorrow
LEADERS_FILE = "top-leaders.txt"    # Top leaders as a TradingView watchlist, for the Export button
EMA_FAST, EMA_MID, EMA_SLOW = 9, 21, 50   # Martin Luk's three EMAs
# ---------------------------------------------

SCAN_URL = "https://scanner.tradingview.com/america/scan"
COLUMNS = ["name", "close", "Perf.1M", "industry",
           "market_cap_basic", "average_volume_30d_calc"]

# Vela chart library (LuxAlgo, Apache-2.0), pinned so it can't change under us.
VELA_URL = "https://cdn.jsdelivr.net/npm/@luxalgo/vela@0.11.2/dist/vela.global.min.js"
VELA_SRI = "sha384-nmheChB/GGQRznCsxWD9/m/EL9o59NDFriDcv3M9YjdieEEVBJbLoI0+SCz9YR3c"

# Lines drawn on every chart: the same three EMAs classify() uses.
CHART_MAS = [
    {"type": "ema", "length": EMA_FAST, "color": "#2962ff"},   # blue
    {"type": "ema", "length": EMA_MID, "color": "#f57c00"},    # orange
    {"type": "ema", "length": EMA_SLOW, "color": "#8e24aa"},   # purple
]

LEADING, MEDIOCRE, LAGGING = "Leading", "Mediocre", "Lagging"
ORDER = [LEADING, MEDIOCRE, LAGGING]


def fetch_stocks():
    """Ask TradingView's screener for every stock that passes the filters."""
    payload = {
        "filter": [
            {"left": "type", "operation": "equal", "right": "stock"},
            {"left": "subtype", "operation": "in_range", "right": ["common", "foreign-issuer"]},
            {"left": "exchange", "operation": "in_range", "right": ["NASDAQ", "NYSE", "AMEX"]},
            {"left": "is_primary", "operation": "equal", "right": True},
            {"left": "market_cap_basic", "operation": "egreater", "right": MIN_MARKET_CAP},
            {"left": "close", "operation": "egreater", "right": MIN_PRICE},
        ],
        "columns": COLUMNS,
        "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"},
        "range": [0, 5000],
    }
    r = requests.post(SCAN_URL, json=payload, timeout=60,
                      headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    return parse_response(r.json())


def parse_response(data):
    """Turn TradingView's reply into a list of dicts, dropping bad rows."""
    stocks = []
    for row in data.get("data", []):
        d = dict(zip(COLUMNS, row["d"]))
        if any(d.get(k) is None for k in ("close", "industry")):
            continue
        if (d.get("average_volume_30d_calc") or 0) * d["close"] < MIN_DOLLAR_VOLUME:
            continue
        d["symbol"] = row["s"]
        stocks.append(d)
    return stocks


def classify(ema_fast, ema_mid, ema_slow):
    """Martin Luk's EMA alignment.
    Leading:  9 EMA > 21 EMA > 50 EMA (stacked up - strongest trend)
    Lagging:  9 EMA < 21 EMA < 50 EMA (stacked down - weakest trend)
    Mediocre: anything in between."""
    if ema_fast > ema_mid > ema_slow:
        return LEADING
    if ema_fast < ema_mid < ema_slow:
        return LAGGING
    return MEDIOCRE


def ema(values, length):
    """Latest EMA value, seeded with a simple average of the first `length`
    values - the same way TradingView and the Vela chart work it out.
    Returns None if there aren't enough values."""
    if len(values) < length:
        return None
    alpha = 2 / (length + 1)
    e = sum(values[:length]) / length
    for v in values[length:]:
        e = alpha * v + (1 - alpha) * e
    return e


def add_emas(stocks, charts):
    """Give each stock its 9/21/50 EMA from its Yahoo daily closes.
    Stocks with no Yahoo data or under 50 days of history are left out."""
    ranked = []
    for s in stocks:
        closes = [b[4] for b in charts.get(ticker(s["symbol"]), [])]
        values = [ema(closes, n) for n in (EMA_FAST, EMA_MID, EMA_SLOW)]
        if None in values:
            continue
        s["EMA_FAST"], s["EMA_MID"], s["EMA_SLOW"] = values
        s["last_close"] = closes[-1]          # the same close the EMAs end on
        ranked.append(s)
    return ranked


def industry_label(counts):
    """Largest share wins. Ties go to Mediocre."""
    top = max(counts.values())
    winners = [k for k in ORDER if counts[k] == top]
    return winners[0] if len(winners) == 1 else MEDIOCRE


def perf_sort_key(s):
    """Best one-month return first; stocks with no return go last."""
    p = s.get("Perf.1M")
    return (p is None, -(p or 0), s.get("symbol", ""))


def summarise(stocks):
    for s in stocks:
        s["class"] = classify(s["EMA_FAST"], s["EMA_MID"], s["EMA_SLOW"])

    totals = {k: sum(s["class"] == k for s in stocks) for k in ORDER}

    groups = {}
    for s in stocks:
        groups.setdefault(s["industry"], []).append(s)

    industries = []
    for name, members in groups.items():
        if len(members) < MIN_STOCKS_PER_INDUSTRY:
            continue
        counts = {k: sum(m["class"] == k for m in members) for k in ORDER}
        perfs = [m["Perf.1M"] for m in members if m.get("Perf.1M") is not None]
        n = len(members)
        industries.append({
            "name": name,
            "n": n,
            "counts": counts,
            "pct": {k: counts[k] / n * 100 for k in ORDER},
            "median_1m": statistics.median(perfs) if perfs else None,
            "label": industry_label(counts),
            "stocks": {k: sorted((m for m in members if m["class"] == k),
                                 key=perf_sort_key) for k in ORDER},
        })

    sections = {}
    for k in ORDER:
        items = [i for i in industries if i["label"] == k]
        # Strongest leaders first / weakest laggards first
        items.sort(key=lambda i: (-i["pct"][k], i["name"]))
        sections[k] = items
    return totals, sections


def above_all_emas(s):
    """True when the latest close is above the 9, 21 and 50 EMA."""
    price = s.get("last_close", s.get("close"))
    if price is None:
        return False
    return all(price > s[k] for k in ("EMA_FAST", "EMA_MID", "EMA_SLOW"))


def top_leaders(stocks, n=TOP_LEADERS):
    """The best leading stocks across every industry, best one-month return
    first. Only stocks whose price is above all three of Martin's EMAs
    (9 / 21 / 50) make the list, so it can hold fewer than n on a weak day.
    Call after summarise(), which gives each stock its class."""
    leaders = [s for s in stocks if s.get("class") == LEADING and above_all_emas(s)]
    return sorted(leaders, key=perf_sort_key)[:n]


# ---------------- What changed since yesterday ----------------
def industry_labels(sections):
    """{industry name: label} for every industry on the page."""
    return {i["name"]: k for k in ORDER for i in sections[k]}


def baseline(prev_state, today):
    """Which earlier day to compare with. prev_state is the state.json the
    live page published last time (or None). If that was built today too
    (a re-run), compare with the day before it instead, so the arrows don't
    vanish on a second run."""
    if not prev_state or not isinstance(prev_state.get("labels"), dict):
        return None
    if prev_state.get("date") == today:
        return prev_state.get("prev")
    return {"date": prev_state.get("date"), "labels": prev_state["labels"]}


def make_state(sections, today, base):
    return {"date": today, "labels": industry_labels(sections), "prev": base}


def changes(sections, base):
    """{industry name: (direction, old label)} for industries whose label
    moved since the baseline day. direction is 'up', 'down' or 'new'."""
    if not base:
        return {}
    old = base.get("labels") or {}
    out = {}
    for name, label in industry_labels(sections).items():
        before = old.get(name)
        if before not in ORDER:
            out[name] = ("new", None)
        elif before != label:
            up = ORDER.index(label) < ORDER.index(before)
            out[name] = ("up" if up else "down", before)
    return out


def fetch_prev_state(site_url):
    """Download the state.json the live page published last time.
    Any problem just means no arrows today - the page still publishes."""
    if not site_url:
        return None
    try:
        r = requests.get(site_url.rstrip("/") + "/" + STATE_FILE, timeout=30)
        if r.status_code != 200:
            print(f"No earlier state to compare with (HTTP {r.status_code})")
            return None
        data = r.json()
        return data if isinstance(data, dict) else None
    except Exception as e:                                # noqa: BLE001
        print(f"Could not read earlier state: {e}")
        return None


# ---------------- Daily chart data (yFinance) ----------------
def ticker(symbol):
    """'NASDAQ:AAPL' -> 'AAPL'."""
    return symbol.split(":")[-1]


def yahoo_symbol(t):
    """TradingView writes share classes as BRK.B, Yahoo as BRK-B."""
    return t.replace(".", "-")


def chart_file(t):
    """Safe file name for a ticker's price file."""
    return re.sub(r"[^A-Za-z0-9.\-]", "_", t) + ".json"


def bars_from_frame(frame):
    """One ticker's yFinance table -> [[time_ms, open, high, low, close, volume], ...]."""
    bars = []
    for ts, r in frame.iterrows():
        vals = [r.get(k) for k in ("Open", "High", "Low", "Close")]
        if any(v is None or v != v for v in vals):      # v != v catches NaN
            continue
        vol = r.get("Volume")
        vol = 0 if vol is None or vol != vol else int(vol)
        ms = int(ts.timestamp() * 1000)
        bars.append([ms] + [round(float(v), 4) for v in vals] + [vol])
    return bars


def pick(df, ysym):
    """Pull one ticker's columns out of a multi-ticker yFinance download."""
    if getattr(df.columns, "nlevels", 1) < 2:
        return df
    for level in (0, 1):
        if ysym in df.columns.get_level_values(level):
            return df.xs(ysym, axis=1, level=level)
    return None


def fetch_charts(tickers):
    """Download daily bars for every ticker. Returns {ticker: bars}.
    A failed batch or ticker is skipped - the page still publishes."""
    out = {}
    tickers = sorted(set(tickers))
    for start in range(0, len(tickers), CHART_BATCH):
        batch = tickers[start:start + CHART_BATCH]
        ysyms = [yahoo_symbol(t) for t in batch]
        try:
            df = yf.download(ysyms, period=CHART_PERIOD, interval="1d", group_by="ticker",
                             auto_adjust=False, threads=True, progress=False)
        except Exception as e:                            # noqa: BLE001
            print(f"yFinance batch {start // CHART_BATCH + 1} failed: {e}")
            continue
        if df is None or df.empty:
            continue
        for t, ysym in zip(batch, ysyms):
            frame = pick(df, ysym)
            if frame is None:
                continue
            bars = bars_from_frame(frame)
            if bars:
                out[t] = bars
    return out


def write_charts(charts, folder):
    folder.mkdir(parents=True, exist_ok=True)
    for t, bars in charts.items():
        (folder / chart_file(t)).write_text(json.dumps(bars, separators=(",", ":")))


def page_tickers(sections, leaders=()):
    return [ticker(s["symbol"]) for items in sections.values() for i in items
            for k in ORDER for s in i["stocks"][k]] + [ticker(s["symbol"]) for s in leaders]


# ---------------- HTML ----------------
CSS = """
:root{--bg:#fff;--fg:#1b2a3a;--muted:#5b6b7c;--line:#e3e8ee;--track:#eef1f4;--panel:#f7f9fb;
--hover:#e9eef4;--cL:#0f8a6c;--cM:#9a6a08;--cG:#c43a48;color-scheme:light}
[data-theme=dark]{--bg:#0f1419;--fg:#e6edf3;--muted:#9aa7b4;--line:#2a333d;--track:#222b35;
--panel:#161d25;--hover:#222c37;--cL:#34c99f;--cM:#e2b75c;--cG:#f27a84;color-scheme:dark}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:28px 22px 40px}
.date{display:flex;justify-content:space-between;align-items:center;color:var(--muted);font-size:14px;padding-bottom:18px;border-bottom:1px solid var(--line)}
.hero{display:flex;flex-wrap:wrap;gap:24px;justify-content:space-between;
padding:28px 0;border-bottom:1px solid var(--line)}
h1{font-size:40px;margin:0}.sub{color:var(--muted);font-size:17px;margin-top:6px}
.totals{flex:1;min-width:280px;max-width:620px}
.tnums{display:flex;justify-content:space-between}
.tnum b{font-size:30px;display:block}.tnum span{font-size:15px}
.bar{display:flex;height:9px;border-radius:5px;overflow:hidden;margin-top:12px;background:var(--track)}
.L{background:#0f9b7a}.M{background:#d9a94b}.G{background:#d9535f}
.cL{color:var(--cL)}.cM{color:var(--cM)}.cG{color:var(--cG)}
.ihead{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;
gap:6px;margin-top:26px}
h2{font-size:28px;margin:0}.note{color:var(--muted);font-size:14px}
h3{font-size:21px;margin:30px 0 0;padding-bottom:8px;border-bottom:2px solid}
.grid{display:grid;grid-template-columns:repeat(3,1fr);column-gap:44px}
.card{padding:18px 4px 14px;border-bottom:1px solid var(--line)}
.name{font-weight:700;font-size:17px}
.meta{display:flex;justify-content:space-between;color:var(--muted);font-size:13px;margin-top:4px}
.card .bar{height:8px;margin-top:10px}
.pcts{display:flex;justify-content:space-between;font-size:14px;margin-top:10px}
.dot{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:6px;vertical-align:middle}
.empty{color:var(--muted);padding:14px 4px}
details.card>summary{list-style:none;cursor:pointer}
details.card>summary::-webkit-details-marker{display:none}
details.card>summary:hover .name{text-decoration:underline}
.chev{float:right;color:#8a98a8;font-size:13px;transition:transform .15s}
details[open] .chev{transform:rotate(90deg)}
details.card[open]{grid-column:1/-1;background:var(--panel);padding-left:14px;padding-right:14px}
.stocks{display:grid;grid-template-columns:repeat(3,1fr);gap:20px;margin-top:16px}
.scol h4{margin:0 0 6px;font-size:15px;padding-bottom:4px;border-bottom:2px solid}
.srow{display:flex;justify-content:space-between;font-size:14px;padding:4px 0;
border-bottom:1px solid var(--line)}.srow b{font-weight:600}
.srow .none{color:var(--muted)}
.srow[data-t]{cursor:pointer}.srow[data-t]:hover,.srow[data-t]:focus{background:var(--hover);outline:none}
.modal{position:fixed;inset:0;background:rgba(15,25,35,.55);display:none;align-items:center;
justify-content:center;z-index:50;padding:20px}.modal.show{display:flex}
.mbox{background:var(--bg);border-radius:10px;width:min(1100px,100%);height:min(680px,100%);
border:1px solid var(--line);display:flex;flex-direction:column;overflow:hidden;box-shadow:0 10px 40px rgba(0,0,0,.3)}
.mhead{display:flex;justify-content:space-between;align-items:center;padding:10px 16px;
border-bottom:1px solid var(--line)}.mhead b{font-size:18px}
.mclose{border:0;background:none;font-size:26px;line-height:1;cursor:pointer;color:var(--muted)}
#chart{flex:1;position:relative;min-height:0}
.mstatus{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;
color:var(--muted);font-size:15px;text-align:center;padding:20px}
@media (max-width:600px){.modal{padding:0}.mbox{border-radius:0;height:100%}}
footer{margin-top:30px;padding-top:14px;border-top:1px solid var(--line);color:var(--muted);
font-size:13px;line-height:1.7;display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap}
@media (max-width:900px){.grid{grid-template-columns:repeat(2,1fr)}}
@media (max-width:600px){.grid{grid-template-columns:1fr}.stocks{grid-template-columns:1fr}h1{font-size:30px}
.tnum b{font-size:24px}.tnum span{font-size:13px}.wrap{padding:20px 16px 30px}}
.tools{display:flex;gap:10px;align-items:center}
.search{display:flex;gap:6px;align-items:center}
.search input{border:1px solid var(--line);background:var(--bg);color:var(--fg);border-radius:16px;
padding:4px 12px;font-size:13px;width:150px}
.smsg{font-size:13px;color:var(--muted)}
.srow.hit{animation:hit 2.4s ease-out}
@keyframes hit{0%,40%{background:#ffd54a66}100%{background:transparent}}
.move{font-size:12px;font-weight:600;margin-left:8px;white-space:nowrap}
.move.up{color:var(--cL)}.move.down{color:var(--cG)}.move.new{color:var(--muted)}
.since{color:var(--muted);font-size:14px;margin-top:8px}
.leaders{display:grid;grid-template-columns:repeat(4,1fr);column-gap:28px;margin-top:10px}
.leaders .srow span.ind{color:var(--muted);font-size:12px;flex:1;margin:0 8px;
overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
@media (max-width:900px){.leaders{grid-template-columns:repeat(2,1fr)}}
@media (max-width:600px){.leaders{grid-template-columns:1fr}.date{flex-wrap:wrap;gap:8px}
.search input{width:120px}}
.lnote{display:flex;align-items:center;gap:14px;flex-wrap:wrap}
.export{border:1px solid var(--line);background:var(--panel);color:var(--fg);border-radius:16px;
padding:4px 12px;font-size:13px;text-decoration:none;white-space:nowrap}.export:hover{background:var(--hover)}
.theme{border:1px solid var(--line);background:var(--panel);color:var(--fg);border-radius:16px;
padding:4px 12px;font-size:13px;cursor:pointer}.theme:hover{background:var(--hover)}
"""

CLS = {LEADING: "L", MEDIOCRE: "M", LAGGING: "G"}


def bar(pct):
    return '<div class="bar">' + "".join(
        f'<div class="{CLS[k]}" style="width:{pct[k]:.2f}%"></div>' for k in ORDER) + "</div>"


def stock_row(s):
    p = s.get("Perf.1M")
    p_txt = '<span class="none">1M n/a</span>' if p is None else f"1M {p:+.2f}%"
    t = ticker(s.get("symbol", "?"))
    return (f'<div class="srow" role="button" tabindex="0" title="Open daily chart" '
            f'data-t="{html.escape(t)}" data-f="{html.escape(chart_file(t))}">'
            f'<b>{html.escape(t)}</b><span>{p_txt}</span></div>')


def stock_lists(i):
    """The panel that opens when an industry is clicked."""
    label = {LEADING: "Leaders", MEDIOCRE: "Mediocre", LAGGING: "Lagging"}
    cols = ""
    for k in ORDER:
        rows = "".join(stock_row(s) for s in i["stocks"][k]) or '<div class="empty">None</div>'
        cols += (f'<div class="scol"><h4 class="c{CLS[k]}">{label[k]} · {len(i["stocks"][k])}</h4>'
                 f'{rows}</div>')
    return f'<div class="stocks">{cols}</div>'


MOVE_TEXT = {"up": "▲ up from {}", "down": "▼ down from {}", "new": "New"}


def move_badge(move):
    if not move:
        return ""
    direction, before = move
    text = MOVE_TEXT[direction].format(before)
    return f'<span class="move {direction}" title="Changed since the last update">{html.escape(text)}</span>'


def leader_row(s):
    p = s.get("Perf.1M")
    p_txt = '<span class="none">1M n/a</span>' if p is None else f"1M {p:+.2f}%"
    t = ticker(s.get("symbol", "?"))
    return (f'<div class="srow" role="button" tabindex="0" title="Open daily chart" '
            f'data-t="{html.escape(t)}" data-f="{html.escape(chart_file(t))}">'
            f'<b>{html.escape(t)}</b><span class="ind">{html.escape(s.get("industry", ""))}</span>'
            f'<span>{p_txt}</span></div>')


def leaders_watchlist(leaders):
    """The Top leaders as a TradingView watchlist file: EXCHANGE:TICKER,
    comma separated, best first. Import it with TradingView's "Import list"."""
    return ",".join(s["symbol"] for s in leaders if s.get("symbol")) + "\n"


def leaders_section(leaders, file_date=""):
    if not leaders:
        return ""
    rows = "".join(leader_row(s) for s in leaders)
    name = f"top-leaders-{file_date}.txt" if file_date else LEADERS_FILE
    # .tools is hidden in the Discord screenshot, so the button stays out of the picture
    export = (f'<span class="tools"><a class="export" href="{LEADERS_FILE}" '
              f'download="{html.escape(name)}" title="Download as a TradingView watchlist (use Import list in TradingView)">'
              f'⬇ Export to TradingView</a></span>')
    return (f'<div class="ihead"><h2>Top leaders · {len(leaders)}</h2>'
            f'<span class="lnote"><span class="note">Leading stocks above the 9, 21 and 50 EMA · best one-month return first</span>'
            f'{export}</span></div>'
            f'<div class="leaders">{rows}</div>')


def since_line(moves, base):
    """One sentence under the industries heading about what changed."""
    if not base or not base.get("date"):
        return '<div class="since">No earlier day to compare with yet. Arrows start from the next update.</div>'
    try:
        when = datetime.strptime(base["date"], "%Y-%m-%d").strftime("%B %-d")
    except (TypeError, ValueError):
        when = "the last update"
    up = sum(d == "up" for d, _ in moves.values())
    down = sum(d == "down" for d, _ in moves.values())
    if not up and not down:
        return f'<div class="since">No industry changed group since {html.escape(when)}.</div>'
    return (f'<div class="since">Since {html.escape(when)}: '
            f'<span class="cL">{up} moved up</span>, <span class="cG">{down} moved down</span>.</div>')


def card(i, move=None):
    m = i["median_1m"]
    m_txt = "1M n/a" if m is None else f"1M {m:+.2f}%"
    pcts = "".join(
        f'<span><span class="dot {CLS[k]}"></span>{round(i["pct"][k])}%</span>' for k in ORDER)
    return (f'<details class="card"><summary>'
            f'<div class="name">{html.escape(i["name"])}{move_badge(move)}<span class="chev">▶</span></div>'
            f'<div class="meta"><span>{i["n"]} stocks</span><span>{m_txt}</span></div>'
            f'{bar(i["pct"])}<div class="pcts">{pcts}</div></summary>'
            f'{stock_lists(i)}</details>')


# Runs before the page paints, so there's no white flash in dark mode.
# A saved choice wins; otherwise follow the device's setting.
THEME_BOOT = ("(function(){var t;try{t=localStorage.getItem('theme');}catch(e){}"
              "if(t!=='dark'&&t!=='light')t=window.matchMedia&&"
              "matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light';"
              "document.documentElement.dataset.theme=t;})();")

MODAL = """<div class="modal" id="modal" aria-hidden="true"><div class="mbox" role="dialog" aria-modal="true">
<div class="mhead"><b id="mtitle"></b><span class="note">Daily</span>
<button class="mclose" id="mclose" aria-label="Close chart">&times;</button></div>
<div id="chart"><div class="mstatus" id="mstatus"></div></div></div></div>"""

JS = """
(function(){
var modal=document.getElementById('modal'),box=document.getElementById('chart'),
    status=document.getElementById('mstatus'),title=document.getElementById('mtitle'),
    chart=null,loading=null,token=0;
function dark(){return document.documentElement.dataset.theme==='dark';}
var btn=document.getElementById('theme');
function showTheme(){btn.textContent=dark()?'\\u2600\\ufe0f Light':'\\ud83c\\udf19 Dark';
  btn.setAttribute('aria-label',dark()?'Switch to light mode':'Switch to dark mode');}
showTheme();
btn.addEventListener('click',function(){
  var next=dark()?'light':'dark';document.documentElement.dataset.theme=next;
  try{localStorage.setItem('theme',next);}catch(e){}
  showTheme();if(chart){try{chart.setTheme(next);}catch(e){}}});
function say(t){status.textContent=t;status.style.display=t?'flex':'none';}
function loadVela(){
  if(window.Vela&&window.Vela.Vela)return Promise.resolve(window.Vela);
  if(!loading)loading=new Promise(function(ok,bad){
    var s=document.createElement('script');s.src=VELA_URL;s.integrity=VELA_SRI;s.crossOrigin='anonymous';
    s.onload=function(){ok(window.Vela);};
    s.onerror=function(){loading=null;bad(new Error('Could not load the chart library.'));};
    document.head.appendChild(s);});
  return loading;}
function clear(){if(chart){try{chart.destroy();}catch(e){}chart=null;}
  Array.prototype.slice.call(box.children).forEach(function(c){if(c!==status)box.removeChild(c);});}
function close(){token++;clear();modal.classList.remove('show');modal.setAttribute('aria-hidden','true');}
function open(t,f){
  var my=++token;clear();title.textContent=t;say('Loading '+t+'\\u2026');
  modal.classList.add('show');modal.setAttribute('aria-hidden','false');
  Promise.all([loadVela(),fetch(CHART_DIR+'/'+encodeURIComponent(f)).then(function(r){
      if(!r.ok)throw new Error('No chart data for '+t+' today.');return r.json();})])
  .then(function(res){
    if(my!==token)return;
    var data=res[1].map(function(b){return{time:b[0],open:b[1],high:b[2],low:b[3],close:b[4],volume:b[5]};});
    if(!data.length)throw new Error('No chart data for '+t+' today.');
    say('');chart=new res[0].Vela(box,{data:data,timeframe:'D',theme:dark()?'dark':'light'});
    CHART_MAS.forEach(function(ma){
      chart.addNativeIndicator(ma.type,{inputs:{length:ma.length,color:ma.color}});});})
  .catch(function(e){if(my===token)say(e.message);});}
document.addEventListener('click',function(e){
  var row=e.target.closest('.srow[data-t]');if(row){open(row.dataset.t,row.dataset.f);return;}
  if(e.target===modal||e.target.closest('#mclose'))close();});
var form=document.getElementById('search'),q=document.getElementById('q'),
    smsg=document.getElementById('smsg');
form.addEventListener('submit',function(e){
  e.preventDefault();var t=q.value.trim().toUpperCase().replace(/^[A-Z]+:/,'');smsg.textContent='';
  if(!t)return;
  var row=document.querySelector('details.card .srow[data-t="'+(window.CSS&&CSS.escape?CSS.escape(t):t)+'"]');
  if(!row){smsg.textContent=t+' is not on today\\u2019s page';return;}
  var card=row.closest('details.card');if(card)card.open=true;
  row.classList.remove('hit');void row.offsetWidth;row.classList.add('hit');
  row.scrollIntoView({block:'center'});q.value='';open(row.dataset.t,row.dataset.f);});
document.addEventListener('keydown',function(e){
  if(e.key==='Escape'&&modal.classList.contains('show'))close();
  var row=e.target.closest&&e.target.closest('.srow[data-t]');
  if(row&&(e.key==='Enter'||e.key===' ')){e.preventDefault();open(row.dataset.t,row.dataset.f);}});
})();
"""


def render(totals, sections, date_text, leaders=(), moves=None, base=None, file_date=""):
    total = sum(totals.values()) or 1
    pct = {k: totals[k] / total * 100 for k in ORDER}
    n_ind = sum(len(v) for v in sections.values())
    tnums = "".join(
        f'<div class="tnum"><b class="c{CLS[k]}">{pct[k]:.1f}%</b>'
        f'<span>{k} ({totals[k]})</span></div>' for k in ORDER)
    options = "".join(f'<option value="{html.escape(t)}">' for t in sorted(set(page_tickers(sections))))
    body = ""
    for k in ORDER:
        items = sections[k]
        cards = "".join(card(i, (moves or {}).get(i["name"])) for i in items) or '<div class="empty">None today</div>'
        body += (f'<h3 class="c{CLS[k]}">{k} · {len(items)}</h3>'
                 f'<div class="grid">{cards}</div>')
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Market leadership · {date_text}</title>
<script>{THEME_BOOT}</script><style>{CSS}</style></head>
<body><div class="wrap">
<div class="date"><span>{date_text}</span><div class="tools">
<form class="search" id="search" role="search"><input id="q" list="tickers" placeholder="Find a ticker" aria-label="Find a ticker" autocomplete="off" spellcheck="false">
<span class="smsg" id="smsg" aria-live="polite"></span></form>
<button class="theme" id="theme" type="button"></button></div></div>
<datalist id="tickers">{options}</datalist>
<div class="hero"><div><h1>Market leadership</h1>
<div class="sub">{total} classified stocks</div></div>
<div class="totals"><div class="tnums">{tnums}</div>{bar(pct)}</div></div>
<div class="ihead"><h2>Industries · {n_ind}</h2>
<span class="note">{MIN_STOCKS_PER_INDUSTRY}+ stocks · Strongest leaders / weakest laggards</span></div>
{since_line(moves or dict(), base)}
{body}
{leaders_section(leaders, file_date)}
<footer><div>Ranked the way Martin Luk ranks stocks, by how the 9, 21 and 50 day EMAs line up.<br>
Leading: 9 EMA above 21 EMA above 50 EMA. Lagging: 9 below 21 below 50. Everything else: Mediocre.<br>
Bars show the share leading, mediocre and lagging. The largest share sets the label. Ties go to Mediocre.<br>
Click an industry to see its stocks, best one-month return first.<br>
▲ / ▼ mark industries that changed group since the last update. Type a ticker in the search box to jump to it.<br>
Click a stock to open its daily chart (1 year of prices from Yahoo Finance) with the
<span style="color:#2962ff">9 EMA</span>, <span style="color:#f57c00">21 EMA</span> and
<span style="color:#8e24aa">50 EMA</span>.<br>
1M is the median one-month return. Each stock counts equally. Small groups can be sensitive to individual stocks.</div>
<div>Source / TradingView · Charts / Yahoo Finance, Vela by LuxAlgo</div></footer>
</div>{MODAL}
<script>var VELA_URL={json.dumps(VELA_URL)},VELA_SRI={json.dumps(VELA_SRI)},CHART_DIR={json.dumps(CHART_DIR)},CHART_MAS={json.dumps(CHART_MAS)};{JS}</script>
</body></html>"""


def main():
    stocks = fetch_stocks()
    if len(stocks) < 100:
        sys.exit(f"Only {len(stocks)} stocks came back - something is wrong, not publishing.")
    # The ranking needs each stock's EMAs, so Yahoo prices come first.
    charts = fetch_charts([ticker(s["symbol"]) for s in stocks])
    ranked = add_emas(stocks, charts)
    print(f"Yahoo prices for {len(charts)} of {len(stocks)} stocks; {len(ranked)} have 50+ days")
    if len(ranked) < 100:
        sys.exit(f"Only {len(ranked)} stocks could be ranked - Yahoo may be down, not publishing.")
    totals, sections = summarise(ranked)
    leaders = top_leaders(ranked)
    now = datetime.now(timezone.utc)
    today, date_text = now.strftime("%Y-%m-%d"), now.strftime("%B %-d, %Y")
    base = baseline(fetch_prev_state(os.environ.get("SITE_URL")), today)
    moves = changes(sections, base)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(render(totals, sections, date_text, leaders, moves, base, today), encoding="utf-8")
    (OUTPUT.parent / LEADERS_FILE).write_text(leaders_watchlist(leaders), encoding="utf-8")
    (OUTPUT.parent / STATE_FILE).write_text(json.dumps(make_state(sections, today, base)))
    print(f"Wrote {OUTPUT}: {sum(totals.values())} stocks, totals {json.dumps(totals)}")
    shown = set(page_tickers(sections, leaders))
    write_charts({t: b for t, b in charts.items() if t in shown}, OUTPUT.parent / CHART_DIR)
    print(f"Wrote daily charts for {len(shown)} stocks")


if __name__ == "__main__":
    main()
