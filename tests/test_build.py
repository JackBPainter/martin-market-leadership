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
    return {"symbol": "X", "close": f, "EMA_FAST": f, "EMA_MID": m, "EMA_SLOW": s,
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
    assert "theme:dark()?'dark':'light'" in page             # charts match the page
    assert "chart.setTheme(next)" in page                    # an open chart switches too


def test_no_hard_coded_page_colours_left_in_css():
    # every page colour comes from a variable, so dark mode can't miss a spot
    body_css = build.CSS.split("color-scheme:dark}", 1)[1]
    for c in ("#fff", "#1b2a3a", "#5b6b7c", "#e3e8ee"):
        assert c not in body_css
