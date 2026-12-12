import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build  # noqa: E402
from build import LEADING, MEDIOCRE, LAGGING  # noqa: E402


# ---------- classify ----------
def test_leading_when_price_above_rising_trend():
    assert build.classify(110, 105, 100) == LEADING


def test_lagging_when_price_below_falling_trend():
    assert build.classify(90, 95, 100) == LAGGING


@pytest.mark.parametrize("close,ema,sma", [
    (104, 105, 100),   # dipped under 20 EMA in an uptrend
    (106, 95, 100),    # bouncing above 20 EMA in a downtrend
    (100, 100, 100),   # flat
])
def test_mixed_signals_are_mediocre(close, ema, sma):
    assert build.classify(close, ema, sma) == MEDIOCRE


# ---------- industry label ----------
def test_largest_share_wins():
    assert build.industry_label({LEADING: 6, MEDIOCRE: 3, LAGGING: 1}) == LEADING
    assert build.industry_label({LEADING: 0, MEDIOCRE: 1, LAGGING: 12}) == LAGGING


def test_ties_go_to_mediocre():
    assert build.industry_label({LEADING: 5, MEDIOCRE: 2, LAGGING: 5}) == MEDIOCRE
    assert build.industry_label({LEADING: 4, MEDIOCRE: 4, LAGGING: 2}) == MEDIOCRE


# ---------- parse_response ----------
def row(sym, close, ema, sma, perf, ind, vol=1_000_000):
    return {"s": sym, "d": [sym, close, ema, sma, perf, ind, 5e9, vol]}


def test_parse_drops_missing_values_and_thin_volume():
    data = {"data": [
        row("A", 50, 48, 45, 2.0, "Tech"),
        row("B", 50, None, 45, 2.0, "Tech"),         # missing EMA
        row("C", 50, 48, 45, 2.0, None),             # missing industry
        row("D", 10, 9, 8, 1.0, "Tech", vol=100),    # $1k dollar volume
    ]}
    out = build.parse_response(data)
    assert [s["symbol"] for s in out] == ["A"]


# ---------- summarise ----------
def make(ind, cls, perf=0.0):
    prices = {LEADING: (110, 105, 100), LAGGING: (90, 95, 100), MEDIOCRE: (104, 105, 100)}[cls]
    c, e, s = prices
    return {"symbol": "X", "close": c, "EMA20": e, "SMA50": s, "Perf.1M": perf, "industry": ind}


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
    rows = []
    for i in range(400):
        sma = 100
        ema = random.uniform(90, 110)
        close = random.uniform(85, 115)
        rows.append(row(f"T{i}", close, ema, sma, random.uniform(-10, 10), inds[i % 4]))

    class Resp:
        def raise_for_status(self): pass
        def json(self): return {"data": rows}

    monkeypatch.setattr(build.requests, "post", lambda *a, **k: Resp())
    monkeypatch.setattr(build, "OUTPUT", tmp_path / "index.html")
    build.main()
    page = (tmp_path / "index.html").read_text()
    assert "400 classified stocks" in page
    assert "Industries · 4" in page


def test_main_refuses_to_publish_tiny_result(tmp_path, monkeypatch):
    class Resp:
        def raise_for_status(self): pass
        def json(self): return {"data": [row("A", 50, 48, 45, 1, "Tech")]}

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
