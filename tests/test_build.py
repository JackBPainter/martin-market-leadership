import json
import random
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build  # noqa: E402
from build import LEADING, MEDIOCRE, LAGGING  # noqa: E402


# ---------- fake Yahoo Finance (tests never touch the internet) ----------
def fake_frame(tickers, days=5, missing=()):
    """Looks like yf.download(..., group_by='ticker'): columns are (ticker, field)."""
    idx = pd.date_range("2026-12-01", periods=days, freq="D")
    cols, data = [], {}
    for t in tickers:
        if t in missing:
            continue
        for f, base in (("Open", 10), ("High", 12), ("Low", 9), ("Close", 11),
                        ("Adj Close", 11), ("Volume", 1000)):
            cols.append((t, f))
            data[(t, f)] = [base + i for i in range(days)]
    return pd.DataFrame(data, index=idx, columns=pd.MultiIndex.from_tuples(cols))


def trend_frame(tickers, shape_of, days=120):
    """Fake Yahoo download with a price path per ticker:
    'up' climbs, 'down' falls, 'chop' rose then fell (EMAs tangled)."""
    idx = pd.bdate_range(end="2026-12-11", periods=days)
    data = {}
    for t in tickers:
        shape = shape_of(t)
        if shape == "up":
            close = [50 + i for i in range(days)]
        elif shape == "down":
            close = [200 - i for i in range(days)]
        else:   # up for most of the year, then a sharp short drop
            close = [50 + i for i in range(days - 8)] + [150 - 8 * i for i in range(8)]
        data[(t, "Open")] = close
        data[(t, "High")] = [c + 1 for c in close]
        data[(t, "Low")] = [c - 1 for c in close]
        data[(t, "Close")] = close
        data[(t, "Volume")] = [1000] * days
    return pd.DataFrame(data, index=idx)


@pytest.fixture(autouse=True)
def fake_yahoo(monkeypatch):
    calls = []

    def download(tickers, **kw):
        calls.append(list(tickers))
        return fake_frame(tickers)

    monkeypatch.setattr(build.yf, "download", download)
    return calls


# ---------- classify (Martin Luk: 9 / 21 / 50 EMA alignment) ----------
def test_leading_when_emas_stacked_up():
    assert build.classify(110, 105, 100) == LEADING      # 9 > 21 > 50


def test_lagging_when_emas_stacked_down():
    assert build.classify(90, 95, 100) == LAGGING        # 9 < 21 < 50


@pytest.mark.parametrize("e9,e21,e50", [
    (104, 105, 100),   # 9 dipped under 21 in an uptrend
    (106, 95, 100),    # 9 bounced above 21 in a downtrend
    (100, 100, 100),   # flat
    (105, 110, 100),   # 21 above both: not stacked
])
def test_mixed_alignment_is_mediocre(e9, e21, e50):
    assert build.classify(e9, e21, e50) == MEDIOCRE


def test_uses_martins_ema_lengths():
    assert (build.EMA_FAST, build.EMA_MID, build.EMA_SLOW) == (9, 21, 50)


# ---------- EMA maths ----------
def test_ema_seeds_with_simple_average_then_smooths():
    assert build.ema([1, 2, 3], 3) == 2                  # just the seed
    # seed 2, then 2/(3+1)=0.5 weight on the new value: 0.5*6 + 0.5*2 = 4
    assert build.ema([1, 2, 3, 6], 3) == 4
    assert build.ema([1, 2], 3) is None                  # not enough history


def test_ema_matches_pandas_after_warm_up():
    vals = [100 + ((i * 37) % 23) - i * 0.1 for i in range(300)]
    ours = build.ema(vals, 21)
    seed = pd.Series([sum(vals[:21]) / 21] + vals[21:])  # same seeding
    theirs = seed.ewm(span=21, adjust=False).mean().iloc[-1]
    assert abs(ours - theirs) < 1e-9


def test_add_emas_ranks_from_yahoo_closes_and_skips_short_history():
    up = [[0, 0, 0, 0, 50 + i, 0] for i in range(100)]
    short = up[:40]                                       # under 50 days
    stocks = [{"symbol": "NYSE:UP"}, {"symbol": "NYSE:NEW"}, {"symbol": "NYSE:NONE"}]
    ranked = build.add_emas(stocks, {"UP": up, "NEW": short})
    assert [s["symbol"] for s in ranked] == ["NYSE:UP"]
    s = ranked[0]
    assert s["EMA_FAST"] > s["EMA_MID"] > s["EMA_SLOW"]  # steady climb = stacked up


# ---------- industry label ----------
def test_largest_share_wins():
    assert build.industry_label({LEADING: 6, MEDIOCRE: 3, LAGGING: 1}) == LEADING
    assert build.industry_label({LEADING: 0, MEDIOCRE: 1, LAGGING: 12}) == LAGGING


def test_ties_go_to_mediocre():
    assert build.industry_label({LEADING: 5, MEDIOCRE: 2, LAGGING: 5}) == MEDIOCRE
    assert build.industry_label({LEADING: 4, MEDIOCRE: 4, LAGGING: 2}) == MEDIOCRE


# ---------- parse_response ----------
def row(sym, close, perf, ind, vol=1_000_000):
    return {"s": sym, "d": [sym, close, perf, ind, 5e9, vol]}


def test_parse_drops_missing_values_and_thin_volume():
    data = {"data": [
        row("A", 50, 2.0, "Tech"),
        row("B", None, 2.0, "Tech"),                 # missing price
        row("C", 50, 2.0, None),                     # missing industry
        row("D", 10, 1.0, "Tech", vol=100),          # $1k dollar volume
    ]}
    out = build.parse_response(data)
    assert [s["symbol"] for s in out] == ["A"]


# ---------- summarise ----------
def make(ind, cls, perf=0.0):
    f, m, s = {LEADING: (110, 105, 100), LAGGING: (90, 95, 100), MEDIOCRE: (104, 105, 100)}[cls]
    return {"symbol": "X", "close": f + 1, "EMA_FAST": f, "EMA_MID": m, "EMA_SLOW": s,
            "Perf.1M": perf, "industry": ind}


def test_summarise_totals_sections_and_median():
    stocks = (
        [make("Restaurants", LEADING, p) for p in [1, 2, 3, 4, 5, 6]] +
        [make("Restaurants", MEDIOCRE, 10)] * 3 +
        [make("Restaurants", LAGGING, -10)] +
        [make("Banks", LAGGING, -5)] * 11 +
        [make("Tiny", LEADING)] * 9                      # under 10 stocks: hidden
    )
    totals, sections = build.summarise(stocks)
    assert totals == {LEADING: 15, MEDIOCRE: 3, LAGGING: 12}
    assert [i["name"] for i in sections[LEADING]] == ["Restaurants"]
    assert [i["name"] for i in sections[LAGGING]] == ["Banks"]
    assert sections[MEDIOCRE] == []
    r = sections[LEADING][0]
    assert r["n"] == 10 and r["pct"][LEADING] == 60
    assert r["median_1m"] == 4.5     # median of 1..6,10,10,10,-10


def test_sections_sorted_strongest_first():
    stocks = ([make("A", LEADING)] * 6 + [make("A", LAGGING)] * 4 +
              [make("B", LEADING)] * 9 + [make("B", LAGGING)] * 1)
    _, sections = build.summarise(stocks)
    assert [i["name"] for i in sections[LEADING]] == ["B", "A"]


# ---------- render ----------
def test_render_contains_key_parts_and_escapes_names():
    stocks = [make("R&D <Labs>", LEADING, 2.0)] * 10
    totals, sections = build.summarise(stocks)
    page = build.render(totals, sections, "December 11, 2026")
    assert "Market leadership" in page
    assert "10 classified stocks" in page
    assert "R&amp;D &lt;Labs&gt;" in page
    assert "1M +2.00%" in page
    assert "None today" in page        # empty mediocre/lagging sections


# ---------- whole run with a fake TradingView ----------
def test_main_end_to_end(tmp_path, monkeypatch):
    random.seed(1)
    inds = ["Semis", "Banks", "Software", "Oil"]
    rows = [row(f"T{i}", 100, random.uniform(-10, 10), inds[i % 4]) for i in range(400)]
    shapes = ["up", "down", "chop", "up"]                # T0 up, T1 down, T2 chop, T3 up ...

    class Resp:
        def raise_for_status(self): pass
        def json(self): return {"data": rows}

    monkeypatch.setattr(build.requests, "post", lambda *a, **k: Resp())
    monkeypatch.setattr(build.yf, "download", lambda tickers, **k: trend_frame(
        tickers, lambda t: shapes[int(t[1:]) % 4]))
    monkeypatch.setattr(build, "OUTPUT", tmp_path / "index.html")
    build.main()
    page = (tmp_path / "index.html").read_text()
    assert "400 classified stocks" in page
    assert "Industries · 4" in page
    # Each industry gets one shape: Semis up, Banks down, Software chop, Oil up
    assert "Leading (200)" in page and "Lagging (100)" in page and "Mediocre (100)" in page
    charts = sorted(p.name for p in (tmp_path / "charts").iterdir())
    assert len(charts) == 400 and "T0.json" in charts     # one price file per stock


def test_main_refuses_to_publish_tiny_result(tmp_path, monkeypatch):
    class Resp:
        def raise_for_status(self): pass
        def json(self): return {"data": [row("A", 50, 1, "Tech")]}

    monkeypatch.setattr(build.requests, "post", lambda *a, **k: Resp())
    monkeypatch.setattr(build, "OUTPUT", tmp_path / "index.html")
    with pytest.raises(SystemExit):
        build.main()
    assert not (tmp_path / "index.html").exists()


# ---------- click-to-expand stock lists ----------
def test_summarise_keeps_stocks_split_by_class_best_first():
    stocks = ([dict(make("Semis", LEADING, p), symbol=f"NASDAQ:L{p}") for p in [1, 9, 5]] +
              [dict(make("Semis", MEDIOCRE, 0), symbol="NYSE:MID")] * 4 +
              [dict(make("Semis", LAGGING, None), symbol="NYSE:NOPERF")] +
              [dict(make("Semis", LAGGING, -3), symbol="NYSE:DOWN")] * 2)
    _, sections = build.summarise(stocks)
    ind = sections[MEDIOCRE][0]
    syms = {k: [s["symbol"] for s in ind["stocks"][k]] for k in build.ORDER}
    assert syms[LEADING] == ["NASDAQ:L9", "NASDAQ:L5", "NASDAQ:L1"]   # best 1M first
    assert len(syms[MEDIOCRE]) == 4
    assert syms[LAGGING][-1] == "NYSE:NOPERF"                          # missing 1M goes last
    assert sum(len(v) for v in syms.values()) == ind["n"]


def test_render_industry_is_clickable_and_lists_tickers():
    stocks = ([dict(make("Banks", LEADING, 3.0), symbol="NYSE:JPM")] * 6 +
              [dict(make("Banks", LAGGING, -4.0), symbol="NYSE:<BAD>")] * 4)
    totals, sections = build.summarise(stocks)
    page = build.render(totals, sections, "December 12, 2026")
    assert '<details class="card"><summary>' in page   # clicking opens it
    assert "Leaders · 6" in page
    assert "Mediocre · 0" in page
    assert "Lagging · 4" in page
    assert "<b>JPM</b>" in page and "NYSE:JPM" not in page   # exchange prefix removed
    assert "&lt;BAD&gt;" in page                              # tickers are escaped
    assert "1M -4.00%" in page


def test_ticker_strips_exchange():
    assert build.ticker("NASDAQ:AAPL") == "AAPL"
    assert build.ticker("AAPL") == "AAPL"



# ---------- daily charts (yFinance + Vela) ----------
def test_yahoo_symbol_and_file_names():
    assert build.yahoo_symbol("BRK.B") == "BRK-B"
    assert build.yahoo_symbol("AAPL") == "AAPL"
    assert build.chart_file("BRK.B") == "BRK.B.json"
    assert build.chart_file("../x") == ".._x.json"       # no sneaky paths


def test_bars_from_frame_skips_gaps_and_uses_ms():
    frame = fake_frame(["AAA"], days=3)["AAA"].copy()
    frame.iloc[1, frame.columns.get_loc("Close")] = float("nan")   # a missing day
    bars = build.bars_from_frame(frame)
    assert len(bars) == 2
    assert bars[0] == [1796083200000, 10.0, 12.0, 9.0, 11.0, 1000]  # 2026-12-01 in ms


def slow_bars(frame):
    """The old row-by-row version of bars_from_frame, kept here so the fast
    version can be checked against it number for number."""
    bars = []
    for ts, r in frame.iterrows():
        vals = [r.get(k) for k in ("Open", "High", "Low", "Close")]
        if any(v is None or v != v for v in vals):
            continue
        vol = r.get("Volume")
        vol = 0 if vol is None or vol != vol else int(vol)
        bars.append([int(ts.timestamp() * 1000)] + [round(float(v), 4) for v in vals] + [vol])
    return bars


def yahoo_like_frame(days=300, seed=7, tz="America/New_York"):
    """Random real-looking prices (floats with long decimals), a few gaps."""
    import numpy as np
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2024-12-13", periods=days, tz=tz)
    cols = ["Open", "High", "Low", "Close", "Adj Close", "Volume"]
    frame = pd.DataFrame(rng.random((days, 6)) * 500 + 0.01, index=idx, columns=cols)
    frame["Volume"] = (frame["Volume"] * 1e6).round()
    for _ in range(15):                                   # random missing values
        frame.iloc[rng.integers(days), rng.integers(6)] = float("nan")
    return frame


@pytest.mark.parametrize("tz", ["America/New_York", "UTC", None])
def test_fast_bars_match_the_old_row_by_row_version(tz):
    frame = yahoo_like_frame(tz=tz)
    assert build.bars_from_frame(frame) == slow_bars(frame)


def test_fast_bars_handle_odd_frames():
    frame = yahoo_like_frame(days=20)
    no_vol = frame.drop(columns="Volume")
    assert build.bars_from_frame(no_vol) == slow_bars(no_vol)      # volume 0
    assert all(b[5] == 0 for b in build.bars_from_frame(no_vol))
    assert build.bars_from_frame(frame.iloc[0:0]) == []             # no rows
    empty = frame.copy()
    empty["Close"] = float("nan")
    assert build.bars_from_frame(empty) == []                       # no prices at all
    assert build.bars_from_frame(frame.drop(columns="Low")) == []   # a column missing
    ints = fake_frame(["AAA"], days=4)["AAA"]                       # whole numbers
    assert build.bars_from_frame(ints) == slow_bars(ints)


def test_fast_bars_are_much_faster_than_row_by_row():
    import time
    frame = yahoo_like_frame(days=500)
    t = time.perf_counter()
    for _ in range(5):
        slow_bars(frame)
    slow = time.perf_counter() - t
    t = time.perf_counter()
    for _ in range(5):
        build.bars_from_frame(frame)
    fast = time.perf_counter() - t
    assert fast * 3 < slow, f"fast {fast:.3f}s vs slow {slow:.3f}s"   # really ~10x; 3x leaves room for noisy machines


def test_fetch_charts_batches_and_maps_share_classes(monkeypatch, fake_yahoo):
    monkeypatch.setattr(build, "CHART_BATCH", 2)
    out = build.fetch_charts(["AAPL", "BRK.B", "MSFT", "AAPL"])
    assert sorted(out) == ["AAPL", "BRK.B", "MSFT"]
    assert fake_yahoo == [["AAPL", "BRK-B"], ["MSFT"]]     # 2 per batch, Yahoo spelling
    assert len(out["MSFT"]) == 5


def test_fetch_charts_survives_a_failed_batch_and_missing_ticker(monkeypatch):
    monkeypatch.setattr(build, "CHART_BATCH", 2)

    def download(tickers, **kw):
        if "BAD" in tickers:
            raise RuntimeError("Yahoo said no")
        return fake_frame(tickers, missing={"GONE"})

    monkeypatch.setattr(build.yf, "download", download)
    out = build.fetch_charts(["AAA", "BAD", "GONE", "ZZZ"])
    assert sorted(out) == ["ZZZ"]       # AAA+BAD batch failed, GONE had no data


def test_refuses_to_publish_if_yahoo_is_down(tmp_path, monkeypatch):
    # Rankings now come from Yahoo prices, so with no Yahoo there is nothing
    # trustworthy to show - keep yesterday's page instead of a blank one.
    rows = [row(f"T{i}", 110, 1.0, "Semis") for i in range(150)]

    class Resp:
        def raise_for_status(self): pass
        def json(self): return {"data": rows}

    def boom(*a, **k):
        raise RuntimeError("no internet")

    monkeypatch.setattr(build.requests, "post", lambda *a, **k: Resp())
    monkeypatch.setattr(build.yf, "download", boom)
    monkeypatch.setattr(build, "OUTPUT", tmp_path / "index.html")
    with pytest.raises(SystemExit):
        build.main()
    assert not (tmp_path / "index.html").exists()


def test_render_stock_rows_open_charts():
    stocks = [dict(make("Banks", LEADING, 3.0), symbol="NYSE:BRK.B")] * 10
    totals, sections = build.summarise(stocks)
    page = build.render(totals, sections, "December 13, 2026")
    assert 'data-t="BRK.B" data-f="BRK.B.json"' in page
    assert build.VELA_URL in page and build.VELA_SRI in page
    assert 'timeframe:\'D\'' in page                       # daily by default
    assert 'id="modal"' in page


def test_charts_draw_the_same_averages_used_to_classify():
    # classify() uses the 9/21/50 EMAs, so the chart must show exactly those
    assert [(m["type"], m["length"]) for m in build.CHART_MAS] == [
        ("ema", 9), ("ema", 21), ("ema", 50)]
    totals, sections = build.summarise([make("Banks", LEADING)] * 10)
    page = build.render(totals, sections, "December 13, 2026")
    for n in (9, 21, 50):
        assert f'"type": "ema", "length": {n}' in page
    assert "addNativeIndicator(ma.type" in page


# ---------- dark mode ----------
def test_page_has_dark_mode_toggle_and_colours():
    totals, sections = build.summarise([make("Banks", LEADING)] * 10)
    page = build.render(totals, sections, "December 13, 2026")
    assert 'id="theme"' in page                              # the toggle button
    assert "[data-theme=dark]{" in page                      # dark colours exist
    assert "prefers-color-scheme: dark" in page              # follows the device by default
    assert "localStorage" in page                            # remembers the choice
    # the theme is set in <head>, before the page paints (no white flash)
    assert page.index(build.THEME_BOOT) < page.index("<body>")
    assert "theme:sp.chart||(dark()?'dark':'light')" in page   # charts match the page (Match page theme)
    assert "chart.setTheme(next)" in page                    # an open chart switches too


def test_no_hard_coded_page_colours_left_in_css():
    # every page colour comes from a variable, so dark mode can't miss a spot
    body_css = build.CSS.split("color-scheme:dark}", 1)[1]
    for c in ("#fff", "#1b2a3a", "#5b6b7c", "#e3e8ee"):
        assert c not in body_css


# ---------- A: what changed since yesterday ----------
@pytest.fixture(autouse=True)
def no_site_url(monkeypatch):
    monkeypatch.delenv("SITE_URL", raising=False)     # tests never read the live page


def sections_for(labels):
    """Build sections where each industry gets the given label."""
    stocks = []
    for name, cls in labels.items():
        stocks += [dict(make(name, cls, 1.0), symbol=f"NYSE:{name[:3].upper()}")] * 10
    return build.summarise(stocks)[1]


def test_changes_spots_moves_up_down_and_new():
    secs = sections_for({"Banks": LEADING, "Oil": LAGGING, "Semis": MEDIOCRE, "Fresh": LEADING})
    base = {"date": "2026-12-12",
            "labels": {"Banks": MEDIOCRE, "Oil": MEDIOCRE, "Semis": MEDIOCRE}}
    assert build.changes(secs, base) == {
        "Banks": ("up", MEDIOCRE), "Oil": ("down", MEDIOCRE), "Fresh": ("new", None)}


def test_no_baseline_means_no_arrows():
    secs = sections_for({"Banks": LEADING})
    assert build.changes(secs, None) == {}


def test_baseline_uses_yesterday_and_survives_a_same_day_rerun():
    yesterday = {"date": "2026-12-12", "labels": {"Banks": LAGGING}, "prev": None}
    base = build.baseline(yesterday, "2026-12-13")
    assert base == {"date": "2026-12-12", "labels": {"Banks": LAGGING}}
    # second run on the 13th: the live state is today's, so keep comparing with the 12th
    first_run = build.make_state(sections_for({"Banks": LEADING}), "2026-12-13", base)
    assert build.baseline(first_run, "2026-12-13") == base
    assert build.baseline(None, "2026-12-13") is None
    assert build.baseline({"oops": 1}, "2026-12-13") is None      # junk file is ignored


def test_fetch_prev_state_never_breaks_the_build(monkeypatch):
    class Resp:
        def __init__(self, code, data): self.status_code, self._d = code, data
        def json(self): return self._d

    assert build.fetch_prev_state(None) is None
    monkeypatch.setattr(build.requests, "get", lambda *a, **k: Resp(404, None))
    assert build.fetch_prev_state("https://x.test/") is None
    monkeypatch.setattr(build.requests, "get", lambda *a, **k: Resp(200, ["not", "a", "dict"]))
    assert build.fetch_prev_state("https://x.test/") is None

    def boom(*a, **k):
        raise RuntimeError("no internet")
    monkeypatch.setattr(build.requests, "get", boom)
    assert build.fetch_prev_state("https://x.test/") is None
    seen = []
    monkeypatch.setattr(build.requests, "get",
                        lambda url, **k: seen.append(url) or Resp(200, {"date": "d", "labels": {}}))
    assert build.fetch_prev_state("https://x.test/site/") == {"date": "d", "labels": {}}
    assert seen == ["https://x.test/site/state.json"]


def test_render_shows_arrows_and_summary_line():
    secs = sections_for({"Banks": LEADING, "Oil": LAGGING})
    base = {"date": "2026-12-12", "labels": {"Banks": MEDIOCRE, "Oil": LEADING}}
    page = build.render({LEADING: 10, MEDIOCRE: 0, LAGGING: 10}, secs, "December 13, 2026",
                        moves=build.changes(secs, base), base=base)
    assert "▲ up from Mediocre" in page and "▼ down from Leading" in page
    assert "Since December 12:" in page and "1 moved up" in page and "1 moved down" in page


def test_render_without_history_says_so():
    secs = sections_for({"Banks": LEADING})
    page = build.render({LEADING: 10, MEDIOCRE: 0, LAGGING: 0}, secs, "December 13, 2026")
    assert "No earlier day to compare with yet" in page
    assert "▲" not in page.split("<footer>")[0]


def test_main_compares_with_the_live_page(tmp_path, monkeypatch):
    random.seed(1)
    inds = ["Semis", "Banks", "Software", "Oil"]
    rows = [row(f"T{i}", 100, random.uniform(-10, 10), inds[i % 4]) for i in range(400)]
    shapes = ["up", "down", "chop", "up"]

    class Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"data": rows}

    class Prev:
        status_code = 200
        def json(self): return {"date": "2000-01-01",
                                "labels": {"Semis": LAGGING, "Banks": LAGGING}}

    monkeypatch.setenv("SITE_URL", "https://example.test/")
    monkeypatch.setattr(build.requests, "post", lambda *a, **k: Resp())
    monkeypatch.setattr(build.requests, "get", lambda *a, **k: Prev())
    monkeypatch.setattr(build.yf, "download", lambda tickers, **k: trend_frame(
        tickers, lambda t: shapes[int(t[1:]) % 4]))
    monkeypatch.setattr(build, "OUTPUT", tmp_path / "index.html")
    build.main()
    page = (tmp_path / "index.html").read_text()
    assert "▲ up from Lagging" in page                       # Semis went Lagging -> Leading
    assert "Since January 1:" in page
    state = json.loads((tmp_path / "state.json").read_text())
    assert state["labels"]["Semis"] == LEADING and state["labels"]["Banks"] == LAGGING
    assert state["prev"]["date"] == "2000-01-01"


# ---------- B: top leaders ----------
def test_top_leaders_best_first_and_capped():
    stocks = ([dict(make("Semis", LEADING, p), symbol=f"NYSE:L{p}") for p in range(30)] +
              [dict(make("Oil", LAGGING, 99), symbol="NYSE:LAG")] +
              [dict(make("Banks", LEADING, None), symbol="NYSE:NONE")])
    build.summarise(stocks)
    top = build.top_leaders(stocks, n=5)
    assert [s["symbol"] for s in top] == ["NYSE:L29", "NYSE:L28", "NYSE:L27", "NYSE:L26", "NYSE:L25"]
    assert all(s["class"] == LEADING for s in build.top_leaders(stocks, n=100))
    assert build.top_leaders(stocks, n=100)[-1]["symbol"] == "NYSE:NONE"   # no 1M goes last


def test_render_top_leaders_are_clickable_and_show_industry():
    stocks = [dict(make("R&D Labs", LEADING, 4.0), symbol="NYSE:ABC")] * 10
    totals, sections = build.summarise(stocks)
    page = build.render(totals, sections, "December 13, 2026", leaders=stocks[:1])
    assert "Top leaders · 1" in page
    assert '<div class="lgroup"><h4>R&amp;D Labs · 1</h4>' in page      # industry heading, escaped
    # at the bottom: after every industry group, just before the footer
    assert page.index("Lagging ·") < page.index("Top leaders") < page.index("<footer>")
    no_leaders = build.render(totals, sections, "December 13, 2026")
    assert "Top leaders" not in no_leaders


def test_main_writes_charts_for_top_leaders_too(tmp_path, monkeypatch):
    # a leader whose industry is too small to show still gets a chart file
    rows = [row(f"T{i}", 100, 1.0, "Semis") for i in range(150)] + [row("SOLO", 100, 50.0, "Tiny")]
    class Resp:
        def raise_for_status(self): pass
        def json(self): return {"data": rows}
    monkeypatch.setattr(build.requests, "post", lambda *a, **k: Resp())
    monkeypatch.setattr(build.yf, "download", lambda tickers, **k: trend_frame(tickers, lambda t: "up"))
    monkeypatch.setattr(build, "OUTPUT", tmp_path / "index.html")
    build.main()
    page = (tmp_path / "index.html").read_text()
    assert '<h4>Tiny · 1</h4><div class="srow lrow' in page and "<b>SOLO</b>" in page
    assert (tmp_path / "charts" / "SOLO.json").exists()


# ---------- D: ticker search ----------
def test_render_has_search_box_with_every_ticker():
    stocks = ([dict(make("Banks", LEADING, 1.0), symbol="NYSE:JPM")] * 5 +
              [dict(make("Banks", LAGGING, 1.0), symbol="NYSE:BRK.B")] * 5)
    totals, sections = build.summarise(stocks)
    page = build.render(totals, sections, "December 13, 2026")
    assert 'id="search"' in page and 'list="tickers"' in page
    assert '<option value="BRK.B">' in page and '<option value="JPM">' in page
    assert page.count('<option value="JPM">') == 1                   # no duplicates
    assert "is not on today\\u2019s page" in page


# ---------- Export button for Top leaders (TradingView watchlist) ----------
def test_leaders_watchlist_is_tradingview_format_best_first():
    leaders = [{"symbol": "NASDAQ:NVDA"}, {"symbol": "NYSE:BRK.B"}, {"symbol": "AMEX:SPY"}, {}]
    assert build.leaders_watchlist(leaders) == "NASDAQ:NVDA,NYSE:BRK.B,AMEX:SPY\n"   # one group keeps its order
    assert build.leaders_watchlist([]) == "\n"


def test_render_has_export_button_hidden_in_screenshots():
    stocks = [dict(make("Banks", LEADING, 4.0), symbol="NYSE:ABC")] * 10
    totals, sections = build.summarise(stocks)
    page = build.render(totals, sections, "December 14, 2026", leaders=stocks[:1], file_date="2026-12-14")
    assert 'href="top-leaders.txt" download="top-leaders-2026-12-14.txt"' in page
    assert "Export to TradingView" in page
    # it sits inside a .tools element, which the Discord screenshot hides
    i = page.index('class="export"')
    assert page.rfind('<span class="tools">', 0, i) > page.index("Top leaders")
    # the list still follows its heading directly (the screenshot code relies on it)
    assert '</div><div class="leaders">' in page
    assert 'class="export"' not in build.render(totals, sections, "December 14, 2026")  # no list, no button


def test_main_writes_the_watchlist_file(tmp_path, monkeypatch):
    rows = [{"s": f"NASDAQ:T{i}", "d": [f"T{i}", 100, float(i), "Semis", 5e9, 1_000_000]} for i in range(150)]
    class Resp:
        def raise_for_status(self): pass
        def json(self): return {"data": rows}
    monkeypatch.setattr(build.requests, "post", lambda *a, **k: Resp())
    monkeypatch.setattr(build.yf, "download", lambda tickers, **k: trend_frame(tickers, lambda t: "up"))
    monkeypatch.setattr(build, "OUTPUT", tmp_path / "index.html")
    build.main()
    syms = (tmp_path / "top-leaders.txt").read_text().strip().split(",")
    assert len(syms) == build.TOP_LEADERS
    assert syms[:2] == ["NASDAQ:T149", "NASDAQ:T148"]     # best 1M first, with exchange


# ---------- Top leaders must be above all of Martin's EMAs ----------
def lead(sym, perf, price):
    """A Leading stock (9 EMA 110 > 21 EMA 105 > 50 EMA 100) at a given price."""
    return dict(make("Semis", LEADING, perf), symbol=sym, last_close=price)


def test_top_leaders_only_keeps_stocks_above_all_three_emas():
    stocks = [lead("NYSE:ABOVE", 5, 111),       # above 9, 21 and 50: kept
              lead("NYSE:ON9", 9, 110),         # sitting on the 9 EMA: not above it
              lead("NYSE:UNDER9", 8, 107),      # under the 9, above 21 and 50
              lead("NYSE:UNDER21", 7, 102),     # under 9 and 21
              lead("NYSE:UNDER50", 6, 95)]      # under all three
    build.summarise(stocks)
    assert [s["symbol"] for s in build.top_leaders(stocks)] == ["NYSE:ABOVE"]


def test_top_leaders_can_be_fewer_than_20_on_a_weak_day():
    stocks = ([lead(f"NYSE:A{i}", i, 120) for i in range(5)] +
              [lead(f"NYSE:B{i}", 50 + i, 104) for i in range(30)])     # strong 1M but under the 9 EMA
    build.summarise(stocks)
    top = build.top_leaders(stocks)
    assert len(top) == 5 and all(s["symbol"].startswith("NYSE:A") for s in top)
    totals, sections = build.summarise(stocks)
    page = build.render(totals, sections, "December 14, 2026", leaders=top)
    assert "Top leaders · 5" in page
    assert "above the 9, 21 and 50 EMA" in page


def test_add_emas_remembers_the_latest_yahoo_close():
    up = [[0, 0, 0, 0, 50 + i, 0] for i in range(100)]
    s = build.add_emas([{"symbol": "NYSE:UP"}], {"UP": up})[0]
    assert s["last_close"] == 149
    assert build.above_all_emas(s)                      # a steady climb sits above all three
    down = [[0, 0, 0, 0, 200 - i, 0] for i in range(100)]
    assert not build.above_all_emas(build.add_emas([{"symbol": "NYSE:DN"}], {"DN": down})[0])


# ---------- chart themes ----------
import re as _re
import shutil
import subprocess

COLOR = _re.compile(r"^(#[0-9a-fA-F]{6}|rgba\(\d{1,3},\d{1,3},\d{1,3},(0(\.\d+)?|1)\))$")


def luminance(hex_color):
    rgb = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a, b):
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def test_theme_list_has_page_default_and_the_tradingview_looks():
    assert build.DEFAULT_CHART_THEME == "page"
    assert build.CHART_THEMES["page"]["chart"] is None          # follows light / dark mode
    for key in ("cream", "grey", "mono", "bw"):
        assert key in build.CHART_THEMES
    assert build.CHART_THEMES["cream"]["chart"]["background"] == "#fff9c4"   # pale yellow
    assert build.CHART_THEMES["grey"]["chart"]["background"] == "#b2b2b2"    # mid grey


@pytest.mark.parametrize("key", list(build.CHART_THEMES))
def test_every_theme_is_complete_and_readable(key):
    t = build.CHART_THEMES[key]
    assert t["label"]
    assert len(t["emas"]) == 3 and all(COLOR.match(c) for c in t["emas"])   # 9 / 21 / 50
    if t["chart"] is not None:
        # Vela needs all seven fields of a theme object
        assert set(t["chart"]) == {"background", "textColor", "gridColor", "borderColor",
                                   "upColor", "downColor", "fontFamily"}
        for k, v in t["chart"].items():
            if k != "fontFamily":
                assert COLOR.match(v), (k, v)
        assert contrast(t["chart"]["textColor"], t["chart"]["background"]) >= 4.5  # axis labels readable
        # up and down candles must look different from each other and from the background
        assert t["chart"]["upColor"] != t["chart"]["downColor"]
    for part in ("ribbon",):
        if t[part]:
            assert COLOR.match(t[part]["up"]) and COLOR.match(t[part]["down"])
    if t["ema200"]:
        assert COLOR.match(t["ema200"]["color"]) and 1 <= t["ema200"]["width"] <= 6
    if t["candles"]:
        assert all(COLOR.match(v) for k, v in t["candles"].items() if k.endswith("Color"))


def test_tradingview_looks_have_white_and_black_candles_ribbon_and_thick_200():
    for key in ("cream", "grey"):
        t = build.CHART_THEMES[key]
        assert (t["chart"]["upColor"], t["chart"]["downColor"]) == ("#ffffff", "#000000")
        assert t["candles"]["borderUpColor"] == "#000000"     # white candles get a black outline
        assert t["ribbon"] and t["ema200"]["color"] == "#000000" and t["ema200"]["width"] >= 3


def test_page_has_theme_menu_and_theme_code():
    totals, sections = build.summarise([make("Banks", LEADING)] * 10)
    page = build.render(totals, sections, "December 14, 2026")
    assert 'id="ctheme"' in page and 'aria-label="Chart theme"' in page
    assert '"cream": {"label": "Cream (TradingView style)"' in page
    assert "registerRendererLayer" in page and "localStorage.setItem(KEY" in page
    assert "renderer.applyConfig({candles:sp.candles})" in page


def test_charts_have_enough_history_for_the_200_ema():
    assert build.CHART_PERIOD == "2y"          # ~500 trading days, so the 200 EMA spans the view


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js to run the page's JavaScript")
def test_page_javascript_parses_and_its_ema_matches_python(tmp_path):
    totals, sections = build.summarise([make("Banks", LEADING)] * 10)
    page = build.render(totals, sections, "December 14, 2026")
    js = "\n;\n".join(_re.findall(r"<script>(.*?)</script>", page, _re.S))
    script = tmp_path / "page.js"
    script.write_text(js)
    assert subprocess.run(["node", "--check", str(script)], capture_output=True).returncode == 0
    vals = [100 + ((i * 37) % 23) - i * 0.1 for i in range(300)]
    check = tmp_path / "ema.js"
    check.write_text(build.THEME_JS.replace("var TH=", "var CHART_THEMES={},DEFAULT_CHART_THEME='page',"
                                            "CHART_MAS=[];var localStorage={getItem(){}};var TH=")
                     + f"\nconst s=TH.emaSeries({vals},21);console.log(JSON.stringify([s[19],s[20],s[299]]));")
    out = subprocess.run(["node", str(check)], capture_output=True, text=True, check=True).stdout
    before, first, last = json.loads(out)
    assert before is None
    assert abs(first - build.ema(vals[:21], 21)) < 1e-9
    assert abs(last - build.ema(vals, 21)) < 1e-9


@pytest.mark.parametrize("key", list(build.CHART_THEMES))
def test_every_theme_says_how_to_colour_volume(key):
    v = build.CHART_THEMES[key]["volume"]
    assert v is None or (COLOR.match(v["up"]) and COLOR.match(v["down"]) and v["up"] != v["down"])



# ---------- Top 50, grouped by industry ----------
def test_top_leaders_is_50():
    assert build.TOP_LEADERS == 50
    stocks = [dict(make("Semis", LEADING, p), symbol=f"NYSE:L{p}", last_close=999) for p in range(80)]
    build.summarise(stocks)
    top = build.top_leaders(stocks)
    assert len(top) == 50 and top[0]["symbol"] == "NYSE:L79" and top[-1]["symbol"] == "NYSE:L30"


def test_leaders_grouped_by_industry_a_to_z_best_first_inside():
    leaders = [{"symbol": "A:SEMI1", "industry": "Semiconductors"},
               {"symbol": "A:bank1", "industry": "banks"},           # lower-case still sorts as B
               {"symbol": "A:SEMI2", "industry": "Semiconductors"},
               {"symbol": "A:AIR1", "industry": "Airlines"},
               {"symbol": "A:BANK2", "industry": "banks"},
               {"symbol": "A:X", "industry": None}]                   # no industry -> "Other"
    groups = build.leaders_by_industry(leaders)
    assert [g for g, _ in groups] == ["Airlines", "banks", "Other", "Semiconductors"]
    assert [s["symbol"] for s in dict(groups)["Semiconductors"]] == ["A:SEMI1", "A:SEMI2"]
    assert [s["symbol"] for s in dict(groups)["banks"]] == ["A:bank1", "A:BANK2"]
    # the TradingView export follows the page order
    assert build.leaders_watchlist(leaders) == "A:AIR1,A:bank1,A:BANK2,A:X,A:SEMI1,A:SEMI2\n"


def test_render_shows_industry_groups_in_order():
    stocks = [dict(make("Semis", LEADING, 9.0), symbol="NYSE:S1", last_close=999),
              dict(make("Airlines", LEADING, 5.0), symbol="NYSE:A1", last_close=999),
              dict(make("Semis", LEADING, 3.0), symbol="NYSE:S2", last_close=999)]
    totals, sections = build.summarise(stocks * 4)
    page = build.render(totals, sections, "December 15, 2026", leaders=stocks)
    block = page[page.index('<div class="leaders">'):page.index("<footer>")]
    assert block.index("<h4>Airlines · 1</h4>") < block.index("<h4>Semis · 2</h4>")
    assert block.index("<b>S1</b>") < block.index("<b>S2</b>")          # best 1M first inside
    assert "grouped by industry A–Z" in page
    assert "The 50 leading stocks" in page


# ---------- rank and % Leading arrows ----------
def mixed_sections(spec):
    """spec: {industry: (leading, mediocre, lagging) stock counts}."""
    stocks = []
    for name, (l, m, g) in spec.items():
        stocks += ([make(name, LEADING)] * l + [make(name, MEDIOCRE)] * m + [make(name, LAGGING)] * g)
    return build.summarise(stocks)[1]


def test_industry_stats_ranks_by_most_leading_then_least_lagging():
    secs = mixed_sections({"Semis": (8, 2, 0), "Banks": (5, 5, 0), "Oil": (5, 0, 5), "Retail": (1, 1, 8)})
    st = build.industry_stats(secs)
    assert {n: s["rank"] for n, s in st.items()} == {"Semis": 1, "Banks": 2, "Oil": 3, "Retail": 4}
    assert st["Semis"]["leading"] == 80.0 and st["Retail"]["leading"] == 10.0


def test_deltas_count_places_and_percent():
    secs = mixed_sections({"Semis": (8, 2, 0), "Banks": (5, 5, 0), "Oil": (5, 0, 5), "Fresh": (1, 1, 8)})
    base = {"date": "2026-12-18", "stats": {
        "Semis": {"rank": 4, "leading": 50.0},    # climbed 3 places, +30%
        "Banks": {"rank": 2, "leading": 50.0},    # same place, same %
        "Oil": {"rank": 1, "leading": 62.4}}}     # fell 2 places, -12.4% -> -12
    d = build.deltas(secs, base)
    pick = lambda x: {k: x[k] for k in ("rank", "rank_change", "leading_change")}
    assert pick(d["Semis"]) == {"rank": 1, "rank_change": 3, "leading_change": 30}
    assert pick(d["Banks"]) == {"rank": 2, "rank_change": 0, "leading_change": 0}
    assert pick(d["Oil"]) == {"rank": 3, "rank_change": -2, "leading_change": -12}
    assert pick(d["Fresh"]) == {"rank": 4, "rank_change": None, "leading_change": None}   # new: no arrows


def test_deltas_without_history_still_give_ranks():
    secs = mixed_sections({"Semis": (8, 2, 0), "Banks": (5, 5, 0)})
    for base in (None, {"date": "2026-12-18", "labels": {}}):        # none, or an old state file
        d = build.deltas(secs, base)
        assert d["Semis"] == {"rank": 1, "rank_change": None, "leading_change": None, "pos_change": None}


def test_state_saves_stats_and_baseline_reads_them_back():
    secs = mixed_sections({"Semis": (8, 2, 0), "Banks": (5, 5, 0)})
    state = build.make_state(secs, "2026-12-18", None)
    assert state["stats"]["Semis"] == {"rank": 1, "leading": 80.0, "group": LEADING, "pos": 1}
    base = build.baseline(json.loads(json.dumps(state)), "2026-12-19")   # as tomorrow reads it
    assert base["stats"] == state["stats"] and base["date"] == "2026-12-18"
    # a re-run later the same day keeps comparing with the 18th
    again = build.make_state(secs, "2026-12-19", base)
    assert build.baseline(again, "2026-12-19")["stats"] == state["stats"]


def test_delta_arrow_text_and_colour():
    up = build.delta_arrow(3, "", "places", "December 18")
    assert 'class="delta up"' in up and ">▲3<" in up and 'title="Up 3 places since December 18"' in up
    down = build.delta_arrow(-12, "%", "in stocks Leading", "December 18")
    assert 'class="delta down"' in down and ">▼12%<" in down
    assert build.delta_arrow(0, "", "places", "x") == "" and build.delta_arrow(None, "", "places", "x") == ""


def test_render_shows_rank_without_arrow_and_percent_arrow():
    secs = mixed_sections({"Semis": (8, 2, 0), "Banks": (5, 5, 0), "Oil": (5, 0, 5)})
    base = {"date": "2026-12-18", "labels": {"Semis": LEADING, "Banks": MEDIOCRE, "Oil": MEDIOCRE},
            "stats": {"Semis": {"rank": 3, "leading": 70.0}, "Banks": {"rank": 2, "leading": 50.0},
                      "Oil": {"rank": 1, "leading": 70.0}}}
    page = build.render({LEADING: 18, MEDIOCRE: 7, LAGGING: 5}, secs, "December 19, 2026",
                        moves=build.changes(secs, base), base=base)
    semis = page[page.index(">Semis<"):page.index("</summary>", page.index(">Semis<"))]
    assert "Rank #1</span>" in semis and ">▲10%<" in semis     # no arrow after the rank
    assert ">▲2<" not in semis and "places since" not in semis
    banks = page[page.index(">Banks<"):page.index("</summary>", page.index(">Banks<"))]
    assert "Rank #2" in banks and "delta" not in banks              # unchanged: no arrows
    oil = page[page.index(">Oil<"):page.index("</summary>", page.index(">Oil<"))]
    assert "Rank #3</span>" in oil and ">▼20%<" in oil and ">▼2<" not in oil


def test_main_saves_stats_for_tomorrow(tmp_path, monkeypatch):
    rows = [row(f"T{i}", 100, 1.0, ["Semis", "Banks"][i % 2]) for i in range(150)]
    class Resp:
        def raise_for_status(self): pass
        def json(self): return {"data": rows}
    monkeypatch.setattr(build.requests, "post", lambda *a, **k: Resp())
    monkeypatch.setattr(build.yf, "download", lambda tickers, **k: trend_frame(tickers, lambda t: "up"))
    monkeypatch.setattr(build, "OUTPUT", tmp_path / "index.html")
    build.main()
    state = json.loads((tmp_path / "state.json").read_text())
    assert set(state["stats"]) == {"Semis", "Banks"}
    assert sorted(s["rank"] for s in state["stats"].values()) == [1, 2]
    assert "Rank #1" in (tmp_path / "index.html").read_text()



# ---------- arrows for moves inside the same group ----------
def test_stats_record_group_and_place_on_the_page():
    secs = mixed_sections({"Semis": (8, 2, 0), "Banks": (6, 4, 0), "Oil": (1, 2, 7), "Retail": (2, 1, 7)})
    st = build.industry_stats(secs)
    assert (st["Semis"]["group"], st["Semis"]["pos"]) == (LEADING, 1)
    assert (st["Banks"]["group"], st["Banks"]["pos"]) == (LEADING, 2)
    # both 70% Lagging, so the page lists them by name: Oil 1st, Retail 2nd
    assert (st["Oil"]["group"], st["Oil"]["pos"]) == (LAGGING, 1)
    assert (st["Retail"]["group"], st["Retail"]["pos"]) == (LAGGING, 2)


def test_pos_change_counts_places_within_the_same_group_only():
    secs = mixed_sections({"Semis": (8, 2, 0), "Banks": (7, 3, 0), "Media": (6, 4, 0), "Oil": (1, 2, 7)})
    base = {"date": "2026-12-18", "stats": {
        "Semis": {"rank": 3, "leading": 60.0, "group": LEADING, "pos": 3},   # 3rd -> 1st: up 2
        "Banks": {"rank": 1, "leading": 70.0, "group": LEADING, "pos": 1},   # 1st -> 2nd: down 1
        "Media": {"rank": 2, "leading": 60.0, "group": MEDIOCRE, "pos": 1},  # changed group: no count
        "Oil": {"rank": 4, "leading": 10.0, "group": LAGGING, "pos": 1}}}    # same place: 0
    d = build.deltas(secs, base)
    assert d["Semis"]["pos_change"] == 2
    assert d["Banks"]["pos_change"] == -1
    assert d["Media"]["pos_change"] is None
    assert d["Oil"]["pos_change"] == 0


def test_older_state_without_places_gives_no_place_arrows():
    secs = mixed_sections({"Semis": (8, 2, 0)})
    base = {"date": "2026-12-18", "stats": {"Semis": {"rank": 1, "leading": 70.0}}}   # from before this change
    assert build.deltas(secs, base)["Semis"]["pos_change"] is None


def test_card_shows_place_arrow_next_to_name_but_not_for_group_changes():
    secs = mixed_sections({"Semis": (8, 2, 0), "Banks": (7, 3, 0), "Media": (6, 4, 0)})
    base = {"date": "2026-12-18",
            "labels": {"Semis": LEADING, "Banks": LEADING, "Media": MEDIOCRE},
            "stats": {"Semis": {"rank": 3, "leading": 60.0, "group": LEADING, "pos": 3},
                      "Banks": {"rank": 1, "leading": 70.0, "group": LEADING, "pos": 1},
                      "Media": {"rank": 2, "leading": 60.0, "group": MEDIOCRE, "pos": 1}}}
    page = build.render({LEADING: 21, MEDIOCRE: 9, LAGGING: 0}, secs, "December 19, 2026",
                        moves=build.changes(secs, base), base=base)
    name_line = lambda n: page[page.index(f">{n}<"):page.index('<span class="chev">', page.index(f">{n}<"))]
    assert ">▲2<" in name_line("Semis") and 'title="Up 2 places in Leading since December 18"' in name_line("Semis")
    assert ">▼1<" in name_line("Banks") and "Down 1 place in Leading" in name_line("Banks")
    assert "up from Mediocre" in name_line("Media") and "delta" not in name_line("Media")
    assert "Rank #1</span>" in page          # still no arrow after the rank


# ---------- Leaders near the 50 SMA (within 2 ATR) ----------
def test_atr_matches_tradingview_wilder_by_hand():
    random.seed(3)
    bars, c = [], 100.0
    for i in range(60):
        o = c + random.uniform(-1, 1)
        h, lo = o + random.uniform(0, 3), o - random.uniform(0, 3)
        c = random.uniform(lo, h)
        bars.append([i, o, h, lo, c, 1000])
    df = pd.DataFrame(bars, columns=["t", "o", "h", "l", "c", "v"])
    tr = pd.concat([df.h - df.l, (df.h - df.c.shift()).abs(), (df.l - df.c.shift()).abs()], axis=1).max(axis=1)
    tr.iloc[0] = df.h.iloc[0] - df.l.iloc[0]
    want = tr.iloc[:14].mean()
    for v in tr.iloc[14:]:
        want = (want * 13 + v) / 14
    assert build.atr(bars) == pytest.approx(want)
    assert build.atr(bars[:13]) is None


def test_atr_of_a_steady_range():
    bars = [[i, 10, 12, 9, 11, 0] for i in range(30)]       # every true range is 3
    assert build.atr(bars) == pytest.approx(3)


def test_add_emas_works_out_distance_from_50_sma_in_atrs():
    bars = [[i, 99, 101, 99, 100.0, 0] for i in range(59)] + [[59, 100, 106, 100, 105.0, 0]]
    s = {"symbol": "NYSE:X"}
    build.add_emas([s], {"X": bars})
    assert s["SMA_50"] == pytest.approx((49 * 100 + 105) / 50)
    assert s["atr_above_sma"] == pytest.approx((105 - s["SMA_50"]) / s["ATR_14"])
    assert s["ATR_14"] == pytest.approx((2 * 13 + 6) / 14)    # last true range 6, the rest 2


def near(sym, atr_above, perf=1.0, cls=LEADING):
    s = dict(make("Semis", cls, perf), symbol=sym, last_close=999)
    s["atr_above_sma"] = atr_above
    return s


def test_near_sma_leaders_keeps_only_leaders_within_2_atr():
    stocks = [near("A:IN", 1.0, 5), near("A:EDGE", 2.0, 4), near("A:FAR", 2.01, 9),
              near("A:NEG", -0.5, 3), near("A:NOATR", None, 8),
              near("A:LAG", 0.5, 7, LAGGING), dict(near("A:BELOW", 0.5, 6), last_close=1)]
    build.summarise(stocks)
    got = [s["symbol"] for s in build.near_sma_leaders(stocks)]
    # best 1M first; 2.0 counts, 2.01 does not; just under the SMA is still within 2 ATR
    assert got == ["A:IN", "A:EDGE", "A:NEG"]


def test_near_sma_leaders_capped_at_50_best_first():
    stocks = [near(f"A:S{p}", 1.0, p) for p in range(80)]
    build.summarise(stocks)
    got = build.near_sma_leaders(stocks)
    assert len(got) == 50 and got[0]["symbol"] == "A:S79" and got[-1]["symbol"] == "A:S30"


def test_render_near_section_after_top_leaders_with_atr():
    stocks = [near(f"A:S{p}", 1.234, p) for p in range(10)]
    totals, sections = build.summarise(stocks)
    page = build.render(totals, sections, "December 13, 2026", leaders=stocks[:3], near=stocks[:4],
                        file_date="2026-12-13")
    assert "Leaders near the 50&nbsp;SMA&nbsp;· 4" in page
    assert page.index("Top leaders · 3") < page.index('id="near"') < page.index("<footer>")
    assert "1.2× ATR" in page and 'class="leaders near"' in page
    assert 'href="near-50sma-leaders.txt" download="near-50sma-leaders-2026-12-13.txt"' in page
    # the Top leaders list itself shows no ATR
    top = page[page.index("Top leaders · 3"):page.index('id="near"')]
    assert "× ATR" not in top
    empty = build.render(totals, sections, "December 13, 2026", leaders=stocks[:3], near=[])
    assert "Leaders near the 50&nbsp;SMA&nbsp;· 0" in empty and "No leader is within 2 ATR" in empty
    assert 'id="near"' not in build.render(totals, sections, "December 13, 2026")


def test_main_writes_near_list_and_its_charts(tmp_path, monkeypatch):
    rows = [row(f"T{i}", 100, float(i), "Semis") for i in range(150)]

    class Resp:
        def raise_for_status(self): pass
        def json(self): return {"data": rows}
    monkeypatch.setattr(build.requests, "post", lambda *a, **k: Resp())
    monkeypatch.setattr(build.yf, "download", lambda tickers, **k: trend_frame(tickers, lambda t: "up"))
    monkeypatch.setattr(build, "MAX_ATR_ABOVE", 1000)        # the fake trend is far above its SMA
    monkeypatch.setattr(build, "OUTPUT", tmp_path / "index.html")
    build.main()
    page = (tmp_path / "index.html").read_text()
    assert "Leaders near the 50&nbsp;SMA&nbsp;· 50" in page
    wl = (tmp_path / "near-50sma-leaders.txt").read_text().strip().split(",")
    assert len(wl) == 50
    for sym in wl:
        assert (tmp_path / "charts" / build.chart_file(build.ticker(sym))).exists()


# ---------- NEW tags, ADR%, earnings warnings ----------
from datetime import date as _date, datetime as _dt   # noqa: E402


def test_adr_pct_formula():
    bars = [[i, 10, 11, 10, 10.5, 0] for i in range(25)]      # high/low = 1.1 every day
    assert build.adr_pct(bars) == pytest.approx(10.0)
    bars[-1] = [24, 10, 12, 10, 11, 0]                          # one 20% day in the last 20
    assert build.adr_pct(bars) == pytest.approx(100 * ((19 * 1.1 + 1.2) / 20 - 1))
    assert build.adr_pct(bars[:19]) is None
    assert build.adr_pct([[i, 1, 1, 0, 1, 0] for i in range(25)]) is None   # a zero low can't divide


def test_add_emas_sets_adr():
    bars = [[i, 100, 103, 100, 101.0, 0] for i in range(60)]
    s = {"symbol": "NYSE:X"}
    build.add_emas([s], {"X": bars})
    assert s["ADR"] == pytest.approx(3.0)


def test_new_on_list_only_with_an_earlier_list():
    today = [{"symbol": "A:OLD"}, {"symbol": "A:FRESH"}]
    base = {"lists": {"top": ["A:OLD", "A:GONE"], "near": []}}
    assert build.new_on_list(base, "top", today) == {"A:FRESH"}
    assert build.new_on_list(base, "near", today) == {"A:OLD", "A:FRESH"}
    assert build.new_on_list({"labels": {}}, "top", today) == set()       # older state: no tags
    assert build.new_on_list(None, "top", today) == set()


def test_state_remembers_lists_and_baseline_passes_them_on():
    secs = sections_for({"Banks": LEADING})
    lists = build.list_symbols([{"symbol": "A:X"}], [{"symbol": "A:Y"}])
    state = build.make_state(secs, "2026-12-22", None, lists)
    assert state["lists"] == {"top": ["A:X"], "near": ["A:Y"]}
    base = build.baseline(json.loads(json.dumps(state)), "2026-12-23")
    assert base["lists"] == lists
    # a re-run on the same day still compares with the day before
    again = build.make_state(secs, "2026-12-23", base, lists)
    assert build.baseline(again, "2026-12-23")["lists"] == lists


@pytest.mark.parametrize("cal,want", [
    ({"Earnings Date": [_date(2026, 12, 30), _date(2027, 1, 5)]}, _date(2026, 12, 30)),
    ({"Earnings Date": [_date(2026, 12, 1)]}, None),                  # already happened
    ({"Earnings Date": [_dt(2027, 1, 2, 21, 0)]}, _date(2027, 1, 2)),
    ({"Earnings Date": "2027-01-04"}, _date(2027, 1, 4)),
    ({}, None), (None, None), ({"Earnings Date": ["junk"]}, None),
    (pd.DataFrame({0: [pd.Timestamp("2027-01-07")]}, index=["Earnings Date"]), _date(2027, 1, 7)),
])
def test_earnings_date_reads_yfinance_calendar(cal, want):
    assert build.earnings_date(cal, _date(2026, 12, 23)) == want


def test_fetch_earnings_survives_failures(monkeypatch):
    asked = []

    class T:
        def __init__(self, sym):
            asked.append(sym)
            if sym == "BAD":
                raise RuntimeError("Yahoo said no")
            self.calendar = {"Earnings Date": [_date(2026, 12, 28)]} if sym != "NONE" else {}

    monkeypatch.setattr(build.yf, "Ticker", T)
    got = build.fetch_earnings(["AAA", "BRK.B", "BAD", "NONE", "AAA"], _date(2026, 12, 23))
    assert got == {"AAA": _date(2026, 12, 28), "BRK.B": _date(2026, 12, 28)}
    assert asked[0] == "AAA"                                     # one on its own first
    # once each in Yahoo spelling, then one retry of the two that got nothing
    assert sorted(asked) == ["AAA", "BAD", "BAD", "BRK-B", "NONE", "NONE"]
    assert build.fetch_earnings([], _date(2026, 12, 23)) == {}


def test_earnings_soon_window():
    t = _date(2026, 12, 23)
    e = {"A": t, "B": _date(2027, 1, 2), "C": _date(2027, 1, 3), "D": _date(2026, 12, 20)}
    assert build.earnings_soon(e, t) == {"A": 0, "B": 10}


def test_leader_row_tags_adr_and_grey():
    s = dict(make("Semis", LEADING, 5.0), symbol="NYSE:ABC", ADR=6.25, atr_above_sma=1.0)
    row = build.leader_row(s, show_atr=True, new=True, earn_in=7)
    assert ">NEW<" in row and "📅7d" in row and 'title="Earnings in 7 days"' in row
    assert "ADR 6.2%" in row or "ADR 6.3%" in row
    assert row.index("ADR") < row.index("× ATR") < row.index("1M +5.00%")
    assert "lowadr" not in row
    plain = build.leader_row(dict(s, ADR=2.0))
    assert "lowadr" in plain and "NEW" not in plain and "📅" not in plain and "× ATR" not in plain
    assert "📅today" in build.leader_row(s, earn_in=0)
    assert "ADR" not in build.leader_row(dict(s, ADR=None))


def test_render_passes_tags_to_each_list():
    stocks = [dict(make("Semis", LEADING, p), symbol=f"NYSE:S{p}", last_close=999, atr_above_sma=1.0)
              for p in range(6)]
    totals, sections = build.summarise(stocks)
    page = build.render(totals, sections, "December 23, 2026", leaders=stocks[:3], near=stocks[3:],
                        new={"top": {"NYSE:S1"}, "near": {"NYSE:S4"}}, soon={"S2": 3, "S5": 9})
    top = page[page.index("Top leaders ·"):page.index('id="near"')]
    nr = page[page.index('id="near"'):page.index("<footer>")]
    tag = 'title="Not on this list at the last update"'
    assert top.count(tag) == 1 and 'data-t="S1"' in top.split(tag)[0].rsplit("srow", 1)[1]
    assert nr.count(tag) == 1 and 'data-t="S4"' in nr.split(tag)[0].rsplit("srow", 1)[1]
    assert "📅3d" in top and "📅9d" in nr


def test_main_tags_new_leaders_and_earnings(tmp_path, monkeypatch):
    rows = [row(f"T{i}", 100, float(i), "Semis") for i in range(150)]
    yesterday = {"date": "2026-12-22", "labels": {"Semis": LEADING},
                 "lists": {"top": [f"T{i}" for i in range(149, 101, -1)], "near": []}}

    class Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"data": rows}

    class Prev(Resp):
        def json(self): return yesterday

    class T:
        def __init__(self, sym):
            self.calendar = {"Earnings Date": [_dt.now(build.timezone.utc).date()]} if sym == "T149" else {}

    monkeypatch.setattr(build.requests, "post", lambda *a, **k: Resp())
    monkeypatch.setattr(build.requests, "get", lambda url, **k: Prev() if url.endswith("state.json") else Resp())
    monkeypatch.setattr(build.yf, "download", lambda tickers, **k: trend_frame(tickers, lambda t: "up"))
    monkeypatch.setattr(build.yf, "Ticker", T)
    monkeypatch.setattr(build.rotation, "build_data", lambda *a, **k: None)
    monkeypatch.setenv("SITE_URL", "https://example.test/")
    monkeypatch.setattr(build, "OUTPUT", tmp_path / "index.html")
    build.main()
    page = (tmp_path / "index.html").read_text()
    top = page[page.index("Top leaders ·"):page.index('id="near"')]
    assert top.count('title="Not on this list at the last update"') == 2                      # T100 and T101 joined; T102-T149 were there
    assert "📅today" in top
    state = json.loads((tmp_path / "state.json").read_text())
    assert len(state["lists"]["top"]) == 50 and "T100" in state["lists"]["top"]


# ---------- universe: companies worth $1B and up ----------
def test_screener_asks_for_companies_worth_1bn_and_up(monkeypatch):
    sent = []

    class Resp:
        def raise_for_status(self): pass
        def json(self): return {"data": [row("NYSE:A", 50, 2.0, "Tech")]}

    monkeypatch.setattr(build.requests, "post", lambda url, json=None, **k: sent.append(json) or Resp())
    build.fetch_stocks()
    caps = [f["right"] for f in sent[0]["filter"] if f["left"] == "market_cap_basic"]
    assert caps == [1_000_000_000] and build.MIN_MARKET_CAP == 1_000_000_000


# ---------- earnings: Yahoo retry + Nasdaq backup ----------
def test_fetch_earnings_retries_after_invalid_crumb(monkeypatch):
    """Yahoo refuses the first round (yFinance then just returns nothing);
    the slow retry with a fresh key gets the dates."""
    seen, resets = {}, []

    class T:
        def __init__(self, sym):
            seen[sym] = seen.get(sym, 0) + 1
            self.calendar = {} if seen[sym] == 1 else {"Earnings Date": [_date(2026, 12, 30)]}

    monkeypatch.setattr(build.yf, "Ticker", T)
    monkeypatch.setattr(build, "reset_yahoo_session", lambda: resets.append(1))
    got = build.fetch_earnings([f"T{i}" for i in range(20)], _date(2026, 12, 26))
    assert len(got) == 20 and set(got.values()) == {_date(2026, 12, 30)}
    assert resets == [1] and set(seen.values()) == {2}


def test_fetch_earnings_no_retry_when_all_found(monkeypatch):
    resets = []

    class T:
        def __init__(self, sym):
            self.calendar = {"Earnings Date": [_date(2027, 1, 20)]}

    monkeypatch.setattr(build.yf, "Ticker", T)
    monkeypatch.setattr(build, "reset_yahoo_session", lambda: resets.append(1))
    assert len(build.fetch_earnings(["A", "B"], _date(2026, 12, 26))) == 2 and resets == []


def test_reset_yahoo_session_clears_the_key_and_never_breaks(monkeypatch):
    # the test setup swaps reset_yahoo_session for a stand-in, so load the real one
    src = Path(build.__file__).read_text()
    ns = {}
    exec(src[src.index("def reset_yahoo_session"):src.index("def fetch_earnings")], ns)

    class Fake:
        _crumb, _cookie = "old", "old"
    fake_mod = type(sys)("yfinance.data")
    fake_mod.YfData = lambda: Fake
    monkeypatch.setitem(sys.modules, "yfinance.data", fake_mod)
    ns["reset_yahoo_session"]()
    assert Fake._crumb is None and Fake._cookie is None
    monkeypatch.setitem(sys.modules, "yfinance.data", None)     # import fails -> no error
    ns["reset_yahoo_session"]()


class NasdaqResp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def test_nasdaq_earnings_reads_weekdays_and_survives_bad_days():
    from conftest import REAL_NASDAQ_EARNINGS as nasdaq
    asked = []
    days = {
        "2026-12-28": NasdaqResp(200, {"data": {"rows": [{"symbol": "aaa"}, {"symbol": "BRK/B"}]}}),
        "2026-12-29": NasdaqResp(403, {}),
        "2026-12-30": NasdaqResp(200, {"data": None}),
        "2026-12-31": NasdaqResp(200, ValueError("not json")),
        "2027-01-01": NasdaqResp(200, {"data": {"rows": [{"symbol": "AAA"}, {"symbol": "ZZZ"}, None]}}),
    }

    def get(url, params=None, headers=None, timeout=None):
        asked.append(params["date"])
        assert url == build.NASDAQ_EARNINGS and "Mozilla" in headers["User-Agent"]
        return days.get(params["date"], NasdaqResp(200, {"data": {"rows": []}}))

    got = nasdaq(_date(2026, 12, 26), days=7, get=get)       # Sat 26 Dec to Sat 2 Jan
    assert asked == ["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01"]  # weekdays only
    assert got == {"AAA": _date(2026, 12, 28), "BRK.B": _date(2026, 12, 28), "ZZZ": _date(2027, 1, 1)}


def test_nasdaq_earnings_survives_no_network():
    from conftest import REAL_NASDAQ_EARNINGS as nasdaq

    def get(*a, **k):
        raise build.requests.ConnectionError("blocked")
    assert nasdaq(_date(2026, 12, 28), get=get) == {}


def test_merge_earnings_prefers_yahoo_then_nasdaq():
    y = {"AAA": _date(2027, 1, 5)}
    n = {"AAA": _date(2027, 1, 6), "BRK.B": _date(2027, 1, 7), "XYZ": _date(2027, 1, 8)}
    assert build.merge_earnings(["AAA", "BRK.B", "QQQ"], y, n) == {"AAA": _date(2027, 1, 5),
                                                                   "BRK.B": _date(2027, 1, 7)}


def test_main_uses_nasdaq_when_yahoo_refuses(tmp_path, monkeypatch):
    rows = [row(f"T{i}", 100, float(i), "Semis") for i in range(150)]

    class Resp:
        def raise_for_status(self): pass
        def json(self): return {"data": rows}

    today = _dt.now(build.timezone.utc).date()
    monkeypatch.setattr(build.requests, "post", lambda *a, **k: Resp())
    monkeypatch.setattr(build.yf, "download", lambda tickers, **k: trend_frame(tickers, lambda t: "up"))
    monkeypatch.setattr(build.rotation, "build_data", lambda *a, **k: None)
    monkeypatch.setattr(build, "nasdaq_earnings", lambda d, days=None, get=None: {"T149": today})
    monkeypatch.setattr(build, "OUTPUT", tmp_path / "index.html")
    build.main()
    page = (tmp_path / "index.html").read_text()
    assert "📅today" in page[page.index("Top leaders ·"):]
