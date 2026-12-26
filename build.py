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
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf

import rotation

# ---------- Settings you can change ----------
MIN_MARKET_CAP = 1_000_000_000      # $1B and up
MIN_PRICE = 5                       # $5 and up
MIN_DOLLAR_VOLUME = 20_000_000      # 30-day avg volume x price
MIN_STOCKS_PER_INDUSTRY = 10        # smaller industries are hidden
TOP_LEADERS = 50                    # how many stocks the "Top leaders" list shows
OUTPUT = Path("site/index.html")
CHART_DIR = "charts"                # daily price files go in site/charts/
CHART_PERIOD = "2y"                 # daily history per chart (2 years, so the 200 EMA is drawn across the view)
CHART_BATCH = 100                   # tickers per yFinance download
STATE_FILE = "state.json"           # today's industry labels, ranks and % Leading, read back tomorrow
LEADERS_FILE = "top-leaders.txt"    # Top leaders as a TradingView watchlist, for the Export button
NEAR_FILE = "near-50sma-leaders.txt"   # the "near the 50 SMA" list, same format
SMA_LEN, ATR_LEN = 50, 14           # 50-day SMA, 14-day ATR (Wilder, like TradingView)
MAX_ATR_ABOVE = 2.0                 # near list: close at most 2 ATR above the 50 SMA
ADR_LEN = 20                        # ADR% = average daily range over the last 20 days
MIN_ADR = 4.0                       # leaders below this ADR% are greyed out (still listed)
EARNINGS_DAYS = 10                  # 📅 warning when earnings are this many days away or fewer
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

# Chart themes, picked from the menu in the chart window (remembered per browser).
# "page" follows the page's light / dark mode, exactly as before.
# Every other theme sets the chart's own colours:
#   chart   - background, text, grid, border, up and down candle colours
#   candles - outline and wick colours (e.g. white candles with black outlines)
#   emas    - colours of the 9 / 21 / 50 EMA lines, in that order
#   ribbon  - fill between the 9 and 21 EMA: "up" when the 9 is above the 21, "down" below
#   ema200  - a thick 200 EMA line ({"color", "width"}), or None for none
#   volume  - volume bar colours ({"up", "down"}), or None for the chart's own
_FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif"
CHART_THEMES = {
    "page": {"label": "Match page (light / dark)", "chart": None, "candles": None,
             "emas": [m["color"] for m in CHART_MAS], "ribbon": None, "ema200": None,
             "volume": None},
    "cream": {
        "label": "Cream (TradingView style)",
        "chart": {"background": "#fff9c4", "textColor": "#131722", "gridColor": "#fff9c4",
                  "borderColor": "#b8b07a", "upColor": "#ffffff", "downColor": "#000000",
                  "fontFamily": _FONT},
        "candles": {"borderVisible": True, "borderUpColor": "#000000", "borderDownColor": "#000000",
                    "wickUpColor": "#000000", "wickDownColor": "#000000"},
        "emas": ["#f23645", "#2196a6", "#f06292"],
        "ribbon": {"up": "rgba(102,187,106,0.30)", "down": "rgba(255,152,92,0.35)"},
        "ema200": {"color": "#000000", "width": 3},
        "volume": {"up": "#3b3b3b", "down": "#a8a27a"},
    },
    "grey": {
        "label": "Grey (TradingView style)",
        "chart": {"background": "#b2b2b2", "textColor": "#131722", "gridColor": "#b2b2b2",
                  "borderColor": "#8c8c8c", "upColor": "#ffffff", "downColor": "#000000",
                  "fontFamily": _FONT},
        "candles": {"borderVisible": True, "borderUpColor": "#000000", "borderDownColor": "#000000",
                    "wickUpColor": "#000000", "wickDownColor": "#000000"},
        "emas": ["#e53935", "#1e8c9c", "#e57393"],
        "ribbon": {"up": "rgba(0,137,123,0.28)", "down": "rgba(198,90,90,0.30)"},
        "ema200": {"color": "#000000", "width": 3},
        "volume": {"up": "#1f1f1f", "down": "#e8e8e8"},
    },
    "mono": {
        "label": "Monochrome (greys)",
        "chart": {"background": "#ffffff", "textColor": "#212121", "gridColor": "#eeeeee",
                  "borderColor": "#bdbdbd", "upColor": "#ffffff", "downColor": "#424242",
                  "fontFamily": _FONT},
        "candles": {"borderVisible": True, "borderUpColor": "#212121", "borderDownColor": "#212121",
                    "wickUpColor": "#212121", "wickDownColor": "#212121"},
        "emas": ["#9e9e9e", "#616161", "#212121"],
        "ribbon": {"up": "rgba(0,0,0,0.06)", "down": "rgba(0,0,0,0.16)"},
        "ema200": {"color": "#000000", "width": 3},
        "volume": {"up": "#757575", "down": "#c4c4c4"},
    },
    "bw": {
        "label": "Black & white",
        "chart": {"background": "#000000", "textColor": "#ffffff", "gridColor": "#1a1a1a",
                  "borderColor": "#444444", "upColor": "#000000", "downColor": "#ffffff",
                  "fontFamily": _FONT},
        "candles": {"borderVisible": True, "borderUpColor": "#ffffff", "borderDownColor": "#ffffff",
                    "wickUpColor": "#ffffff", "wickDownColor": "#ffffff"},
        "emas": ["#9e9e9e", "#e0e0e0", "#ffffff"],
        "ribbon": {"up": "rgba(255,255,255,0.08)", "down": "rgba(255,255,255,0.18)"},
        "ema200": {"color": "#ffffff", "width": 3},
        "volume": {"up": "#d0d0d0", "down": "#5a5a5a"},
    },
    "midnight": {
        "label": "Midnight blue",
        "chart": {"background": "#0b1426", "textColor": "#d1d9e6", "gridColor": "#16233b",
                  "borderColor": "#2a3a57", "upColor": "#26a69a", "downColor": "#ef5350",
                  "fontFamily": _FONT},
        "candles": None,
        "emas": ["#4fc3f7", "#ffb74d", "#ba68c8"],
        "ribbon": {"up": "rgba(38,166,154,0.18)", "down": "rgba(239,83,80,0.18)"},
        "ema200": {"color": "#eceff1", "width": 3},
        "volume": None,
    },
}
DEFAULT_CHART_THEME = "page"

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


def atr(bars, length=ATR_LEN):
    """Latest Average True Range, Wilder-smoothed and seeded with a simple
    average of the first `length` true ranges - TradingView's ta.atr.
    bars are [time, open, high, low, close, volume]. None if too short."""
    if len(bars) < length:
        return None
    trs = [bars[0][2] - bars[0][3]]
    for prev, b in zip(bars, bars[1:]):
        trs.append(max(b[2] - b[3], abs(b[2] - prev[4]), abs(b[3] - prev[4])))
    a = sum(trs[:length]) / length
    for tr in trs[length:]:
        a = (a * (length - 1) + tr) / length
    return a


def adr_pct(bars, length=ADR_LEN):
    """Average daily range in %: 100 * (average of high/low over the last
    `length` days - 1). The usual TradingView "ADR%" formula. None if too short."""
    recent = [b for b in bars[-length:] if b[3] and b[3] > 0]
    if len(bars) < length or len(recent) < length:
        return None
    return 100 * (sum(b[2] / b[3] for b in recent) / length - 1)


def add_emas(stocks, charts):
    """Give each stock its 9/21/50 EMA from its Yahoo daily closes.
    Stocks with no Yahoo data or under 50 days of history are left out."""
    ranked = []
    for s in stocks:
        bars = charts.get(ticker(s["symbol"]), [])
        closes = [b[4] for b in bars]
        values = [ema(closes, n) for n in (EMA_FAST, EMA_MID, EMA_SLOW)]
        if None in values:
            continue
        s["EMA_FAST"], s["EMA_MID"], s["EMA_SLOW"] = values
        s["last_close"] = closes[-1]          # the same close the EMAs end on
        s["SMA_50"] = sum(closes[-SMA_LEN:]) / SMA_LEN
        s["ATR_14"] = atr(bars)
        # How far the close sits above the 50 SMA, counted in ATRs (negative = below)
        s["atr_above_sma"] = ((closes[-1] - s["SMA_50"]) / s["ATR_14"]) if s["ATR_14"] else None
        s["ADR"] = adr_pct(bars)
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


def near_sma_leaders(stocks, n=TOP_LEADERS, max_atr=None):
    """Like top_leaders, but only stocks whose close is no more than max_atr
    ATRs above their 50-day SMA - leaders that are not stretched.
    Call after add_emas() and summarise()."""
    max_atr = MAX_ATR_ABOVE if max_atr is None else max_atr
    leaders = [s for s in stocks if s.get("class") == LEADING and above_all_emas(s)
               and s.get("atr_above_sma") is not None and s["atr_above_sma"] <= max_atr]
    return sorted(leaders, key=perf_sort_key)[:n]


def leaders_by_industry(leaders):
    """The Top leaders grouped by industry, industries A to Z, each group
    keeping the list's own order (best one-month return first).
    Returns [(industry, [stocks])]."""
    groups = {}
    for s in leaders:
        groups.setdefault(s.get("industry") or "Other", []).append(s)
    return [(name, groups[name]) for name in sorted(groups, key=str.casefold)]


# ---------------- What changed since yesterday ----------------
def industry_labels(sections):
    """{industry name: label} for every industry on the page."""
    return {i["name"]: k for k in ORDER for i in sections[k]}


def industry_stats(sections):
    """{industry: {"rank", "leading", "group", "pos"}} for every industry on the page.
    rank: 1 = strongest overall - highest % Leading, then lowest % Lagging,
          then name (so ties always come out the same way).
    leading: % of its stocks Leading.
    group, pos: its group (Leading / Mediocre / Lagging) and its place in that
          group's list as the page shows it (1 = first card)."""
    items = [i for k in ORDER for i in sections[k]]
    items.sort(key=lambda i: (-i["pct"][LEADING], i["pct"][LAGGING], i["name"]))
    out = {i["name"]: {"rank": n, "leading": round(i["pct"][LEADING], 1)}
           for n, i in enumerate(items, 1)}
    for k in ORDER:
        for pos, i in enumerate(sections[k], 1):
            out[i["name"]].update(group=k, pos=pos)
    return out


def deltas(sections, base):
    """{industry: {"rank", "rank_change", "leading_change", "pos_change"}}.
    rank_change: places climbed overall since the baseline (+3 = up 3, -2 = down 2).
    leading_change: change in % Leading, whole numbers (+8 = 8% more Leading).
    pos_change: places climbed inside its group's list, only when it is in the
          same group as before (a group change gets the "up from" tag instead).
    Each is None when there is nothing to compare with (first day, an older
    state file, or an industry that wasn't on the page then)."""
    now = industry_stats(sections)
    old = (base or {}).get("stats") or {}
    out = {}
    for name, st in now.items():
        before = old.get(name) if isinstance(old.get(name), dict) else None
        rc = lc = pc = None
        if before and isinstance(before.get("rank"), int):
            rc = before["rank"] - st["rank"]
        if before and isinstance(before.get("leading"), (int, float)):
            lc = round(st["leading"] - before["leading"])
        if before and before.get("group") == st["group"] and isinstance(before.get("pos"), int):
            pc = before["pos"] - st["pos"]
        out[name] = {"rank": st["rank"], "rank_change": rc, "leading_change": lc, "pos_change": pc}
    return out


def baseline(prev_state, today):
    """Which earlier day to compare with. prev_state is the state.json the
    live page published last time (or None). If that was built today too
    (a re-run), compare with the day before it instead, so the arrows don't
    vanish on a second run."""
    if not prev_state or not isinstance(prev_state.get("labels"), dict):
        return None
    if prev_state.get("date") == today:
        return prev_state.get("prev")
    base = {"date": prev_state.get("date"), "labels": prev_state["labels"]}
    if isinstance(prev_state.get("stats"), dict):     # older state files don't have it
        base["stats"] = prev_state["stats"]
    if isinstance(prev_state.get("lists"), dict):
        base["lists"] = prev_state["lists"]
    return base


def list_symbols(leaders=(), near=()):
    """Which stocks were on each leader list, for tomorrow's NEW tags."""
    return {"top": [s["symbol"] for s in leaders if s.get("symbol")],
            "near": [s["symbol"] for s in near if s.get("symbol")]}


def make_state(sections, today, base, lists=None):
    state = {"date": today, "labels": industry_labels(sections),
             "stats": industry_stats(sections), "prev": base}
    if lists is not None:
        state["lists"] = lists
    return state


def new_on_list(base, key, leaders):
    """Symbols on today's list that weren't on it at the last update.
    Empty when there is no earlier list to compare with (so the first day
    after this change doesn't tag everything NEW)."""
    old = ((base or {}).get("lists") or {}).get(key)
    if not isinstance(old, list):
        return set()
    old = set(old)
    return {s["symbol"] for s in leaders if s.get("symbol") and s["symbol"] not in old}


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


def earnings_date(cal, today):
    """The next earnings date (on or after today) from yFinance's Ticker.calendar,
    which is a dict with an 'Earnings Date' list (older versions: a table)."""
    try:
        if isinstance(cal, dict):
            raw = cal.get("Earnings Date")
        elif cal is not None and hasattr(cal, "loc") and "Earnings Date" in getattr(cal, "index", []):
            raw = list(cal.loc["Earnings Date"])
        else:
            raw = None
        if raw is None:
            return None
        if not isinstance(raw, (list, tuple)):
            raw = [raw]
        days = []
        for d in raw:
            if isinstance(d, datetime):
                d = d.date()
            elif not isinstance(d, date):
                d = pd.Timestamp(d).date()
            if d >= today:
                days.append(d)
        return min(days) if days else None
    except Exception:                                     # noqa: BLE001
        return None


def reset_yahoo_session():
    """Make yFinance fetch a fresh cookie and 'crumb' (Yahoo's access key)
    on its next request. Best effort: yFinance keeps these in a private
    shared object, so if that ever changes this quietly does nothing."""
    try:
        from yfinance.data import YfData
        d = YfData()
        for name in ("_crumb", "_cookie"):
            if hasattr(d, name):
                setattr(d, name, None)
    except Exception:                                     # noqa: BLE001
        pass


def fetch_earnings(tickers, today, workers=4, pause=0.3):
    """{ticker: next earnings date} for the given tickers, from Yahoo.

    Yahoo hands out an access key ('crumb') on the first request; many
    requests at once before that can all be refused ('Invalid Crumb'). So:
    one request on its own first, then the rest a few at a time, then one
    slow retry of every ticker that got nothing, with a fresh key.
    Anything that still fails is left out - no 📅, never a failed build."""
    def one(t):
        try:
            return t, earnings_date(yf.Ticker(yahoo_symbol(t)).calendar, today)
        except Exception:                                 # noqa: BLE001
            return t, None
    tickers = sorted(set(tickers))
    if not tickers:
        return {}
    found = dict([one(tickers[0])])                       # sets up the access key
    with ThreadPoolExecutor(max_workers=workers) as pool:
        found.update(pool.map(one, tickers[1:]))
    missing = [t for t, d in found.items() if not d]
    if missing:
        reset_yahoo_session()
        for t in missing:                                 # slow retry, one at a time
            time.sleep(pause)
            found.update([one(t)])
    got = {t: d for t, d in found.items() if d}
    print(f"Yahoo earnings dates: {len(got)} of {len(tickers)} leaders "
          f"({len(missing)} retried)")
    return got


NASDAQ_EARNINGS = "https://api.nasdaq.com/api/calendar/earnings"
NASDAQ_HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                                "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
                  "Accept": "application/json, text/plain, */*",
                  "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"}


def nasdaq_earnings(today, days=None, get=None):
    """{TICKER: date} for every company Nasdaq's public earnings calendar lists
    in the next `days` days (one request per weekday). The backup for when
    Yahoo refuses. Failures are skipped."""
    days = EARNINGS_DAYS if days is None else days
    get = get or requests.get
    out, asked, failed = {}, 0, 0
    for k in range(days + 1):
        d = today + timedelta(days=k)
        if d.weekday() >= 5:
            continue
        asked += 1
        try:
            r = get(NASDAQ_EARNINGS, params={"date": d.isoformat()}, headers=NASDAQ_HEADERS, timeout=20)
            data = r.json().get("data") if r.status_code == 200 else None
            rows = data.get("rows") if isinstance(data, dict) else None
        except Exception:                                 # noqa: BLE001
            rows = None
        if not isinstance(rows, list):
            failed += 1
            continue
        for row in rows:
            sym = str((row or {}).get("symbol") or "").strip().upper().replace("/", ".")
            if sym and sym not in out:
                out[sym] = d
    print(f"Nasdaq earnings calendar: {len(out)} companies in the next {days} days "
          f"({asked - failed} of {asked} days read)")
    return out


def merge_earnings(tickers, yahoo, nasdaq):
    """Yahoo's date where it has one, otherwise Nasdaq's."""
    out = {}
    for t in set(tickers):
        d = (yahoo or {}).get(t) or (nasdaq or {}).get(t.upper())
        if d:
            out[t] = d
    return out


def earnings_soon(earnings, today, days=None):
    """{ticker: days away} for earnings within the warning window."""
    days = EARNINGS_DAYS if days is None else days
    out = {}
    for t, d in (earnings or {}).items():
        gap = (d - today).days
        if 0 <= gap <= days:
            out[t] = gap
    return out


def chart_file(t):
    """Safe file name for a ticker's price file."""
    return re.sub(r"[^A-Za-z0-9.\-]", "_", t) + ".json"


PRICE_COLS = ("Open", "High", "Low", "Close")


def bars_from_frame(frame):
    """One ticker's yFinance table -> [[time_ms, open, high, low, close, volume], ...].
    Works on whole columns at once instead of row by row: about 10x faster,
    and gives exactly the same numbers."""
    if frame is None or len(frame) == 0 or any(k not in frame.columns for k in PRICE_COLS):
        return []
    prices = frame[list(PRICE_COLS)]
    if not all(pd.api.types.is_float_dtype(t) for t in prices.dtypes):   # Yahoo sends floats; be safe
        prices = prices.apply(pd.to_numeric, errors="coerce")
    keep = prices.notna().all(axis=1).to_numpy()        # skip days with a missing price
    if not keep.any():
        return []
    rows = prices.to_numpy(dtype=float)[keep].tolist()
    if "Volume" in frame.columns:
        vols = pd.to_numeric(frame["Volume"], errors="coerce").to_numpy(dtype=float)[keep]
        vols = [0 if v != v else int(v) for v in vols.tolist()]   # v != v catches NaN
    else:
        vols = [0] * len(rows)
    times = (pd.DatetimeIndex(frame.index[keep]).as_unit("ns").asi8 // 1_000_000).tolist()
    return [[ms, round(o, 4), round(h, 4), round(lo, 4), round(c, 4), vol]
            for ms, (o, h, lo, c), vol in zip(times, rows, vols)]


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


def page_tickers(sections, leaders=(), near=()):
    return [ticker(s["symbol"]) for items in sections.values() for i in items
            for k in ORDER for s in i["stocks"][k]] + [ticker(s["symbol"]) for s in [*leaders, *near]]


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
.mopts{display:flex;align-items:center;gap:10px}
.ctheme{border:1px solid var(--line);background:var(--panel);color:var(--fg);border-radius:8px;
padding:3px 6px;font-size:13px;max-width:190px}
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
.delta{font-size:12px;font-weight:700;margin-left:5px;white-space:nowrap}
.delta.up{color:var(--cL)}.delta.down{color:var(--cG)}
.since{color:var(--muted);font-size:14px;margin-top:8px}
.leaders{columns:310px 4;column-gap:28px;margin-top:10px}
.lgroup{padding-bottom:14px}
.lrow .tl,.lrow .tr{display:flex;gap:6px;align-items:center;min-width:0;white-space:nowrap}
.lrow{flex-wrap:wrap;column-gap:8px}
.lrow .tr{gap:8px;margin-left:auto}
.lkey{color:var(--muted);font-size:12px;margin-top:6px}
.lrow .adr{color:var(--muted);font-size:12px}
.lrow.lowadr b{color:var(--muted);font-weight:500}
.tag{font-style:normal;font-size:11px;font-weight:700;letter-spacing:.02em;padding:0 4px;border-radius:6px;line-height:1.5}
.tag.new{background:var(--cL);color:var(--bg)}
.tag.earn{border:1px solid var(--cM);color:var(--cM)}
.atrx{color:var(--fg);font-size:13px;font-weight:600;white-space:nowrap}
.leaders .srow{break-inside:avoid}
.lgroup h4{break-after:avoid;margin:0 0 2px;font-size:13px;font-weight:600;color:var(--muted);
padding-bottom:4px;border-bottom:1px solid var(--line)}
@media (max-width:600px){.date{flex-wrap:wrap;gap:8px}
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


def leader_row(s, show_atr=False, new=False, earn_in=None):
    """One leader: ticker (+ NEW / 📅 tags) on the left; ADR%, ATR distance
    (near list only) and one-month return on the right."""
    p = s.get("Perf.1M")
    right = '<span class="none">1M n/a</span>' if p is None else f"<span>1M {p:+.2f}%</span>"
    a = s.get("atr_above_sma")
    if show_atr and a is not None:
        right = f'<span class="atrx" title="{a:.1f} ATR above the 50-day SMA">{a:.1f}× ATR</span>' + right
    adr = s.get("ADR")
    if adr is not None:
        right = f'<span class="adr" title="Average daily range over {ADR_LEN} days">ADR {adr:.1f}%</span>' + right
    t = ticker(s.get("symbol", "?"))
    tags = ""
    if new:
        tags += '<i class="tag new" title="Not on this list at the last update">NEW</i>'
    if earn_in is not None:
        when = "today" if earn_in == 0 else ("tomorrow" if earn_in == 1 else f"in {earn_in} days")
        tags += (f'<i class="tag earn" title="Earnings {when}">'
                 f'📅{"today" if earn_in == 0 else f"{earn_in}d"}</i>')
    low = " lowadr" if adr is not None and adr < MIN_ADR else ""
    return (f'<div class="srow lrow{low}" role="button" tabindex="0" title="Open daily chart" '
            f'data-t="{html.escape(t)}" data-f="{html.escape(chart_file(t))}">'
            f'<span class="tl"><b>{html.escape(t)}</b>{tags}</span><span class="tr">{right}</span></div>')


def leaders_watchlist(leaders):
    """The Top leaders as a TradingView watchlist file: EXCHANGE:TICKER,
    comma separated, in the same order as the page (industries A to Z, best
    first within each). Import it with TradingView's "Import list"."""
    ordered = [s for _, group in leaders_by_industry(leaders) for s in group]
    return ",".join(s["symbol"] for s in ordered if s.get("symbol")) + "\n"


def leaders_section(leaders, file_date="", near=False, new=frozenset(), soon=None):
    """Top leaders, or (near=True) the leaders within 2 ATR of their 50 SMA."""
    if not leaders:
        if near:
            return ('<div class="ihead" id="near"><h2>Leaders near the 50&nbsp;SMA&nbsp;· 0</h2></div>'
                    f'<div class="empty">No leader is within {MAX_ATR_ABOVE:g} ATR of its 50-day SMA today.</div>')
        return ""
    groups = "".join(
        f'<div class="lgroup"><h4>{html.escape(name)} · {len(group)}</h4>'
        + "".join(leader_row(s, near, s.get("symbol") in new,
                             (soon or {}).get(ticker(s.get("symbol", "")))) for s in group) + "</div>"
        for name, group in leaders_by_industry(leaders))
    file = NEAR_FILE if near else LEADERS_FILE
    stem = file.rsplit(".", 1)[0]
    name = f"{stem}-{file_date}.txt" if file_date else file
    # .tools is hidden in the Discord screenshot, so the button stays out of the picture
    export = (f'<span class="tools"><a class="export" href="{file}" '
              f'download="{html.escape(name)}" title="Download as a TradingView watchlist (use Import list in TradingView)">'
              f'⬇ Export to TradingView</a></span>')
    if near:
        head = f'<div class="ihead" id="near"><h2>Leaders near the 50&nbsp;SMA&nbsp;· {len(leaders)}</h2>'
        note = (f'Up to {TOP_LEADERS} leading stocks above the 9, 21 and 50 EMA and no more than '
                f'{MAX_ATR_ABOVE:g} ATR ({ATR_LEN}-day) above the {SMA_LEN}-day SMA '
                f'(“1.4× ATR” = how far above; negative = just below), '
                f'best one-month return · grouped by industry A–Z')
    else:
        head = f'<div class="ihead"><h2>Top leaders · {len(leaders)}</h2>'
        note = (f'The {TOP_LEADERS} leading stocks above the 9, 21 and 50 EMA '
                f'with the best one-month return · grouped by industry A–Z')
    key = (f'<div class="lkey"><i class="tag new">NEW</i> new on this list since the last update · '
           f'<i class="tag earn">📅7d</i> earnings in 7 days · ADR = average daily range ({ADR_LEN}-day); '
           f'greyed ticker = ADR under {MIN_ADR:g}%</div>')
    return (f'{head}<span class="lnote"><span class="note">{note}</span>'
            f'{export}</span></div>{key}'
            f'<div class="leaders{" near" if near else ""}">{groups}</div>')


def baseline_when(base):
    """'December 17' for the day we compare with, or 'the last update'."""
    try:
        return datetime.strptime(base["date"], "%Y-%m-%d").strftime("%B %-d")
    except (TypeError, ValueError, KeyError):
        return "the last update"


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


def delta_arrow(change, unit, what, when):
    """A small green ▲n or red ▼n. Nothing when unchanged or unknown."""
    if not change:
        return ""
    up = change > 0
    words = f"{'Up' if up else 'Down'} {abs(change)}{unit} {what} since {when}"
    return (f'<span class="delta {"up" if up else "down"}" title="{html.escape(words)}">'
            f'{"▲" if up else "▼"}{abs(change)}{unit}</span>')


def card(i, move=None, delta=None, when="the last update"):
    m = i["median_1m"]
    m_txt = "1M n/a" if m is None else f"1M {m:+.2f}%"
    d = delta or {}
    lead_arrow = delta_arrow(d.get("leading_change"), "%", "in stocks Leading", when)
    pcts = "".join(
        f'<span><span class="dot {CLS[k]}"></span>{round(i["pct"][k])}%'
        f'{lead_arrow if k == LEADING else ""}</span>' for k in ORDER)
    rank = f' · Rank #{d["rank"]}' if d.get("rank") else ""
    places = abs(d.get("pos_change") or 0)
    pos_arrow = "" if move else delta_arrow(
        d.get("pos_change"), "", f'{"place" if places == 1 else "places"} in {i.get("label", "its group")}', when)
    return (f'<details class="card"><summary>'
            f'<div class="name">{html.escape(i["name"])}{move_badge(move)}{pos_arrow}<span class="chev">▶</span></div>'
            f'<div class="meta"><span>{i["n"]} stocks{rank}</span><span>{m_txt}</span></div>'
            f'{bar(i["pct"])}<div class="pcts">{pcts}</div></summary>'
            f'{stock_lists(i)}</details>')


# Runs before the page paints, so there's no white flash in dark mode.
# A saved choice wins; otherwise follow the device's setting.
THEME_BOOT = ("(function(){var t;try{t=localStorage.getItem('theme');}catch(e){}"
              "if(t!=='dark'&&t!=='light')t=window.matchMedia&&"
              "matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light';"
              "document.documentElement.dataset.theme=t;})();")

MODAL = """<div class="modal" id="modal" aria-hidden="true"><div class="mbox" role="dialog" aria-modal="true">
<div class="mhead"><b id="mtitle"></b><span class="mopts"><label class="note" for="ctheme">Theme</label>
<select id="ctheme" class="ctheme" aria-label="Chart theme"></select><span class="note">Daily</span></span>
<button class="mclose" id="mclose" aria-label="Close chart">&times;</button></div>
<div id="chart"><div class="mstatus" id="mstatus"></div></div></div></div>"""

# Chart themes: the menu, remembering the choice, and the two drawings the chart
# library has no setting for (the 9/21 EMA ribbon and a thick 200 EMA).
THEME_JS = r"""
var TH=(function(){
var KEY='chartTheme',cur=null,layers=false;
function id(){var t;try{t=localStorage.getItem(KEY);}catch(e){}
  return Object.prototype.hasOwnProperty.call(CHART_THEMES,t)?t:DEFAULT_CHART_THEME;}
function fill(sel,changed){
  Object.keys(CHART_THEMES).forEach(function(k){var o=document.createElement('option');
    o.value=k;o.textContent=CHART_THEMES[k].label;sel.appendChild(o);});
  sel.value=id();
  sel.addEventListener('change',function(){try{localStorage.setItem(KEY,sel.value);}catch(e){}changed();});}
// Same EMA as build.py: seeded with a simple average, then smoothed.
function emaSeries(c,n){var out=new Array(c.length).fill(null);if(c.length<n)return out;
  var a=2/(n+1),e=0,i;for(i=0;i<n;i++)e+=c[i];e/=n;out[n-1]=e;
  for(i=n;i<c.length;i++){e=a*c[i]+(1-a)*e;out[i]=e;}return out;}
var memo={key:'',fast:null,mid:null,slow:null};
function series(bars){var last=bars[bars.length-1],key=bars.length+':'+last.time+':'+last.close;
  if(memo.key!==key){var c=bars.map(function(b){return b.close;});
    memo={key:key,fast:emaSeries(c,CHART_MAS[0].length),mid:emaSeries(c,CHART_MAS[1].length),slow:emaSeries(c,200)};}
  return memo;}
function frame(a,cv){var ctx=cv.getContext('2d');ctx.restore();ctx.save();ctx.setTransform(1,0,0,1,0,0);ctx.clearRect(0,0,cv.width,cv.height);
  if(!cur||!a.bars||!a.bars.length||!a.coords)return null;
  // k: canvas pixels per CSS pixel. The canvas can be wider than the plot (it runs under the
  // price axis), so clip to the plot and never stretch by the width ratio.
  var k=a.coords.dpr||window.devicePixelRatio||1,r=a.coords.visibleLogicalRange(),n=a.bars.length,
      b=a.bounds||{top:0,height:cv.height/k};
  ctx.beginPath();ctx.rect(0,b.top*k,a.coords.width*k,b.height*k);ctx.clip();
  return{ctx:ctx,k:k,from:Math.max(0,Math.floor(r.from)-1),to:Math.min(n-1,Math.ceil(r.to)+1),
    x:function(i){return a.coords.logicalToX(i)*k;},y:function(p){return a.coords.priceToY(p,a.scale,a.bounds)*k;}};}
function ribbon(a,cv){var f=frame(a,cv);if(!f||!cur.ribbon)return;var s=series(a.bars),i=f.from;
  while(i<=f.to){
    if(s.fast[i]==null||s.mid[i]==null){i++;continue;}
    var up=s.fast[i]>=s.mid[i],j=i;
    while(j+1<=f.to&&s.mid[j+1]!=null&&(s.fast[j+1]>=s.mid[j+1])===up)j++;
    var end=Math.min(j+1,f.to),ctx=f.ctx,m;ctx.beginPath();
    for(m=i;m<=end;m++){var X=f.x(m),Y=f.y(s.fast[m]);m===i?ctx.moveTo(X,Y):ctx.lineTo(X,Y);}
    for(m=end;m>=i;m--)ctx.lineTo(f.x(m),f.y(s.mid[m]));
    ctx.closePath();ctx.fillStyle=up?cur.ribbon.up:cur.ribbon.down;ctx.fill();i=j+1;}}
function ema200(a,cv){var f=frame(a,cv);if(!f||!cur.ema200)return;var s=series(a.bars),ctx=f.ctx,on=false;
  ctx.beginPath();for(var i=f.from;i<=f.to;i++){if(s.slow[i]==null)continue;
    var X=f.x(i),Y=f.y(s.slow[i]);on?ctx.lineTo(X,Y):ctx.moveTo(X,Y);on=true;}
  ctx.lineWidth=cur.ema200.width*f.k;ctx.lineJoin='round';ctx.strokeStyle=cur.ema200.color;ctx.stroke();}
function layer(V,lid,where,draw){V.registerRendererLayer({id:lid,placement:where,create:function(){var cv;
  return{mount:function(c){cv=c;},render:function(a){if(cv)try{draw(a,cv);}catch(e){}}};}});}
function use(V,isDark){
  if(!layers&&V.registerRendererLayer){layers=true;
    layer(V,'mml.ribbon','below-data',ribbon);layer(V,'mml.ema200','above-data',ema200);}
  cur=CHART_THEMES[id()];return cur;}
return{id:id,fill:fill,use:use,emaSeries:emaSeries};
})();
"""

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
  showTheme();if(chart&&TH.id()==='page'){try{chart.setTheme(next);}catch(e){}}});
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
var current=null;
TH.fill(document.getElementById('ctheme'),function(){if(current)open(current[0],current[1]);});
function close(){current=null;token++;clear();modal.classList.remove('show');modal.setAttribute('aria-hidden','true');}
function open(t,f){
  current=[t,f];var my=++token;clear();title.textContent=t;say('Loading '+t+'\\u2026');
  modal.classList.add('show');modal.setAttribute('aria-hidden','false');
  Promise.all([loadVela(),fetch(CHART_DIR+'/'+encodeURIComponent(f)).then(function(r){
      if(!r.ok)throw new Error('No chart data for '+t+' today.');return r.json();})])
  .then(function(res){
    if(my!==token)return;
    var data=res[1].map(function(b){return{time:b[0],open:b[1],high:b[2],low:b[3],close:b[4],volume:b[5]};});
    if(!data.length)throw new Error('No chart data for '+t+' today.');
    say('');var sp=TH.use(res[0],dark());
    chart=new res[0].Vela(box,{data:data,timeframe:'D',theme:sp.chart||(dark()?'dark':'light'),volume:!sp.volume});
    if(sp.volume){chart.addNativeIndicator('volume',{inputs:{upColor:sp.volume.up,downColor:sp.volume.down}});}
    if(sp.candles){try{chart.renderer.applyConfig({candles:sp.candles});}catch(e){}}
    CHART_MAS.forEach(function(ma,i){
      chart.addNativeIndicator(ma.type,{inputs:{length:ma.length,color:sp.emas[i]||ma.color}});});})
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


def render(totals, sections, date_text, leaders=(), moves=None, base=None, file_date="", rrg=None,
           near=None, new=None, soon=None):
    total = sum(totals.values()) or 1
    pct = {k: totals[k] / total * 100 for k in ORDER}
    n_ind = sum(len(v) for v in sections.values())
    tnums = "".join(
        f'<div class="tnum"><b class="c{CLS[k]}">{pct[k]:.1f}%</b>'
        f'<span>{k} ({totals[k]})</span></div>' for k in ORDER)
    options = "".join(f'<option value="{html.escape(t)}">' for t in sorted(set(page_tickers(sections, leaders, near or ()))))
    ds = deltas(sections, base)
    when = baseline_when(base)
    body = ""
    for k in ORDER:
        items = sections[k]
        cards = "".join(card(i, (moves or {}).get(i["name"]), ds.get(i["name"]), when)
                        for i in items) or '<div class="empty">None today</div>'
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
{rotation.section(rrg)}
{leaders_section(leaders, file_date, new=(new or {}).get("top", ()), soon=soon)}
{"" if near is None else leaders_section(near, file_date, near=True, new=(new or {}).get("near", ()), soon=soon)}
<footer><div>Ranked the way Martin Luk ranks stocks, by how the 9, 21 and 50 day EMAs line up.<br>
Leading: 9 EMA above 21 EMA above 50 EMA. Lagging: 9 below 21 below 50. Everything else: Mediocre.<br>
Bars show the share leading, mediocre and lagging. The largest share sets the label. Ties go to Mediocre.<br>
Click an industry to see its stocks, best one-month return first.<br>
▲ / ▼ mark industries that changed group since the last update.
▲2 / ▼2 next to a name: moved up / down 2 places within the same group.
Rank #1 is the industry with the most stocks Leading. ▲8% next to the green % means
8% more of its stocks are Leading than at the last update. Type a ticker in the search box to jump to it.<br>
Click a stock to open its daily chart (2 years of prices from Yahoo Finance) with the
<span style="color:#2962ff">9 EMA</span>, <span style="color:#f57c00">21 EMA</span> and
<span style="color:#8e24aa">50 EMA</span>.<br>
Pick a chart theme from the Theme menu in the chart window. Every theme except "Match page" also shades the gap between the 9 and 21 EMA and draws a thick 200 EMA.<br>
Leaders near the 50 SMA: the same kind of list, keeping only stocks whose close is no more than
{MAX_ATR_ABOVE:g} ATR ({ATR_LEN}-day, Wilder) above their {SMA_LEN}-day SMA, so they are not stretched. "1.4× ATR" is how far above.<br>
On both leader lists: NEW = not on that list at the last update · 📅 7d = earnings in 7 days
(Yahoo Finance, within {EARNINGS_DAYS} days) · ADR = average daily range over {ADR_LEN} days; tickers under {MIN_ADR:g}% are greyed out.<br>
1M is the median one-month return. Each stock counts equally. Small groups can be sensitive to individual stocks.</div>
<div>Source / TradingView · Charts and rotation map / Yahoo Finance, Vela by LuxAlgo</div></footer>
</div>{MODAL}
<script>var VELA_URL={json.dumps(VELA_URL)},VELA_SRI={json.dumps(VELA_SRI)},CHART_DIR={json.dumps(CHART_DIR)},CHART_MAS={json.dumps(CHART_MAS)},CHART_THEMES={json.dumps(CHART_THEMES)},DEFAULT_CHART_THEME={json.dumps(DEFAULT_CHART_THEME)};{THEME_JS}{JS}</script>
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
    near = near_sma_leaders(ranked)
    now = datetime.now(timezone.utc)
    today, date_text = now.strftime("%Y-%m-%d"), now.strftime("%B %-d, %Y")
    base = baseline(fetch_prev_state(os.environ.get("SITE_URL")), today)
    moves = changes(sections, base)
    rrg = rotation.build_data(os.environ.get("SITE_URL"), now)
    new = {"top": new_on_list(base, "top", leaders), "near": new_on_list(base, "near", near)}
    lead_tickers = [ticker(s["symbol"]) for s in [*leaders, *near]]
    earnings = merge_earnings(lead_tickers, fetch_earnings(lead_tickers, now.date()),
                              nasdaq_earnings(now.date()))
    soon = earnings_soon(earnings, now.date())
    print(f"Earnings dates for {len(earnings)} leaders; {len(soon)} within {EARNINGS_DAYS} days")
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(render(totals, sections, date_text, leaders, moves, base, today, rrg, near, new, soon),
                      encoding="utf-8")
    if rrg:
        (OUTPUT.parent / rotation.ROTATION_FILE).write_text(json.dumps(rrg, separators=(",", ":")))
    (OUTPUT.parent / LEADERS_FILE).write_text(leaders_watchlist(leaders), encoding="utf-8")
    (OUTPUT.parent / NEAR_FILE).write_text(leaders_watchlist(near), encoding="utf-8")
    print(f"{len(near)} leaders within {MAX_ATR_ABOVE:g} ATR of their 50 SMA")
    (OUTPUT.parent / STATE_FILE).write_text(json.dumps(make_state(sections, today, base, list_symbols(leaders, near))))
    print(f"Wrote {OUTPUT}: {sum(totals.values())} stocks, totals {json.dumps(totals)}")
    shown = set(page_tickers(sections, leaders, near))
    write_charts({t: b for t, b in charts.items() if t in shown}, OUTPUT.parent / CHART_DIR)
    print(f"Wrote daily charts for {len(shown)} stocks")


if __name__ == "__main__":
    main()
