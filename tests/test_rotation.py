"""Tests for the Sector Rotation Map (rotation.py). Nothing here talks to Yahoo."""
import json
import math
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import build  # noqa: E402
import rotation  # noqa: E402

TICKERS = [t for t, _, _ in rotation.SECTORS]


def make_closes(days=340, rs_of=None, spy=None):
    """Fake closes. rs_of(ticker, i) gives the sector/SPY ratio on day i (default 1.0)."""
    idx = pd.bdate_range(end="2026-12-18", periods=days)
    spy = spy or (lambda i: 400 * (1 + 0.001 * i))
    out = {"SPY": pd.Series([spy(i) for i in range(days)], index=idx)}
    for t in TICKERS:
        f = rs_of or (lambda _t, _i: 1.0)
        out[t] = pd.Series([spy(i) * f(t, i) for i in range(days)], index=idx)
    return out


def yahoo_frame(closes):
    """Shape closes like yf.download(..., group_by='ticker')."""
    data = {}
    for t, s in closes.items():
        for f in ("Open", "High", "Low", "Close", "Adj Close", "Volume"):
            data[(t, f)] = s.values if f != "Volume" else [1000] * len(s)
    idx = next(iter(closes.values())).index
    return pd.DataFrame(data, index=idx, columns=pd.MultiIndex.from_tuples(list(data)))


def sector(data, t):
    return next(s for s in data["sectors"] if s["t"] == t)


# ---------- quadrants ----------
@pytest.mark.parametrize("x,y,q", [
    (101, 101, "LEADING"), (100, 100, "LEADING"), (100, 99.9, "WEAKENING"),
    (99.9, 99.9, "LAGGING"), (99.9, 100, "IMPROVING"), (105, 95, "WEAKENING"),
])
def test_quadrant_boundaries(x, y, q):
    assert rotation.quadrant(x, y) == q


# ---------- the maths ----------
def test_flat_relative_strength_sits_on_the_centre():
    data = rotation.rotation_data(make_closes())
    for s in data["sectors"]:
        assert set(s["x"]) == {100.0} and set(s["y"]) == {100.0} and set(s["c"]) == {0.0}


def test_keeps_one_year_plus_the_oldest_trail():
    data = rotation.rotation_data(make_closes(days=400))
    assert len(data["sessions"]) == rotation.KEEP == 261
    assert all(len(s[k]) == 261 for s in data["sectors"] for k in "xyc")
    assert data["sessions"][-1] == "2026-12-18" and data["asof"] == "2026-12-18"
    assert data["live"] is False and data["bench"] == "SPY"
    assert [s["t"] for s in data["sectors"]] == TICKERS
    assert sector(data, "XLRE")["label"] == "REITs" and sector(data, "XLU")["name"] == "Utilities"


def test_matches_the_formulas_by_hand():
    rs = lambda t, i: 1 + 0.002 * i + 0.01 * math.sin(i / 7)   # noqa: E731
    closes = make_closes(rs_of=rs)
    data = rotation.rotation_data(closes)
    ratio = closes["XLK"] / closes["SPY"]
    n = len(ratio)

    def x_at(j):
        return 100 * ratio.iloc[j] / ratio.iloc[j - 49:j + 1].mean()

    s = sector(data, "XLK")
    assert s["x"][-1] == pytest.approx(x_at(n - 1), abs=0.001)
    assert s["y"][-1] == pytest.approx(100 * x_at(n - 1) / x_at(n - 11), abs=0.001)
    assert s["c"][-1] == pytest.approx(100 * (ratio.iloc[-1] / ratio.iloc[-11] - 1), abs=0.01)


def test_outperformer_leads_and_underperformer_lags():
    def rs(t, i):
        if t == "XLK":
            return 1.0005 ** (i * i / 40)       # beating SPY, faster and faster
        if t == "XLU":
            return 0.9995 ** (i * i / 40)       # trailing SPY, faster and faster
        return 1.0
    data = rotation.rotation_data(make_closes(rs_of=rs))
    k, u = sector(data, "XLK"), sector(data, "XLU")
    assert rotation.quadrant(k["x"][-1], k["y"][-1]) == "LEADING" and k["c"][-1] > 0
    assert rotation.quadrant(u["x"][-1], u["y"][-1]) == "LAGGING" and u["c"][-1] < 0


def test_too_little_history_gives_nothing():
    assert rotation.rotation_data(make_closes(days=60)) is None    # needs 59 warm-up + 10
    assert rotation.rotation_data(make_closes(days=69))["sessions"][-1] == "2026-12-18"


def test_needs_spy_and_drops_a_missing_sector():
    closes = make_closes()
    no_spy = {k: v for k, v in closes.items() if k != "SPY"}
    assert rotation.rotation_data(no_spy) is None
    del closes["XLC"]
    data = rotation.rotation_data(closes)
    assert len(data["sectors"]) == 10 and "XLC" not in [s["t"] for s in data["sectors"]]


def test_only_uses_days_every_fund_traded():
    closes = make_closes(days=200)
    gap = closes["XLE"].index[-3]
    closes["XLE"] = closes["XLE"].drop(gap)
    data = rotation.rotation_data(closes)
    assert gap.strftime("%Y-%m-%d") not in data["sessions"]
    assert data["sessions"][-1] == "2026-12-18"


# ---------- fetching ----------
def test_fetch_closes_asks_yahoo_once_for_everything(monkeypatch):
    calls = []
    closes = make_closes(days=100)

    def download(tickers, **kw):
        calls.append((list(tickers), kw))
        return yahoo_frame(closes)

    monkeypatch.setattr(rotation.yf, "download", download)
    out = rotation.fetch_closes(datetime(2026, 12, 19, tzinfo=timezone.utc))
    (syms, kw), = calls
    assert syms == ["SPY"] + TICKERS
    assert kw["start"] == "2025-08-06" and kw["interval"] == "1d" and kw["auto_adjust"] is False
    assert sorted(out) == sorted(["SPY"] + TICKERS)
    assert out["XLK"].iloc[-1] == pytest.approx(closes["XLK"].iloc[-1])


def test_build_data_uses_yahoo_when_it_works(monkeypatch):
    monkeypatch.setattr(rotation.yf, "download", lambda t, **k: yahoo_frame(make_closes()))
    monkeypatch.setattr(rotation.requests, "get", lambda *a, **k: pytest.fail("no fallback needed"))
    data = rotation.build_data("https://example.test/site")
    assert len(data["sectors"]) == 11


def test_build_data_falls_back_to_the_live_site(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("Yahoo is down")

    class Resp:
        status_code = 200
        def json(self): return {"sessions": ["2026-12-17"], "sectors": [{"t": "XLK"}]}

    asked = []
    monkeypatch.setattr(rotation.yf, "download", boom)
    monkeypatch.setattr(rotation.requests, "get", lambda url, **k: asked.append(url) or Resp())
    data = rotation.build_data("https://example.test/site/")
    assert asked == ["https://example.test/site/rotation.json"]
    assert data["sessions"] == ["2026-12-17"]


def test_build_data_gives_up_quietly(monkeypatch):
    monkeypatch.setattr(rotation.yf, "download", lambda t, **k: pd.DataFrame())

    class Resp:
        status_code = 404
        def json(self): return {}

    monkeypatch.setattr(rotation.requests, "get", lambda *a, **k: Resp())
    assert rotation.build_data("https://example.test") is None
    assert rotation.build_data(None) is None


# ---------- the page ----------
def test_section_is_empty_without_data():
    assert rotation.section(None) == ""


def test_section_embeds_data_safely():
    data = rotation.rotation_data(make_closes())
    data["sectors"][0]["name"] = "</script><b>x"
    out = rotation.section(data)
    assert '<rotation-map data-src="rrg-data">' in out
    assert "</script><b>" not in out.split('id="rrg-data">', 1)[1].split("</script>", 1)[0]
    blob = out.split('id="rrg-data">', 1)[1].split("</script>", 1)[0]
    assert json.loads(blob)["sectors"][0]["name"] == "</script><b>x"
    assert "customElements.define('rotation-map'" in out


def test_render_places_the_map_between_industries_and_leaders():
    from test_build import make
    stocks = [dict(make("Banks", build.LEADING, 1.0), symbol=f"NYSE:A{i}") for i in range(6)]
    totals, sections = build.summarise(stocks)
    leaders = build.top_leaders(stocks)
    data = rotation.rotation_data(make_closes())
    page = build.render(totals, sections, "December 18, 2026", leaders, rrg=data)
    assert page.index("Industries ·") < page.index("<rotation-map") < page.index('class="leaders"')
    assert "<rotation-map" not in build.render(totals, sections, "December 18, 2026", leaders)


def test_main_writes_rotation_json(tmp_path, monkeypatch):
    import random
    from test_build import row, trend_frame
    random.seed(1)
    rows = [row(f"T{i}", 100, random.uniform(-10, 10), "Semis") for i in range(150)]

    class Resp:
        def raise_for_status(self): pass
        def json(self): return {"data": rows}

    data = rotation.rotation_data(make_closes())
    monkeypatch.setattr(build.requests, "post", lambda *a, **k: Resp())
    monkeypatch.setattr(build.yf, "download", lambda tickers, **k: trend_frame(tickers, lambda t: "up"))
    monkeypatch.setattr(build.rotation, "build_data", lambda site, now=None: data)
    monkeypatch.setattr(build, "OUTPUT", tmp_path / "index.html")
    build.main()
    assert json.loads((tmp_path / "rotation.json").read_text()) == data
    assert "<rotation-map" in (tmp_path / "index.html").read_text()


# ---------- in a real browser ----------
def demo_data():
    """Sectors spread round the map, so every quadrant and label case shows up."""
    phase = {t: k * 2 * math.pi / len(TICKERS) for k, t in enumerate(TICKERS)}

    def rs(t, i):
        return 1 + 0.06 * math.sin(i / 25 + phase[t]) + (0.0004 * i if t == "XLK" else 0)
    return rotation.rotation_data(make_closes(days=400, rs_of=rs))


@pytest.fixture(scope="module")
def page():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    html = ("<!DOCTYPE html><html><head><meta charset='utf-8'></head>"
            "<body style='background:#0e1422;margin:0;padding:20px'><div style='max-width:900px'>"
            + rotation.section(demo_data()) + "</div></body></html>")
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None)
        pg = browser.new_page(viewport={"width": 960, "height": 900})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.set_content(html)
        pg.wait_for_selector(".rrg-s")
        pg.errors = errors
        yield pg
        browser.close()


def domain(pg):
    return [float(v) for v in pg.get_attribute(".rrg-plot svg", "data-domain").split(",")]


def test_ui_draws_every_sector_with_3m_default(page):
    assert page.errors == []
    assert page.locator(".rrg-s").count() == 11
    assert page.locator(".rrg-dot[r='5']").count() == 11
    assert page.inner_text(".rrg-tfs button.on") == "3M"
    assert page.inner_text(".rrg-title") == "Rotation Map"
    texts = page.locator("svg text").all_text_contents()
    for q in ("IMPROVING", "LEADING", "LAGGING", "WEAKENING"):
        assert f"■ {q}" in texts
    assert page.inner_text(".rrg-date") == "Dec 18"
    s = page.locator(".rrg-slider")
    assert int(s.get_attribute("max")) - int(s.get_attribute("min")) == 62


def test_ui_trail_has_ten_points(page):
    pts = page.locator(".rrg-s[data-t=XLK] polyline").first.get_attribute("points").split()
    assert len(pts) == 10


def test_ui_dot_colour_matches_quadrant(page):
    data = demo_data()
    colours = {"LEADING": "#00d294", "WEAKENING": "#f59e0b", "LAGGING": "#fb2c36", "IMPROVING": "#7d76ff"}
    for s in data["sectors"]:
        q = rotation.quadrant(s["x"][-1], s["y"][-1])
        assert page.get_attribute(f".rrg-s[data-t={s['t']}] .rrg-dot", "fill") == colours[q]


def test_ui_centre_keeps_18_percent_from_every_edge(page):
    x0, x1, y0, y1 = domain(page)
    for lo, hi in ((x0, x1), (y0, y1)):
        assert (100 - lo) / (hi - lo) >= 0.179 and (hi - 100) / (hi - lo) >= 0.179


def test_ui_labels_never_overlap(page):
    boxes = [[float(v) for v in b.split(",")] for b in
             page.eval_on_selector_all(".rrg-s", "gs=>gs.map(g=>g.dataset.box)")]
    assert len(boxes) == 11
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert not (a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3])


def test_ui_hover_dims_others_and_shows_tooltip(page):
    page.hover(".rrg-s[data-t=XLK] .rrg-dot")
    assert page.locator("svg.rrg-hl").count() == 1
    assert page.get_attribute(".rrg-s[data-t=XLK]", "class") == "rrg-s on"
    tip = page.inner_text(".rrg-tt")
    for bit in ("Technology", "XLK", "RS-Ratio", "RS-Momentum", "10-session change"):
        assert bit in tip
    page.mouse.move(2, 2)
    assert page.locator("svg.rrg-hl").count() == 0


def test_ui_axes_stay_put_while_scrubbing(page):
    fitted = domain(page)
    s = page.locator(".rrg-slider")
    lo = int(s.get_attribute("min"))
    s.evaluate("(e,v)=>{e.value=v;e.dispatchEvent(new Event('input'))}", lo)
    a = domain(page)
    s.evaluate("(e,v)=>{e.value=v;e.dispatchEvent(new Event('input'))}", lo + 30)
    assert domain(page) == a                       # locked: no rescale mid-replay
    assert a != fitted
    assert page.inner_text(".rrg-date") != "Dec 18"
    s.evaluate("(e,v)=>{e.value=v;e.dispatchEvent(new Event('input'));e.dispatchEvent(new Event('change'))}",
               int(s.get_attribute("max")))
    assert domain(page) == fitted                  # back at the latest session: fitted again


def test_ui_play_runs_and_pauses(page):
    page.click(".rrg-play")
    assert page.inner_text(".rrg-play") == "⏸ Pause"
    page.wait_for_timeout(500)
    assert page.inner_text(".rrg-date") != "Dec 18"
    page.click(".rrg-play")
    assert page.inner_text(".rrg-play") == "▶ Play"


def test_ui_one_day_disables_replay(page):
    page.click(".rrg-tfs button:text('1D')")
    assert page.is_disabled(".rrg-play") and page.is_disabled(".rrg-slider")
    page.click(".rrg-tfs button:text('1Y')")
    assert not page.is_disabled(".rrg-play")
    s = page.locator(".rrg-slider")
    assert int(s.get_attribute("max")) - int(s.get_attribute("min")) == 251
    assert page.inner_text(".rrg-date") == "Dec 18"


def test_ui_redraws_on_resize(page):
    page.set_viewport_size({"width": 420, "height": 900})
    page.wait_for_timeout(200)
    assert int(page.get_attribute(".rrg-plot svg", "width")) < 420
    assert page.locator(".rrg-s").count() == 11
    page.set_viewport_size({"width": 960, "height": 900})
    page.wait_for_timeout(200)
    assert page.errors == []


def test_ui_labels_avoid_the_corner_names(page):
    page.set_viewport_size({"width": 400, "height": 900})
    page.wait_for_timeout(200)
    corners = page.eval_on_selector_all(
        ".rrg-plot svg > text", "ts=>ts.filter(t=>t.textContent.startsWith('■')).map(t=>{const b=t.getBBox();return [b.x,b.y,b.width,b.height]})")
    boxes = [[float(v) for v in b.split(",")] for b in
             page.eval_on_selector_all(".rrg-s", "gs=>gs.map(g=>g.dataset.box)")]
    assert len(corners) == 4
    for a in boxes:
        for b in corners:
            assert not (a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3])
    page.set_viewport_size({"width": 960, "height": 900})
    page.wait_for_timeout(200)
