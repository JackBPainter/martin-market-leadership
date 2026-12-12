"""Daily market leadership page.

Pulls US stocks from the TradingView screener, sorts each one into
Leading / Mediocre / Lagging, groups them by industry, and writes
site/index.html.

Run:  python build.py
"""
import html
import json
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

# ---------- Settings you can change ----------
MIN_MARKET_CAP = 2_000_000_000      # $2B and up
MIN_PRICE = 5                       # $5 and up
MIN_DOLLAR_VOLUME = 20_000_000      # 30-day avg volume x price
MIN_STOCKS_PER_INDUSTRY = 10        # smaller industries are hidden
OUTPUT = Path("site/index.html")
# ---------------------------------------------

SCAN_URL = "https://scanner.tradingview.com/america/scan"
COLUMNS = ["name", "close", "EMA20", "SMA50", "Perf.1M", "industry",
           "market_cap_basic", "average_volume_30d_calc"]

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
        if any(d.get(k) is None for k in ("close", "EMA20", "SMA50", "industry")):
            continue
        if (d.get("average_volume_30d_calc") or 0) * d["close"] < MIN_DOLLAR_VOLUME:
            continue
        d["symbol"] = row["s"]
        stocks.append(d)
    return stocks


def classify(close, ema20, sma50):
    """Leading = price above a rising short trend; Lagging = the mirror image."""
    if close > ema20 > sma50:
        return LEADING
    if close < ema20 < sma50:
        return LAGGING
    return MEDIOCRE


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
        s["class"] = classify(s["close"], s["EMA20"], s["SMA50"])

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


# ---------------- HTML ----------------
CSS = """
*{box-sizing:border-box}body{margin:0;background:#fff;color:#1b2a3a;
font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:28px 22px 40px}
.date{color:#5b6b7c;font-size:14px;padding-bottom:18px;border-bottom:1px solid #e3e8ee}
.hero{display:flex;flex-wrap:wrap;gap:24px;justify-content:space-between;
padding:28px 0;border-bottom:1px solid #e3e8ee}
h1{font-size:40px;margin:0}.sub{color:#5b6b7c;font-size:17px;margin-top:6px}
.totals{flex:1;min-width:280px;max-width:620px}
.tnums{display:flex;justify-content:space-between}
.tnum b{font-size:30px;display:block}.tnum span{font-size:15px}
.bar{display:flex;height:9px;border-radius:5px;overflow:hidden;margin-top:12px;background:#eef1f4}
.L{background:#0f9b7a}.M{background:#d9a94b}.G{background:#d9535f}
.cL{color:#0f8a6c}.cM{color:#9a6a08}.cG{color:#c43a48}
.ihead{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;
gap:6px;margin-top:26px}
h2{font-size:28px;margin:0}.note{color:#5b6b7c;font-size:14px}
h3{font-size:21px;margin:30px 0 0;padding-bottom:8px;border-bottom:2px solid}
.grid{display:grid;grid-template-columns:repeat(3,1fr);column-gap:44px}
.card{padding:18px 4px 14px;border-bottom:1px solid #e3e8ee}
.name{font-weight:700;font-size:17px}
.meta{display:flex;justify-content:space-between;color:#5b6b7c;font-size:13px;margin-top:4px}
.card .bar{height:8px;margin-top:10px}
.pcts{display:flex;justify-content:space-between;font-size:14px;margin-top:10px}
.dot{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:6px;vertical-align:middle}
.empty{color:#5b6b7c;padding:14px 4px}
details.card>summary{list-style:none;cursor:pointer}
details.card>summary::-webkit-details-marker{display:none}
details.card>summary:hover .name{text-decoration:underline}
.chev{float:right;color:#8a98a8;font-size:13px;transition:transform .15s}
details[open] .chev{transform:rotate(90deg)}
details.card[open]{grid-column:1/-1;background:#f7f9fb;padding-left:14px;padding-right:14px}
.stocks{display:grid;grid-template-columns:repeat(3,1fr);gap:20px;margin-top:16px}
.scol h4{margin:0 0 6px;font-size:15px;padding-bottom:4px;border-bottom:2px solid}
.srow{display:flex;justify-content:space-between;font-size:14px;padding:4px 0;
border-bottom:1px solid #e3e8ee}.srow b{font-weight:600}
.srow .none{color:#5b6b7c}
footer{margin-top:30px;padding-top:14px;border-top:1px solid #e3e8ee;color:#5b6b7c;
font-size:13px;line-height:1.7;display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap}
@media (max-width:900px){.grid{grid-template-columns:repeat(2,1fr)}}
@media (max-width:600px){.grid{grid-template-columns:1fr}.stocks{grid-template-columns:1fr}h1{font-size:30px}
.tnum b{font-size:24px}.tnum span{font-size:13px}.wrap{padding:20px 16px 30px}}
"""

CLS = {LEADING: "L", MEDIOCRE: "M", LAGGING: "G"}


def bar(pct):
    return '<div class="bar">' + "".join(
        f'<div class="{CLS[k]}" style="width:{pct[k]:.2f}%"></div>' for k in ORDER) + "</div>"


def ticker(symbol):
    """'NASDAQ:AAPL' -> 'AAPL'."""
    return symbol.split(":")[-1]


def stock_row(s):
    p = s.get("Perf.1M")
    p_txt = '<span class="none">1M n/a</span>' if p is None else f"1M {p:+.2f}%"
    return (f'<div class="srow"><b>{html.escape(ticker(s.get("symbol", "?")))}</b>'
            f'<span>{p_txt}</span></div>')


def stock_lists(i):
    """The panel that opens when an industry is clicked."""
    label = {LEADING: "Leaders", MEDIOCRE: "Mediocre", LAGGING: "Lagging"}
    cols = ""
    for k in ORDER:
        rows = "".join(stock_row(s) for s in i["stocks"][k]) or '<div class="empty">None</div>'
        cols += (f'<div class="scol"><h4 class="c{CLS[k]}">{label[k]} · {len(i["stocks"][k])}</h4>'
                 f'{rows}</div>')
    return f'<div class="stocks">{cols}</div>'


def card(i):
    m = i["median_1m"]
    m_txt = "1M n/a" if m is None else f"1M {m:+.2f}%"
    pcts = "".join(
        f'<span><span class="dot {CLS[k]}"></span>{round(i["pct"][k])}%</span>' for k in ORDER)
    return (f'<details class="card"><summary>'
            f'<div class="name">{html.escape(i["name"])}<span class="chev">▶</span></div>'
            f'<div class="meta"><span>{i["n"]} stocks</span><span>{m_txt}</span></div>'
            f'{bar(i["pct"])}<div class="pcts">{pcts}</div></summary>'
            f'{stock_lists(i)}</details>')


def render(totals, sections, date_text):
    total = sum(totals.values()) or 1
    pct = {k: totals[k] / total * 100 for k in ORDER}
    n_ind = sum(len(v) for v in sections.values())
    tnums = "".join(
        f'<div class="tnum"><b class="c{CLS[k]}">{pct[k]:.1f}%</b>'
        f'<span>{k} ({totals[k]})</span></div>' for k in ORDER)
    body = ""
    for k in ORDER:
        items = sections[k]
        cards = "".join(card(i) for i in items) or '<div class="empty">None today</div>'
        body += (f'<h3 class="c{CLS[k]}">{k} · {len(items)}</h3>'
                 f'<div class="grid">{cards}</div>')
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Market leadership · {date_text}</title><style>{CSS}</style></head>
<body><div class="wrap">
<div class="date">{date_text}</div>
<div class="hero"><div><h1>Market leadership</h1>
<div class="sub">{total} classified stocks</div></div>
<div class="totals"><div class="tnums">{tnums}</div>{bar(pct)}</div></div>
<div class="ihead"><h2>Industries · {n_ind}</h2>
<span class="note">{MIN_STOCKS_PER_INDUSTRY}+ stocks · Strongest leaders / weakest laggards</span></div>
{body}
<footer><div>Leading: price above 20 EMA, 20 EMA above 50 SMA. Lagging: the reverse. Everything else: Mediocre.<br>
Bars show the share leading, mediocre and lagging. The largest share sets the label. Ties go to Mediocre.<br>
Click an industry to see its stocks, best one-month return first.<br>
1M is the median one-month return. Each stock counts equally. Small groups can be sensitive to individual stocks.</div>
<div>Source / TradingView</div></footer>
</div></body></html>"""


def main():
    stocks = fetch_stocks()
    if len(stocks) < 100:
        sys.exit(f"Only {len(stocks)} stocks came back - something is wrong, not publishing.")
    totals, sections = summarise(stocks)
    date_text = datetime.now(timezone.utc).strftime("%B %-d, %Y")
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(render(totals, sections, date_text), encoding="utf-8")
    print(f"Wrote {OUTPUT}: {sum(totals.values())} stocks, totals {json.dumps(totals)}")


if __name__ == "__main__":
    main()
